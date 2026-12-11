import { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, CreditCard, RefreshCw, ShieldCheck, Smartphone, Landmark, XCircle } from 'lucide-react';
import Modal from '../ui/Modal';
import { Spinner } from '../ui/misc';
import { api } from '../../api';
import { fmtINR } from '../../utils/format';
import { useToast } from '../../context/ToastContext';

const FAILURE_REASONS = [
  { code: 'UPI_COLLECT_EXPIRED', label: 'UPI approval timed out on customer device' },
  { code: 'CARD_DECLINED', label: 'Card declined by issuing bank (insufficient funds)' },
  { code: 'NETBANKING_CANCELLED', label: 'Bank authentication cancelled or session expired' },
  { code: 'GATEWAY_ERROR', label: 'Temporary gateway communication failure' },
];

function loadRazorpayScript() {
  return new Promise((resolve) => {
    if (window.Razorpay) {
      resolve(true);
      return;
    }
    const existing = document.querySelector('script[src="https://checkout.razorpay.com/v1/checkout.js"]');
    if (existing) {
      existing.addEventListener('load', () => resolve(Boolean(window.Razorpay)));
      existing.addEventListener('error', () => resolve(false));
      return;
    }
    const script = document.createElement('script');
    script.src = 'https://checkout.razorpay.com/v1/checkout.js';
    script.async = true;
    script.onload = () => resolve(Boolean(window.Razorpay));
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}

export default function RazorpayCheckoutModal({
  open,
  session,
  onClose,
  onCompleted,
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState('checkout'); // checkout | failed | cancelled | verified
  const [errorMsg, setErrorMsg] = useState('');
  const [failIdx, setFailIdx] = useState(0);
  const [activeSession, setActiveSession] = useState(session);

  useEffect(() => {
    setActiveSession(session);
    setPhase('checkout');
    setErrorMsg('');
    setBusy(false);
  }, [session, open]);

  const payment = activeSession?.payment;
  const gateway = activeSession?.gateway;

  useEffect(() => {
    if (!open || !payment || !gateway || gateway.mode !== 'test_api' || phase !== 'checkout') return;
    let cancelled = false;
    (async () => {
      const ok = await loadRazorpayScript();
      if (!ok || cancelled) {
        if (!cancelled) setErrorMsg('Could not load Razorpay Checkout script; using Test Sandbox controls.');
        return;
      }
      const options = {
        key: gateway.keyId,
        amount: Math.round(Number(payment.amount) * 100),
        currency: payment.currency || 'INR',
        name: 'FoodOps',
        description: `Order ${payment.order_id} · ${payment.payment_method} (${payment.payment_submethod})`,
        order_id: payment.gateway_order_id,
        prefill: {
          name: activeSession.customerName || '',
          contact: activeSession.customerPhone || '',
        },
        theme: { color: '#244f37' },
        handler: async (response) => {
          try {
            setBusy(true);
            const verified = await api('/payments/verify', {
              method: 'POST',
              body: JSON.stringify({
                paymentId: payment.id,
                razorpayOrderId: response.razorpay_order_id,
                razorpayPaymentId: response.razorpay_payment_id,
                razorpaySignature: response.razorpay_signature,
              }),
            });
            setPhase('verified');
            toast.success(`Payment ${verified.payment.id} verified and completed.`);
            onCompleted?.(verified.payment);
          } catch (err) {
            setPhase('failed');
            setErrorMsg(err.message || 'Signature verification failed');
            toast.error(err.message || 'Payment verification failed');
            onCompleted?.();
          } finally {
            setBusy(false);
          }
        },
        modal: {
          ondismiss: async () => {
            try {
              await api(`/payments/${payment.id}/cancel`, {
                method: 'POST',
                body: JSON.stringify({ reason: 'Razorpay checkout dismissed by user' }),
              });
              setPhase('cancelled');
              onCompleted?.();
            } catch {
              /* Ignore cancel logging error */
            }
          },
        },
      };
      const rzp = new window.Razorpay(options);
      rzp.on('payment.failed', async (resp) => {
        const err = resp?.error || {};
        try {
          await api(`/payments/${payment.id}/fail`, {
            method: 'POST',
            body: JSON.stringify({
              failureCode: err.code || 'RAZORPAY_FAILED',
              failureReason: err.description || 'Payment failed in Razorpay checkout',
              gatewayPaymentId: err.metadata?.payment_id || null,
            }),
          });
        } catch {
          /* Ignore */
        }
        setPhase('failed');
        setErrorMsg(err.description || 'Payment failed in Razorpay checkout.');
        onCompleted?.();
      });
      rzp.open();
    })();
    return () => {
      cancelled = true;
    };
  }, [open, payment?.id, payment?.gateway_order_id, gateway?.mode, phase]); // eslint-disable-line

  if (!open || !payment) return null;

  const Icon = payment.payment_method === 'UPI' ? Smartphone : payment.payment_method === 'Net Banking' ? Landmark : CreditCard;

  const approveSandbox = async () => {
    setBusy(true);
    setErrorMsg('');
    try {
      const fakeGatewayPaymentId = `pay_test_${Math.random().toString(36).slice(2, 14)}`;
      const res = await api('/payments/verify', {
        method: 'POST',
        body: JSON.stringify({
          paymentId: payment.id,
          razorpayOrderId: payment.gateway_order_id,
          razorpayPaymentId: fakeGatewayPaymentId,
          testSandboxApprove: true,
        }),
      });
      setPhase('verified');
      toast.success(`Payment ${res.payment.id} verified via Razorpay Test Mode.`);
      onCompleted?.(res.payment);
    } catch (err) {
      setPhase('failed');
      setErrorMsg(err.message || 'Verification failed');
      toast.error(err.message || 'Verification failed');
    } finally {
      setBusy(false);
    }
  };

  const simulateFailure = async () => {
    const chosen = FAILURE_REASONS[failIdx] || FAILURE_REASONS[0];
    setBusy(true);
    try {
      await api(`/payments/${payment.id}/fail`, {
        method: 'POST',
        body: JSON.stringify({
          failureCode: chosen.code,
          failureReason: chosen.label,
          gatewayPaymentId: `pay_fail_${Math.random().toString(36).slice(2, 12)}`,
        }),
      });
      setPhase('failed');
      setErrorMsg(chosen.label);
      toast.error(`Payment failed: ${chosen.label}`);
      onCompleted?.();
    } catch (err) {
      toast.error(err.message || 'Could not record payment failure');
    } finally {
      setBusy(false);
    }
  };

  const cancelCheckout = async () => {
    setBusy(true);
    try {
      await api(`/payments/${payment.id}/cancel`, {
        method: 'POST',
        body: JSON.stringify({ reason: 'Customer cancelled checkout window' }),
      });
      setPhase('cancelled');
      toast.info('Payment cancelled. You can retry anytime from Orders or Payments.');
      onCompleted?.();
    } catch (err) {
      toast.error(err.message || 'Could not cancel payment');
    } finally {
      setBusy(false);
    }
  };

  const retryNow = async () => {
    setBusy(true);
    setErrorMsg('');
    try {
      const res = await api(`/payments/${payment.id}/retry`, {
        method: 'POST',
        body: JSON.stringify({
          paymentMethod: payment.payment_method,
          paymentSubmethod: payment.payment_submethod,
        }),
      });
      setActiveSession((prev) => ({ ...prev, payment: res.payment, gateway: res.gateway }));
      setPhase('checkout');
      toast.info('New Razorpay test order created for retry.');
      onCompleted?.();
    } catch (err) {
      toast.error(err.message || 'Could not retry payment');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={busy ? () => {} : onClose}
      size="sm"
      title="Razorpay Secure Checkout"
      subtitle={gateway?.label || 'Razorpay Test Mode'}
      footer={
        phase === 'verified' ? (
          <button className="btn-primary" onClick={onClose}>Done</button>
        ) : phase === 'failed' || phase === 'cancelled' ? (
          <>
            <button className="btn-ghost" disabled={busy} onClick={onClose}>Close</button>
            <button className="btn-primary" disabled={busy} onClick={retryNow}>
              {busy ? <Spinner /> : <RefreshCw size={15} />} Retry Payment
            </button>
          </>
        ) : (
          <>
            <button className="btn-ghost" disabled={busy} onClick={cancelCheckout}>Cancel</button>
            <button className="btn-primary" disabled={busy} onClick={approveSandbox}>
              {busy && <Spinner />} Pay {fmtINR(payment.amount)}
            </button>
          </>
        )
      }
    >
      <div className="space-y-4">
        <div className="flex items-center justify-between rounded-xl bg-ink-900 p-4 text-white">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/10">
              <Icon size={20} />
            </div>
            <div>
              <p className="text-xs uppercase tracking-wider text-brand-200">Test Mode · {payment.payment_method}</p>
              <p className="text-sm font-semibold">{payment.payment_submethod || payment.payment_method}</p>
            </div>
          </div>
          <div className="text-right">
            <p className="text-xs text-slate-300">Payable</p>
            <p className="text-lg font-bold">{fmtINR(payment.amount)}</p>
          </div>
        </div>

        <dl className="grid grid-cols-2 gap-2 rounded-xl border border-slate-200 bg-slate-50/70 p-3 text-xs">
          <div>
            <dt className="text-slate-500">Order ID</dt>
            <dd className="font-semibold text-slate-900">{payment.order_id}</dd>
          </div>
          <div>
            <dt className="text-slate-500">Payment ID</dt>
            <dd className="font-semibold text-slate-900">{payment.id}</dd>
          </div>
          <div className="col-span-2">
            <dt className="text-slate-500">Razorpay Order Reference</dt>
            <dd className="font-mono text-[11px] text-slate-700">{payment.gateway_order_id || 'Offline / Pending'}</dd>
          </div>
        </dl>

        {phase === 'verified' && (
          <div className="flex items-start gap-3 rounded-xl border border-emerald-200 bg-emerald-50 p-3.5 text-sm text-emerald-900">
            <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-emerald-600" />
            <div>
              <p className="font-semibold">Payment Verified & Recorded</p>
              <p className="mt-0.5 text-xs text-emerald-700">Server-side HMAC-SHA256 signature verification succeeded. No duplicate payments allowed.</p>
            </div>
          </div>
        )}

        {phase === 'failed' && (
          <div className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-3.5 text-sm text-red-900">
            <AlertCircle size={18} className="mt-0.5 shrink-0 text-red-600" />
            <div>
              <p className="font-semibold">Payment Failed</p>
              <p className="mt-0.5 text-xs text-red-700">{errorMsg || 'The payment attempt could not be completed. Click Retry Payment to generate a fresh attempt.'}</p>
            </div>
          </div>
        )}

        {phase === 'cancelled' && (
          <div className="flex items-start gap-3 rounded-xl border border-amber-200 bg-amber-50 p-3.5 text-sm text-amber-900">
            <XCircle size={18} className="mt-0.5 shrink-0 text-amber-600" />
            <div>
              <p className="font-semibold">Checkout Cancelled</p>
              <p className="mt-0.5 text-xs text-amber-700">This payment attempt was cancelled and logged. You can retry whenever ready.</p>
            </div>
          </div>
        )}

        {phase === 'checkout' && (
          <>
            <div className="flex items-start gap-2.5 rounded-xl border border-brand-200 bg-brand-50/60 p-3 text-xs text-brand-900">
              <ShieldCheck size={16} className="mt-0.5 shrink-0 text-brand-700" />
              <div>
                <p className="font-semibold">Encrypted Razorpay Test Mode</p>
                <p className="mt-0.5 text-brand-700">
                  Card numbers, CVVs and UPI PINs are never stored by FranchiseFoodOps. Signature verification runs on the server.
                </p>
              </div>
            </div>

            <div className="rounded-xl border border-slate-200 p-3">
              <p className="text-xs font-semibold text-slate-700">Test Failure Simulation (Optional)</p>
              <div className="mt-2 flex flex-col gap-2 sm:flex-row">
                <select
                  aria-label="Failure reason"
                  className="input flex-1 py-2 text-xs"
                  value={failIdx}
                  onChange={(e) => setFailIdx(Number(e.target.value))}
                >
                  {FAILURE_REASONS.map((r, i) => (
                    <option key={r.code} value={i}>{r.label}</option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={busy}
                  onClick={simulateFailure}
                  className="btn-ghost shrink-0 border-red-200 px-3 py-2 text-xs text-red-700 hover:bg-red-50"
                >
                  Simulate Failure
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
