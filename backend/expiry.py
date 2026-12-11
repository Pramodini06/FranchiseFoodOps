from __future__ import annotations

import io
import json
from datetime import datetime, timedelta
from typing import Any, Callable, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

CATEGORY_DEFAULT_SHELF_DAYS = {
    'Produce': 5,
    'Protein': 6,
    'Dairy': 10,
    'Beverages': 25,
    'Grains': 60,
    'Pantry': 90,
    'Packaging': 365,
}


def local_today() -> datetime.date:
    return datetime.now().astimezone().date()


def local_today_iso() -> str:
    return local_today().isoformat()


def _parse_iso_date(val: str) -> datetime.date:
    try:
        return datetime.strptime(val.strip()[:10], '%Y-%m-%d').date()
    except Exception as exc:
        raise HTTPException(422, 'Dates must use YYYY-MM-DD format') from exc


def compute_expiry_status(batch: dict[str, Any], alert_days: int = 15, today_date: datetime.date | None = None) -> tuple[str, int]:
    today_date = today_date or local_today()
    exp_date = datetime.strptime(batch['expiry_date'][:10], '%Y-%m-%d').date()
    days_left = (exp_date - today_date).days
    avail = float(batch['available_quantity'])
    if batch['status'] == 'Wastage':
        return 'Wastage', days_left
    if avail <= 0 or batch['status'] == 'Depleted':
        return 'Depleted', days_left
    if days_left < 0:
        return 'Expired', days_left
    if days_left <= alert_days:
        return 'Expiring Soon', days_left
    return 'Safe', days_left


def sync_inventory_quantity(con: Any, inventory_id: str, now: str) -> float:
    today_iso = local_today_iso()
    eligible_sum = con.execute(
        '''SELECT COALESCE(SUM(available_quantity), 0)
           FROM inventory_batches
           WHERE inventory_id = ? AND status = 'Active' AND available_quantity > 0 AND expiry_date >= ?''',
        (inventory_id, today_iso),
    ).fetchone()[0]
    qty = round(float(eligible_sum or 0.0), 4)
    con.execute('UPDATE inventory_items SET quantity = ?, updated_at = ? WHERE id = ?', (qty, now, inventory_id))
    return qty


def sync_all_inventory_quantities(con: Any, now: str) -> None:
    today_iso = local_today_iso()
    rows = con.execute('SELECT id FROM inventory_items').fetchall()
    for row in rows:
        iid = row['id']
        eligible_sum = con.execute(
            '''SELECT COALESCE(SUM(available_quantity), 0)
               FROM inventory_batches
               WHERE inventory_id = ? AND status = 'Active' AND available_quantity > 0 AND expiry_date >= ?''',
            (iid, today_iso),
        ).fetchone()[0]
        qty = round(float(eligible_sum or 0.0), 4)
        con.execute('UPDATE inventory_items SET quantity = ?, updated_at = ? WHERE id = ? AND ABS(quantity - ?) > 1e-6', (qty, now, iid, qty))


def deduct_inventory_fefo(
    con: Any,
    *,
    inventory_id: str,
    needed: float,
    reason: str,
    reference_id: str | None,
    user_id: str | None,
    now: str,
    idempotency_key: str | None = None,
) -> list[dict[str, Any]]:
    needed = round(float(needed), 4)
    if needed <= 0:
        raise HTTPException(422, 'Deduction quantity must be greater than zero')

    if idempotency_key:
        existing = con.execute('SELECT batch_id, delta, reference_id FROM batch_movements WHERE idempotency_key=?', (idempotency_key,)).fetchall()
        if existing:
            return [{'batchId': r['batch_id'], 'deducted': round(abs(float(r['delta'])), 4), 'idempotent': True} for r in existing]

    inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (inventory_id,)).fetchone()
    if not inv:
        raise HTTPException(404, 'Inventory item not found')

    today_iso = local_today_iso()
    eligible = con.execute(
        '''SELECT * FROM inventory_batches
           WHERE inventory_id = ? AND status = 'Active' AND available_quantity > 0 AND expiry_date >= ?
           ORDER BY expiry_date ASC, received_date ASC, created_at ASC, id ASC''',
        (inventory_id, today_iso),
    ).fetchall()
    eligible_total = round(sum(float(b['available_quantity']) for b in eligible), 4)

    if eligible_total + 1e-9 < needed:
        expired_total = con.execute(
            '''SELECT COALESCE(SUM(available_quantity), 0)
               FROM inventory_batches
               WHERE inventory_id = ? AND status = 'Active' AND available_quantity > 0 AND expiry_date < ?''',
            (inventory_id, today_iso),
        ).fetchone()[0]
        if float(expired_total or 0) > 0:
            raise HTTPException(
                409,
                f"Only {eligible_total:g} {inv['unit']} of non-expired {inv['name']} available ({float(expired_total):g} {inv['unit']} expired cannot be used)",
            )
        raise HTTPException(409, f"Not enough non-expired {inv['name']} to complete deduction ({eligible_total:g} {inv['unit']} available)")

    remaining = needed
    deductions: list[dict[str, Any]] = []
    for idx, batch in enumerate(eligible):
        if remaining <= 1e-9:
            break
        avail = round(float(batch['available_quantity']), 4)
        take = round(min(avail, remaining), 4)
        new_avail = round(max(0.0, avail - take), 4)
        new_status = 'Depleted' if new_avail <= 1e-9 else 'Active'
        con.execute(
            'UPDATE inventory_batches SET available_quantity=?, status=?, updated_at=? WHERE id=?',
            (new_avail, new_status, now, batch['id']),
        )
        bm_idem = f'{idempotency_key}:{idx}' if idempotency_key else None
        con.execute(
            '''INSERT INTO batch_movements(id,batch_id,inventory_id,branch_id,delta,reason,reference_id,idempotency_key,created_by,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (f'bm-{uuid4().hex[:12]}', batch['id'], inventory_id, inv['branchId'], -take, reason, reference_id, bm_idem, user_id, now),
        )
        deductions.append({
            'batchId': batch['id'],
            'batchNumber': batch['batch_number'],
            'expiryDate': batch['expiry_date'],
            'deducted': take,
            'remaining': new_avail,
        })
        remaining = round(remaining - take, 4)

    con.execute(
        'INSERT INTO stock_movements VALUES(?,?,?,?,?,?)',
        (uuid4().hex, inventory_id, -needed, reason, reference_id, now),
    )
    sync_inventory_quantity(con, inventory_id, now)
    return deductions


def create_synchronized_batch(
    con: Any,
    *,
    inventory_id: str,
    branch_id: str,
    supplier_id: str | None,
    batch_number: str,
    ingredient_name: str,
    category: str,
    unit: str,
    received_date: str,
    expiry_date: str,
    quantity: float,
    unit_cost: float,
    notes: str,
    reason: str,
    reference_id: str | None,
    user_id: str | None,
    now: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    bid = f'bat-{uuid4().hex[:10]}'
    con.execute(
        '''INSERT INTO inventory_batches(
            id,inventory_id,branch_id,supplier_id,batch_number,ingredient_name,category,unit,
            received_date,expiry_date,initial_quantity,available_quantity,unit_cost,status,notes,
            idempotency_key,created_by,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
        (
            bid,
            inventory_id,
            branch_id,
            supplier_id,
            batch_number,
            ingredient_name,
            category,
            unit,
            received_date,
            expiry_date,
            round(float(quantity), 4),
            round(float(quantity), 4),
            round(float(unit_cost), 2),
            'Active',
            notes,
            idempotency_key,
            user_id,
            now,
            now,
        ),
    )
    con.execute(
        '''INSERT INTO batch_movements(id,batch_id,inventory_id,branch_id,delta,reason,reference_id,idempotency_key,created_by,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)''',
        (f'bm-{uuid4().hex[:12]}', bid, inventory_id, branch_id, round(float(quantity), 4), reason, reference_id or bid, idempotency_key, user_id, now),
    )
    con.execute(
        'INSERT INTO stock_movements VALUES(?,?,?,?,?,?)',
        (uuid4().hex, inventory_id, round(float(quantity), 4), reason, reference_id or bid, now),
    )
    sync_inventory_quantity(con, inventory_id, now)
    return dict(con.execute('SELECT * FROM inventory_batches WHERE id=?', (bid,)).fetchone())


def init_expiry_db(db_fn: Callable[[], Any], stamp_fn: Callable[[], str]) -> None:
    con = db_fn()
    con.executescript(
        '''
        CREATE TABLE IF NOT EXISTS inventory_batches(
            id TEXT PRIMARY KEY,
            inventory_id TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            supplier_id TEXT,
            batch_number TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            category TEXT NOT NULL,
            unit TEXT NOT NULL,
            received_date TEXT NOT NULL,
            expiry_date TEXT NOT NULL,
            initial_quantity REAL NOT NULL CHECK(initial_quantity > 0),
            available_quantity REAL NOT NULL CHECK(available_quantity >= 0),
            unit_cost REAL NOT NULL DEFAULT 0 CHECK(unit_cost >= 0),
            status TEXT NOT NULL DEFAULT 'Active',
            notes TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(inventory_id, batch_number),
            FOREIGN KEY(inventory_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY(branch_id) REFERENCES branches(id),
            FOREIGN KEY(supplier_id) REFERENCES suppliers(id) ON DELETE SET NULL,
            FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_batches_inventory_fefo
            ON inventory_batches(inventory_id, status, expiry_date ASC);

        CREATE INDEX IF NOT EXISTS idx_batches_branch_expiry
            ON inventory_batches(branch_id, expiry_date ASC);

        CREATE TABLE IF NOT EXISTS batch_movements(
            id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            inventory_id TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            delta REAL NOT NULL,
            reason TEXT NOT NULL,
            reference_id TEXT,
            idempotency_key TEXT UNIQUE,
            created_by TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(batch_id) REFERENCES inventory_batches(id) ON DELETE CASCADE,
            FOREIGN KEY(inventory_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY(branch_id) REFERENCES branches(id)
        );

        CREATE TABLE IF NOT EXISTS wastage_records(
            id TEXT PRIMARY KEY,
            batch_id TEXT NOT NULL,
            inventory_id TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            ingredient_name TEXT NOT NULL,
            batch_number TEXT NOT NULL,
            quantity REAL NOT NULL CHECK(quantity > 0),
            unit TEXT NOT NULL,
            unit_cost REAL NOT NULL DEFAULT 0 CHECK(unit_cost >= 0),
            total_cost REAL NOT NULL DEFAULT 0 CHECK(total_cost >= 0),
            reason TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            recorded_by TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(batch_id) REFERENCES inventory_batches(id) ON DELETE CASCADE,
            FOREIGN KEY(inventory_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY(branch_id) REFERENCES branches(id),
            FOREIGN KEY(recorded_by) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS expiry_alert_settings(
            user_id TEXT PRIMARY KEY,
            alert_days INTEGER NOT NULL DEFAULT 15 CHECK(alert_days IN (3, 7, 15, 30)),
            updated_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        '''
    )

    # Synchronize existing inventory_items into initial batches once when inventory_batches is empty.
    if con.execute('SELECT COUNT(*) FROM inventory_batches').fetchone()[0] == 0:
        now = stamp_fn()
        today_date = local_today()
        today_iso = today_date.isoformat()
        items = con.execute('SELECT * FROM inventory_items ORDER BY branchId, name').fetchall()
        suppliers_by_branch = {}
        for sup in con.execute('SELECT id, branchId FROM suppliers ORDER BY name').fetchall():
            suppliers_by_branch.setdefault(sup['branchId'], sup['id'])

        for idx, item in enumerate(items, start=1):
            qty = round(float(item['quantity']), 4)
            if qty <= 0:
                continue
            shelf_days = CATEGORY_DEFAULT_SHELF_DAYS.get(item['category'], 20)
            exp_iso = (today_date + timedelta(days=shelf_days)).isoformat()
            batch_no = f"BAT-INIT-{item['branchId'].upper()}-{idx:03d}"
            bid = f'bat-init-{idx:03d}'
            sup_id = suppliers_by_branch.get(item['branchId'])
            con.execute(
                '''INSERT INTO inventory_batches(
                    id,inventory_id,branch_id,supplier_id,batch_number,ingredient_name,category,unit,
                    received_date,expiry_date,initial_quantity,available_quantity,unit_cost,status,notes,
                    idempotency_key,created_by,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    bid,
                    item['id'],
                    item['branchId'],
                    sup_id,
                    batch_no,
                    item['name'],
                    item['category'],
                    item['unit'],
                    today_iso,
                    exp_iso,
                    qty,
                    qty,
                    0.0,
                    'Active',
                    'Synchronized from opening inventory stock',
                    f'init-{item["id"]}',
                    None,
                    now,
                    now,
                ),
            )
    sync_all_inventory_quantities(con, stamp_fn())
    con.commit()
    con.close()


class BatchIn(BaseModel):
    branchId: str
    inventoryId: str | None = None
    ingredientName: str = Field(min_length=2, max_length=120)
    category: str = Field(default='Produce', min_length=2, max_length=80)
    unit: str = Field(min_length=1, max_length=20)
    batchNumber: str = Field(min_length=2, max_length=60)
    supplierId: str | None = None
    receivedDate: str
    expiryDate: str
    quantity: float = Field(gt=0, le=1000000)
    unitCost: float = Field(default=0, ge=0, le=1000000)
    minimum: float = Field(default=5, ge=0, le=1000000)
    notes: str = Field(default='', max_length=400)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class BatchDeductIn(BaseModel):
    quantity: float = Field(gt=0, le=1000000)
    reason: str = Field(default='Kitchen usage', min_length=2, max_length=200)
    referenceId: str | None = Field(default=None, max_length=120)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class FefoDeductIn(BaseModel):
    inventoryId: str
    quantity: float = Field(gt=0, le=1000000)
    reason: str = Field(default='FEFO kitchen consumption', min_length=2, max_length=200)
    referenceId: str | None = Field(default=None, max_length=120)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class WastageIn(BaseModel):
    quantity: float = Field(gt=0, le=1000000)
    reason: str = Field(min_length=2, max_length=160)
    unitCost: float | None = Field(default=None, ge=0, le=1000000)
    notes: str = Field(default='', max_length=400)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class AlertSettingIn(BaseModel):
    alertDays: Literal[3, 7, 15, 30]


def build_expiry_router(
    *,
    db_fn: Callable[[], Any],
    stamp_fn: Callable[[], str],
    current_user_dep: Callable[..., dict[str, Any]],
    scope_fn: Callable[[dict[str, Any], str], None],
    allowed_branch_ids_fn: Callable[[dict[str, Any]], set[str]],
    require_fn: Callable[[dict[str, Any], list[str]], None],
) -> APIRouter:
    router = APIRouter(prefix='/api', tags=['expiry'])
    allowed_roles = ['Super Admin', 'Franchise Owner', 'Branch Manager']

    def _get_user_alert_days(con: Any, user_id: str) -> int:
        row = con.execute('SELECT alert_days FROM expiry_alert_settings WHERE user_id=?', (user_id,)).fetchone()
        return int(row['alert_days']) if row else 15

    def _hydrate_batch(row: Any, alert_days: int, today_date: datetime.date) -> dict[str, Any]:
        d = dict(row)
        d['initial_quantity'] = round(float(d['initial_quantity']), 4)
        d['available_quantity'] = round(float(d['available_quantity']), 4)
        d['unit_cost'] = round(float(d['unit_cost']), 2)
        exp_status, days_left = compute_expiry_status(d, alert_days=alert_days, today_date=today_date)
        d['expiryStatus'] = exp_status
        d['daysRemaining'] = days_left
        d['isExpired'] = exp_status == 'Expired'
        return d

    def _fetch_scoped_batches(
        con: Any,
        user: dict[str, Any],
        *,
        alert_days: int,
        search: str = '',
        branch_id: str = 'All',
        expiry_status: str = 'All',
        sort_by: str = 'expiry_asc',
    ) -> list[dict[str, Any]]:
        allowed = sorted(allowed_branch_ids_fn(user))
        if not allowed:
            return []
        if branch_id and branch_id != 'All':
            scope_fn(user, branch_id)
            target_branches = [branch_id]
        else:
            target_branches = allowed

        marks = ','.join('?' for _ in target_branches)
        sql = f'''
            SELECT eb.*,
                   b.name AS branchName,
                   b.short AS branchShort,
                   s.name AS supplierName,
                   i.quantity AS inventoryTotalQuantity,
                   i.minimum AS inventoryMinimum
            FROM inventory_batches eb
            JOIN branches b ON b.id = eb.branch_id
            JOIN inventory_items i ON i.id = eb.inventory_id
            LEFT JOIN suppliers s ON s.id = eb.supplier_id
            WHERE eb.branch_id IN ({marks})
            ORDER BY eb.expiry_date ASC, eb.received_date ASC, eb.created_at DESC
        '''
        today_date = local_today()
        items = [_hydrate_batch(r, alert_days, today_date) for r in con.execute(sql, target_branches).fetchall()]

        if expiry_status and expiry_status != 'All':
            if expiry_status == 'Closed':
                items = [x for x in items if x['expiryStatus'] in {'Depleted', 'Wastage'}]
            else:
                items = [x for x in items if x['expiryStatus'] == expiry_status]

        if search:
            q = search.strip().lower()
            items = [
                x
                for x in items
                if q in f"{x['batch_number']} {x['ingredient_name']} {x['category']} {x.get('supplierName') or ''} {x['branchName']}".lower()
            ]

        if sort_by == 'expiry_desc':
            items.sort(key=lambda x: x['expiry_date'], reverse=True)
        elif sort_by == 'qty_desc':
            items.sort(key=lambda x: x['available_quantity'], reverse=True)
        elif sort_by == 'qty_asc':
            items.sort(key=lambda x: x['available_quantity'])
        elif sort_by == 'received_desc':
            items.sort(key=lambda x: x['received_date'], reverse=True)
        elif sort_by == 'ingredient_asc':
            items.sort(key=lambda x: (x['ingredient_name'].lower(), x['expiry_date']))
        elif sort_by == 'batch_asc':
            items.sort(key=lambda x: x['batch_number'].lower())
        else:  # expiry_asc (FEFO)
            items.sort(key=lambda x: (x['expiry_date'], x['received_date']))

        return items

    @router.get('/expiry/ingredients')
    def get_dynamic_ingredients(
        branchId: str = Query(default='All'),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        allowed = sorted(allowed_branch_ids_fn(user))
        if branchId != 'All':
            scope_fn(user, branchId)
            target_branches = [branchId]
        else:
            target_branches = allowed
        if not target_branches:
            return []

        con = db_fn()
        marks = ','.join('?' for _ in target_branches)
        inv_rows = con.execute(
            f'SELECT id, name, category, quantity, unit, minimum, branchId FROM inventory_items WHERE branchId IN ({marks}) ORDER BY name',
            target_branches,
        ).fetchall()
        recipe_rows = con.execute(
            f'''SELECT br.branchId, br.ingredient_name, br.unit, m.name AS menuName, m.category AS menuCategory
                FROM branch_recipes br
                JOIN menu_items m ON m.id = br.menu_item_id
                WHERE br.branchId IN ({marks})
                ORDER BY br.ingredient_name''',
            target_branches,
        ).fetchall()
        global_recipes = con.execute(
            'SELECT r.ingredient_name, r.unit, m.name AS menuName FROM recipes r JOIN menu_items m ON m.id = r.menu_item_id ORDER BY r.ingredient_name'
        ).fetchall()
        con.close()

        merged: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in inv_rows:
            key = (r['branchId'], r['name'].strip().casefold(), r['unit'].strip().casefold())
            merged[key] = {
                'branchId': r['branchId'],
                'inventoryId': r['id'],
                'name': r['name'].strip(),
                'category': r['category'],
                'unit': r['unit'].strip(),
                'availableQuantity': round(float(r['quantity']), 4),
                'minimum': round(float(r['minimum']), 4),
                'sources': ['Inventory'],
                'menuItems': [],
            }

        for r in recipe_rows:
            key = (r['branchId'], r['ingredient_name'].strip().casefold(), r['unit'].strip().casefold())
            entry = merged.get(key)
            if entry:
                if 'Recipe' not in entry['sources']:
                    entry['sources'].append('Recipe')
                if r['menuName'] not in entry['menuItems']:
                    entry['menuItems'].append(r['menuName'])
            else:
                merged[key] = {
                    'branchId': r['branchId'],
                    'inventoryId': None,
                    'name': r['ingredient_name'].strip(),
                    'category': 'Produce',
                    'unit': r['unit'].strip(),
                    'availableQuantity': 0.0,
                    'minimum': 5.0,
                    'sources': ['Recipe', 'Menu'],
                    'menuItems': [r['menuName']],
                }

        # Attach global recipe links if present for branches in scope
        for r in global_recipes:
            for bid in target_branches:
                key = (bid, r['ingredient_name'].strip().casefold(), r['unit'].strip().casefold())
                if key in merged and r['menuName'] not in merged[key]['menuItems']:
                    merged[key]['menuItems'].append(r['menuName'])
                    if 'Recipe' not in merged[key]['sources']:
                        merged[key]['sources'].append('Recipe')

        return sorted(merged.values(), key=lambda x: (x['branchId'], x['name'].lower()))

    @router.get('/expiry/settings')
    def get_alert_settings(user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        days = _get_user_alert_days(con, user['id'])
        con.close()
        return {'alertDays': days}

    @router.put('/expiry/settings')
    def save_alert_settings(body: AlertSettingIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        con.execute(
            '''INSERT INTO expiry_alert_settings(user_id, alert_days, updated_at) VALUES(?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET alert_days=excluded.alert_days, updated_at=excluded.updated_at''',
            (user['id'], body.alertDays, stamp_fn()),
        )
        con.commit()
        con.close()
        return {'alertDays': body.alertDays}

    @router.get('/expiry/overview')
    def get_expiry_overview(
        branchId: str = Query(default='All'),
        alertDays: int | None = Query(default=None),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        if alertDays is not None and alertDays not in {3, 7, 15, 30}:
            raise HTTPException(422, 'Alert threshold must be 3, 7, 15, or 30 days')
        con = db_fn()
        con.execute('BEGIN IMMEDIATE')
        sync_all_inventory_quantities(con, stamp_fn())
        con.commit()
        threshold = alertDays or _get_user_alert_days(con, user['id'])
        batches = _fetch_scoped_batches(con, user, alert_days=threshold, branch_id=branchId)
        wastage_rows = _fetch_scoped_wastage(con, user, branch_id=branchId)
        con.close()

        active_or_expired = [b for b in batches if b['available_quantity'] > 0 and b['status'] == 'Active']
        expired = [b for b in active_or_expired if b['expiryStatus'] == 'Expired']
        expiring_soon = [b for b in active_or_expired if b['expiryStatus'] == 'Expiring Soon']
        safe = [b for b in active_or_expired if b['expiryStatus'] == 'Safe']

        alerts = sorted(
            [b for b in active_or_expired if b['expiryStatus'] in {'Expired', 'Expiring Soon'}],
            key=lambda x: x['daysRemaining'],
        )

        # Branch-wise expiry report summary
        branch_map: dict[str, dict[str, Any]] = {}
        for b in batches:
            entry = branch_map.setdefault(
                b['branch_id'],
                {
                    'branchId': b['branch_id'],
                    'branchName': b['branchName'],
                    'totalBatches': 0,
                    'expiredBatches': 0,
                    'expiringSoonBatches': 0,
                    'safeBatches': 0,
                    'eligibleQuantity': 0.0,
                    'expiredQuantity': 0.0,
                    'wastageQuantity': 0.0,
                    'wastageCost': 0.0,
                },
            )
            entry['totalBatches'] += 1
            if b['expiryStatus'] == 'Expired':
                entry['expiredBatches'] += 1
                entry['expiredQuantity'] = round(entry['expiredQuantity'] + b['available_quantity'], 4)
            elif b['expiryStatus'] == 'Expiring Soon':
                entry['expiringSoonBatches'] += 1
                entry['eligibleQuantity'] = round(entry['eligibleQuantity'] + b['available_quantity'], 4)
            elif b['expiryStatus'] == 'Safe':
                entry['safeBatches'] += 1
                entry['eligibleQuantity'] = round(entry['eligibleQuantity'] + b['available_quantity'], 4)

        for w in wastage_rows:
            entry = branch_map.setdefault(
                w['branch_id'],
                {
                    'branchId': w['branch_id'],
                    'branchName': w['branchName'],
                    'totalBatches': 0,
                    'expiredBatches': 0,
                    'expiringSoonBatches': 0,
                    'safeBatches': 0,
                    'eligibleQuantity': 0.0,
                    'expiredQuantity': 0.0,
                    'wastageQuantity': 0.0,
                    'wastageCost': 0.0,
                },
            )
            entry['wastageQuantity'] = round(entry['wastageQuantity'] + float(w['quantity']), 4)
            entry['wastageCost'] = round(entry['wastageCost'] + float(w['total_cost']), 2)

        return {
            'alertDays': threshold,
            'cards': {
                'totalBatches': {
                    'count': len(batches),
                    'activeCount': len(active_or_expired),
                },
                'expiredStock': {
                    'count': len(expired),
                    'quantity': round(sum(b['available_quantity'] for b in expired), 2),
                },
                'expiringSoon': {
                    'count': len(expiring_soon),
                    'quantity': round(sum(b['available_quantity'] for b in expiring_soon), 2),
                },
                'safeStock': {
                    'count': len(safe),
                    'quantity': round(sum(b['available_quantity'] for b in safe), 2),
                },
            },
            'alerts': alerts,
            'branchReport': sorted(branch_map.values(), key=lambda x: (x['expiredBatches'], x['expiringSoonBatches'], x['totalBatches']), reverse=True),
            'wastageSummary': {
                'count': len(wastage_rows),
                'totalQuantity': round(sum(float(w['quantity']) for w in wastage_rows), 2),
                'totalCost': round(sum(float(w['total_cost']) for w in wastage_rows), 2),
            },
        }

    @router.get('/expiry/batches')
    def list_batches(
        search: str = Query(default=''),
        branchId: str = Query(default='All'),
        expiryStatus: str = Query(default='All'),
        sortBy: Literal['expiry_asc', 'expiry_desc', 'qty_desc', 'qty_asc', 'received_desc', 'ingredient_asc', 'batch_asc'] = Query(default='expiry_asc'),
        alertDays: int | None = Query(default=None),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        if alertDays is not None and alertDays not in {3, 7, 15, 30}:
            raise HTTPException(422, 'Alert threshold must be 3, 7, 15, or 30 days')
        con = db_fn()
        con.execute('BEGIN IMMEDIATE')
        sync_all_inventory_quantities(con, stamp_fn())
        con.commit()
        threshold = alertDays or _get_user_alert_days(con, user['id'])
        batches = _fetch_scoped_batches(
            con,
            user,
            alert_days=threshold,
            search=search,
            branch_id=branchId,
            expiry_status=expiryStatus,
            sort_by=sortBy,
        )
        con.close()
        return batches

    @router.post('/expiry/batches')
    def add_batch(body: BatchIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        scope_fn(user, body.branchId)
        rec_date = _parse_iso_date(body.receivedDate)
        exp_date = _parse_iso_date(body.expiryDate)
        if exp_date < rec_date:
            raise HTTPException(422, 'Expiry date cannot be earlier than received date')

        con = db_fn()
        now = stamp_fn()
        threshold = _get_user_alert_days(con, user['id'])

        if body.idempotencyKey:
            existing_idem = con.execute('SELECT * FROM inventory_batches WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if existing_idem:
                scope_fn(user, existing_idem['branch_id'])
                hydrated = _hydrate_batch(existing_idem, threshold, local_today())
                con.close()
                return {'batch': hydrated, 'idempotent': True}

        if body.supplierId:
            sup = con.execute('SELECT branchId FROM suppliers WHERE id=?', (body.supplierId,)).fetchone()
            if not sup or sup['branchId'] != body.branchId:
                con.close()
                raise HTTPException(422, 'Selected supplier does not belong to this branch')

        con.execute('BEGIN IMMEDIATE')
        try:
            inv = None
            if body.inventoryId:
                inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (body.inventoryId,)).fetchone()
                if not inv:
                    con.rollback()
                    con.close()
                    raise HTTPException(404, 'Inventory item not found')
                if inv['branchId'] != body.branchId:
                    con.rollback()
                    con.close()
                    raise HTTPException(422, 'Inventory item belongs to a different branch')
            else:
                inv = con.execute(
                    'SELECT * FROM inventory_items WHERE branchId=? AND lower(name)=lower(?) AND lower(unit)=lower(?)',
                    (body.branchId, body.ingredientName.strip(), body.unit.strip()),
                ).fetchone()

            if not inv:
                iid = f'inv-{uuid4().hex[:10]}'
                con.execute(
                    'INSERT INTO inventory_items VALUES(?,?,?,?,?,?,?,?)',
                    (iid, body.ingredientName.strip(), body.category.strip(), 0.0, body.unit.strip(), body.minimum, body.branchId, now),
                )
                inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (iid,)).fetchone()

            dup_batch = con.execute(
                'SELECT id FROM inventory_batches WHERE inventory_id=? AND lower(batch_number)=lower(?)',
                (inv['id'], body.batchNumber.strip()),
            ).fetchone()
            if dup_batch:
                con.rollback()
                con.close()
                raise HTTPException(409, f'Batch number "{body.batchNumber.strip()}" already exists for {inv["name"]}')

            created = create_synchronized_batch(
                con,
                inventory_id=inv['id'],
                branch_id=body.branchId,
                supplier_id=body.supplierId,
                batch_number=body.batchNumber.strip(),
                ingredient_name=inv['name'],
                category=inv['category'],
                unit=inv['unit'],
                received_date=rec_date.isoformat(),
                expiry_date=exp_date.isoformat(),
                quantity=body.quantity,
                unit_cost=body.unitCost,
                notes=body.notes.strip(),
                reason='Batch received',
                reference_id=body.batchNumber.strip(),
                user_id=user['id'],
                now=now,
                idempotency_key=body.idempotencyKey,
            )
            con.commit()
            full_row = con.execute(
                '''SELECT eb.*, b.name AS branchName, b.short AS branchShort, s.name AS supplierName,
                          i.quantity AS inventoryTotalQuantity, i.minimum AS inventoryMinimum
                   FROM inventory_batches eb
                   JOIN branches b ON b.id = eb.branch_id
                   JOIN inventory_items i ON i.id = eb.inventory_id
                   LEFT JOIN suppliers s ON s.id = eb.supplier_id
                   WHERE eb.id = ?''',
                (created['id'],),
            ).fetchone()
            hydrated = _hydrate_batch(full_row, threshold, local_today())
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'batch': hydrated, 'idempotent': False}

    @router.post('/expiry/batches/{batch_id}/deduct')
    def deduct_single_batch(batch_id: str, body: BatchDeductIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        row = con.execute('SELECT * FROM inventory_batches WHERE id=?', (batch_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Batch not found')
        scope_fn(user, row['branch_id'])

        if body.idempotencyKey:
            dup = con.execute('SELECT id FROM batch_movements WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if dup:
                threshold = _get_user_alert_days(con, user['id'])
                hydrated = _hydrate_batch(row, threshold, local_today())
                con.close()
                return {'batch': hydrated, 'idempotent': True}

        if row['expiry_date'] < local_today_iso():
            con.close()
            raise HTTPException(409, 'Expired batches cannot be deducted for use; mark them as wastage instead')
        if row['status'] != 'Active' or float(row['available_quantity']) <= 0:
            con.close()
            raise HTTPException(409, 'This batch has no available stock remaining')

        req_qty = round(float(body.quantity), 4)
        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            latest = con.execute('SELECT * FROM inventory_batches WHERE id=?', (batch_id,)).fetchone()
            avail = round(float(latest['available_quantity']), 4)
            if req_qty > avail + 1e-9:
                con.rollback()
                con.close()
                raise HTTPException(422, f'Deduction exceeds available batch quantity ({avail:g} {latest["unit"]})')
            new_avail = round(max(0.0, avail - req_qty), 4)
            new_status = 'Depleted' if new_avail <= 1e-9 else 'Active'
            con.execute(
                'UPDATE inventory_batches SET available_quantity=?, status=?, updated_at=? WHERE id=?',
                (new_avail, new_status, now, batch_id),
            )
            con.execute(
                '''INSERT INTO batch_movements(id,batch_id,inventory_id,branch_id,delta,reason,reference_id,idempotency_key,created_by,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (f'bm-{uuid4().hex[:12]}', batch_id, latest['inventory_id'], latest['branch_id'], -req_qty, body.reason.strip(), body.referenceId or batch_id, body.idempotencyKey, user['id'], now),
            )
            con.execute(
                'INSERT INTO stock_movements VALUES(?,?,?,?,?,?)',
                (uuid4().hex, latest['inventory_id'], -req_qty, body.reason.strip(), batch_id, now),
            )
            synced_qty = sync_inventory_quantity(con, latest['inventory_id'], now)
            con.commit()
            threshold = _get_user_alert_days(con, user['id'])
            updated_row = con.execute(
                '''SELECT eb.*, b.name AS branchName, b.short AS branchShort, s.name AS supplierName,
                          i.quantity AS inventoryTotalQuantity, i.minimum AS inventoryMinimum
                   FROM inventory_batches eb
                   JOIN branches b ON b.id = eb.branch_id
                   JOIN inventory_items i ON i.id = eb.inventory_id
                   LEFT JOIN suppliers s ON s.id = eb.supplier_id
                   WHERE eb.id = ?''',
                (batch_id,),
            ).fetchone()
            hydrated = _hydrate_batch(updated_row, threshold, local_today())
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'batch': hydrated, 'inventoryQuantity': synced_qty, 'idempotent': False}

    @router.post('/expiry/fefo-deduct')
    def fefo_deduct(body: FefoDeductIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        inv = con.execute('SELECT * FROM inventory_items WHERE id=?', (body.inventoryId,)).fetchone()
        if not inv:
            con.close()
            raise HTTPException(404, 'Inventory item not found')
        scope_fn(user, inv['branchId'])

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            deductions = deduct_inventory_fefo(
                con,
                inventory_id=body.inventoryId,
                needed=body.quantity,
                reason=body.reason.strip(),
                reference_id=body.referenceId,
                user_id=user['id'],
                now=now,
                idempotency_key=body.idempotencyKey,
            )
            con.commit()
            synced = con.execute('SELECT quantity FROM inventory_items WHERE id=?', (body.inventoryId,)).fetchone()['quantity']
        except HTTPException:
            con.rollback()
            con.close()
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'inventoryId': body.inventoryId, 'deducted': round(float(body.quantity), 4), 'inventoryQuantity': round(float(synced), 4), 'batches': deductions}

    @router.post('/expiry/batches/{batch_id}/wastage')
    def mark_batch_wastage(batch_id: str, body: WastageIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, allowed_roles)
        con = db_fn()
        if body.idempotencyKey:
            existing_w = con.execute('SELECT * FROM wastage_records WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if existing_w:
                scope_fn(user, existing_w['branch_id'])
                con.close()
                return {'wastage': dict(existing_w), 'idempotent': True}

        row = con.execute('SELECT * FROM inventory_batches WHERE id=?', (batch_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Batch not found')
        scope_fn(user, row['branch_id'])

        req_qty = round(float(body.quantity), 4)
        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            latest = con.execute('SELECT * FROM inventory_batches WHERE id=?', (batch_id,)).fetchone()
            avail = round(float(latest['available_quantity']), 4)
            if avail <= 0:
                con.rollback()
                con.close()
                raise HTTPException(409, 'This batch has no remaining quantity to mark as wastage')
            if req_qty > avail + 1e-9:
                con.rollback()
                con.close()
                raise HTTPException(422, f'Wastage quantity exceeds remaining batch quantity ({avail:g} {latest["unit"]})')

            new_avail = round(max(0.0, avail - req_qty), 4)
            new_status = 'Wastage' if new_avail <= 1e-9 else 'Active'
            unit_cost = round(float(body.unitCost if body.unitCost is not None else latest['unit_cost']), 2)
            total_cost = round(req_qty * unit_cost, 2)
            wid = f'WST-{datetime.now().strftime("%y%m")}-{uuid4().hex[:6].upper()}'

            con.execute(
                'UPDATE inventory_batches SET available_quantity=?, status=?, updated_at=? WHERE id=?',
                (new_avail, new_status, now, batch_id),
            )
            con.execute(
                '''INSERT INTO wastage_records(
                    id,batch_id,inventory_id,branch_id,ingredient_name,batch_number,
                    quantity,unit,unit_cost,total_cost,reason,notes,idempotency_key,recorded_by,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    wid,
                    batch_id,
                    latest['inventory_id'],
                    latest['branch_id'],
                    latest['ingredient_name'],
                    latest['batch_number'],
                    req_qty,
                    latest['unit'],
                    unit_cost,
                    total_cost,
                    body.reason.strip(),
                    body.notes.strip(),
                    body.idempotencyKey,
                    user['id'],
                    now,
                ),
            )
            con.execute(
                '''INSERT INTO batch_movements(id,batch_id,inventory_id,branch_id,delta,reason,reference_id,idempotency_key,created_by,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)''',
                (f'bm-{uuid4().hex[:12]}', batch_id, latest['inventory_id'], latest['branch_id'], -req_qty, f'Wastage: {body.reason.strip()}', wid, body.idempotencyKey, user['id'], now),
            )
            con.execute(
                'INSERT INTO stock_movements VALUES(?,?,?,?,?,?)',
                (uuid4().hex, latest['inventory_id'], -req_qty, f'Wastage: {body.reason.strip()}', wid, now),
            )
            synced_qty = sync_inventory_quantity(con, latest['inventory_id'], now)
            con.commit()
            wastage_row = dict(con.execute('SELECT * FROM wastage_records WHERE id=?', (wid,)).fetchone())
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'wastage': wastage_row, 'inventoryQuantity': synced_qty, 'idempotent': False}

    def _fetch_scoped_wastage(
        con: Any,
        user: dict[str, Any],
        *,
        branch_id: str = 'All',
        search: str = '',
    ) -> list[dict[str, Any]]:
        allowed = sorted(allowed_branch_ids_fn(user))
        if not allowed:
            return []
        if branch_id and branch_id != 'All':
            scope_fn(user, branch_id)
            target_branches = [branch_id]
        else:
            target_branches = allowed
        marks = ','.join('?' for _ in target_branches)
        rows = [
            dict(r)
            for r in con.execute(
                f'''SELECT w.*, b.name AS branchName, b.short AS branchShort, u.name AS recordedByName
                    FROM wastage_records w
                    JOIN branches b ON b.id = w.branch_id
                    LEFT JOIN users u ON u.id = w.recorded_by
                    WHERE w.branch_id IN ({marks})
                    ORDER BY w.created_at DESC''',
                target_branches,
            ).fetchall()
        ]
        if search:
            q = search.strip().lower()
            rows = [r for r in rows if q in f"{r['id']} {r['batch_number']} {r['ingredient_name']} {r['reason']} {r['branchName']}".lower()]
        return rows

    @router.get('/expiry/wastage')
    def list_wastage(
        branchId: str = Query(default='All'),
        search: str = Query(default=''),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        con = db_fn()
        rows = _fetch_scoped_wastage(con, user, branch_id=branchId, search=search)
        con.close()
        return rows

    @router.get('/expiry/reports/export')
    def export_expiry_report(
        format: Literal['xlsx', 'pdf'] = Query(default='xlsx'),
        branchId: str = Query(default='All'),
        alertDays: int | None = Query(default=None),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, allowed_roles)
        con = db_fn()
        con.execute('BEGIN IMMEDIATE')
        sync_all_inventory_quantities(con, stamp_fn())
        con.commit()
        threshold = alertDays or _get_user_alert_days(con, user['id'])
        batches = _fetch_scoped_batches(con, user, alert_days=threshold, branch_id=branchId, sort_by='expiry_asc')
        wastage = _fetch_scoped_wastage(con, user, branch_id=branchId)
        con.close()

        filename_base = f"foodops-expiry-report-{datetime.now().strftime('%Y%m%d-%H%M')}"
        headers = ['Batch No', 'Ingredient', 'Branch', 'Supplier', 'Received', 'Expiry Date', 'Days Left', 'Available', 'Unit', 'Status']
        table_rows = [
            [
                b['batch_number'],
                b['ingredient_name'],
                b['branchName'],
                b.get('supplierName') or '—',
                b['received_date'],
                b['expiry_date'],
                b['daysRemaining'],
                b['available_quantity'],
                b['unit'],
                b['expiryStatus'],
            ]
            for b in batches
        ]

        if format == 'xlsx':
            wb = Workbook()
            ws = wb.active
            ws.title = 'Batch Expiry'
            fill = PatternFill(start_color='173526', end_color='173526', fill_type='solid')
            font = Font(color='FFFFFF', bold=True)
            ws.append([f'FoodOps Expiry Date Tracking Report (Alert window: {threshold} days)'])
            ws.append([f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | Batches: {len(batches)}"])
            ws.append([])
            ws.append(headers)
            for cell in ws[4]:
                cell.fill = fill
                cell.font = font
            for r in table_rows:
                ws.append(r)
            for col_cells in ws.columns:
                max_len = max(len(str(c.value or '')) for c in col_cells)
                ws.column_dimensions[col_cells[0].column_letter].width = min(max(max_len + 3, 12), 36)

            ws2 = wb.create_sheet('Wastage Log')
            w_headers = ['Wastage ID', 'Batch No', 'Ingredient', 'Branch', 'Qty', 'Unit', 'Total Cost (₹)', 'Reason', 'Recorded At']
            ws2.append(w_headers)
            for cell in ws2[1]:
                cell.fill = fill
                cell.font = font
            for w in wastage:
                ws2.append([w['id'], w['batch_number'], w['ingredient_name'], w['branchName'], w['quantity'], w['unit'], w['total_cost'], w['reason'], w['created_at'][:19].replace('T', ' ')])

            out = io.BytesIO()
            wb.save(out)
            out.seek(0)
            return StreamingResponse(
                out,
                media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                headers={'Content-Disposition': f'attachment; filename="{filename_base}.xlsx"'},
            )

        out = io.BytesIO()
        doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24)
        styles = getSampleStyleSheet()
        elements = [
            Paragraph('FoodOps — Expiry Date Tracking Report', styles['Title']),
            Paragraph(f"Alert Window: {threshold} days · Batches: {len(batches)} · Wastage Records: {len(wastage)}", styles['Normal']),
            Spacer(1, 12),
        ]
        pdf_data = [headers] + [[str(x)[:28] for x in r] for r in table_rows[:200]]
        if len(pdf_data) == 1:
            pdf_data.append(['No batches in scope'] + [''] * (len(headers) - 1))
        tbl = Table(pdf_data, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#173526')),
                    ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                    ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                    ('FONTSIZE', (0, 0), (-1, -1), 8),
                    ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
                    ('PADDING', (0, 0), (-1, -1), 5),
                ]
            )
        )
        elements.append(tbl)
        doc.build(elements)
        out.seek(0)
        return StreamingResponse(
            out,
            media_type='application/pdf',
            headers={'Content-Disposition': f'attachment; filename="{filename_base}.pdf"'},
        )

    return router
