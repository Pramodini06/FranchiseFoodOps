from __future__ import annotations

import importlib
import os
import sys
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_app(db_path: Path):
    os.environ['FRANCHISE_DB_PATH'] = str(db_path)

    import expiry as exp_mod
    import main as main_mod

    importlib.reload(exp_mod)
    importlib.reload(main_mod)
    return main_mod, exp_mod


def _login(client: TestClient, email: str, password: str = 'demo1234') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'email': email, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def _assert_inventory_synced(con, today_iso: str):
    rows = con.execute(
        '''SELECT i.id, i.name, i.quantity,
                  COALESCE((SELECT SUM(b.available_quantity)
                            FROM inventory_batches b
                            WHERE b.inventory_id = i.id AND b.status = 'Active' AND b.available_quantity > 0 AND b.expiry_date >= ?), 0) AS eligible_sum
           FROM inventory_items i''',
        (today_iso,),
    ).fetchall()
    for r in rows:
        assert abs(float(r['quantity']) - float(r['eligible_sum'])) < 1e-6, (
            f"Sync mismatch for {r['id']} ({r['name']}): inv={r['quantity']}, batches={r['eligible_sum']}"
        )


def test_expiry_sync_fefo_alerts_wastage_and_restart_persistence(tmp_path: Path):
    db_path = tmp_path / 'test_expiry.db'
    main_mod, exp_mod = _load_app(db_path)
    client = TestClient(main_mod.app)

    admin_hdr = _login(client, 'admin@franchiseops.ai')
    owner_hdr = _login(client, 'owner@franchiseops.ai')
    mgr_hdr = _login(client, 'manager@franchiseops.ai')
    staff_hdr = _login(client, 'staff@franchiseops.ai')

    today = exp_mod.local_today()
    today_iso = today.isoformat()

    # 1. RBAC checks: Staff blocked, Owner scoped to b1..b4
    assert client.get('/api/expiry/batches', headers=staff_hdr).status_code == 403
    owner_batches = client.get('/api/expiry/batches', headers=owner_hdr).json()
    assert all(b['branch_id'] in {'b1', 'b2', 'b3', 'b4'} for b in owner_batches)

    # 2. Initial inventory synchronization holds
    con = main_mod.db()
    _assert_inventory_synced(con, today_iso)
    con.close()

    # 3. Dynamic ingredients fetch from Inventory & Recipes without duplicates
    ings = client.get('/api/expiry/ingredients?branchId=b5', headers=mgr_hdr).json()
    paneer_ing = next(i for i in ings if i['name'] == 'Paneer' and i['branchId'] == 'b5')
    assert 'Inventory' in paneer_ing['sources'] and 'Recipe' in paneer_ing['sources']
    assert 'Paneer Tikka' in paneer_ing['menuItems']
    keys = [(i['branchId'], i['name'].lower(), i['unit'].lower()) for i in ings]
    assert len(keys) == len(set(keys))

    # 4. Add batches (expired, soon-expiring, later-expiring) and verify sync + idempotency
    # Add an expired batch for Basmati rice (inv-3, initially 0 kg) -> Inventory MUST stay 0 because expired stock is ineligible
    exp_bat = client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-3',
            'ingredientName': 'Basmati rice',
            'category': 'Grains',
            'unit': 'kg',
            'batchNumber': 'BAT-RICE-OLD',
            'receivedDate': (today - timedelta(days=20)).isoformat(),
            'expiryDate': (today - timedelta(days=2)).isoformat(),
            'quantity': 5.0,
            'unitCost': 80.0,
            'idempotencyKey': 'idem-rice-old',
        },
    )
    assert exp_bat.status_code == 200, exp_bat.text
    assert exp_bat.json()['batch']['expiryStatus'] == 'Expired'

    # Idempotency check
    exp_bat_dup = client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-3',
            'ingredientName': 'Basmati rice',
            'category': 'Grains',
            'unit': 'kg',
            'batchNumber': 'BAT-RICE-OLD',
            'receivedDate': (today - timedelta(days=20)).isoformat(),
            'expiryDate': (today - timedelta(days=2)).isoformat(),
            'quantity': 5.0,
            'unitCost': 80.0,
            'idempotencyKey': 'idem-rice-old',
        },
    )
    assert exp_bat_dup.status_code == 200
    assert exp_bat_dup.json()['idempotent'] is True

    # Duplicate batch number rejected
    dup_num = client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-3',
            'ingredientName': 'Basmati rice',
            'category': 'Grains',
            'unit': 'kg',
            'batchNumber': 'BAT-RICE-OLD',
            'receivedDate': today_iso,
            'expiryDate': (today + timedelta(days=10)).isoformat(),
            'quantity': 3.0,
            'unitCost': 80.0,
        },
    )
    assert dup_num.status_code == 409

    # Expired batch deduction must be blocked
    assert client.post(
        f"/api/expiry/batches/{exp_bat.json()['batch']['id']}/deduct",
        headers=mgr_hdr,
        json={'quantity': 1.0, 'reason': 'Test'},
    ).status_code == 409

    # Add two eligible Paneer batches (inv-1 initially 3.5 kg expiring in +10d)
    b_soon = client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-1',
            'ingredientName': 'Paneer',
            'category': 'Dairy',
            'unit': 'kg',
            'batchNumber': 'BAT-PAN-SOON',
            'receivedDate': today_iso,
            'expiryDate': (today + timedelta(days=3)).isoformat(),
            'quantity': 2.0,
            'unitCost': 320.0,
        },
    )
    assert b_soon.status_code == 200, b_soon.text

    b_later = client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-1',
            'ingredientName': 'Paneer',
            'category': 'Dairy',
            'unit': 'kg',
            'batchNumber': 'BAT-PAN-LATER',
            'receivedDate': today_iso,
            'expiryDate': (today + timedelta(days=25)).isoformat(),
            'quantity': 4.0,
            'unitCost': 340.0,
        },
    )
    assert b_later.status_code == 200, b_later.text

    # Inventory quantity for inv-1 must equal 3.5 + 2.0 + 4.0 = 9.5
    inv_list = client.get('/api/inventory', headers=mgr_hdr).json()
    inv_paneer = next(i for i in inv_list if i['id'] == 'inv-1')
    assert inv_paneer['quantity'] == 9.5
    inv_rice = next(i for i in inv_list if i['id'] == 'inv-3')
    assert inv_rice['quantity'] == 0.0  # Expired batch excluded

    # 5. FEFO deduction via Order Completion (m1 Paneer Tikka uses 0.15 kg/serving; 20 servings = 3.0 kg)
    # Must consume BAT-PAN-SOON (2.0 kg, +3d) FIRST, then 1.0 kg from opening batch (+10d)!
    order = client.post(
        '/api/orders',
        headers=mgr_hdr,
        json={
            'customer': 'FEFO Test Guest',
            'phone': '9876543211',
            'branchId': 'b5',
            'type': 'Dine-in',
            'payment': 'UPI',
            'lines': [{'itemId': 'm1', 'name': 'Paneer Tikka', 'price': 249, 'qty': 20}],
        },
    ).json()
    assert client.patch(f"/api/orders/{order['id']}/status", headers=mgr_hdr, json={'status': 'Preparing'}).status_code == 200
    assert client.patch(f"/api/orders/{order['id']}/status", headers=mgr_hdr, json={'status': 'Ready'}).status_code == 200
    comp = client.patch(f"/api/orders/{order['id']}/status", headers=mgr_hdr, json={'status': 'Completed'})
    assert comp.status_code == 200, comp.text

    b5_batches = client.get('/api/expiry/batches?branchId=b5', headers=mgr_hdr).json()
    soon_after = next(b for b in b5_batches if b['batch_number'] == 'BAT-PAN-SOON')
    init_after = next(b for b in b5_batches if b['id'].startswith('bat-init-') and b['inventory_id'] == 'inv-1')
    later_after = next(b for b in b5_batches if b['batch_number'] == 'BAT-PAN-LATER')
    assert soon_after['available_quantity'] == 0.0
    assert soon_after['expiryStatus'] == 'Depleted'
    assert init_after['available_quantity'] == 2.5
    assert later_after['available_quantity'] == 4.0

    # Inventory synced to 6.5 kg
    inv_paneer_after = next(i for i in client.get('/api/inventory', headers=mgr_hdr).json() if i['id'] == 'inv-1')
    assert inv_paneer_after['quantity'] == 6.5

    # 6. Configurable expiry alerts (30 vs 3 days) & proactive monitoring notifications
    # Add an active soon-expiring batch (expiring in 2 days) since BAT-PAN-SOON was fully consumed by FEFO above
    client.post(
        '/api/expiry/batches',
        headers=mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-2',
            'ingredientName': 'Fresh tomatoes',
            'category': 'Produce',
            'unit': 'kg',
            'batchNumber': 'BAT-TOM-ALERT-2D',
            'receivedDate': today_iso,
            'expiryDate': (today + timedelta(days=2)).isoformat(),
            'quantity': 1.0,
            'unitCost': 40.0,
        },
    )
    assert client.put('/api/expiry/settings', headers=mgr_hdr, json={'alertDays': 3}).status_code == 200
    ov_3 = client.get('/api/expiry/overview?branchId=b5', headers=mgr_hdr).json()
    mon_3 = client.get('/api/monitoring/recommendations', headers=mgr_hdr).json()['signals']
    assert any(s['type'] == 'Expiring soon' and 'BAT-TOM-ALERT-2D' in s['title'] for s in mon_3)
    assert any(s['type'] == 'Expired stock' and 'BAT-RICE-OLD' in s['title'] for s in mon_3)
    assert all(s['branchId'] == 'b5' for s in mon_3)
    mon_owner = client.get('/api/monitoring/recommendations', headers=owner_hdr).json()['signals']
    assert all(s['branchId'] in {'b1', 'b2', 'b3', 'b4'} for s in mon_owner)

    assert client.put('/api/expiry/settings', headers=mgr_hdr, json={'alertDays': 30}).status_code == 200
    ov_30 = client.get('/api/expiry/overview?branchId=b5', headers=mgr_hdr).json()
    assert ov_30['cards']['expiringSoon']['count'] >= ov_3['cards']['expiringSoon']['count']

    # 7. Mark expired & damaged stock as wastage -> updates inventory & records cost
    # Mark expired rice batch (5 kg * ₹80 = ₹400) as wastage
    wst_exp = client.post(
        f"/api/expiry/batches/{exp_bat.json()['batch']['id']}/wastage",
        headers=mgr_hdr,
        json={'quantity': 5.0, 'reason': 'Expired'},
    )
    assert wst_exp.status_code == 200, wst_exp.text
    assert wst_exp.json()['wastage']['total_cost'] == 400.0

    # Mark 1.5 kg of BAT-PAN-LATER as damaged wastage (1.5 * 340 = 510) -> inv-1 drops 6.5 -> 5.0
    wst_dmg = client.post(
        f"/api/expiry/batches/{b_later.json()['batch']['id']}/wastage",
        headers=mgr_hdr,
        json={'quantity': 1.5, 'reason': 'Damaged / Spoiled', 'notes': 'Packaging punctured'},
    )
    assert wst_dmg.status_code == 200, wst_dmg.text
    assert wst_dmg.json()['wastage']['total_cost'] == 510.0
    assert wst_dmg.json()['inventoryQuantity'] == 5.0

    # Cross-branch wastage blocked for owner on b5
    assert client.post(
        f"/api/expiry/batches/{b_later.json()['batch']['id']}/wastage",
        headers=owner_hdr,
        json={'quantity': 0.5, 'reason': 'Damaged'},
    ).status_code == 403

    # 8. Exports (Excel & PDF)
    xlsx_resp = client.get('/api/expiry/reports/export?format=xlsx', headers=admin_hdr)
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.content[:2] == b'PK'

    pdf_resp = client.get('/api/expiry/reports/export?format=pdf', headers=admin_hdr)
    assert pdf_resp.status_code == 200
    assert pdf_resp.content[:4] == b'%PDF'

    # 9. Restart persistence & full inventory sync invariant
    restarted_mod, _ = _load_app(db_path)
    client2 = TestClient(restarted_mod.app)
    mgr_hdr2 = _login(client2, 'manager@franchiseops.ai')
    inv_persisted = next(i for i in client2.get('/api/inventory', headers=mgr_hdr2).json() if i['id'] == 'inv-1')
    assert inv_persisted['quantity'] == 5.0
    assert client2.get('/api/expiry/settings', headers=mgr_hdr2).json()['alertDays'] == 30
    assert len(client2.get('/api/expiry/wastage', headers=mgr_hdr2).json()) == 2

    con2 = restarted_mod.db()
    _assert_inventory_synced(con2, today_iso)
    con2.close()
