from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from razorpay_service import RazorpayGatewayError, RazorpayService

PAYMENT_METHODS: dict[str, dict[str, Any]] = {
    'UPI': {
        'label': 'UPI',
        'channel': 'online',
        'gateway': 'razorpay',
        'submethods': ['Google Pay', 'PhonePe', 'Paytm', 'BHIM'],
    },
    'Card': {
        'label': 'Credit / Debit Card',
        'channel': 'online',
        'gateway': 'razorpay',
        'submethods': ['Visa', 'Mastercard', 'RuPay'],
    },
    'Net Banking': {
        'label': 'Net Banking',
        'channel': 'online',
        'gateway': 'razorpay',
        'submethods': [
            'HDFC Bank',
            'ICICI Bank',
            'State Bank of India',
            'Axis Bank',
            'Kotak Mahindra Bank',
            'Other Bank',
        ],
    },
    'Cash on Delivery': {
        'label': 'Cash on Delivery',
        'channel': 'cod',
        'gateway': 'offline',
        'submethods': ['Cash on Delivery'],
    },
    'Pay at Restaurant': {
        'label': 'Pay at Restaurant',
        'channel': 'pay_at_restaurant',
        'gateway': 'hybrid',
        'submethods': ['Cash', 'UPI', 'Card'],
    },
}

SUCCESS_STATUSES = ('Success', 'Partially Refunded', 'Refunded')
REFUND_ROLES = ['Super Admin', 'Franchise Owner', 'Branch Manager']

_SENSITIVE_PATTERN = re.compile(r'\b\d{12,19}\b')


def _normalize_method(method: str, submethod: str = '', order_type: str = '') -> tuple[str, str, str, str]:
    raw = (method or '').strip()
    sub = (submethod or '').strip()
    if raw == 'Cash':
        if order_type == 'Delivery':
            return 'Cash on Delivery', 'Cash on Delivery', 'cod', 'offline'
        return 'Pay at Restaurant', 'Cash', 'pay_at_restaurant', 'offline'
    if raw not in PAYMENT_METHODS:
        raise HTTPException(422, f'Unsupported payment method: {raw}')
    meta = PAYMENT_METHODS[raw]
    allowed_subs = meta['submethods']
    chosen_sub = sub if sub in allowed_subs else allowed_subs[0]
    if sub and sub not in allowed_subs:
        raise HTTPException(422, f'Unsupported option "{sub}" for {raw}')
    if _SENSITIVE_PATTERN.search(chosen_sub):
        raise HTTPException(422, 'Sensitive card or account numbers must never be submitted')
    if raw == 'Pay at Restaurant':
        gateway = 'offline' if chosen_sub == 'Cash' else 'razorpay'
        return raw, chosen_sub, meta['channel'], gateway
    return raw, chosen_sub, meta['channel'], meta['gateway']


def _upsert_customer(con: Any, name: str, phone: str, branch_id: str, now: str) -> str:
    clean_phone = re.sub(r'\D', '', phone or '') or (phone or '0000000000')
    existing = con.execute('SELECT id FROM customers WHERE phone=?', (clean_phone,)).fetchone()
    if existing:
        con.execute(
            'UPDATE customers SET name=?, branchId=?, updated_at=? WHERE id=?',
            (name.strip(), branch_id, now, existing['id']),
        )
        return existing['id']
    cid = f'CUST-{uuid4().hex[:8].upper()}'
    con.execute(
        'INSERT INTO customers(id,name,phone,branchId,created_at,updated_at) VALUES(?,?,?,?,?,?)',
        (cid, name.strip(), clean_phone, branch_id, now, now),
    )
    return cid


def _next_payment_id(con: Any) -> str:
    prefix = f"PAY-{datetime.now().strftime('%y%m')}-"
    row = con.execute(
        "SELECT COALESCE(MAX(CAST(substr(id, 10) AS INTEGER)), 1000) + 1 FROM payments WHERE id LIKE ?",
        (f'{prefix}%',),
    ).fetchone()
    return f'{prefix}{row[0]}'


def _next_refund_id(con: Any) -> str:
    prefix = f"REF-{datetime.now().strftime('%y%m')}-"
    row = con.execute(
        "SELECT COALESCE(MAX(CAST(substr(id, 10) AS INTEGER)), 1000) + 1 FROM refunds WHERE id LIKE ?",
        (f'{prefix}%',),
    ).fetchone()
    return f'{prefix}{row[0]}'


def _gen_txn_id() -> str:
    return f"TXN-{datetime.now().strftime('%y%m%d')}-{uuid4().hex[:8].upper()}"


def init_payments_db(db_fn: Callable[[], Any], stamp_fn: Callable[[], str]) -> None:
    con = db_fn()
    con.executescript(
        '''
        CREATE TABLE IF NOT EXISTS customers(
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL UNIQUE,
            branchId TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payments(
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            customer_id TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            transaction_id TEXT UNIQUE,
            payment_method TEXT NOT NULL,
            payment_submethod TEXT NOT NULL DEFAULT '',
            payment_channel TEXT NOT NULL DEFAULT 'online',
            amount REAL NOT NULL CHECK(amount > 0),
            currency TEXT NOT NULL DEFAULT 'INR',
            refunded_amount REAL NOT NULL DEFAULT 0 CHECK(refunded_amount >= 0),
            status TEXT NOT NULL,
            gateway TEXT NOT NULL DEFAULT 'razorpay',
            gateway_mode TEXT NOT NULL DEFAULT 'test_sandbox',
            gateway_order_id TEXT,
            gateway_payment_id TEXT,
            gateway_signature TEXT,
            gateway_reference TEXT NOT NULL DEFAULT '',
            failure_code TEXT NOT NULL DEFAULT '',
            failure_reason TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE,
            FOREIGN KEY(customer_id) REFERENCES customers(id),
            FOREIGN KEY(branch_id) REFERENCES branches(id)
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_one_success_per_order
            ON payments(order_id)
            WHERE status IN ('Success', 'Partially Refunded', 'Refunded');

        CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_gateway_order
            ON payments(gateway_order_id)
            WHERE gateway_order_id IS NOT NULL;

        CREATE INDEX IF NOT EXISTS idx_payments_branch_created
            ON payments(branch_id, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_payments_status
            ON payments(status);

        CREATE TABLE IF NOT EXISTS payment_attempts(
            id TEXT PRIMARY KEY,
            payment_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL,
            payment_method TEXT NOT NULL,
            payment_submethod TEXT NOT NULL DEFAULT '',
            gateway_order_id TEXT,
            gateway_payment_id TEXT,
            status TEXT NOT NULL,
            error_code TEXT NOT NULL DEFAULT '',
            error_description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY(payment_id) REFERENCES payments(id) ON DELETE CASCADE,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS refunds(
            id TEXT PRIMARY KEY,
            payment_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            branch_id TEXT NOT NULL,
            amount REAL NOT NULL CHECK(amount > 0),
            refund_type TEXT NOT NULL,
            reason TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            gateway_refund_id TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            initiated_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(payment_id) REFERENCES payments(id) ON DELETE CASCADE,
            FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE,
            FOREIGN KEY(branch_id) REFERENCES branches(id),
            FOREIGN KEY(initiated_by) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS webhook_events(
            id TEXT PRIMARY KEY,
            event_id TEXT UNIQUE,
            event_type TEXT NOT NULL,
            gateway_order_id TEXT,
            gateway_payment_id TEXT,
            signature_verified INTEGER NOT NULL,
            payload_summary TEXT NOT NULL,
            processed_status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        '''
    )

    # Backfill existing seeded orders once when payments table is empty.
    if con.execute('SELECT COUNT(*) FROM payments').fetchone()[0] == 0:
        existing_orders = con.execute('SELECT * FROM orders ORDER BY date ASC').fetchall()
        for idx, order in enumerate(existing_orders):
            now = order['date'] or stamp_fn()
            cid = _upsert_customer(con, order['customer'], order['phone'], order['branchId'], now)
            raw_method = order['payment']
            if raw_method == 'UPI':
                method, sub, channel, gw = 'UPI', ['Google Pay', 'PhonePe', 'Paytm', 'BHIM'][idx % 4], 'online', 'razorpay'
            elif raw_method == 'Card':
                method, sub, channel, gw = 'Card', ['Visa', 'Mastercard', 'RuPay'][idx % 3], 'online', 'razorpay'
            else:
                method, sub, channel, gw = _normalize_method(raw_method, '', order['type'])

            order_status = order['status']
            if order_status == 'Cancelled':
                pay_status = 'Failed' if channel == 'online' else 'Cancelled'
            elif order_status in {'Completed', 'Ready', 'Preparing'}:
                pay_status = 'Success' if channel == 'online' or order_status == 'Completed' else 'Pending'
            else:
                pay_status = 'Pending'

            pid = f'PAY-SEED-{1001 + idx}'
            gw_order_id = f'order_seed_{order["id"].lower().replace("-", "_")}' if gw == 'razorpay' else None
            gw_pay_id = f'pay_seed_{order["id"].lower().replace("-", "_")}' if (gw == 'razorpay' and pay_status == 'Success') else None
            txn_id = f'TXN-SEED-{1001 + idx}' if pay_status == 'Success' else None
            gw_ref = gw_pay_id or (f'OFFLINE-{order["id"]}' if pay_status == 'Success' else (gw_order_id or f'PENDING-{order["id"]}'))
            fail_code = 'GATEWAY_TIMEOUT' if pay_status == 'Failed' else ''
            fail_reason = 'Customer payment timed out before order cancellation' if pay_status == 'Failed' else ''

            con.execute(
                '''INSERT INTO payments(
                    id,order_id,customer_id,branch_id,transaction_id,payment_method,payment_submethod,
                    payment_channel,amount,currency,refunded_amount,status,gateway,gateway_mode,
                    gateway_order_id,gateway_payment_id,gateway_signature,gateway_reference,
                    failure_code,failure_reason,idempotency_key,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    pid,
                    order['id'],
                    cid,
                    order['branchId'],
                    txn_id,
                    method,
                    sub,
                    channel,
                    round(float(order['total']), 2),
                    'INR',
                    0.0,
                    pay_status,
                    gw,
                    'test_sandbox' if gw == 'razorpay' else 'offline',
                    gw_order_id,
                    gw_pay_id,
                    '',
                    gw_ref,
                    fail_code,
                    fail_reason,
                    f'seed-{order["id"]}',
                    now,
                    now,
                ),
            )
            attempt_status = 'Success' if pay_status == 'Success' else ('Failed' if pay_status == 'Failed' else ('Cancelled' if pay_status == 'Cancelled' else 'Pending'))
            con.execute(
                '''INSERT INTO payment_attempts(
                    id,payment_id,order_id,attempt_number,payment_method,payment_submethod,
                    gateway_order_id,gateway_payment_id,status,error_code,error_description,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    f'att-seed-{1001 + idx}',
                    pid,
                    order['id'],
                    1,
                    method,
                    sub,
                    gw_order_id,
                    gw_pay_id,
                    attempt_status,
                    fail_code,
                    fail_reason,
                    now,
                ),
            )
    else:
        distinct_seed_days = con.execute(
            "SELECT COUNT(DISTINCT substr(created_at, 1, 10)) FROM payments WHERE id LIKE 'PAY-SEED-%'"
        ).fetchone()[0]
        if distinct_seed_days and distinct_seed_days <= 2:
            seed_rows = con.execute(
                "SELECT id, order_id FROM payments WHERE id LIKE 'PAY-SEED-%' ORDER BY id ASC"
            ).fetchall()
            base_now = datetime.now(timezone.utc)
            for idx, sr in enumerate(seed_rows):
                days_ago = 0 if idx < 2 else (1 if idx < 4 else (idx - 2) * 2)
                dt_iso = (base_now - timedelta(days=days_ago, hours=(idx * 5) % 14, minutes=(idx * 23) % 60)).isoformat()
                con.execute('UPDATE orders SET date=? WHERE id=?', (dt_iso, sr['order_id']))
                con.execute('UPDATE payments SET created_at=?, updated_at=? WHERE id=?', (dt_iso, dt_iso, sr['id']))
                con.execute('UPDATE payment_attempts SET created_at=? WHERE payment_id=? AND id LIKE ?', (dt_iso, sr['id'], 'att-seed-%'))
    con.commit()
    con.close()


class CreatePaymentOrderIn(BaseModel):
    orderId: str
    paymentMethod: Literal['UPI', 'Card', 'Net Banking', 'Cash on Delivery', 'Pay at Restaurant', 'Cash']
    paymentSubmethod: str = Field(default='', max_length=60)
    collectImmediately: bool = False
    idempotencyKey: str | None = Field(default=None, max_length=120)


class VerifyPaymentIn(BaseModel):
    paymentId: str
    razorpayOrderId: str
    razorpayPaymentId: str
    razorpaySignature: str = ''
    testSandboxApprove: bool = False


class FailPaymentIn(BaseModel):
    failureCode: str = Field(default='PAYMENT_FAILED', max_length=80)
    failureReason: str = Field(default='Transaction declined by issuer or cancelled at bank page', max_length=300)
    gatewayPaymentId: str | None = Field(default=None, max_length=120)


class CancelPaymentIn(BaseModel):
    reason: str = Field(default='Checkout cancelled by customer', max_length=240)


class RetryPaymentIn(BaseModel):
    paymentMethod: Literal['UPI', 'Card', 'Net Banking', 'Cash on Delivery', 'Pay at Restaurant', 'Cash'] | None = None
    paymentSubmethod: str = Field(default='', max_length=60)


class CollectPaymentIn(BaseModel):
    paymentSubmethod: str | None = Field(default=None, max_length=60)
    referenceNote: str = Field(default='', max_length=160)


class RefundIn(BaseModel):
    amount: float = Field(gt=0)
    reason: str = Field(min_length=3, max_length=240)
    notes: str = Field(default='', max_length=400)
    idempotencyKey: str | None = Field(default=None, max_length=120)


class SimulateWebhookIn(BaseModel):
    event: Literal['payment.captured', 'payment.failed', 'refund.processed'] = 'payment.captured'
    paymentId: str
    failureReason: str = Field(default='Simulated webhook failure notification', max_length=240)


def build_payments_router(
    *,
    db_fn: Callable[[], Any],
    stamp_fn: Callable[[], str],
    current_user_dep: Callable[..., dict[str, Any]],
    scope_fn: Callable[[dict[str, Any], str], None],
    allowed_branch_ids_fn: Callable[[dict[str, Any]], set[str]],
    require_fn: Callable[[dict[str, Any], list[str]], None],
) -> APIRouter:
    router = APIRouter(prefix='/api', tags=['payments'])
    gateway = RazorpayService()

    def _hydrate_payment(row: Any) -> dict[str, Any]:
        d = dict(row)
        d['amount'] = round(float(d['amount']), 2)
        d['refunded_amount'] = round(float(d['refunded_amount']), 2)
        d['refundable_amount'] = round(max(0.0, d['amount'] - d['refunded_amount']), 2)
        return d

    def _fetch_scoped_payments(
        con: Any,
        user: dict[str, Any],
        *,
        search: str = '',
        status: str = 'All',
        method: str = 'All',
        branch_id: str = 'All',
        date_from: str = '',
        date_to: str = '',
        sort_by: str = 'date',
        sort_dir: str = 'desc',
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
            SELECT p.*,
                   c.name AS customerName,
                   c.phone AS customerPhone,
                   b.name AS branchName,
                   b.short AS branchShort,
                   o.type AS orderType,
                   o.status AS orderStatus,
                   (SELECT COUNT(*) FROM payment_attempts pa WHERE pa.payment_id = p.id) AS attemptCount
            FROM payments p
            JOIN customers c ON c.id = p.customer_id
            JOIN branches b ON b.id = p.branch_id
            JOIN orders o ON o.id = p.order_id
            WHERE p.branch_id IN ({marks})
        '''
        args: list[Any] = list(target_branches)
        if status and status != 'All':
            sql += ' AND p.status = ?'
            args.append(status)
        if method and method != 'All':
            sql += ' AND p.payment_method = ?'
            args.append(method)
        if date_from:
            sql += ' AND substr(p.created_at, 1, 10) >= ?'
            args.append(date_from)
        if date_to:
            sql += ' AND substr(p.created_at, 1, 10) <= ?'
            args.append(date_to)
        sort_cols = {
            'date': 'p.created_at',
            'amount': 'p.amount',
            'status': 'p.status',
            'method': 'p.payment_method',
            'branch': 'b.name',
            'customer': 'c.name',
            'id': 'p.id',
        }
        order_col = sort_cols.get(sort_by, 'p.created_at')
        order_dir = 'ASC' if str(sort_dir).lower() == 'asc' else 'DESC'
        sql += f' ORDER BY {order_col} {order_dir}, p.created_at DESC'

        rows = [_hydrate_payment(r) for r in con.execute(sql, args).fetchall()]
        if search:
            q = search.strip().lower()
            rows = [
                r
                for r in rows
                if q in f"{r['id']} {r['order_id']} {r.get('transaction_id') or ''} {r.get('gateway_payment_id') or ''} {r.get('gateway_order_id') or ''} {r.get('gateway_reference') or ''} {r['customerName']} {r['customerPhone']} {r['payment_method']} {r['payment_submethod']}".lower()
            ]
        return rows

    def _fetch_scoped_refunds(
        con: Any,
        user: dict[str, Any],
        *,
        branch_id: str = 'All',
        date_from: str = '',
        date_to: str = '',
        search: str = '',
        sort_by: str = 'date',
        sort_dir: str = 'desc',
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
            SELECT r.*,
                   p.payment_method AS paymentMethod,
                   p.payment_submethod AS paymentSubmethod,
                   p.amount AS paymentAmount,
                   p.transaction_id AS transactionId,
                   c.name AS customerName,
                   c.phone AS customerPhone,
                   b.name AS branchName,
                   b.short AS branchShort,
                   u.name AS initiatedByName
            FROM refunds r
            JOIN payments p ON p.id = r.payment_id
            JOIN customers c ON c.id = p.customer_id
            JOIN branches b ON b.id = r.branch_id
            JOIN users u ON u.id = r.initiated_by
            WHERE r.branch_id IN ({marks})
        '''
        args: list[Any] = list(target_branches)
        if date_from:
            sql += ' AND substr(r.created_at, 1, 10) >= ?'
            args.append(date_from)
        if date_to:
            sql += ' AND substr(r.created_at, 1, 10) <= ?'
            args.append(date_to)
        ref_sort_cols = {
            'date': 'r.created_at',
            'amount': 'r.amount',
            'type': 'r.refund_type',
            'branch': 'b.name',
            'id': 'r.id',
        }
        ref_col = ref_sort_cols.get(sort_by, 'r.created_at')
        ref_dir = 'ASC' if str(sort_dir).lower() == 'asc' else 'DESC'
        sql += f' ORDER BY {ref_col} {ref_dir}, r.created_at DESC'
        items = [dict(r) for r in con.execute(sql, args).fetchall()]
        if search:
            q = search.strip().lower()
            items = [
                r
                for r in items
                if q in f"{r['id']} {r['payment_id']} {r['order_id']} {r['customerName']} {r['reason']} {r['gateway_refund_id']}".lower()
            ]
        return items

    @router.get('/payments/config')
    def get_payment_config(user: dict[str, Any] = Depends(current_user_dep)):
        try:
            gw_cfg = gateway.public_config()
        except RazorpayGatewayError as exc:
            gw_cfg = {
                'gateway': 'razorpay',
                'mode': 'misconfigured',
                'label': str(exc),
                'keyId': '',
                'testModeOnly': True,
                'currency': 'INR',
            }
        return {
            'gateway': gw_cfg,
            'methods': PAYMENT_METHODS,
            'permissions': {
                'canRefund': user['role'] in REFUND_ROLES,
                'canExport': user['role'] in REFUND_ROLES,
                'canCollectOffline': True,
            },
        }

    @router.get('/payments/overview')
    def get_payments_overview(
        period: str = Query(default='daily', alias='range'),
        branchId: str = Query(default='All'),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        if period not in {'daily', 'weekly', 'monthly'}:
            raise HTTPException(400, 'Invalid analytics range')
        con = db_fn()
        payments = _fetch_scoped_payments(con, user, branch_id=branchId)
        refunds = _fetch_scoped_refunds(con, user, branch_id=branchId)
        allowed = sorted(allowed_branch_ids_fn(user))
        if branchId != 'All':
            branches = [dict(r) for r in con.execute('SELECT id,name,short FROM branches WHERE id=?', (branchId,)).fetchall()]
        elif allowed:
            marks = ','.join('?' for _ in allowed)
            branches = [dict(r) for r in con.execute(f'SELECT id,name,short FROM branches WHERE id IN ({marks}) ORDER BY name', allowed).fetchall()]
        else:
            branches = []
        con.close()

        today_str = datetime.now(timezone.utc).date().isoformat()
        local_today_str = datetime.now().astimezone().date().isoformat()
        today_dates = {today_str, local_today_str}

        successful = [p for p in payments if p['status'] in SUCCESS_STATUSES]
        pending = [p for p in payments if p['status'] == 'Pending']
        failed = [p for p in payments if p['status'] == 'Failed']
        cancelled = [p for p in payments if p['status'] == 'Cancelled']
        processed_refunds = [r for r in refunds if r['status'] == 'Processed']

        today_success = [p for p in successful if p['created_at'][:10] in today_dates or p['updated_at'][:10] in today_dates]
        todays_collection = round(sum(p['amount'] for p in today_success), 2)

        now_date = datetime.now().astimezone().date()
        if period == 'daily':
            buckets = [now_date - timedelta(days=i) for i in reversed(range(7))]
            trends = []
            for d in buckets:
                key = d.isoformat()
                day_ok = [p for p in successful if p['created_at'][:10] == key]
                day_fail = [p for p in failed if p['created_at'][:10] == key]
                day_ref = [r for r in processed_refunds if r['created_at'][:10] == key]
                trends.append({
                    'label': d.strftime('%d %b'),
                    'collected': round(sum(p['amount'] for p in day_ok), 2),
                    'refunded': round(sum(float(r['amount']) for r in day_ref), 2),
                    'failed': round(sum(p['amount'] for p in day_fail), 2),
                    'count': len(day_ok),
                })
        elif period == 'weekly':
            start = now_date - timedelta(days=55)
            trends = []
            for i in range(8):
                b_start = start + timedelta(days=7 * i)
                b_end = b_start + timedelta(days=6)
                s_key, e_key = b_start.isoformat(), b_end.isoformat()
                wk_ok = [p for p in successful if s_key <= p['created_at'][:10] <= e_key]
                wk_fail = [p for p in failed if s_key <= p['created_at'][:10] <= e_key]
                wk_ref = [r for r in processed_refunds if s_key <= r['created_at'][:10] <= e_key]
                trends.append({
                    'label': f'W{i + 1}',
                    'collected': round(sum(p['amount'] for p in wk_ok), 2),
                    'refunded': round(sum(float(r['amount']) for r in wk_ref), 2),
                    'failed': round(sum(p['amount'] for p in wk_fail), 2),
                    'count': len(wk_ok),
                })
        else:
            trends = []
            cursor = (now_date.replace(day=1) - timedelta(days=150)).replace(day=1)
            while cursor <= now_date:
                m_key = cursor.strftime('%Y-%m')
                m_ok = [p for p in successful if p['created_at'][:7] == m_key]
                m_fail = [p for p in failed if p['created_at'][:7] == m_key]
                m_ref = [r for r in processed_refunds if r['created_at'][:7] == m_key]
                trends.append({
                    'label': cursor.strftime('%b %y'),
                    'collected': round(sum(p['amount'] for p in m_ok), 2),
                    'refunded': round(sum(float(r['amount']) for r in m_ref), 2),
                    'failed': round(sum(p['amount'] for p in m_fail), 2),
                    'count': len(m_ok),
                })
                cursor = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)

        branch_collection = []
        for b in branches:
            b_ok = [p for p in successful if p['branch_id'] == b['id']]
            b_ref = [r for r in processed_refunds if r['branch_id'] == b['id']]
            gross = round(sum(p['amount'] for p in b_ok), 2)
            ref_amt = round(sum(float(r['amount']) for r in b_ref), 2)
            branch_collection.append({
                'branchId': b['id'],
                'name': b.get('short') or b['name'],
                'fullName': b['name'],
                'collected': gross,
                'refunded': ref_amt,
                'net': round(gross - ref_amt, 2),
                'count': len(b_ok),
            })
        branch_collection.sort(key=lambda x: x['collected'], reverse=True)

        method_map: dict[str, dict[str, Any]] = {}
        submethod_map: dict[str, dict[str, Any]] = {}
        for p in payments:
            m = p['payment_method']
            entry = method_map.setdefault(m, {'method': m, 'count': 0, 'successCount': 0, 'amount': 0.0})
            entry['count'] += 1
            if p['status'] in SUCCESS_STATUSES:
                entry['successCount'] += 1
                entry['amount'] = round(entry['amount'] + p['amount'], 2)

            sub_key = f"{m}:{p['payment_submethod'] or m}"
            sub_entry = submethod_map.setdefault(
                sub_key,
                {
                    'method': m,
                    'submethod': p['payment_submethod'] or m,
                    'count': 0,
                    'successCount': 0,
                    'amount': 0.0,
                },
            )
            sub_entry['count'] += 1
            if p['status'] in SUCCESS_STATUSES:
                sub_entry['successCount'] += 1
                sub_entry['amount'] = round(sub_entry['amount'] + p['amount'], 2)

        return {
            'cards': {
                'totalPayments': {'count': len(payments), 'amount': round(sum(p['amount'] for p in payments), 2)},
                'successfulPayments': {'count': len(successful), 'amount': round(sum(p['amount'] for p in successful), 2)},
                'pendingPayments': {'count': len(pending), 'amount': round(sum(p['amount'] for p in pending), 2)},
                'failedPayments': {'count': len(failed), 'amount': round(sum(p['amount'] for p in failed), 2)},
                'cancelledPayments': {'count': len(cancelled), 'amount': round(sum(p['amount'] for p in cancelled), 2)},
                'totalRefunds': {'count': len(processed_refunds), 'amount': round(sum(float(r['amount']) for r in processed_refunds), 2)},
                'todaysCollection': {'count': len(today_success), 'amount': todays_collection},
            },
            'trends': trends,
            'branchCollection': branch_collection,
            'methodBreakdown': sorted(method_map.values(), key=lambda x: x['amount'], reverse=True),
            'submethodBreakdown': sorted(submethod_map.values(), key=lambda x: x['amount'], reverse=True),
        }

    @router.get('/payments')
    def list_payments(
        search: str = Query(default=''),
        status: str = Query(default='All'),
        method: str = Query(default='All'),
        branchId: str = Query(default='All'),
        dateFrom: str = Query(default=''),
        dateTo: str = Query(default=''),
        sortBy: Literal['date', 'amount', 'status', 'method', 'branch', 'customer', 'id'] = Query(default='date'),
        sortDir: Literal['asc', 'desc'] = Query(default='desc'),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        con = db_fn()
        rows = _fetch_scoped_payments(
            con,
            user,
            search=search,
            status=status,
            method=method,
            branch_id=branchId,
            date_from=dateFrom,
            date_to=dateTo,
            sort_by=sortBy,
            sort_dir=sortDir,
        )
        con.close()
        return rows

    @router.get('/payments/reports')
    def get_payment_reports(
        reportType: Literal['daily', 'weekly', 'monthly', 'branch', 'method', 'failed', 'refund'] = Query(default='daily'),
        branchId: str = Query(default='All'),
        dateFrom: str = Query(default=''),
        dateTo: str = Query(default=''),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        con = db_fn()
        payments = _fetch_scoped_payments(con, user, branch_id=branchId, date_from=dateFrom, date_to=dateTo)
        refunds = _fetch_scoped_refunds(con, user, branch_id=branchId, date_from=dateFrom, date_to=dateTo)
        con.close()
        return _build_report_payload(reportType, payments, refunds)

    @router.get('/payments/reports/export')
    def export_payment_report(
        reportType: Literal['daily', 'weekly', 'monthly', 'branch', 'method', 'failed', 'refund'] = Query(default='daily'),
        format: Literal['csv', 'xlsx', 'pdf'] = Query(default='csv'),
        branchId: str = Query(default='All'),
        dateFrom: str = Query(default=''),
        dateTo: str = Query(default=''),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        require_fn(user, REFUND_ROLES)
        con = db_fn()
        payments = _fetch_scoped_payments(con, user, branch_id=branchId, date_from=dateFrom, date_to=dateTo)
        refunds = _fetch_scoped_refunds(con, user, branch_id=branchId, date_from=dateFrom, date_to=dateTo)
        con.close()
        report = _build_report_payload(reportType, payments, refunds)
        filename_base = f"foodops-payment-{reportType}-report-{datetime.now().strftime('%Y%m%d-%H%M')}"

        if format == 'csv':
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([col['label'] for col in report['columns']])
            for row in report['rows']:
                writer.writerow([row.get(col['key'], '') for col in report['columns']])
            data = buf.getvalue().encode('utf-8-sig')
            return StreamingResponse(
                io.BytesIO(data),
                media_type='text/csv; charset=utf-8',
                headers={'Content-Disposition': f'attachment; filename="{filename_base}.csv"'},
            )

        if format == 'xlsx':
            wb = Workbook()
            ws = wb.active
            ws.title = report['title'][:31]
            header_fill = PatternFill(start_color='173526', end_color='173526', fill_type='solid')
            header_font = Font(color='FFFFFF', bold=True)
            ws.append([report['title']])
            ws.append([f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | Records: {len(report['rows'])}"])
            ws.append([])
            ws.append([col['label'] for col in report['columns']])
            for cell in ws[4]:
                cell.fill = header_fill
                cell.font = header_font
            for row in report['rows']:
                ws.append([row.get(col['key'], '') for col in report['columns']])
            for col_cells in ws.columns:
                max_len = max(len(str(c.value or '')) for c in col_cells)
                ws.column_dimensions[col_cells[0].column_letter].width = min(max(max_len + 3, 12), 40)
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
            Paragraph(f"FoodOps — {report['title']}", styles['Title']),
            Paragraph(
                f"Generated {datetime.now().strftime('%d %b %Y %H:%M')} · {report['subtitle']}",
                styles['Normal'],
            ),
            Spacer(1, 12),
        ]
        table_data = [[col['label'] for col in report['columns']]]
        for row in report['rows'][:250]:
            table_data.append([str(row.get(col['key'], ''))[:42] for col in report['columns']])
        if len(table_data) == 1:
            table_data.append(['No records for the selected filters'] + [''] * (len(report['columns']) - 1))
        tbl = Table(table_data, repeatRows=1)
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

    @router.get('/refunds')
    def list_refunds(
        branchId: str = Query(default='All'),
        dateFrom: str = Query(default=''),
        dateTo: str = Query(default=''),
        search: str = Query(default=''),
        sortBy: Literal['date', 'amount', 'type', 'branch', 'id'] = Query(default='date'),
        sortDir: Literal['asc', 'desc'] = Query(default='desc'),
        user: dict[str, Any] = Depends(current_user_dep),
    ):
        con = db_fn()
        items = _fetch_scoped_refunds(
            con,
            user,
            branch_id=branchId,
            date_from=dateFrom,
            date_to=dateTo,
            search=search,
            sort_by=sortBy,
            sort_dir=sortDir,
        )
        con.close()
        return items

    @router.get('/payments/{payment_id}')
    def get_payment_detail(payment_id: str, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute(
            '''
            SELECT p.*, c.name AS customerName, c.phone AS customerPhone,
                   b.name AS branchName, b.short AS branchShort,
                   o.type AS orderType, o.status AS orderStatus, o.subtotal, o.tax, o.total AS orderTotal, o.date AS orderDate
            FROM payments p
            JOIN customers c ON c.id = p.customer_id
            JOIN branches b ON b.id = p.branch_id
            JOIN orders o ON o.id = p.order_id
            WHERE p.id = ?
            ''',
            (payment_id,),
        ).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        payment = _hydrate_payment(row)
        attempts = [
            dict(a)
            for a in con.execute(
                'SELECT * FROM payment_attempts WHERE payment_id=? ORDER BY attempt_number DESC, created_at DESC',
                (payment_id,),
            ).fetchall()
        ]
        refunds = [
            dict(r)
            for r in con.execute(
                '''SELECT r.*, u.name AS initiatedByName
                   FROM refunds r LEFT JOIN users u ON u.id = r.initiated_by
                   WHERE r.payment_id=? ORDER BY r.created_at DESC''',
                (payment_id,),
            ).fetchall()
        ]
        order_items = [
            dict(x)
            for x in con.execute('SELECT itemId, name, price, qty FROM order_items WHERE order_id=?', (row['order_id'],)).fetchall()
        ]
        con.close()
        payment['attempts'] = attempts
        payment['refunds'] = refunds
        payment['orderItems'] = order_items
        return payment

    @router.post('/payments/create-order')
    def create_payment_order(body: CreatePaymentOrderIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        if body.idempotencyKey:
            existing_idem = con.execute('SELECT * FROM payments WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if existing_idem:
                scope_fn(user, existing_idem['branch_id'])
                res = _hydrate_payment(existing_idem)
                gw_cfg = gateway.public_config()
                con.close()
                return {'payment': res, 'gateway': gw_cfg, 'idempotent': True}

        order = con.execute('SELECT * FROM orders WHERE id=?', (body.orderId,)).fetchone()
        if not order:
            con.close()
            raise HTTPException(404, 'Order not found')
        scope_fn(user, order['branchId'])
        if order['status'] == 'Cancelled':
            con.close()
            raise HTTPException(409, 'Cannot initiate payment for a cancelled order')

        method, submethod, channel, gw = _normalize_method(body.paymentMethod, body.paymentSubmethod, order['type'])
        now = stamp_fn()

        con.execute('BEGIN IMMEDIATE')
        try:
            existing_success = con.execute(
                "SELECT id FROM payments WHERE order_id=? AND status IN ('Success','Partially Refunded','Refunded')",
                (order['id'],),
            ).fetchone()
            if existing_success:
                con.rollback()
                con.close()
                raise HTTPException(409, f'Order {order["id"]} already has a completed payment ({existing_success["id"]})')

            cid = _upsert_customer(con, order['customer'], order['phone'], order['branchId'], now)
            pid = _next_payment_id(con)
            amount = round(float(order['total']), 2)
            gw_cfg = gateway.public_config()

            gw_order_id = None
            gw_payment_id = None
            txn_id = None
            gw_ref = ''
            status = 'Pending'
            gw_mode = 'offline'
            attempt_status = 'Pending'

            if gw == 'razorpay':
                rzp_order = gateway.create_order(
                    amount_inr=amount,
                    receipt=pid,
                    notes={'order_id': order['id'], 'branch_id': order['branchId'], 'method': method, 'submethod': submethod},
                )
                gw_order_id = rzp_order['id']
                gw_mode = rzp_order.get('_gateway_mode', gw_cfg['mode'])
                gw_ref = gw_order_id
                attempt_status = 'Initiated'
            elif method == 'Pay at Restaurant' and submethod == 'Cash' and body.collectImmediately:
                status = 'Success'
                txn_id = _gen_txn_id()
                gw_ref = f'COUNTER-CASH-{order["id"]}'
                attempt_status = 'Success'
            else:
                gw_ref = f'PENDING-{channel.upper()}-{order["id"]}'

            con.execute(
                '''INSERT INTO payments(
                    id,order_id,customer_id,branch_id,transaction_id,payment_method,payment_submethod,
                    payment_channel,amount,currency,refunded_amount,status,gateway,gateway_mode,
                    gateway_order_id,gateway_payment_id,gateway_signature,gateway_reference,
                    failure_code,failure_reason,idempotency_key,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    pid,
                    order['id'],
                    cid,
                    order['branchId'],
                    txn_id,
                    method,
                    submethod,
                    channel,
                    amount,
                    'INR',
                    0.0,
                    status,
                    gw,
                    gw_mode,
                    gw_order_id,
                    gw_payment_id,
                    '',
                    gw_ref,
                    '',
                    '',
                    body.idempotencyKey,
                    now,
                    now,
                ),
            )
            con.execute(
                '''INSERT INTO payment_attempts(
                    id,payment_id,order_id,attempt_number,payment_method,payment_submethod,
                    gateway_order_id,gateway_payment_id,status,error_code,error_description,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    f'att-{uuid4().hex[:10]}',
                    pid,
                    order['id'],
                    1,
                    method,
                    submethod,
                    gw_order_id,
                    gw_payment_id,
                    attempt_status,
                    '',
                    '',
                    now,
                ),
            )
            order_pay_label = 'Cash' if (method in {'Cash on Delivery', 'Pay at Restaurant'} and submethod in {'Cash', 'Cash on Delivery'}) else method
            con.execute('UPDATE orders SET payment=? WHERE id=?', (order_pay_label, order['id']))
            con.commit()
            created = con.execute('SELECT * FROM payments WHERE id=?', (pid,)).fetchone()
            res = _hydrate_payment(created)
        except HTTPException:
            raise
        except RazorpayGatewayError as exc:
            con.rollback()
            con.close()
            raise HTTPException(exc.status_code, str(exc))
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'payment': res, 'gateway': gw_cfg, 'idempotent': False}

    @router.post('/payments/verify')
    def verify_payment(body: VerifyPaymentIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (body.paymentId,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])

        if row['status'] in SUCCESS_STATUSES:
            if row['gateway_payment_id'] == body.razorpayPaymentId or not body.razorpayPaymentId:
                res = _hydrate_payment(row)
                con.close()
                return {'payment': res, 'verified': True, 'duplicate': True}
            con.close()
            raise HTTPException(409, 'Order payment has already been completed')

        if row['gateway_order_id'] != body.razorpayOrderId:
            con.close()
            raise HTTPException(400, 'Razorpay order ID mismatch')

        gw_cfg = gateway.public_config()
        signature_to_check = body.razorpaySignature
        if body.testSandboxApprove and gw_cfg['mode'] == 'test_sandbox' and not signature_to_check:
            signature_to_check = gateway.sign_payment(body.razorpayOrderId, body.razorpayPaymentId)

        if not gateway.verify_payment_signature(body.razorpayOrderId, body.razorpayPaymentId, signature_to_check):
            now = stamp_fn()
            con.execute('BEGIN IMMEDIATE')
            attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (row['id'],)).fetchone()[0]
            con.execute(
                '''UPDATE payments SET status='Failed', gateway_payment_id=?, failure_code='SIGNATURE_INVALID',
                   failure_reason='Server-side Razorpay signature verification failed', updated_at=? WHERE id=?''',
                (body.razorpayPaymentId, now, row['id']),
            )
            con.execute(
                'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'att-{uuid4().hex[:10]}',
                    row['id'],
                    row['order_id'],
                    attempt_no,
                    row['payment_method'],
                    row['payment_submethod'],
                    body.razorpayOrderId,
                    body.razorpayPaymentId,
                    'Failed',
                    'SIGNATURE_INVALID',
                    'Signature verification failed',
                    now,
                ),
            )
            con.commit()
            con.close()
            raise HTTPException(400, 'Invalid payment signature')

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            existing_success = con.execute(
                "SELECT id FROM payments WHERE order_id=? AND status IN ('Success','Partially Refunded','Refunded') AND id!=?",
                (row['order_id'], row['id']),
            ).fetchone()
            if existing_success:
                con.rollback()
                con.close()
                raise HTTPException(409, 'Duplicate successful payment prevented for this order')

            txn_id = row['transaction_id'] or _gen_txn_id()
            con.execute(
                '''UPDATE payments SET status='Success', transaction_id=?, gateway_payment_id=?, gateway_signature=?,
                   gateway_reference=?, failure_code='', failure_reason='', updated_at=? WHERE id=?''',
                (txn_id, body.razorpayPaymentId, signature_to_check, body.razorpayPaymentId, now, row['id']),
            )
            attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (row['id'],)).fetchone()[0]
            con.execute(
                'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'att-{uuid4().hex[:10]}',
                    row['id'],
                    row['order_id'],
                    attempt_no,
                    row['payment_method'],
                    row['payment_submethod'],
                    body.razorpayOrderId,
                    body.razorpayPaymentId,
                    'Success',
                    '',
                    '',
                    now,
                ),
            )
            con.commit()
            updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (row['id'],)).fetchone())
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'payment': updated, 'verified': True, 'duplicate': False}

    @router.post('/payments/{payment_id}/fail')
    def mark_payment_failed(payment_id: str, body: FailPaymentIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        if row['status'] in SUCCESS_STATUSES:
            con.close()
            raise HTTPException(409, 'Cannot mark a successful payment as failed')

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment_id,)).fetchone()[0]
        gw_pay_id = body.gatewayPaymentId or row['gateway_payment_id']
        con.execute(
            '''UPDATE payments SET status='Failed', gateway_payment_id=?, failure_code=?, failure_reason=?, updated_at=? WHERE id=?''',
            (gw_pay_id, body.failureCode.strip(), body.failureReason.strip(), now, payment_id),
        )
        con.execute(
            'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                f'att-{uuid4().hex[:10]}',
                payment_id,
                row['order_id'],
                attempt_no,
                row['payment_method'],
                row['payment_submethod'],
                row['gateway_order_id'],
                gw_pay_id,
                'Failed',
                body.failureCode.strip(),
                body.failureReason.strip(),
                now,
            ),
        )
        con.commit()
        updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone())
        con.close()
        return {'payment': updated}

    @router.post('/payments/{payment_id}/cancel')
    def cancel_payment_checkout(payment_id: str, body: CancelPaymentIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        if row['status'] in SUCCESS_STATUSES:
            con.close()
            raise HTTPException(409, 'Cannot cancel an already completed payment')

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment_id,)).fetchone()[0]
        con.execute(
            "UPDATE payments SET status='Cancelled', failure_code='USER_CANCELLED', failure_reason=?, updated_at=? WHERE id=?",
            (body.reason.strip(), now, payment_id),
        )
        con.execute(
            'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                f'att-{uuid4().hex[:10]}',
                payment_id,
                row['order_id'],
                attempt_no,
                row['payment_method'],
                row['payment_submethod'],
                row['gateway_order_id'],
                None,
                'Cancelled',
                'USER_CANCELLED',
                body.reason.strip(),
                now,
            ),
        )
        con.commit()
        updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone())
        con.close()
        return {'payment': updated}

    @router.post('/payments/{payment_id}/retry')
    def retry_payment(payment_id: str, body: RetryPaymentIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        if row['status'] in SUCCESS_STATUSES:
            con.close()
            raise HTTPException(409, 'This payment is already successful')

        order = con.execute('SELECT * FROM orders WHERE id=?', (row['order_id'],)).fetchone()
        if not order or order['status'] == 'Cancelled':
            con.close()
            raise HTTPException(409, 'Order was cancelled; cannot retry payment')

        method_in = body.paymentMethod or row['payment_method']
        sub_in = body.paymentSubmethod or row['payment_submethod']
        method, submethod, channel, gw = _normalize_method(method_in, sub_in, order['type'])
        now = stamp_fn()
        gw_cfg = gateway.public_config()

        con.execute('BEGIN IMMEDIATE')
        try:
            existing_success = con.execute(
                "SELECT id FROM payments WHERE order_id=? AND status IN ('Success','Partially Refunded','Refunded')",
                (row['order_id'],),
            ).fetchone()
            if existing_success:
                con.rollback()
                con.close()
                raise HTTPException(409, 'Order already has a successful payment')

            gw_order_id = None
            gw_ref = f'RETRY-{channel.upper()}-{row["order_id"]}'
            gw_mode = 'offline'
            attempt_status = 'Pending'
            if gw == 'razorpay':
                rzp_order = gateway.create_order(
                    amount_inr=float(row['amount']),
                    receipt=row['id'],
                    notes={'order_id': row['order_id'], 'retry_of': row['id']},
                )
                gw_order_id = rzp_order['id']
                gw_ref = gw_order_id
                gw_mode = rzp_order.get('_gateway_mode', gw_cfg['mode'])
                attempt_status = 'Initiated'

            attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment_id,)).fetchone()[0]
            con.execute(
                '''UPDATE payments SET payment_method=?, payment_submethod=?, payment_channel=?, gateway=?, gateway_mode=?,
                   gateway_order_id=?, gateway_payment_id=NULL, gateway_signature='', gateway_reference=?,
                   status='Pending', failure_code='', failure_reason='', updated_at=? WHERE id=?''',
                (method, submethod, channel, gw, gw_mode, gw_order_id, gw_ref, now, payment_id),
            )
            con.execute(
                'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'att-{uuid4().hex[:10]}',
                    payment_id,
                    row['order_id'],
                    attempt_no,
                    method,
                    submethod,
                    gw_order_id,
                    None,
                    attempt_status,
                    '',
                    '',
                    now,
                ),
            )
            con.commit()
            updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone())
        except HTTPException:
            raise
        except RazorpayGatewayError as exc:
            con.rollback()
            con.close()
            raise HTTPException(exc.status_code, str(exc))
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'payment': updated, 'gateway': gw_cfg}

    @router.post('/payments/{payment_id}/collect')
    def collect_offline_payment(payment_id: str, body: CollectPaymentIn, user: dict[str, Any] = Depends(current_user_dep)):
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        if row['status'] in SUCCESS_STATUSES:
            res = _hydrate_payment(row)
            con.close()
            return {'payment': res, 'duplicate': True}
        if row['payment_channel'] not in {'cod', 'pay_at_restaurant'}:
            con.close()
            raise HTTPException(409, 'Only Cash on Delivery or Pay at Restaurant payments can be collected manually')

        order = con.execute('SELECT status FROM orders WHERE id=?', (row['order_id'],)).fetchone()
        if order and order['status'] == 'Cancelled':
            con.close()
            raise HTTPException(409, 'Cannot collect payment for a cancelled order')

        sub = body.paymentSubmethod or row['payment_submethod']
        if row['payment_method'] == 'Pay at Restaurant' and sub not in PAYMENT_METHODS['Pay at Restaurant']['submethods']:
            con.close()
            raise HTTPException(422, 'Invalid Pay at Restaurant collection mode')

        now = stamp_fn()
        con.execute('BEGIN IMMEDIATE')
        try:
            existing_success = con.execute(
                "SELECT id FROM payments WHERE order_id=? AND status IN ('Success','Partially Refunded','Refunded') AND id!=?",
                (row['order_id'], payment_id),
            ).fetchone()
            if existing_success:
                con.rollback()
                con.close()
                raise HTTPException(409, 'Duplicate successful payment prevented for this order')

            txn_id = _gen_txn_id()
            ref = body.referenceNote.strip() or f"{row['payment_channel'].upper()}-COLLECTED-{row['order_id']}"
            attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment_id,)).fetchone()[0]
            con.execute(
                '''UPDATE payments SET status='Success', transaction_id=?, payment_submethod=?, gateway_reference=?,
                   failure_code='', failure_reason='', updated_at=? WHERE id=?''',
                (txn_id, sub, ref, now, payment_id),
            )
            con.execute(
                'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'att-{uuid4().hex[:10]}',
                    payment_id,
                    row['order_id'],
                    attempt_no,
                    row['payment_method'],
                    sub,
                    row['gateway_order_id'],
                    None,
                    'Success',
                    '',
                    '',
                    now,
                ),
            )
            con.commit()
            updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone())
        except HTTPException:
            raise
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'payment': updated, 'duplicate': False}

    @router.post('/payments/{payment_id}/refund')
    def create_refund(payment_id: str, body: RefundIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, REFUND_ROLES)
        con = db_fn()
        if body.idempotencyKey:
            existing_ref = con.execute('SELECT * FROM refunds WHERE idempotency_key=?', (body.idempotencyKey,)).fetchone()
            if existing_ref:
                scope_fn(user, existing_ref['branch_id'])
                pay = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (existing_ref['payment_id'],)).fetchone())
                con.close()
                return {'refund': dict(existing_ref), 'payment': pay, 'idempotent': True}

        row = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])
        if row['status'] not in {'Success', 'Partially Refunded'}:
            con.close()
            raise HTTPException(409, 'Only successful or partially refunded payments can be refunded')

        remaining = round(float(row['amount']) - float(row['refunded_amount']), 2)
        req_amount = round(float(body.amount), 2)
        if req_amount > remaining:
            con.close()
            raise HTTPException(422, f'Refund amount exceeds remaining refundable balance (₹{remaining:.2f})')

        refund_type = 'Full' if abs(req_amount - remaining) < 0.01 and float(row['refunded_amount']) == 0 else ('Full' if abs(req_amount - remaining) < 0.01 else 'Partial')
        now = stamp_fn()

        con.execute('BEGIN IMMEDIATE')
        try:
            latest = con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone()
            latest_rem = round(float(latest['amount']) - float(latest['refunded_amount']), 2)
            if req_amount > latest_rem:
                con.rollback()
                con.close()
                raise HTTPException(422, f'Refund amount exceeds remaining balance (₹{latest_rem:.2f})')

            gw_refund_id = f'rfnd_offline_{uuid4().hex[:10]}'
            if latest['gateway'] == 'razorpay':
                rzp_ref = gateway.create_refund(
                    razorpay_payment_id=latest['gateway_payment_id'] or '',
                    amount_inr=req_amount,
                    reason=body.reason.strip(),
                    notes={'order_id': latest['order_id'], 'payment_id': payment_id},
                )
                gw_refund_id = rzp_ref['id']

            rid = _next_refund_id(con)
            new_refunded = round(float(latest['refunded_amount']) + req_amount, 2)
            new_status = 'Refunded' if abs(new_refunded - float(latest['amount'])) < 0.01 else 'Partially Refunded'
            con.execute(
                '''INSERT INTO refunds(
                    id,payment_id,order_id,branch_id,amount,refund_type,reason,notes,
                    status,gateway_refund_id,idempotency_key,initiated_by,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    rid,
                    payment_id,
                    latest['order_id'],
                    latest['branch_id'],
                    req_amount,
                    refund_type,
                    body.reason.strip(),
                    body.notes.strip(),
                    'Processed',
                    gw_refund_id,
                    body.idempotencyKey,
                    user['id'],
                    now,
                    now,
                ),
            )
            con.execute(
                'UPDATE payments SET refunded_amount=?, status=?, updated_at=? WHERE id=?',
                (new_refunded, new_status, now, payment_id),
            )
            con.commit()
            refund_row = dict(con.execute('SELECT * FROM refunds WHERE id=?', (rid,)).fetchone())
            pay_row = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (payment_id,)).fetchone())
        except HTTPException:
            raise
        except RazorpayGatewayError as exc:
            con.rollback()
            con.close()
            raise HTTPException(exc.status_code, str(exc))
        except Exception:
            con.rollback()
            con.close()
            raise
        con.close()
        return {'refund': refund_row, 'payment': pay_row, 'idempotent': False}

    def _process_webhook_payload(con: Any, payload: dict[str, Any], event_id: str, verified: bool) -> dict[str, Any]:
        event_type = payload.get('event', '')
        entity = payload.get('payload', {}).get('payment', {}).get('entity', {})
        refund_entity = payload.get('payload', {}).get('refund', {}).get('entity', {})
        gw_order_id = entity.get('order_id') or ''
        gw_pay_id = entity.get('id') or refund_entity.get('payment_id') or ''
        now = stamp_fn()

        existing_evt = con.execute('SELECT * FROM webhook_events WHERE event_id=?', (event_id,)).fetchone()
        if existing_evt:
            return {'ok': True, 'duplicate': True, 'status': existing_evt['processed_status']}

        processed = 'ignored'
        con.execute('BEGIN IMMEDIATE')
        try:
            payment = None
            if gw_order_id:
                payment = con.execute('SELECT * FROM payments WHERE gateway_order_id=?', (gw_order_id,)).fetchone()
            if not payment and gw_pay_id:
                payment = con.execute('SELECT * FROM payments WHERE gateway_payment_id=?', (gw_pay_id,)).fetchone()

            if payment and event_type in {'payment.captured', 'payment.authorized'}:
                existing_success = con.execute(
                    "SELECT id FROM payments WHERE order_id=? AND status IN ('Success','Partially Refunded','Refunded') AND id!=?",
                    (payment['order_id'], payment['id']),
                ).fetchone()
                if payment['status'] not in SUCCESS_STATUSES and not existing_success:
                    txn_id = payment['transaction_id'] or _gen_txn_id()
                    con.execute(
                        '''UPDATE payments SET status='Success', transaction_id=?, gateway_payment_id=?,
                           gateway_reference=?, failure_code='', failure_reason='', updated_at=? WHERE id=?''',
                        (txn_id, gw_pay_id or payment['gateway_payment_id'], gw_pay_id or payment['gateway_reference'], now, payment['id']),
                    )
                    attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment['id'],)).fetchone()[0]
                    con.execute(
                        'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (f'att-{uuid4().hex[:10]}', payment['id'], payment['order_id'], attempt_no, payment['payment_method'], payment['payment_submethod'], payment['gateway_order_id'], gw_pay_id, 'Success', '', 'Confirmed via webhook', now),
                    )
                    processed = 'payment_captured'
                else:
                    processed = 'already_captured'
            elif payment and event_type == 'payment.failed':
                if payment['status'] not in SUCCESS_STATUSES:
                    err_desc = entity.get('error_description') or 'Payment failed at gateway webhook'
                    err_code = entity.get('error_code') or 'WEBHOOK_FAILED'
                    con.execute(
                        '''UPDATE payments SET status='Failed', gateway_payment_id=?, failure_code=?, failure_reason=?, updated_at=? WHERE id=?''',
                        (gw_pay_id or payment['gateway_payment_id'], err_code, err_desc, now, payment['id']),
                    )
                    attempt_no = con.execute('SELECT COALESCE(MAX(attempt_number),0)+1 FROM payment_attempts WHERE payment_id=?', (payment['id'],)).fetchone()[0]
                    con.execute(
                        'INSERT INTO payment_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (f'att-{uuid4().hex[:10]}', payment['id'], payment['order_id'], attempt_no, payment['payment_method'], payment['payment_submethod'], payment['gateway_order_id'], gw_pay_id, 'Failed', err_code, err_desc, now),
                    )
                    processed = 'payment_failed'
            elif payment and event_type == 'refund.processed':
                processed = 'refund_synced'

            con.execute(
                '''INSERT INTO webhook_events(id,event_id,event_type,gateway_order_id,gateway_payment_id,signature_verified,payload_summary,processed_status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?)''',
                (f'wh-{uuid4().hex[:10]}', event_id, event_type, gw_order_id, gw_pay_id, int(verified), json.dumps(payload)[:1000], processed, now),
            )
            con.commit()
        except Exception:
            con.rollback()
            raise
        return {'ok': True, 'duplicate': False, 'status': processed}

    @router.post('/payments/webhook')
    async def razorpay_webhook(
        request: Request,
        x_razorpay_signature: str | None = Header(default=None),
        x_razorpay_event_id: str | None = Header(default=None),
    ):
        raw_body = await request.body()
        if not gateway.verify_webhook_signature(raw_body, x_razorpay_signature):
            raise HTTPException(400, 'Invalid Razorpay webhook signature')
        try:
            payload = json.loads(raw_body.decode('utf-8'))
        except Exception as exc:
            raise HTTPException(400, 'Invalid JSON webhook payload') from exc

        event_id = x_razorpay_event_id or f"evt-{uuid4().hex[:12]}"
        con = db_fn()
        try:
            result = _process_webhook_payload(con, payload, event_id, True)
        finally:
            con.close()
        return result

    @router.post('/payments/webhook/test-dispatch')
    def test_signed_webhook(body: SimulateWebhookIn, user: dict[str, Any] = Depends(current_user_dep)):
        require_fn(user, REFUND_ROLES)
        con = db_fn()
        row = con.execute('SELECT * FROM payments WHERE id=?', (body.paymentId,)).fetchone()
        if not row:
            con.close()
            raise HTTPException(404, 'Payment not found')
        scope_fn(user, row['branch_id'])

        gw_order_id = row['gateway_order_id'] or f'order_test_{uuid4().hex[:10]}'
        gw_pay_id = row['gateway_payment_id'] or f'pay_test_{uuid4().hex[:10]}'
        payload = {
            'entity': 'event',
            'event': body.event,
            'payload': {
                'payment': {
                    'entity': {
                        'id': gw_pay_id,
                        'order_id': gw_order_id,
                        'amount': int(round(float(row['amount']) * 100)),
                        'currency': 'INR',
                        'error_code': 'BAD_REQUEST_ERROR' if body.event == 'payment.failed' else '',
                        'error_description': body.failureReason if body.event == 'payment.failed' else '',
                    }
                }
            },
        }
        raw_bytes = json.dumps(payload).encode('utf-8')
        signature = gateway.sign_webhook(raw_bytes)
        verified = gateway.verify_webhook_signature(raw_bytes, signature)
        if not verified:
            con.close()
            raise HTTPException(400, 'Webhook signature test failed')
        event_id = f'evt_test_{uuid4().hex[:12]}'
        res = _process_webhook_payload(con, payload, event_id, verified)
        updated = _hydrate_payment(con.execute('SELECT * FROM payments WHERE id=?', (body.paymentId,)).fetchone())
        con.close()
        return {**res, 'signatureVerified': verified, 'signaturePreview': signature[:18] + '…', 'payment': updated}

    return router


def _build_report_payload(report_type: str, payments: list[dict[str, Any]], refunds: list[dict[str, Any]]) -> dict[str, Any]:
    success = [p for p in payments if p['status'] in SUCCESS_STATUSES]

    if report_type in {'daily', 'weekly', 'monthly'}:
        grouped: dict[str, dict[str, Any]] = {}
        for p in payments:
            dt = datetime.fromisoformat(p['created_at'].replace('Z', '+00:00'))
            if report_type == 'daily':
                key = dt.date().isoformat()
                label = dt.strftime('%d %b %Y')
            elif report_type == 'weekly':
                wk_start = dt.date() - timedelta(days=dt.date().weekday())
                key = wk_start.isoformat()
                label = f"Week of {wk_start.strftime('%d %b %Y')}"
            else:
                key = dt.strftime('%Y-%m')
                label = dt.strftime('%B %Y')
            bucket = grouped.setdefault(
                key,
                {
                    'period': label,
                    'totalCount': 0,
                    'successCount': 0,
                    'failedCount': 0,
                    'pendingCount': 0,
                    'grossAmount': 0.0,
                    'refundedAmount': 0.0,
                    'netAmount': 0.0,
                },
            )
            bucket['totalCount'] += 1
            if p['status'] in SUCCESS_STATUSES:
                bucket['successCount'] += 1
                bucket['grossAmount'] = round(bucket['grossAmount'] + p['amount'], 2)
                bucket['refundedAmount'] = round(bucket['refundedAmount'] + p['refunded_amount'], 2)
                bucket['netAmount'] = round(bucket['grossAmount'] - bucket['refundedAmount'], 2)
            elif p['status'] == 'Failed':
                bucket['failedCount'] += 1
            elif p['status'] == 'Pending':
                bucket['pendingCount'] += 1

        rows = [grouped[k] for k in sorted(grouped.keys(), reverse=True)]
        return {
            'title': f'{report_type.capitalize()} Collection Report',
            'subtitle': f'{len(payments)} payments analyzed',
            'columns': [
                {'key': 'period', 'label': 'Period'},
                {'key': 'totalCount', 'label': 'Total Txns'},
                {'key': 'successCount', 'label': 'Successful'},
                {'key': 'pendingCount', 'label': 'Pending'},
                {'key': 'failedCount', 'label': 'Failed'},
                {'key': 'grossAmount', 'label': 'Gross Collected (₹)'},
                {'key': 'refundedAmount', 'label': 'Refunded (₹)'},
                {'key': 'netAmount', 'label': 'Net Collection (₹)'},
            ],
            'rows': rows,
        }

    if report_type == 'branch':
        grouped_b: dict[str, dict[str, Any]] = {}
        for p in payments:
            b = grouped_b.setdefault(
                p['branch_id'],
                {
                    'branchName': p['branchName'],
                    'totalCount': 0,
                    'successCount': 0,
                    'failedCount': 0,
                    'grossAmount': 0.0,
                    'refundedAmount': 0.0,
                    'netAmount': 0.0,
                },
            )
            b['totalCount'] += 1
            if p['status'] in SUCCESS_STATUSES:
                b['successCount'] += 1
                b['grossAmount'] = round(b['grossAmount'] + p['amount'], 2)
                b['refundedAmount'] = round(b['refundedAmount'] + p['refunded_amount'], 2)
                b['netAmount'] = round(b['grossAmount'] - b['refundedAmount'], 2)
            elif p['status'] == 'Failed':
                b['failedCount'] += 1
        rows = sorted(grouped_b.values(), key=lambda x: x['netAmount'], reverse=True)
        return {
            'title': 'Branch-wise Collection Report',
            'subtitle': f'{len(rows)} outlet(s) in scope',
            'columns': [
                {'key': 'branchName', 'label': 'Branch'},
                {'key': 'totalCount', 'label': 'Total Txns'},
                {'key': 'successCount', 'label': 'Successful'},
                {'key': 'failedCount', 'label': 'Failed'},
                {'key': 'grossAmount', 'label': 'Gross Collected (₹)'},
                {'key': 'refundedAmount', 'label': 'Refunded (₹)'},
                {'key': 'netAmount', 'label': 'Net Collection (₹)'},
            ],
            'rows': rows,
        }

    if report_type == 'method':
        grouped_m: dict[str, dict[str, Any]] = {}
        for p in payments:
            key = f"{p['payment_method']}::{p['payment_submethod']}"
            m = grouped_m.setdefault(
                key,
                {
                    'method': p['payment_method'],
                    'submethod': p['payment_submethod'] or p['payment_method'],
                    'totalCount': 0,
                    'successCount': 0,
                    'failedCount': 0,
                    'collectedAmount': 0.0,
                },
            )
            m['totalCount'] += 1
            if p['status'] in SUCCESS_STATUSES:
                m['successCount'] += 1
                m['collectedAmount'] = round(m['collectedAmount'] + p['amount'], 2)
            elif p['status'] == 'Failed':
                m['failedCount'] += 1
        rows = sorted(grouped_m.values(), key=lambda x: x['collectedAmount'], reverse=True)
        return {
            'title': 'Payment Method Breakdown Report',
            'subtitle': f'{len(success)} successful transactions',
            'columns': [
                {'key': 'method', 'label': 'Payment Method'},
                {'key': 'submethod', 'label': 'Provider / Network'},
                {'key': 'totalCount', 'label': 'Attempts'},
                {'key': 'successCount', 'label': 'Successful'},
                {'key': 'failedCount', 'label': 'Failed'},
                {'key': 'collectedAmount', 'label': 'Collected Amount (₹)'},
            ],
            'rows': rows,
        }

    if report_type == 'failed':
        rows = [
            {
                'paymentId': p['id'],
                'orderId': p['order_id'],
                'branchName': p['branchName'],
                'customerName': p['customerName'],
                'method': f"{p['payment_method']} ({p['payment_submethod']})",
                'amount': p['amount'],
                'status': p['status'],
                'reason': p['failure_reason'] or p['failure_code'] or 'Declined / Cancelled',
                'createdAt': p['created_at'][:19].replace('T', ' '),
            }
            for p in payments
            if p['status'] in {'Failed', 'Cancelled'}
        ]
        return {
            'title': 'Failed & Cancelled Payments Report',
            'subtitle': f'{len(rows)} failed or cancelled transactions',
            'columns': [
                {'key': 'paymentId', 'label': 'Payment ID'},
                {'key': 'orderId', 'label': 'Order ID'},
                {'key': 'branchName', 'label': 'Branch'},
                {'key': 'customerName', 'label': 'Customer'},
                {'key': 'method', 'label': 'Method'},
                {'key': 'amount', 'label': 'Amount (₹)'},
                {'key': 'status', 'label': 'Status'},
                {'key': 'reason', 'label': 'Reason'},
                {'key': 'createdAt', 'label': 'Timestamp'},
            ],
            'rows': rows,
        }

    rows = [
        {
            'refundId': r['id'],
            'paymentId': r['payment_id'],
            'orderId': r['order_id'],
            'branchName': r['branchName'],
            'customerName': r['customerName'],
            'refundType': r['refund_type'],
            'amount': round(float(r['amount']), 2),
            'reason': r['reason'],
            'status': r['status'],
            'initiatedByName': r['initiatedByName'],
            'createdAt': r['created_at'][:19].replace('T', ' '),
        }
        for r in refunds
    ]
    return {
        'title': 'Refunds & Adjustments Report',
        'subtitle': f'{len(rows)} refund record(s)',
        'columns': [
            {'key': 'refundId', 'label': 'Refund ID'},
            {'key': 'paymentId', 'label': 'Payment ID'},
            {'key': 'orderId', 'label': 'Order ID'},
            {'key': 'branchName', 'label': 'Branch'},
            {'key': 'customerName', 'label': 'Customer'},
            {'key': 'refundType', 'label': 'Type'},
            {'key': 'amount', 'label': 'Amount (₹)'},
            {'key': 'reason', 'label': 'Reason'},
            {'key': 'status', 'label': 'Status'},
            {'key': 'initiatedByName', 'label': 'Issued By'},
            {'key': 'createdAt', 'label': 'Timestamp'},
        ],
        'rows': rows,
    }
