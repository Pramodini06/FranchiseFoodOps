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
    import transfers as trf_mod
    import main as main_mod

    importlib.reload(exp_mod)
    importlib.reload(trf_mod)
    importlib.reload(main_mod)
    return main_mod, exp_mod


def _login(client: TestClient, email: str, password: str = 'demo1234') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'email': email, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def test_stock_transfer_end_to_end_partial_rejection_and_security(tmp_path: Path):
    db_path = tmp_path / 'test_transfers.db'
    main_mod, exp_mod = _load_app(db_path)
    client = TestClient(main_mod.app)

    admin_hdr = _login(client, 'admin@franchiseops.ai')
    owner_hdr = _login(client, 'owner@franchiseops.ai')
    b5_mgr_hdr = _login(client, 'manager@franchiseops.ai')
    b1_mgr_hdr = _login(client, 'vikram@franchiseops.ai')
    staff_hdr = _login(client, 'staff@franchiseops.ai')

    today = exp_mod.local_today()

    # 1. RBAC checks: Staff blocked
    assert client.get('/api/transfers', headers=staff_hdr).status_code == 403

    # Owner (b1..b4) cannot transfer between b5 and b6
    assert client.post(
        '/api/transfers',
        headers=owner_hdr,
        json={
            'sourceBranchId': 'b5',
            'destinationBranchId': 'b6',
            'sourceInventoryId': 'inv-2',
            'quantity': 2.0,
            'reason': 'Unauthorized cross-group test',
        },
    ).status_code == 403

    # 2. Insufficient stock rejected (inv-2 Fresh tomatoes at b5 has 12 kg)
    assert client.post(
        '/api/transfers',
        headers=b5_mgr_hdr,
        json={
            'sourceBranchId': 'b5',
            'destinationBranchId': 'b1',
            'sourceInventoryId': 'inv-2',
            'quantity': 50.0,
            'reason': 'Too much requested',
        },
    ).status_code == 409

    # Add a specific batch to b5 Fresh tomatoes (inv-2) expiring sooner so FEFO picks it first
    soon_exp = (today + timedelta(days=2)).isoformat()
    soon_bat = client.post(
        '/api/expiry/batches',
        headers=b5_mgr_hdr,
        json={
            'branchId': 'b5',
            'inventoryId': 'inv-2',
            'ingredientName': 'Fresh tomatoes',
            'category': 'Produce',
            'unit': 'kg',
            'batchNumber': 'BAT-TOM-TRF-01',
            'receivedDate': today.isoformat(),
            'expiryDate': soon_exp,
            'quantity': 10.0,
            'unitCost': 45.0,
        },
    )
    assert soon_bat.status_code == 200, soon_bat.text
    # Total eligible inv-2 at b5 is now 12.0 + 10.0 = 22.0 kg

    # 3. Full transfer workflow for 10 kg (b5 -> b1)
    req_res = client.post(
        '/api/transfers',
        headers=b1_mgr_hdr,  # Destination manager requests stock from b5
        json={
            'sourceBranchId': 'b5',
            'destinationBranchId': 'b1',
            'sourceInventoryId': 'inv-2',
            'quantity': 10.0,
            'reason': 'Urgent kitchen demand',
            'remarks': 'Morning prep',
            'idempotencyKey': 'trf-10kg-idem',
        },
    )
    assert req_res.status_code == 200, req_res.text
    trf = req_res.json()['transfer']
    assert trf['status'] == 'Pending'

    # Destination manager (b1) cannot self-approve taking b5's stock!
    assert client.post(f"/api/transfers/{trf['id']}/approve", headers=b1_mgr_hdr).status_code == 403

    # Source stock is NOT deducted while Pending
    inv_b5_before = next(i for i in client.get('/api/inventory', headers=b5_mgr_hdr).json() if i['id'] == 'inv-2')
    assert inv_b5_before['quantity'] == 22.0

    # Source manager (b5) approves
    app_res = client.post(f"/api/transfers/{trf['id']}/approve", headers=b5_mgr_hdr)
    assert app_res.status_code == 200
    assert app_res.json()['transfer']['status'] == 'Approved'

    # Source stock STILL not deducted until Dispatched
    inv_b5_approved = next(i for i in client.get('/api/inventory', headers=b5_mgr_hdr).json() if i['id'] == 'inv-2')
    assert inv_b5_approved['quantity'] == 22.0

    # Source manager (b5) dispatches 10 kg -> source inventory drops 22 -> 12 kg, in_transit = 10
    disp_res = client.post(
        f"/api/transfers/{trf['id']}/dispatch",
        headers=b5_mgr_hdr,
        json={'vehicleRef': 'KA-25-TR-101', 'dispatchNote': 'Crate #4', 'idempotencyKey': 'disp-10kg'},
    )
    assert disp_res.status_code == 200, disp_res.text
    disp_trf = disp_res.json()['transfer']
    assert disp_trf['status'] == 'Dispatched'
    assert disp_trf['in_transit_qty'] == 10.0
    assert disp_trf['batches'][0]['batch_number'] == 'BAT-TOM-TRF-01'
    assert disp_trf['batches'][0]['expiry_date'] == soon_exp

    # Duplicate dispatch blocked / idempotent
    assert client.post(
        f"/api/transfers/{trf['id']}/dispatch",
        headers=b5_mgr_hdr,
        json={'idempotencyKey': 'disp-10kg'},
    ).json()['idempotent'] is True

    inv_b5_dispatched = next(i for i in client.get('/api/inventory', headers=b5_mgr_hdr).json() if i['id'] == 'inv-2')
    assert inv_b5_dispatched['quantity'] == 12.0

    # Source manager (b5) cannot confirm receipt at b1
    assert client.post(
        f"/api/transfers/{trf['id']}/receive",
        headers=b5_mgr_hdr,
        json={'receivedQty': 10.0, 'discrepancyQty': 0.0},
    ).status_code == 403

    # Destination manager (b1) confirms receipt of 10 kg
    rec_res = client.post(
        f"/api/transfers/{trf['id']}/receive",
        headers=b1_mgr_hdr,
        json={'receivedQty': 10.0, 'discrepancyQty': 0.0, 'note': 'All crates intact'},
    )
    assert rec_res.status_code == 200, rec_res.text
    rec_trf = rec_res.json()['transfer']
    assert rec_trf['status'] == 'Received'
    assert rec_trf['in_transit_qty'] == 0.0
    assert rec_trf['received_qty'] == 10.0

    # Verify destination inventory & preserved batch number + expiry date
    b1_inv = client.get('/api/inventory', headers=b1_mgr_hdr).json()
    b1_tomatoes = next(i for i in b1_inv if i['branchId'] == 'b1' and i['name'] == 'Fresh tomatoes')
    assert b1_tomatoes['quantity'] == 10.0

    b1_batches = client.get('/api/expiry/batches?branchId=b1', headers=b1_mgr_hdr).json()
    dest_batch = next(b for b in b1_batches if b['batch_number'] == 'BAT-TOM-TRF-01')
    assert dest_batch['available_quantity'] == 10.0
    assert dest_batch['expiry_date'] == soon_exp

    # 4. Partial receipt & discrepancy test (b1 -> b2, 4 kg of Cooking oil inv-5)
    t_part = client.post(
        '/api/transfers',
        headers=owner_hdr,
        json={
            'sourceBranchId': 'b1',
            'destinationBranchId': 'b2',
            'sourceInventoryId': 'inv-5',
            'quantity': 4.0,
            'reason': 'Low stock replenishment',
        },
    ).json()['transfer']
    assert client.post(f"/api/transfers/{t_part['id']}/approve", headers=owner_hdr).status_code == 200
    assert client.post(f"/api/transfers/{t_part['id']}/dispatch", headers=owner_hdr, json={}).status_code == 200

    # First partial receipt: 2.5 L received, 1.5 L remains in transit
    part1 = client.post(
        f"/api/transfers/{t_part['id']}/receive",
        headers=owner_hdr,
        json={'receivedQty': 2.5, 'discrepancyQty': 0.0, 'note': 'First carton'},
    ).json()['transfer']
    assert part1['status'] == 'Partially Received'
    assert part1['in_transit_qty'] == 1.5

    # Second receipt: 1.0 L received + 0.5 L damaged discrepancy
    part2 = client.post(
        f"/api/transfers/{t_part['id']}/receive",
        headers=owner_hdr,
        json={'receivedQty': 1.0, 'discrepancyQty': 0.5, 'discrepancyReason': 'Leaked bottle in transit'},
    ).json()['transfer']
    assert part2['status'] == 'Received'
    assert part2['in_transit_qty'] == 0.0
    assert part2['received_qty'] == 3.5
    assert part2['discrepancy_qty'] == 0.5

    b2_oil = next(i for i in client.get('/api/inventory', headers=owner_hdr).json() if i['branchId'] == 'b2' and i['name'] == 'Cooking oil')
    assert b2_oil['quantity'] == 3.5

    # 5. Rejected request leaves stock unchanged
    t_rej = client.post(
        '/api/transfers',
        headers=b1_mgr_hdr,
        json={
            'sourceBranchId': 'b5',
            'destinationBranchId': 'b1',
            'sourceInventoryId': 'inv-1',
            'quantity': 1.0,
            'reason': 'Extra paneer',
        },
    ).json()['transfer']
    rej_res = client.post(
        f"/api/transfers/{t_rej['id']}/reject",
        headers=b5_mgr_hdr,
        json={'reason': 'Stock reserved for weekend bookings'},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()['transfer']['status'] == 'Rejected'

    # 6. Overview & persistence across restart
    ov = client.get('/api/transfers/overview', headers=admin_hdr).json()['cards']
    assert ov['totalTransfers'] == 3
    assert ov['completed'] == 2
    assert ov['discrepancies'] == 1

    restarted_mod, _ = _load_app(db_path)
    client2 = TestClient(restarted_mod.app)
    admin_hdr2 = _login(client2, 'admin@franchiseops.ai')
    persisted = client2.get(f"/api/transfers/{trf['id']}", headers=admin_hdr2).json()
    assert persisted['status'] == 'Received'
    assert len(persisted['events']) == 4
