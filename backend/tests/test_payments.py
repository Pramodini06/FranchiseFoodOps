from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_app(db_path: Path):
    os.environ['FRANCHISE_DB_PATH'] = str(db_path)
    os.environ.pop('RAZORPAY_KEY_ID', None)
    os.environ.pop('RAZORPAY_KEY_SECRET', None)
    os.environ.pop('RAZORPAY_WEBHOOK_SECRET', None)

    import main as main_mod
    import payments as pay_mod
    import razorpay_service as rzp_mod

    importlib.reload(rzp_mod)
    importlib.reload(pay_mod)
    importlib.reload(main_mod)
    return main_mod, rzp_mod


def _login(client: TestClient, email: str, password: str = 'demo1234') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'email': email, 'password': password})
    assert resp.status_code == 200, resp.text
    token = resp.json()['token']
    return {'Authorization': f'Bearer {token}'}


def _create_order(client: TestClient, headers: dict[str, str], *, branch_id: str = 'b5', order_type: str = 'Delivery', payment: str = 'UPI'):
    resp = client.post(
        '/api/orders',
        headers=headers,
        json={
            'customer': 'Test Customer',
            'phone': '9876543210',
            'branchId': branch_id,
            'type': order_type,
            'payment': payment,
            'lines': [{'itemId': 'm1', 'name': 'Paneer Tikka', 'price': 249, 'qty': 2}],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_full_payment_lifecycle_and_restart_persistence(tmp_path: Path):
    db_path = tmp_path / 'test_franchiseops.db'
    main_mod, rzp_mod = _load_app(db_path)
    client = TestClient(main_mod.app)
    svc = rzp_mod.RazorpayService()

    admin_hdr = _login(client, 'admin@franchiseops.ai')
    owner_hdr = _login(client, 'owner@franchiseops.ai')
    mgr_hdr = _login(client, 'manager@franchiseops.ai')
    staff_hdr = _login(client, 'staff@franchiseops.ai')

    # 1. Existing seeded records preserved and backfilled across multiple dates
    seeded = client.get('/api/payments', headers=admin_hdr).json()
    assert len(seeded) == 34
    distinct_dates = {p['created_at'][:10] for p in seeded}
    assert len(distinct_dates) >= 15

    # Sorting checks on payments endpoint
    by_amt_desc = client.get('/api/payments?sortBy=amount&sortDir=desc', headers=admin_hdr).json()
    amounts_desc = [p['amount'] for p in by_amt_desc]
    assert amounts_desc == sorted(amounts_desc, reverse=True)

    by_date_asc = client.get('/api/payments?sortBy=date&sortDir=asc', headers=admin_hdr).json()
    dates_asc = [p['created_at'] for p in by_date_asc]
    assert dates_asc == sorted(dates_asc)

    # 2. Successful UPI (Google Pay) payment + duplicate callback idempotency
    order_upi = _create_order(client, mgr_hdr, branch_id='b5', order_type='Dine-in', payment='UPI')
    idem = f'idem-{uuid4().hex}'
    p1 = client.post(
        '/api/payments/create-order',
        headers=mgr_hdr,
        json={'orderId': order_upi['id'], 'paymentMethod': 'UPI', 'paymentSubmethod': 'Google Pay', 'idempotencyKey': idem},
    )
    assert p1.status_code == 200, p1.text
    pay_upi = p1.json()['payment']
    assert pay_upi['status'] == 'Pending'
    assert pay_upi['gateway_order_id'].startswith('order_test_')

    # Idempotent create-order retry with same key returns same record
    p1_dup = client.post(
        '/api/payments/create-order',
        headers=mgr_hdr,
        json={'orderId': order_upi['id'], 'paymentMethod': 'UPI', 'paymentSubmethod': 'Google Pay', 'idempotencyKey': idem},
    )
    assert p1_dup.status_code == 200
    assert p1_dup.json()['idempotent'] is True
    assert p1_dup.json()['payment']['id'] == pay_upi['id']

    # Invalid signature must fail
    bad_verify = client.post(
        '/api/payments/verify',
        headers=mgr_hdr,
        json={
            'paymentId': pay_upi['id'],
            'razorpayOrderId': pay_upi['gateway_order_id'],
            'razorpayPaymentId': 'pay_test_bad_sig',
            'razorpaySignature': 'invalid_sig',
        },
    )
    assert bad_verify.status_code == 400

    # Valid signature verification after retry
    retry_res = client.post(f"/api/payments/{pay_upi['id']}/retry", headers=mgr_hdr, json={'paymentMethod': 'UPI', 'paymentSubmethod': 'PhonePe'})
    assert retry_res.status_code == 200, retry_res.text
    retried_pay = retry_res.json()['payment']
    gw_pay_id = 'pay_test_upi_ok_1'
    sig = svc.sign_payment(retried_pay['gateway_order_id'], gw_pay_id)
    ok_verify = client.post(
        '/api/payments/verify',
        headers=mgr_hdr,
        json={
            'paymentId': pay_upi['id'],
            'razorpayOrderId': retried_pay['gateway_order_id'],
            'razorpayPaymentId': gw_pay_id,
            'razorpaySignature': sig,
        },
    )
    assert ok_verify.status_code == 200, ok_verify.text
    assert ok_verify.json()['payment']['status'] == 'Success'
    assert ok_verify.json()['duplicate'] is False

    # Duplicate callback must be idempotent and never double-record
    dup_verify = client.post(
        '/api/payments/verify',
        headers=mgr_hdr,
        json={
            'paymentId': pay_upi['id'],
            'razorpayOrderId': retried_pay['gateway_order_id'],
            'razorpayPaymentId': gw_pay_id,
            'razorpaySignature': sig,
        },
    )
    assert dup_verify.status_code == 200
    assert dup_verify.json()['duplicate'] is True

    # Creating another payment for the already-paid order must be blocked (409)
    second_pay = client.post(
        '/api/payments/create-order',
        headers=mgr_hdr,
        json={'orderId': order_upi['id'], 'paymentMethod': 'Card', 'paymentSubmethod': 'Visa'},
    )
    assert second_pay.status_code == 409

    # 3. Card payment -> failure -> cancel -> retry -> success
    order_card = _create_order(client, mgr_hdr, branch_id='b5', order_type='Takeaway', payment='Card')
    p_card = client.post(
        '/api/payments/create-order',
        headers=mgr_hdr,
        json={'orderId': order_card['id'], 'paymentMethod': 'Card', 'paymentSubmethod': 'Visa'},
    ).json()['payment']
    fail_res = client.post(
        f"/api/payments/{p_card['id']}/fail",
        headers=mgr_hdr,
        json={'failureCode': 'CARD_DECLINED', 'failureReason': 'Insufficient funds'},
    )
    assert fail_res.status_code == 200
    assert fail_res.json()['payment']['status'] == 'Failed'

    cancel_res = client.post(
        f"/api/payments/{p_card['id']}/cancel",
        headers=mgr_hdr,
        json={'reason': 'User closed checkout'},
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()['payment']['status'] == 'Cancelled'

    retry_card = client.post(f"/api/payments/{p_card['id']}/retry", headers=mgr_hdr, json={'paymentMethod': 'Card', 'paymentSubmethod': 'RuPay'}).json()['payment']
    card_sig = svc.sign_payment(retry_card['gateway_order_id'], 'pay_test_card_rupay')
    assert client.post(
        '/api/payments/verify',
        headers=mgr_hdr,
        json={'paymentId': p_card['id'], 'razorpayOrderId': retry_card['gateway_order_id'], 'razorpayPaymentId': 'pay_test_card_rupay', 'razorpaySignature': card_sig},
    ).status_code == 200

    # 4. Cash on Delivery & Pay at Restaurant
    order_cod = _create_order(client, staff_hdr, branch_id='b5', order_type='Delivery', payment='Cash on Delivery')
    p_cod = client.post(
        '/api/payments/create-order',
        headers=staff_hdr,
        json={'orderId': order_cod['id'], 'paymentMethod': 'Cash on Delivery'},
    ).json()['payment']
    assert p_cod['status'] == 'Pending'
    collect_cod = client.post(f"/api/payments/{p_cod['id']}/collect", headers=staff_hdr, json={})
    assert collect_cod.status_code == 200
    assert collect_cod.json()['payment']['status'] == 'Success'

    order_par = _create_order(client, staff_hdr, branch_id='b5', order_type='Dine-in', payment='Pay at Restaurant')
    p_par = client.post(
        '/api/payments/create-order',
        headers=staff_hdr,
        json={'orderId': order_par['id'], 'paymentMethod': 'Pay at Restaurant', 'paymentSubmethod': 'Cash', 'collectImmediately': True},
    ).json()['payment']
    assert p_par['status'] == 'Success'

    # 5. Webhook verification (invalid rejected, valid processed & deduplicated)
    order_wh = _create_order(client, mgr_hdr, branch_id='b5', order_type='Dine-in', payment='Net Banking')
    p_wh = client.post(
        '/api/payments/create-order',
        headers=mgr_hdr,
        json={'orderId': order_wh['id'], 'paymentMethod': 'Net Banking', 'paymentSubmethod': 'HDFC Bank'},
    ).json()['payment']
    wh_payload = json.dumps({
        'entity': 'event',
        'event': 'payment.captured',
        'payload': {'payment': {'entity': {'id': 'pay_test_wh_1', 'order_id': p_wh['gateway_order_id']}}},
    }).encode('utf-8')
    assert client.post('/api/payments/webhook', content=wh_payload, headers={'x-razorpay-signature': 'bad'}).status_code == 400
    wh_sig = svc.sign_webhook(wh_payload)
    wh_ok = client.post(
        '/api/payments/webhook',
        content=wh_payload,
        headers={'x-razorpay-signature': wh_sig, 'x-razorpay-event-id': 'evt_unique_1'},
    )
    assert wh_ok.status_code == 200
    assert wh_ok.json()['status'] == 'payment_captured'
    wh_dup = client.post(
        '/api/payments/webhook',
        content=wh_payload,
        headers={'x-razorpay-signature': wh_sig, 'x-razorpay-event-id': 'evt_unique_1'},
    )
    assert wh_dup.status_code == 200
    assert wh_dup.json()['duplicate'] is True

    # 6. Partial and Full Refunds + RBAC
    # Staff cannot issue refund
    assert client.post(
        f"/api/payments/{pay_upi['id']}/refund",
        headers=staff_hdr,
        json={'amount': 100, 'reason': 'Test staff block'},
    ).status_code == 403

    # Owner (b1-b4) cannot refund b5 payment
    assert client.post(
        f"/api/payments/{pay_upi['id']}/refund",
        headers=owner_hdr,
        json={'amount': 100, 'reason': 'Cross branch test'},
    ).status_code == 403

    # Manager (b5) can issue partial refund then remaining full refund
    ref1 = client.post(
        f"/api/payments/{pay_upi['id']}/refund",
        headers=mgr_hdr,
        json={'amount': 200, 'reason': 'Partial item missing', 'idempotencyKey': 'ref-k-1'},
    )
    assert ref1.status_code == 200, ref1.text
    assert ref1.json()['payment']['status'] == 'Partially Refunded'

    # Over-refund rejected
    rem = ref1.json()['payment']['refundable_amount']
    assert client.post(
        f"/api/payments/{pay_upi['id']}/refund",
        headers=mgr_hdr,
        json={'amount': rem + 50, 'reason': 'Too large'},
    ).status_code == 422

    ref2 = client.post(
        f"/api/payments/{pay_upi['id']}/refund",
        headers=mgr_hdr,
        json={'amount': rem, 'reason': 'Remaining balance refund'},
    )
    assert ref2.status_code == 200
    assert ref2.json()['payment']['status'] == 'Refunded'
    assert ref2.json()['payment']['refundable_amount'] == 0

    # 7. Branch permission isolation on reads
    owner_payments = client.get('/api/payments', headers=owner_hdr).json()
    assert all(p['branch_id'] in {'b1', 'b2', 'b3', 'b4'} for p in owner_payments)
    assert client.get(f"/api/payments/{pay_upi['id']}", headers=owner_hdr).status_code == 403

    # 8. Overview, Reports, and Exports (CSV, XLSX, PDF)
    ov = client.get('/api/payments/overview?range=daily', headers=admin_hdr)
    assert ov.status_code == 200
    assert ov.json()['cards']['totalPayments']['count'] >= 38

    for rtype in ['daily', 'weekly', 'monthly', 'branch', 'method', 'failed', 'refund']:
        rep = client.get(f'/api/payments/reports?reportType={rtype}', headers=admin_hdr)
        assert rep.status_code == 200

    csv_resp = client.get('/api/payments/reports/export?reportType=daily&format=csv', headers=admin_hdr)
    assert csv_resp.status_code == 200
    assert 'Period' in csv_resp.text

    xlsx_resp = client.get('/api/payments/reports/export?reportType=branch&format=xlsx', headers=admin_hdr)
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.content[:2] == b'PK'

    pdf_resp = client.get('/api/payments/reports/export?reportType=refund&format=pdf', headers=admin_hdr)
    assert pdf_resp.status_code == 200
    assert pdf_resp.content[:4] == b'%PDF'

    # 9. Application restart persistence verification
    restarted_mod, _ = _load_app(db_path)
    client2 = TestClient(restarted_mod.app)
    admin_hdr2 = _login(client2, 'admin@franchiseops.ai')
    persisted = client2.get(f"/api/payments/{pay_upi['id']}", headers=admin_hdr2)
    assert persisted.status_code == 200
    detail = persisted.json()
    assert detail['status'] == 'Refunded'
    assert len(detail['attempts']) >= 2
    assert len(detail['refunds']) == 2


def test_live_razorpay_keys_are_blocked():
    import razorpay_service as rzp_mod

    old_id = os.environ.get('RAZORPAY_KEY_ID')
    try:
        os.environ['RAZORPAY_KEY_ID'] = 'rzp_live_forbidden'
        svc = rzp_mod.RazorpayService()
        with pytest.raises(rzp_mod.RazorpayGatewayError):
            svc.config()
    finally:
        if old_id is None:
            os.environ.pop('RAZORPAY_KEY_ID', None)
        else:
            os.environ['RAZORPAY_KEY_ID'] = old_id
