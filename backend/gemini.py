from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / '.env'

load_dotenv(dotenv_path=ENV_FILE, override=True)


class GeminiServiceError(Exception):
    """Raised when the Gemini API is unavailable or misconfigured."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class AssistantReplySchema(BaseModel):
    answer: str = Field(description='Accurate, concise business response grounded strictly in the provided SQLite data.')
    suggestedQuestions: list[str] = Field(
        default_factory=list,
        description='3 short, relevant follow-up questions the user can ask next based on their role and data.',
    )


class RecommendationItemSchema(BaseModel):
    title: str
    priority: Literal['high', 'medium', 'low']
    category: str
    insight: str
    action: str
    followUpPrompt: str


class RecommendationsBundleSchema(BaseModel):
    recommendations: list[RecommendationItemSchema]
    starterQuestions: list[str]


def _get_client_and_model() -> tuple[genai.Client, str]:
    if ENV_FILE.is_file():
        load_dotenv(dotenv_path=ENV_FILE, override=True)
    api_key = os.getenv('GEMINI_API_KEY', '').strip()
    model = os.getenv('GEMINI_MODEL', '').strip()
    if not api_key:
        raise GeminiServiceError('GEMINI_API_KEY is missing in backend/.env', status_code=503)
    if not model:
        raise GeminiServiceError('GEMINI_MODEL is missing in backend/.env', status_code=503)
    return genai.Client(api_key=api_key), model


async def get_ai_response(question: str) -> str:
    """Simple helper preserved for standalone connectivity checks."""
    client, model = _get_client_and_model()
    response = await client.aio.models.generate_content(
        model=model,
        contents=question,
    )
    return response.text or ''


def _safe_date(iso_str: str | None) -> datetime.date | None:
    if not iso_str:
        return None
    try:
        return datetime.fromisoformat(str(iso_str).replace('Z', '+00:00')).date()
    except ValueError:
        try:
            return datetime.strptime(str(iso_str)[:10], '%Y-%m-%d').date()
        except ValueError:
            return None


def build_operational_context(
    con: sqlite3.Connection,
    user: dict[str, Any],
    allowed_ids: set[str],
) -> dict[str, Any]:
    """Build a strictly role- and branch-scoped operational snapshot from SQLite."""
    now = datetime.now().astimezone()
    today = now.date()
    month_start = today.replace(day=1)
    cur7_start = today - timedelta(days=6)
    prev7_end = cur7_start - timedelta(days=1)
    prev7_start = prev7_end - timedelta(days=6)
    is_manager_plus = user['role'] in {'Super Admin', 'Franchise Owner', 'Branch Manager'}

    ids = sorted(allowed_ids)
    if not ids:
        return {
            'asOf': now.isoformat(),
            'user': {'name': user['name'], 'role': user['role'], 'branchId': user.get('branchId')},
            'branches': [],
            'note': 'No branches are currently assigned to this account.',
        }

    marks = ','.join('?' for _ in ids)

    branches = [
        dict(r)
        for r in con.execute(
            f'SELECT id, name, short, code, city, manager, status, rating, opened FROM branches WHERE id IN ({marks}) ORDER BY name',
            ids,
        ).fetchall()
    ]
    branch_names = {b['id']: b['name'] for b in branches}

    orders = [
        dict(r)
        for r in con.execute(
            f'SELECT id, customer, phone, branchId, type, payment, status, subtotal, tax, total, date FROM orders WHERE branchId IN ({marks}) ORDER BY date DESC',
            ids,
        ).fetchall()
    ]
    order_ids = [o['id'] for o in orders]
    items_by_order: dict[str, list[dict[str, Any]]] = {}
    if order_ids:
        omarks = ','.join('?' for _ in order_ids)
        for row in con.execute(
            f'SELECT order_id, itemId, name, price, qty FROM order_items WHERE order_id IN ({omarks})',
            order_ids,
        ).fetchall():
            items_by_order.setdefault(row['order_id'], []).append(dict(row))

    non_cancelled = [o for o in orders if o['status'] != 'Cancelled']
    today_orders = [o for o in orders if _safe_date(o['date']) == today]
    today_valid = [o for o in today_orders if o['status'] != 'Cancelled']
    month_valid = [o for o in non_cancelled if (_safe_date(o['date']) or today) >= month_start]
    cur7_valid = [o for o in non_cancelled if cur7_start <= (_safe_date(o['date']) or date_min()) <= today]
    prev7_valid = [o for o in non_cancelled if prev7_start <= (_safe_date(o['date']) or date_min()) <= prev7_end]

    cur7_rev = round(sum(float(o['total']) for o in cur7_valid), 2)
    prev7_rev = round(sum(float(o['total']) for o in prev7_valid), 2)
    rev_change_pct = round(((cur7_rev - prev7_rev) / prev7_rev) * 100, 1) if prev7_rev > 0 else None

    status_counts: dict[str, int] = {}
    type_stats: dict[str, dict[str, Any]] = {}
    for o in orders:
        status_counts[o['status']] = status_counts.get(o['status'], 0) + 1
        if o['status'] != 'Cancelled':
            t = type_stats.setdefault(o['type'], {'orders': 0, 'revenue': 0.0})
            t['orders'] += 1
            t['revenue'] = round(t['revenue'] + float(o['total']), 2)

    branch_breakdown = []
    for b in branches:
        bid = b['id']
        b_orders = [o for o in orders if o['branchId'] == bid]
        b_valid = [o for o in b_orders if o['status'] != 'Cancelled']
        b_month = [o for o in month_valid if o['branchId'] == bid]
        b_cur7 = [o for o in cur7_valid if o['branchId'] == bid]
        b_prev7 = [o for o in prev7_valid if o['branchId'] == bid]
        branch_breakdown.append({
            'branchId': bid,
            'name': b['name'],
            'city': b['city'],
            'status': b['status'],
            'rating': b['rating'],
            'totalSavedOrders': len(b_orders),
            'cancelledOrders': sum(1 for o in b_orders if o['status'] == 'Cancelled'),
            'monthOrders': len(b_month),
            'monthRevenue': round(sum(float(o['total']) for o in b_month), 2),
            'last7DaysRevenue': round(sum(float(o['total']) for o in b_cur7), 2),
            'previous7DaysRevenue': round(sum(float(o['total']) for o in b_prev7), 2),
            'allSavedOrdersRevenue': round(sum(float(o['total']) for o in b_valid), 2),
        })

    # Menu & item units
    all_menu = [dict(r) for r in con.execute('SELECT id, name, category, price, veg, branches, available FROM menu_items').fetchall()]
    scoped_menu = [m for m in all_menu if set(json.loads(m['branches'])) & allowed_ids]
    unit_sales: dict[str, dict[str, Any]] = {}
    for o in non_cancelled:
        for line in items_by_order.get(o['id'], []):
            entry = unit_sales.setdefault(line['itemId'], {'name': line['name'], 'units': 0, 'revenue': 0.0})
            entry['units'] += int(line['qty'])
            entry['revenue'] = round(entry['revenue'] + float(line['price']) * int(line['qty']), 2)

    top_items = sorted(unit_sales.values(), key=lambda x: x['units'], reverse=True)[:8]
    lowest_items = sorted(
        [
            {'name': m['name'], 'category': m['category'], 'units': unit_sales.get(m['id'], {}).get('units', 0)}
            for m in scoped_menu
            if m['available']
        ],
        key=lambda x: x['units'],
    )[:5]

    recent_orders = [
        {
            'id': o['id'],
            'customer': o['customer'],
            'branch': branch_names.get(o['branchId'], o['branchId']),
            'type': o['type'],
            'payment': o['payment'],
            'status': o['status'],
            'total': round(float(o['total']), 2),
            'date': o['date'][:16].replace('T', ' '),
        }
        for o in orders[:10]
    ]

    # Payments summary (scoped by branch_id)
    payments_rows = [
        dict(r)
        for r in con.execute(
            f'SELECT id, order_id, branch_id, payment_method, payment_submethod, amount, refunded_amount, status, created_at FROM payments WHERE branch_id IN ({marks}) ORDER BY created_at DESC',
            ids,
        ).fetchall()
    ]
    success_pay_statuses = {'Success', 'Partially Refunded', 'Refunded'}
    successful_pays = [p for p in payments_rows if p['status'] in success_pay_statuses]
    pending_pays = [p for p in payments_rows if p['status'] == 'Pending']
    failed_pays = [p for p in payments_rows if p['status'] == 'Failed']
    today_pays = [p for p in successful_pays if _safe_date(p['created_at']) == today]
    pay_methods: dict[str, dict[str, Any]] = {}
    for p in successful_pays:
        pm = pay_methods.setdefault(p['payment_method'], {'count': 0, 'amount': 0.0})
        pm['count'] += 1
        pm['amount'] = round(pm['amount'] + float(p['amount']), 2)

    refunds_rows = [
        dict(r)
        for r in con.execute(
            f'SELECT id, payment_id, order_id, branch_id, amount, refund_type, reason, status, created_at FROM refunds WHERE branch_id IN ({marks}) ORDER BY created_at DESC',
            ids,
        ).fetchall()
    ]

    # Attendance (Staff sees only their own attendance; Manager+ sees branch attendance)
    att_start = (today - timedelta(days=6)).isoformat()
    if is_manager_plus:
        att_rows = [
            dict(r)
            for r in con.execute(
                f'''SELECT a.employee_id, u.name AS employeeName, u.role, a.branchId, a.attendance_date, a.status, a.check_in, a.check_out
                    FROM attendance_records a JOIN users u ON u.id = a.employee_id
                    WHERE a.branchId IN ({marks}) AND a.attendance_date >= ?
                    ORDER BY a.attendance_date DESC''',
                (*ids, att_start),
            ).fetchall()
        ]
    else:
        att_rows = [
            dict(r)
            for r in con.execute(
                '''SELECT a.employee_id, u.name AS employeeName, u.role, a.branchId, a.attendance_date, a.status, a.check_in, a.check_out
                   FROM attendance_records a JOIN users u ON u.id = a.employee_id
                   WHERE a.employee_id = ? AND a.attendance_date >= ?
                   ORDER BY a.attendance_date DESC''',
                (user['id'], att_start),
            ).fetchall()
        ]

    today_att = [a for a in att_rows if a['attendance_date'] == today.isoformat()]
    att_today_counts: dict[str, int] = {}
    for a in today_att:
        att_today_counts[a['status']] = att_today_counts.get(a['status'], 0) + 1

    context: dict[str, Any] = {
        'asOf': now.isoformat(),
        'todayDate': today.isoformat(),
        'user': {'name': user['name'], 'role': user['role'], 'permittedBranches': [b['name'] for b in branches]},
        'branches': branches,
        'salesAndOrders': {
            'today': {
                'orders': len(today_orders),
                'nonCancelledOrders': len(today_valid),
                'revenue': round(sum(float(o['total']) for o in today_valid), 2),
                'pendingOrders': sum(1 for o in today_orders if o['status'] == 'Placed'),
            },
            'last7Days': {
                'orders': len(cur7_valid),
                'revenue': cur7_rev,
                'avgOrderValue': round(cur7_rev / len(cur7_valid), 2) if cur7_valid else 0.0,
            },
            'previous7Days': {'orders': len(prev7_valid), 'revenue': prev7_rev, 'revenueChangePct': rev_change_pct},
            'currentMonth': {
                'orders': len(month_valid),
                'revenue': round(sum(float(o['total']) for o in month_valid), 2),
            },
            'allSavedOrdersTotal': len(orders),
            'statusBreakdown': status_counts,
            'orderTypes': type_stats,
            'branchBreakdown': branch_breakdown,
            'topSellingItems': top_items,
            'lowestSellingAvailableItems': lowest_items,
            'recentOrders': recent_orders,
        },
        'payments': {
            'totalRecords': len(payments_rows),
            'successfulCount': len(successful_pays),
            'successfulAmount': round(sum(float(p['amount']) for p in successful_pays), 2),
            'pendingCount': len(pending_pays),
            'pendingAmount': round(sum(float(p['amount']) for p in pending_pays), 2),
            'failedCount': len(failed_pays),
            'failedAmount': round(sum(float(p['amount']) for p in failed_pays), 2),
            'refundCount': len(refunds_rows),
            'refundedAmount': round(sum(float(r['amount']) for r in refunds_rows), 2),
            'todaysCollection': round(sum(float(p['amount']) for p in today_pays), 2),
            'methodBreakdown': pay_methods,
        },
        'menu': {
            'totalInScope': len(scoped_menu),
            'availableCount': sum(1 for m in scoped_menu if m['available']),
            'soldOutItems': [m['name'] for m in scoped_menu if not m['available']],
        },
        'attendance': {
            'scope': 'branch_staff' if is_manager_plus else 'self_only',
            'todayDate': today.isoformat(),
            'todayRecordCount': len(today_att),
            'todayStatusCounts': att_today_counts,
            'last7DaysRecordCount': len(att_rows),
            'recentRecords': [
                {
                    'employee': a['employeeName'],
                    'branch': branch_names.get(a['branchId'], a['branchId']),
                    'date': a['attendance_date'],
                    'status': a['status'],
                    'checkIn': a['check_in'],
                    'checkOut': a['check_out'],
                }
                for a in att_rows[:12]
            ],
        },
    }

    if is_manager_plus:
        inv_rows = [
            dict(r)
            for r in con.execute(
                f'SELECT id, name, category, quantity, unit, minimum, branchId, updated_at FROM inventory_items WHERE branchId IN ({marks}) ORDER BY quantity ASC',
                ids,
            ).fetchall()
        ]
        out_of_stock = [
            {'name': r['name'], 'branch': branch_names.get(r['branchId'], r['branchId']), 'quantity': r['quantity'], 'unit': r['unit'], 'minimum': r['minimum']}
            for r in inv_rows
            if float(r['quantity']) <= 0
        ]
        low_stock = [
            {'name': r['name'], 'branch': branch_names.get(r['branchId'], r['branchId']), 'quantity': r['quantity'], 'unit': r['unit'], 'minimum': r['minimum']}
            for r in inv_rows
            if 0 < float(r['quantity']) <= float(r['minimum'])
        ]
        context['inventory'] = {
            'totalItems': len(inv_rows),
            'outOfStockCount': len(out_of_stock),
            'lowStockCount': len(low_stock),
            'outOfStockItems': out_of_stock,
            'lowStockItems': low_stock,
        }

        exp_rows = [
            dict(r)
            for r in con.execute(
                f'SELECT id, branchId, category, description, amount, spent_on FROM expenses WHERE branchId IN ({marks}) ORDER BY spent_on DESC',
                ids,
            ).fetchall()
        ]
        month_exp = [e for e in exp_rows if (_safe_date(e['spent_on']) or date_min()) >= month_start]
        exp_by_cat: dict[str, float] = {}
        exp_by_branch: dict[str, float] = {}
        for e in month_exp:
            exp_by_cat[e['category']] = round(exp_by_cat.get(e['category'], 0.0) + float(e['amount']), 2)
            bname = branch_names.get(e['branchId'], e['branchId'])
            exp_by_branch[bname] = round(exp_by_branch.get(bname, 0.0) + float(e['amount']), 2)
        context['expenses'] = {
            'currentMonthTotal': round(sum(float(e['amount']) for e in month_exp), 2),
            'currentMonthCount': len(month_exp),
            'allSavedTotal': round(sum(float(e['amount']) for e in exp_rows), 2),
            'byCategoryThisMonth': exp_by_cat,
            'byBranchThisMonth': exp_by_branch,
            'recent': [
                {'branch': branch_names.get(e['branchId'], e['branchId']), 'category': e['category'], 'description': e['description'], 'amount': e['amount'], 'date': e['spent_on']}
                for e in exp_rows[:8]
            ],
        }

        fb_rows = [
            dict(r)
            for r in con.execute(
                f'SELECT branchId, customer, rating, comment, created_at, status FROM customer_feedback WHERE branchId IN ({marks}) ORDER BY created_at DESC',
                ids,
            ).fetchall()
        ]
        context['customerFeedback'] = {
            'totalCount': len(fb_rows),
            'averageRating': round(sum(int(f['rating']) for f in fb_rows) / len(fb_rows), 2) if fb_rows else None,
            'lowRatedCount': sum(1 for f in fb_rows if int(f['rating']) <= 2),
            'recent': [
                {'branch': branch_names.get(f['branchId'], f['branchId']), 'customer': f['customer'], 'rating': f['rating'], 'comment': f['comment'], 'date': f['created_at'][:10]}
                for f in fb_rows[:8]
            ],
        }

        purch_rows = [
            dict(r)
            for r in con.execute(
                f'SELECT id, branchId, status, created_at FROM purchases WHERE branchId IN ({marks}) ORDER BY created_at DESC',
                ids,
            ).fetchall()
        ]
        context['purchases'] = {
            'draftCount': sum(1 for p in purch_rows if p['status'] == 'Draft'),
            'receivedCount': sum(1 for p in purch_rows if p['status'] == 'Received'),
        }
    else:
        context['restrictedForRole'] = (
            'Staff accounts cannot access operating expenses, supplier purchases, branch-wide inventory valuations, '
            'customer feedback management, or other staff attendance records.'
        )

    return context


def date_min() -> datetime.date:
    return datetime(1970, 1, 1).date()


def _parse_json_response(text: str, schema_cls: type[BaseModel]) -> dict[str, Any]:
    raw = (text or '').strip()
    if raw.startswith('```'):
        raw = raw.strip('`')
        if raw.lower().startswith('json'):
            raw = raw[4:].strip()
    data = json.loads(raw)
    return schema_cls.model_validate(data).model_dump()


async def ask_business_assistant(
    *,
    question: str,
    context: dict[str, Any],
    user: dict[str, Any],
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Answer a user question with Gemini using scoped SQLite operational context and conversation history."""
    client, model = _get_client_and_model()

    system_prompt = (
        'You are FoodOps AI, the operational intelligence assistant for FranchiseFoodOps.\n'
        'RULES:\n'
        '1. Ground every numeric claim, branch comparison, item ranking, inventory alert, payment figure, expense total, and attendance count strictly in the LIVE_SQLITE_DATA JSON provided below.\n'
        '2. Never fabricate numbers, orders, outlets, or dates. If a metric is 0 or empty (for example, no expenses logged this month or no attendance marked today), state that plainly from the data.\n'
        '3. Respect role-based and branch-based access strictly. The user role is '
        f"{user['role']} with access ONLY to: {', '.join(context.get('user', {}).get('permittedBranches', [])) or 'none'}. "
        'If they ask about an out-of-scope branch or a restricted module (such as expenses/inventory for Staff), politely explain the access restriction.\n'
        '4. Format currency in Indian Rupees (₹). Be clear, concise, and actionable.\n'
        '5. Return valid JSON matching the schema with "answer" and 3 helpful contextual "suggestedQuestions".'
    )

    contents: list[types.Content] = []
    # Include the live SQLite snapshot in the leading context turn so all follow-ups stay grounded.
    contents.append(
        types.Content(
            role='user',
            parts=[types.Part.from_text(text=f'LIVE_SQLITE_DATA:\n{json.dumps(context, ensure_ascii=False)}')],
        )
    )
    contents.append(
        types.Content(
            role='model',
            parts=[types.Part.from_text(text='Understood. I will answer strictly from LIVE_SQLITE_DATA within the user role and branch scope.')],
        )
    )

    for turn in (history or [])[-10:]:
        role = 'model' if turn.get('role') == 'assistant' else 'user'
        text = (turn.get('text') or '').strip()
        if text:
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))

    contents.append(types.Content(role='user', parts=[types.Part.from_text(text=question.strip())]))

    for attempt in range(2):
        try:
            response = await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.2,
                    response_mime_type='application/json',
                    response_schema=AssistantReplySchema,
                ),
            )
            break
        except Exception as exc:
            if attempt == 0 and ('503' in str(exc) or 'UNAVAILABLE' in str(exc)):
                await asyncio.sleep(1.5)
                continue
            raise GeminiServiceError(f'Gemini API request failed: {exc}', status_code=502) from exc

    try:
        parsed = _parse_json_response(response.text or '', AssistantReplySchema)
    except Exception:
        fallback_text = (response.text or '').strip()
        if not fallback_text:
            raise GeminiServiceError('Gemini returned an empty response', status_code=502)
        parsed = {'answer': fallback_text, 'suggestedQuestions': []}

    return {
        'answer': parsed['answer'],
        'suggestedQuestions': [q for q in parsed.get('suggestedQuestions', []) if q][:4],
        'model': model,
    }


async def generate_business_recommendations(
    *,
    context: dict[str, Any],
    user: dict[str, Any],
) -> dict[str, Any]:
    """Generate role- and branch-scoped AI recommendations and dynamic starter questions using Gemini."""
    client, model = _get_client_and_model()

    system_prompt = (
        'You are FoodOps AI, analyzing a live franchise food operations SQLite snapshot.\n'
        'Generate:\n'
        '1. 3 to 4 concise, high-impact business recommendations grounded ONLY in LIVE_SQLITE_DATA (e.g., out-of-stock/low-stock items, sales shifts, top/slow items, failed/pending payments, customer feedback, attendance, or expenses if permitted for this role).\n'
        '2. 4 to 6 short, useful starterQuestions tailored to the user role '
        f"({user['role']}) and the actual records present in LIVE_SQLITE_DATA.\n"
        'Never invent branches or numbers. Return valid JSON matching the schema.'
    )

    for attempt in range(2):
        try:
            response = await client.aio.models.generate_content(
                model=model,
                contents=f'LIVE_SQLITE_DATA:\n{json.dumps(context, ensure_ascii=False)}',
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.3,
                    response_mime_type='application/json',
                    response_schema=RecommendationsBundleSchema,
                ),
            )
            break
        except Exception as exc:
            if attempt == 0 and ('503' in str(exc) or 'UNAVAILABLE' in str(exc)):
                await asyncio.sleep(1.5)
                continue
            raise GeminiServiceError(f'Gemini recommendations request failed: {exc}', status_code=502) from exc

    try:
        parsed = _parse_json_response(response.text or '', RecommendationsBundleSchema)
    except Exception as exc:
        raise GeminiServiceError(f'Could not parse Gemini recommendations: {exc}', status_code=502) from exc

    return {
        'recommendations': parsed.get('recommendations', [])[:4],
        'starterQuestions': parsed.get('starterQuestions', [])[:6],
        'model': model,
    }
