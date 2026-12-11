from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import gemini as gemini_mod  # noqa: E402
import main as main_mod  # noqa: E402


def _login(client: TestClient, email: str, password: str = 'demo1234') -> dict[str, str]:
    resp = client.post('/api/auth/login', json={'email': email, 'password': password})
    assert resp.status_code == 200, resp.text
    return {'Authorization': f"Bearer {resp.json()['token']}"}


def test_assistant_auth_and_context_scoping():
    client = TestClient(main_mod.app)

    # Unauthenticated access rejected
    assert client.post('/api/assistant/ask', json={'question': 'What is total revenue?'}).status_code == 401
    assert client.get('/api/assistant/recommendations').status_code == 401

    con = main_mod.db()
    try:
        owner = main_mod.user_dict(con.execute("SELECT * FROM users WHERE email='owner@franchiseops.ai'").fetchone())
        manager = main_mod.user_dict(con.execute("SELECT * FROM users WHERE email='manager@franchiseops.ai'").fetchone())
        staff = main_mod.user_dict(con.execute("SELECT * FROM users WHERE email='staff@franchiseops.ai'").fetchone())

        owner_ctx = gemini_mod.build_operational_context(con, owner, main_mod.allowed_branch_ids(owner))
        assert {b['id'] for b in owner_ctx['branches']} == {'b1', 'b2', 'b3', 'b4'}
        assert 'inventory' in owner_ctx and 'expenses' in owner_ctx

        mgr_ctx = gemini_mod.build_operational_context(con, manager, main_mod.allowed_branch_ids(manager))
        assert [b['id'] for b in mgr_ctx['branches']] == ['b5']
        assert all(o['branch'] == 'Hubballi Gokul Road' for o in mgr_ctx['salesAndOrders']['recentOrders'])
        assert 'inventory' in mgr_ctx and 'expenses' in mgr_ctx

        staff_ctx = gemini_mod.build_operational_context(con, staff, main_mod.allowed_branch_ids(staff))
        assert [b['id'] for b in staff_ctx['branches']] == ['b5']
        assert staff_ctx['attendance']['scope'] == 'self_only'
        assert 'expenses' not in staff_ctx
        assert 'inventory' not in staff_ctx
        assert 'customerFeedback' not in staff_ctx
    finally:
        con.close()


def test_live_gemini_assistant_contextual_conversation_and_recommendations():
    client = TestClient(main_mod.app)
    mgr_hdr = _login(client, 'manager@franchiseops.ai')

    # Turn 1: Ask about Hubballi branch orders & inventory
    r1 = client.post(
        '/api/assistant/ask',
        headers=mgr_hdr,
        json={'question': 'Summarize saved orders and any low or out-of-stock inventory for my outlet.', 'history': []},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1['answer'].strip()
    assert d1['scope'] == 'Branch Manager'
    assert d1['permittedBranches'] == ['Hubballi Gokul Road']
    assert isinstance(d1['suggestedQuestions'], list)

    # Turn 2: Contextual follow-up relying on conversation history
    r2 = client.post(
        '/api/assistant/ask',
        headers=mgr_hdr,
        json={
            'question': 'Based on what you just mentioned, which item needs restocking first?',
            'history': [
                {'role': 'user', 'text': 'Summarize saved orders and any low or out-of-stock inventory for my outlet.'},
                {'role': 'assistant', 'text': d1['answer']},
            ],
        },
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2['answer'].strip()

    # AI Business Recommendations endpoint
    rec = client.get('/api/assistant/recommendations', headers=mgr_hdr)
    assert rec.status_code == 200, rec.text
    rec_data = rec.json()
    assert len(rec_data['recommendations']) >= 1
    assert len(rec_data['starterQuestions']) >= 1
    first = rec_data['recommendations'][0]
    assert first['title'] and first['insight'] and first['action']
