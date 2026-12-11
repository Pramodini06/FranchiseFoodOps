from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

RAZORPAY_API_BASE = 'https://api.razorpay.com/v1'
_SANDBOX_KEY_ID = 'rzp_test_franchiseops_demo'
_SANDBOX_KEY_SECRET = 'rzp_test_sandbox_secret_franchiseops_2026'
_SANDBOX_WEBHOOK_SECRET = 'rzp_test_webhook_secret_franchiseops_2026'


def load_env_files() -> None:
    """Load key=value pairs from .env files without overriding process environment."""
    backend_dir = Path(__file__).resolve().parent
    for env_path in (backend_dir / '.env', backend_dir.parent / '.env'):
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding='utf-8').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


class RazorpayGatewayError(Exception):
    """Raised when Razorpay gateway configuration or API call fails."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class RazorpayService:
    """Official Razorpay TEST MODE integration with local test sandbox fallback."""

    def __init__(self) -> None:
        load_env_files()

    def config(self) -> dict[str, Any]:
        load_env_files()
        key_id = os.getenv('RAZORPAY_KEY_ID', '').strip()
        key_secret = os.getenv('RAZORPAY_KEY_SECRET', '').strip()
        webhook_secret = os.getenv('RAZORPAY_WEBHOOK_SECRET', '').strip()

        if key_id.startswith('rzp_live_'):
            raise RazorpayGatewayError(
                'Live Razorpay keys are blocked. Configure TEST MODE keys (rzp_test_...).',
                status_code=400,
            )

        if key_id and key_secret:
            if not key_id.startswith('rzp_test_'):
                raise RazorpayGatewayError(
                    'RAZORPAY_KEY_ID must be a Razorpay TEST MODE key starting with rzp_test_.',
                    status_code=400,
                )
            return {
                'mode': 'test_api',
                'key_id': key_id,
                'key_secret': key_secret,
                'webhook_secret': webhook_secret or key_secret,
                'label': 'Razorpay Test API (Connected)',
            }

        return {
            'mode': 'test_sandbox',
            'key_id': _SANDBOX_KEY_ID,
            'key_secret': os.getenv('RAZORPAY_TEST_SANDBOX_SECRET', _SANDBOX_KEY_SECRET),
            'webhook_secret': os.getenv('RAZORPAY_TEST_WEBHOOK_SECRET', _SANDBOX_WEBHOOK_SECRET),
            'label': 'Razorpay Test Sandbox (Demo Mode)',
        }

    def public_config(self) -> dict[str, Any]:
        cfg = self.config()
        return {
            'gateway': 'razorpay',
            'mode': cfg['mode'],
            'label': cfg['label'],
            'keyId': cfg['key_id'],
            'testModeOnly': True,
            'currency': 'INR',
        }

    def create_order(
        self,
        *,
        amount_inr: float,
        receipt: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        cfg = self.config()
        amount_paise = int(round(float(amount_inr) * 100))
        if amount_paise <= 0:
            raise RazorpayGatewayError('Payment amount must be greater than zero', status_code=422)

        payload = {
            'amount': amount_paise,
            'currency': 'INR',
            'receipt': receipt[:40],
            'payment_capture': 1,
            'notes': notes or {},
        }

        if cfg['mode'] == 'test_api':
            try:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(
                        f'{RAZORPAY_API_BASE}/orders',
                        auth=(cfg['key_id'], cfg['key_secret']),
                        json=payload,
                    )
            except httpx.HTTPError as exc:
                raise RazorpayGatewayError(f'Unable to reach Razorpay Test API: {exc}') from exc
            if resp.status_code >= 400:
                detail = resp.json().get('error', {}).get('description') if resp.headers.get('content-type', '').startswith('application/json') else resp.text
                raise RazorpayGatewayError(f'Razorpay order error: {detail or resp.status_code}', status_code=502)
            data = resp.json()
            data['_gateway_mode'] = 'test_api'
            return data

        return {
            'id': f'order_test_{uuid4().hex[:14]}',
            'entity': 'order',
            'amount': amount_paise,
            'amount_paid': 0,
            'amount_due': amount_paise,
            'currency': 'INR',
            'receipt': receipt[:40],
            'status': 'created',
            'attempts': 0,
            'notes': notes or {},
            '_gateway_mode': 'test_sandbox',
        }

    def sign_payment(self, razorpay_order_id: str, razorpay_payment_id: str) -> str:
        """Compute Razorpay HMAC-SHA256 payment signature."""
        cfg = self.config()
        body = f'{razorpay_order_id}|{razorpay_payment_id}'.encode('utf-8')
        return hmac.new(cfg['key_secret'].encode('utf-8'), body, hashlib.sha256).hexdigest()

    def verify_payment_signature(
        self,
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> bool:
        if not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
            return False
        expected = self.sign_payment(razorpay_order_id, razorpay_payment_id)
        return hmac.compare_digest(expected, razorpay_signature.strip())

    def sign_webhook(self, raw_body: bytes) -> str:
        cfg = self.config()
        return hmac.new(cfg['webhook_secret'].encode('utf-8'), raw_body, hashlib.sha256).hexdigest()

    def verify_webhook_signature(self, raw_body: bytes, signature: str | None) -> bool:
        if not signature:
            return False
        expected = self.sign_webhook(raw_body)
        return hmac.compare_digest(expected, signature.strip())

    def fetch_payment(self, razorpay_payment_id: str) -> dict[str, Any] | None:
        cfg = self.config()
        if cfg['mode'] != 'test_api':
            return None
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(
                    f'{RAZORPAY_API_BASE}/payments/{razorpay_payment_id}',
                    auth=(cfg['key_id'], cfg['key_secret']),
                )
        except httpx.HTTPError as exc:
            raise RazorpayGatewayError(f'Unable to fetch Razorpay payment: {exc}') from exc
        if resp.status_code >= 400:
            return None
        return resp.json()

    def create_refund(
        self,
        *,
        razorpay_payment_id: str,
        amount_inr: float,
        reason: str,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        cfg = self.config()
        amount_paise = int(round(float(amount_inr) * 100))
        if amount_paise <= 0:
            raise RazorpayGatewayError('Refund amount must be greater than zero', status_code=422)

        if cfg['mode'] == 'test_api' and razorpay_payment_id and not razorpay_payment_id.startswith('pay_test_'):
            payload = {
                'amount': amount_paise,
                'speed': 'normal',
                'notes': {'reason': reason[:250], **(notes or {})},
            }
            try:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(
                        f'{RAZORPAY_API_BASE}/payments/{razorpay_payment_id}/refund',
                        auth=(cfg['key_id'], cfg['key_secret']),
                        json=payload,
                    )
            except httpx.HTTPError as exc:
                raise RazorpayGatewayError(f'Unable to reach Razorpay Refund API: {exc}') from exc
            if resp.status_code >= 400:
                detail = resp.json().get('error', {}).get('description') if resp.headers.get('content-type', '').startswith('application/json') else resp.text
                raise RazorpayGatewayError(f'Razorpay refund error: {detail or resp.status_code}', status_code=502)
            return resp.json()

        return {
            'id': f'rfnd_test_{uuid4().hex[:14]}',
            'entity': 'refund',
            'amount': amount_paise,
            'currency': 'INR',
            'payment_id': razorpay_payment_id or f'pay_test_{uuid4().hex[:12]}',
            'status': 'processed',
            'notes': {'reason': reason[:250], **(notes or {})},
        }
