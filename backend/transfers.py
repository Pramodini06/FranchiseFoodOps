from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from expiry import (
    create_synchronized_batch,
    deduct_inventory_fefo,
    local_today_iso,
    sync_all_inventory_quantities,
    sync_inventory_quantity,
)

TRANSFER_STATUSES = (
    'Pending',
    'Approved',
    'Rejected',
    'Dispatched',
    'Partially Received',
    'Received',
    'Cancelled',
)


def init_transfers_db(db_fn: Callable[[], Any]) -> None:
    con = db_fn()
    con.executescript(
        '''
        CREATE TABLE IF NOT EXISTS stock_transfers(
            id TEXT PRIMARY KEY,
            source_branch_id TEXT NOT NULL,
            destination_branch_id TEXT NOT NULL,
            source_inventory_id TEXT NOT NULL,
            destination_inventory_id TEXT,
            ingredient_name TEXT NOT NULL,
            category TEXT NOT NULL,
            unit TEXT NOT NULL,
            requested_qty REAL NOT NULL CHECK(requested_qty > 0),
            dispatched_qty REAL NOT NULL DEFAULT 0 CHECK(dispatched_qty >= 0),
            received_qty REAL NOT NULL DEFAULT 0 CHECK(received_qty >= 0),
            discrepancy_qty REAL NOT NULL DEFAULT 0 CHECK(discrepancy_qty >= 0),
            in_transit_qty REAL NOT NULL DEFAULT 0 CHECK(in_transit_qty >= 0),
            status TEXT NOT NULL,
            reason TEXT NOT NULL,
            remarks TEXT NOT NULL DEFAULT '',
            rejection_reason TEXT NOT NULL DEFAULT '',
            dispatch_note TEXT NOT NULL DEFAULT '',
            vehicle_ref TEXT NOT NULL DEFAULT '',
            discrepancy_reason TEXT NOT NULL DEFAULT '',
            requested_by TEXT NOT NULL,
            approved_by TEXT,
            dispatched_by TEXT,
            received_by TEXT,
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL,
            approved_at TEXT,
            dispatched_at TEXT,
            received_at TEXT,
            updated_at TEXT NOT NULL,
            CHECK(source_branch_id != destination_branch_id),
            FOREIGN KEY(source_branch_id) REFERENCES branches(id),
            FOREIGN KEY(destination_branch_id) REFERENCES branches(id),
            FOREIGN KEY(source_inventory_id) REFERENCES inventory_items(id),
            FOREIGN KEY(destination_inventory_id) REFERENCES inventory_items(id),
            FOREIGN KEY(requested_by) REFERENCES users(id),
            FOREIGN KEY(approved_by) REFERENCES users(id),
            FOREIGN KEY(dispatched_by) REFERENCES users(id),
            FOREIGN KEY(received_by) REFERENCES users(id)
        );

        CREATE INDEX IF NOT EXISTS idx_transfers_branches_status
            ON stock_transfers(source_branch_id, destination_branch_id, status, created_at DESC);

        CREATE TABLE IF NOT EXISTS transfer_batch_items(
            id TEXT PRIMARY KEY,
            transfer_id TEXT NOT NULL,
            source_batch_id TEXT NOT NULL,
            destination_batch_id TEXT,
            batch_number TEXT NOT NULL,
            received_date TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            unit_cost REAL NOT NULL DEFAULT 0,
            dispatched_qty REAL NOT NULL CHECK(dispatched_qty > 0),
            received_qty REAL NOT NULL DEFAULT 0 CHECK(received_qty >= 0),
            discrepancy_qty REAL NOT NULL DEFAULT 0 CHECK(discrepancy_qty >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(transfer_id) REFERENCES stock_transfers(id) ON DELETE CASCADE,
            FOREIGN KEY(source_batch_id) REFERENCES inventory_batches(id),
            FOREIGN KEY(destination_batch_id) REFERENCES inventory_batches(id)
        );

        CREATE TABLE IF NOT EXISTS transfer_events(
            id TEXT PRIMARY KEY,
            transfer_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor_id TEXT,
            actor_name TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY(transfer_id) REFERENCES stock_transfers(id) ON DELETE CASCADE,
            FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE SET NULL
        );
        '''
    )
    con.commit()
    con.close()


class TransferCreateIn(BaseModel):
    sourceBranchId: str
    destinationBranchId: str
    sourceInventoryId: str
    quantity: float = Field(gt=0, le=1000000)
    reason: str = Field(min_length=2, max_length=200)
    remarks: str = Field(default='', max_length=400)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class TransferRejectIn(BaseModel):
    reason: str = Field(min_length=2, max_length=240)


class TransferDispatchIn(BaseModel):
    dispatchNote: str = Field(default='', max_length=300)
    vehicleRef: str = Field(default='', max_length=120)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class TransferReceiveIn(BaseModel):
    receivedQty: float = Field(ge=0, le=1000000)
    discrepancyQty: float = Field(default=0, ge=0, le=1000000)
    discrepancyReason: str = Field(default='', max_length=300)
    note: str = Field(default='', max_length=300)
    idempotencyKey: str | None = Field(default=None, max_length=120)


def _next_transfer_id(con: Any) -> str:
    prefix = f"TRF-{datetime.now().strftime('%y%m')}-"
    row = con.execute(
        "SELECT COALESCE(MAX(CAST(substr(id, 10) AS INTEGER)), 1000) + 1 FROM stock_transfers WHERE id LIKE ?",
        (f'{prefix}%',),
    ).fetchone()
    return f'{prefix}{row[0]}'


def build_transfers_router(
    *,
    db_fn: Callable[[], Any],
    stamp_fn: Callable[[], str],
    current_user_dep: Callable[..., dict[str, Any]],
    allowed_branch_ids_fn: Callable[[dict[str, Any]], set[str]],
    require_fn: Callable[[dict[str, Any], list[str]], None],
) -> APIRouter:
    router = APIRouter(prefix='/api', tags=['transfers'])
    allowed_roles = ['Super Admin', 'Franchise Owner', 'Branch Manager']

    def _check_transfer_access(user: dict[str, Any], transfer: Any) -> set[str]:
        allowed = allowed_branch_ids_fn(user)
        if transfer['source_branch_id'] not in allowed and transfer['destination_branch_id'] not in allowed:
            raise HTTPException(403, 'You do not have access to this transfer')
        return allowed

    def _hydrate_transfer(con: Any, row: Any, user: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
        d = dict(row)
        for col in ('requested_qty', 'dispatched_qty', 'received_qty', 'discrepancy_qty', 'in_transit_qty'):
            d[col] = round(float(d[col]), 4)
        src_allowed = d['source_branch_id'] in allowed
        dst_allowed = d['destination_branch_id'] in allowed
        d['permissions'] = {
            'canApprove': d['status'] == 'Pending' and src_allowed,
            'canReject': d['status'] == 'Pending' and src_allowed,
            'canDispatch': d['status'] == 'Approved' and src_allowed,
            'canReceive': d['status'] in {'Dispatched', 'Partially Received'} and dst_allowed and d['in_transit_qty'] > 0,
            'canCancel': d['status'] in {'Pending', 'Approved'} and (src_allowed or dst_allowed),
        }
        return d

    def _fetch_transfer_detail(con: Any, transfer_id: str, user: dict[str, Any]) -> dict[str, Any]:
        row = con.execute(
            '''SELECT t.*,
                      sb.name AS sourceBranchName, sb.short AS sourceBranchShort,
                      db.name AS destinationBranchName, db.short AS destinationBranchShort,
                      ru.name AS requestedByName,
                      au.name AS approvedByName,
                      du.name AS dispatchedByName,
                      rcu.name AS receivedByName
               FROM stock_transfers t
               JOIN branches sb ON sb.id = t.source_branch_id
               JOIN branches db ON db.id = t.destination_branch_id
               LEFT JOIN users ru ON ru.id = t.requested_by
               LEFT JOIN users au ON au.id = t.approved_by
               LEFT JOIN users du ON du.id = t.dispatched_by
               LEFT JOIN users rcu ON rcu.id = t.received_by
               WHERE t.id = ?''',
            (transfer_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, 'Transfer request not found')
        allowed = _check_transfer_access(user, row)
        data = _hydrate_transfer(con, row, user, allowed)
        data['batches'] = [
            dict(b)
            for b in con.execute(
                'SELECT * FROM transfer_batch_items WHERE transfer_id=? ORDER BY expiry_date ASC, batch_number ASC',
                (transfer_id,),
            ).fetchall()
        ]
        data['events'] = [
            dict(e)
            for e in con.execute(
                'SELECT * FROM transfer_events WHERE transfer_id=? ORDER BY created_at ASC',
                (transfer_id,),
            ).fetchall()
        ]
        return data

    def _log_event(con: Any, transfer_id: str, event_type: str, user: dict[str, Any], note: str, now: str) -> None:
        con.execute(
            'INSERT INTO transfer_events(id,transfer_id,event_type,actor_id,actor_name,note,created_at) VALUES(?,?,?,?,?,?,?)',
            (f'te-{uuid4().hex[:10]}', transfer_id, event_type, user['id'], user['name'], note, now),
        )

    @router.get('/transfers/options')
    def get_transfer_options(user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        allowed = allowed_branch_ids_fn(user)
        con = db_fn()
        con.execute('BEGIN IMMEDIATE')
        sync_all_inventory_quantities(con, stamp_fn())
        con.commit()

        active_branches = [
            dict(b)
            for b in con.execute("SELECT id, name, short, city, status FROM branches WHERE status='Active' ORDER BY name").fetchall()
        ]
        # Branch managers can transfer between their branch and other active branches;
        # Franchise Owners can transfer within b1..b4; Super Admin across all active branches.
        if user['role'] == 'Franchise Owner':
            eligible_branches = [b for b in active_branches if b['id'] in allowed]
        else:
            eligible_branches = active_branches

        today_iso = local_today_iso()
        inv_rows = [
            dict(r)
            for r in con.execute(
                'SELECT id, name, category, quantity, unit, minimum, branchId FROM inventory_items WHERE quantity > 0 ORDER BY name'
            ).fetchall()
        ]
        # Include batch count / soonest expiry per inventory item for visibility
        batches_by_inv: dict[str, list[dict[str, Any]]] = {}
        for b in con.execute(
            '''SELECT inventory_id, batch_number, expiry_date, available_quantity
               FROM inventory_batches
               WHERE status='Active' AND available_quantity > 0 AND expiry_date >= ?
               ORDER BY expiry_date ASC''',
            (today_iso,),
        ).fetchall():
            batches_by_inv.setdefault(b['inventory_id'], []).append(dict(b))

        eligible_branch_ids = {b['id'] for b in eligible_branches}
        items = []
        for item in inv_rows:
            if item['branchId'] not in eligible_branch_ids:
                continue
            item_batches = batches_by_inv.get(item['id'], [])
            item['quantity'] = round(float(item['quantity']), 4)
            item['batchCount'] = len(item_batches)
            item['nextExpiryDate'] = item_batches[0]['expiry_date'] if item_batches else None
            items.append(item)

        con.close()
        return {
            'branches': eligible_branches,
            'authorizedBranchIds': sorted(allowed),
            'inventory': items,
        }

    def _query_transfers(
        con: Any,
        user: dict[str, Any],
        *,
        search: str = '',
        status: str = 'All',
        branch_id: str = 'All',
        date_from: str = '',
        date_to: str = '',
    ) -> list[dict[str, Any]]:
        allowed = sorted(allowed_branch_ids_fn(user))
        if not allowed:
            return []
        marks = ','.join('?' for _ in allowed)
        sql = f'''
            SELECT t.*,
                   sb.name AS sourceBranchName, sb.short AS sourceBranchShort,
                   db.name AS destinationBranchName, db.short AS destinationBranchShort,
                   ru.name AS requestedByName,
                   au.name AS approvedByName,
                   du.name AS dispatchedByName,
                   rcu.name AS receivedByName
            FROM stock_transfers t
            JOIN branches sb ON sb.id = t.source_branch_id
            JOIN branches db ON db.id = t.destination_branch_id
            LEFT JOIN users ru ON ru.id = t.requested_by
            LEFT JOIN users au ON au.id = t.approved_by
            LEFT JOIN users du ON du.id = t.dispatched_by
            LEFT JOIN users rcu ON rcu.id = t.received_by
            WHERE (t.source_branch_id IN ({marks}) OR t.destination_branch_id IN ({marks}))
        '''
        args: list[Any] = [*allowed, *allowed]
        if status and status != 'All':
            sql += ' AND t.status = ?'
            args.append(status)
        if branch_id and branch_id != 'All':
            if branch_id not in allowed:
                raise HTTPException(403, 'You do not have access to this branch')
            sql += ' AND (t.source_branch_id = ? OR t.destination_branch_id = ?)'
            args.extend([branch_id, branch_id])
        if date_from:
            sql += ' AND substr(t.created_at, 1, 10) >= ?'
            args.append(date_from)
        if date_to:
            sql += ' AND substr(t.created_at, 1, 10) <= ?'
            args.append(date_to)
        sql += ' ORDER BY t.created_at DESC'

        allowed_set = set(allowed)
        items = [_hydrate_transfer(con, r, user, allowed_set) for r in con.execute(sql, args).fetchall()]
        if search:
            q = search.strip().lower()
            items = [
                x
                for x in items
                if q in f"{x['id']} {x['ingredient_name']} {x['sourceBranchName']} {x['destinationBranchName']} {x['reason']} {x.get('requestedByName') or ''}".lower()
            ]
        return items

    @router.get('/transfers/overview')
    def get_transfers_overview(
        branchId: str = Query(default='All'),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        con = db_fn()
        items = _query_transfers(con, user, branch_id=branchId)
        con.close()

        pending = [t for t in items if t['status'] == 'Pending']
        approved = [t for t in items if t['status'] == 'Approved']
        in_transit = [t for t in items if t['status'] in {'Dispatched', 'Partially Received'}]
        completed = [t for t in items if t['status'] == 'Received']
        discrepancies = [t for t in items if t['discrepancy_qty'] > 0]

        return {
            'cards': {
                'totalTransfers': len(items),
                'pendingRequests': len(pending),
                'approvedReady': len(approved),
                'inTransit': len(in_transit),
                'inTransitUnits': round(sum(t['in_transit_qty'] for t in in_transit), 2),
                'completed': len(completed),
                'discrepancies': len(discrepancies),
            }
        }

    @router.get('/transfers')
    def list_transfers(
        search: str = Query(default=''),
        status: str = Query(default='All'),
        branchId: str = Query(default='All'),
        dateFrom: str = Query(default=''),
        dateTo: str = Query(default=''),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        con = db_fn()
        items = _query_transfers(
            con,
            user,
            search=search,
            status=status,
            branch_id=branchId,
            date_from=dateFrom,
            date_to=dateTo,
        )
        con.close()
        return items

    @router.get('/transfers/{transfer_id}')
    def get_transfer_detail(transfer_id: str, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        try:
            detail = _fetch_transfer_detail(con, transfer_id, user)
        finally:
            con.close()
        return detail

    @router.post('/transfers')
    def create_transfer_request(body: TransferCreateIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        if body.sourceBranchId == body.destinationBranchId:
            raise HTTPException(422, 'Source and destination branches must be different')

        allowed = allowed_branch_ids_fn(user)
        if body.sourceBranchId not in allowed and body.destinationBranchId not in allowed:
            raise HTTPException(403, 'You can only request transfers involving your authorized branch')
        if user['role'] == 'Franchise Owner' and (body.sourceBranchId not in allowed or body.destinationBranchId not in allowed):
            raise HTTPException(403, 'Franchise owners can only transfer stock between their authorized outlets')

        con = db_fn()
        if body.idempotencyKey:
            existing = con.execute('SELECT id FROM stock_transfers WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if existing:
                detail = _fetch_transfer_detail(con, existing['id'], user)
                con.close()
                return {'transfer': detail, 'idempotent': True}

        now = stamp_fn()
        req_qty = round(float(body.quantity), 4)
        con.execute('BEGIN IMMEDIATE')
        try:
            src_branch = con.execute('SELECT id, status FROM branches WHERE id=?', (body.sourceBranchId,)).fetchone()
            dst_branch = con.execute('SELECT id, status FROM branches WHERE id=?', (body.destinationBranchId,)).fetchone()
            if not src_branch or not dst_branch:
                con.rollback()
                con.close()
                raise HTTPException(404, 'Branch not found')
            if src_branch['status'] != 'Active' or dst_branch['status'] != 'Active':
                con.rollback()
                con.close()
                raise HTTPException(409, 'Transfers are only allowed between Active branches')

            inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (body.sourceInventoryId,)).fetchone()
            if not inv or inv['branchId'] != body.sourceBranchId:
                con.rollback()
                con.close()
                raise HTTPException(422, 'Selected ingredient does not belong to the source branch')

            available = sync_inventory_quantity(con, inv['id'], now)
            if req_qty > available + 1e-9:
                con.rollback()
                con.close()
                raise HTTPException(
                    409,
                    f"Requested {req_qty:g} {inv['unit']} exceeds eligible non-expired stock ({available:g} {inv['unit']}) at source branch",
                )

            tid = _next_transfer_id(con)
            con.execute(
                '''INSERT INTO stock_transfers(
                    id,source_branch_id,destination_branch_id,source_inventory_id,destination_inventory_id,
                    ingredient_name,category,unit,requested_qty,dispatched_qty,received_qty,discrepancy_qty,in_transit_qty,
                    status,reason,remarks,rejection_reason,dispatch_note,vehicle_ref,discrepancy_reason,
                    requested_by,approved_by,dispatched_by,received_by,idempotency_key,
                    created_at,approved_at,dispatched_at,received_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    tid,
                    body.sourceBranchId,
                    body.destinationBranchId,
                    inv['id'],
                    None,
                    inv['name'],
                    inv['category'],
                    inv['unit'],
                    req_qty,
                    0.0,
                    0.0,
                    0.0,
                    0.0,
                    'Pending',
                    body.reason.strip(),
                    body.remarks.strip(),
                    '',
                    '',
                    '',
                    '',
                    user['id'],
                    None,
                    None,
                    None,
                    body.idempotencyKey,
                    now,
                    None,
                    None,
                    None,
                    now,
                ),
            )
            _log_event(
                con,
                tid,
                'Requested',
                user,
                f"Requested {req_qty:g} {inv['unit']} of {inv['name']} ({body.reason.strip()})",
                now,
            )
            con.commit()
            detail = _fetch_transfer_detail(con, tid, user)
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'transfer': detail, 'idempotent': False}

    @router.post('/transfers/{transfer_id}/approve')
    def approve_transfer(transfer_id: str, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        allowed = allowed_branch_ids_fn(user)
        con = db_fn()
        row = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Transfer request not found')
        if row['source_branch_id'] not in allowed:
            con.close()
            raise HTTPException(403, 'Only the source branch manager or owner/admin can approve this transfer')
        if row['status'] != 'Pending':
            con.close()
            raise HTTPException(409, f"Cannot approve transfer in '{row['status']}' status")

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            avail = sync_inventory_quantity(con, row['source_inventory_id'], now)
            if float(row['requested_qty']) > avail + 1e-9:
                con.rollback()
                con.close()
                raise HTTPException(409, f"Source stock dropped to {avail:g} {row['unit']}; cannot approve {row['requested_qty']:g} {row['unit']}")

            con.execute(
                "UPDATE stock_transfers SET status='Approved', approved_by=?, approved_at=?, updated_at=? WHERE id=?",
                (user['id'], now, now, transfer_id),
            )
            _log_event(con, transfer_id, 'Approved', user, 'Transfer request approved for dispatch', now)
            con.commit()
            detail = _fetch_transfer_detail(con, transfer_id, user)
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'transfer': detail}

    @router.post('/transfers/{transfer_id}/reject')
    def reject_transfer(transfer_id: str, body: TransferRejectIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        allowed = allowed_branch_ids_fn(user)
        con = db_fn()
        row = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Transfer request not found')
        if row['source_branch_id'] not in allowed:
            con.close()
            raise HTTPException(403, 'Only the source branch manager or owner/admin can reject this transfer')
        if row['status'] != 'Pending':
            con.close()
            raise HTTPException(409, f"Cannot reject transfer in '{row['status']}' status")

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        con.execute(
            "UPDATE stock_transfers SET status='Rejected', rejection_reason=?, approved_by=?, updated_at=? WHERE id=?",
            (body.reason.strip(), user['id'], now, transfer_id),
        )
        _log_event(con, transfer_id, 'Rejected', user, body.reason.strip(), now)
        con.commit()
        detail = _fetch_transfer_detail(con, transfer_id, user)
        con.close()
        return {'transfer': detail}

    @router.post('/transfers/{transfer_id}/cancel')
    def cancel_transfer(transfer_id: str, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        row = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Transfer request not found')
        _check_transfer_access(user, row)
        if row['status'] not in {'Pending', 'Approved'}:
            con.close()
            raise HTTPException(409, f"Cannot cancel transfer in '{row['status']}' status")

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        con.execute("UPDATE stock_transfers SET status='Cancelled', updated_at=? WHERE id=?", (now, transfer_id))
        _log_event(con, transfer_id, 'Cancelled', user, 'Transfer cancelled prior to dispatch', now)
        con.commit()
        detail = _fetch_transfer_detail(con, transfer_id, user)
        con.close()
        return {'transfer': detail}

    @router.post('/transfers/{transfer_id}/dispatch')
    def dispatch_transfer(transfer_id: str, body: TransferDispatchIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        allowed = allowed_branch_ids_fn(user)
        con = db_fn()
        row = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Transfer request not found')
        if row['source_branch_id'] not in allowed:
            con.close()
            raise HTTPException(403, 'Only the source branch or owner/admin can dispatch this transfer')

        # Idempotent replay guard if already dispatched with same idempotencyKey
        if row['status'] in {'Dispatched', 'Partially Received', 'Received'}:
            if body.idempotencyKey and con.execute('SELECT 1 FROM batch_movements WHERE idempotency_key LIKE ?', (f'{body.idempotencyKey}%',)).fetchone():
                detail = _fetch_transfer_detail(con, transfer_id, user)
                con.close()
                return {'transfer': detail, 'idempotent': True}
            con.close()
            raise HTTPException(409, f"Transfer is already in '{row['status']}' status")

        if row['status'] != 'Approved':
            con.close()
            raise HTTPException(409, 'Transfer must be Approved before dispatch')

        now = stamp_fn()
        req_qty = round(float(row['requested_qty']), 4)
        con.execute('BEGIN IMMEDIATE')
        try:
            latest = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
            if latest['status'] != 'Approved':
                con.rollback()
                con.close()
                raise HTTPException(409, 'Transfer status changed; refresh and try again')

            deductions = deduct_inventory_fefo(
                con,
                inventory_id=latest['source_inventory_id'],
                needed=req_qty,
                reason=f'Stock transfer dispatch ({transfer_id})',
                reference_id=transfer_id,
                user_id=user['id'],
                now=now,
                idempotency_key=body.idempotencyKey or f'disp-{transfer_id}',
            )

            for ded in deductions:
                src_bat = con.execute('SELECT * FROM inventory_batches WHERE id=?', (ded['batchId'],)).fetchone()
                con.execute(
                    '''INSERT INTO transfer_batch_items(
                        id,transfer_id,source_batch_id,destination_batch_id,batch_number,
                        received_date,expiry_date,unit_cost,dispatched_qty,received_qty,discrepancy_qty,
                        created_at,updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        f'tbi-{uuid4().hex[:10]}',
                        transfer_id,
                        src_bat['id'],
                        None,
                        src_bat['batch_number'],
                        src_bat['received_date'],
                        src_bat['expiry_date'],
                        src_bat['unit_cost'],
                        ded['deducted'],
                        0.0,
                        0.0,
                        now,
                        now,
                    ),
                )

            con.execute(
                '''UPDATE stock_transfers
                   SET status='Dispatched', dispatched_qty=?, in_transit_qty=?, dispatch_note=?, vehicle_ref=?,
                       dispatched_by=?, dispatched_at=?, updated_at=?
                   WHERE id=?''',
                (req_qty, req_qty, body.dispatchNote.strip(), body.vehicleRef.strip(), user['id'], now, now, transfer_id),
            )
            note = f"Dispatched {req_qty:g} {latest['unit']} across {len(deductions)} batch(es)"
            if body.vehicleRef.strip():
                note += f" · Ref: {body.vehicleRef.strip()}"
            _log_event(con, transfer_id, 'Dispatched', user, note, now)
            con.commit()
            detail = _fetch_transfer_detail(con, transfer_id, user)
        except HTTPException:
            con.rollback()
            con.close()
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'transfer': detail, 'idempotent': False}

    @router.post('/transfers/{transfer_id}/receive')
    def receive_transfer(transfer_id: str, body: TransferReceiveIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        allowed = allowed_branch_ids_fn(user)
        con = db_fn()
        row = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Transfer request not found')
        if row['destination_branch_id'] not in allowed:
            con.close()
            raise HTTPException(403, 'Only the destination branch or owner/admin can confirm receipt')

        if body.idempotencyKey and con.execute('SELECT 1 FROM transfer_events WHERE note LIKE ?', (f'%[idem:{body.idempotencyKey}]%',)).fetchone():
            detail = _fetch_transfer_detail(con, transfer_id, user)
            con.close()
            return {'transfer': detail, 'idempotent': True}

        if row['status'] not in {'Dispatched', 'Partially Received'}:
            con.close()
            raise HTTPException(409, f"Cannot receive transfer in '{row['status']}' status")

        rec_now = round(float(body.receivedQty), 4)
        disc_now = round(float(body.discrepancyQty), 4)
        if rec_now <= 0 and disc_now <= 0:
            con.close()
            raise HTTPException(422, 'Enter a positive received quantity or discrepancy quantity')
        if disc_now > 0 and not body.discrepancyReason.strip():
            con.close()
            raise HTTPException(422, 'Provide a reason when recording a discrepancy')

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            latest = con.execute('SELECT * FROM stock_transfers WHERE id=?', (transfer_id,)).fetchone()
            in_transit = round(float(latest['in_transit_qty']), 4)
            if rec_now + disc_now > in_transit + 1e-9:
                con.rollback()
                con.close()
                raise HTTPException(
                    422,
                    f"Received ({rec_now:g}) + Discrepancy ({disc_now:g}) exceeds in-transit quantity ({in_transit:g} {latest['unit']})",
                )

            # Find or create matching destination inventory item
            dest_inv = None
            if latest['destination_inventory_id']:
                dest_inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (latest['destination_inventory_id'],)).fetchone()
            if not dest_inv:
                dest_inv = con.execute(
                    'SELECT * FROM inventory_items WHERE branchId=? AND lower(name)=lower(?) AND lower(unit)=lower(?)',
                    (latest['destination_branch_id'], latest['ingredient_name'], latest['unit']),
                ).fetchone()
            if not dest_inv:
                src_inv = con.execute('SELECT minimum FROM inventory_items WHERE id=?', (latest['source_inventory_id'],)).fetchone()
                min_lvl = float(src_inv['minimum']) if src_inv else 5.0
                dest_inv_id = f'inv-{uuid4().hex[:10]}'
                con.execute(
                    'INSERT INTO inventory_items VALUES(?,?,?,?,?,?,?,?)',
                    (dest_inv_id, latest['ingredient_name'], latest['category'], 0.0, latest['unit'], min_lvl, latest['destination_branch_id'], now),
                )
                dest_inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (dest_inv_id,)).fetchone()

            # Allocate received & discrepancy quantities across in-transit batch items in FEFO order
            batch_items = con.execute(
                'SELECT * FROM transfer_batch_items WHERE transfer_id=? ORDER BY expiry_date ASC, id ASC',
                (transfer_id,),
            ).fetchall()

            rem_rec = rec_now
            rem_disc = disc_now
            for item in batch_items:
                item_rem = round(float(item['dispatched_qty']) - float(item['received_qty']) - float(item['discrepancy_qty']), 4)
                if item_rem <= 1e-9:
                    continue

                take_rec = round(min(item_rem, rem_rec), 4)
                item_rem_after_rec = round(item_rem - take_rec, 4)
                take_disc = round(min(item_rem_after_rec, rem_disc), 4)
                if take_rec <= 0 and take_disc <= 0:
                    continue

                dest_batch_id = item['destination_batch_id']
                if take_rec > 0:
                    existing_dest_batch = con.execute(
                        'SELECT * FROM inventory_batches WHERE inventory_id=? AND lower(batch_number)=lower(?)',
                        (dest_inv['id'], item['batch_number']),
                    ).fetchone()
                    if existing_dest_batch:
                        con.execute(
                            '''UPDATE inventory_batches
                               SET initial_quantity = initial_quantity + ?,
                                   available_quantity = available_quantity + ?,
                                   status = 'Active',
                                   updated_at = ?
                               WHERE id = ?''',
                            (take_rec, take_rec, now, existing_dest_batch['id']),
                        )
                        dest_batch_id = existing_dest_batch['id']
                        con.execute(
                            '''INSERT INTO batch_movements(id,batch_id,inventory_id,branch_id,delta,reason,reference_id,idempotency_key,created_by,created_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?)''',
                            (f'bm-{uuid4().hex[:12]}', dest_batch_id, dest_inv['id'], latest['destination_branch_id'], take_rec, f'Stock transfer receipt ({transfer_id})', transfer_id, None, user['id'], now),
                        )
                        con.execute(
                            'INSERT INTO stock_movements VALUES(?,?,?,?,?,?)',
                            (uuid4().hex, dest_inv['id'], take_rec, f'Stock transfer receipt ({transfer_id})', transfer_id, now),
                        )
                        sync_inventory_quantity(con, dest_inv['id'], now)
                    else:
                        created_bat = create_synchronized_batch(
                            con,
                            inventory_id=dest_inv['id'],
                            branch_id=latest['destination_branch_id'],
                            supplier_id=None,
                            batch_number=item['batch_number'],
                            ingredient_name=latest['ingredient_name'],
                            category=latest['category'],
                            unit=latest['unit'],
                            received_date=local_today_iso(),
                            expiry_date=item['expiry_date'],
                            quantity=take_rec,
                            unit_cost=float(item['unit_cost']),
                            notes=f'Transferred from {latest["source_branch_id"]} ({transfer_id})',
                            reason=f'Stock transfer receipt ({transfer_id})',
                            reference_id=transfer_id,
                            user_id=user['id'],
                            now=now,
                        )
                        dest_batch_id = created_bat['id']

                con.execute(
                    '''UPDATE transfer_batch_items
                       SET destination_batch_id=?, received_qty=received_qty+?, discrepancy_qty=discrepancy_qty+?, updated_at=?
                       WHERE id=?''',
                    (dest_batch_id, take_rec, take_disc, now, item['id']),
                )
                rem_rec = round(rem_rec - take_rec, 4)
                rem_disc = round(rem_disc - take_disc, 4)

            new_received = round(float(latest['received_qty']) + rec_now, 4)
            new_discrepancy = round(float(latest['discrepancy_qty']) + disc_now, 4)
            new_in_transit = round(max(0.0, float(latest['dispatched_qty']) - new_received - new_discrepancy), 4)
            new_status = 'Received' if new_in_transit <= 1e-9 else 'Partially Received'
            combined_disc_reason = body.discrepancyReason.strip() or latest['discrepancy_reason']

            con.execute(
                '''UPDATE stock_transfers
                   SET destination_inventory_id=?, received_qty=?, discrepancy_qty=?, in_transit_qty=?,
                       status=?, discrepancy_reason=?, received_by=?, received_at=?, updated_at=?
                   WHERE id=?''',
                (
                    dest_inv['id'],
                    new_received,
                    new_discrepancy,
                    new_in_transit,
                    new_status,
                    combined_disc_reason,
                    user['id'],
                    now,
                    now,
                    transfer_id,
                ),
            )
            evt_note = f"Received {rec_now:g} {latest['unit']}"
            if disc_now > 0:
                evt_note += f" · Discrepancy: {disc_now:g} {latest['unit']} ({body.discrepancyReason.strip()})"
            if body.note.strip():
                evt_note += f" · {body.note.strip()}"
            if body.idempotencyKey:
                evt_note += f" [idem:{body.idempotencyKey}]"
            _log_event(con, transfer_id, new_status, user, evt_note, now)
            con.commit()
            detail = _fetch_transfer_detail(con, transfer_id, user)
        except HTTPException:
            con.rollback()
            con.close()
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'transfer': detail, 'idempotent': False}

    return router
