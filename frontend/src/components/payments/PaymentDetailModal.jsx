import { useState } from 'react';
import { Banknote, CheckCircle2, RefreshCw, RotateCcw, ShieldCheck, Webhook } from 'lucide-react';
import Modal from '../ui/Modal';
import StatusBadge from '../ui/StatusBadge';
import { Spinner } from '../ui/misc';
import { fmtDate, fmtINR } from '../../utils/format';
import { api } from '../../api';
import { useToast } from '../../context/ToastContext';

export default function PaymentDetailModal({
  payment,
  canRefund,
  onClose,
  onRefresh,
  onOpenCheckout,
  onOpenRefund,
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [counterMode, setCounterMode] = useState('Cash');

  if (!payment) return null;

  const canRetry = ['Failed', 'Cancelled', 'Pending'].includes(payment.status) && payment.gateway === 'razorpay' && payment.orderStatus !== 'Cancelled';
  const canCollect = payment.status === 'Pending' && ['cod', 'pay_at_restaurant'].includes(payment.payment_channel) && payment.orderStatus !== 'Cancelled';
  const canIssueRefund = canRefund && ['Success', 'Partially Refunded'].includes(payment.status) && payment.refundable_amount > 0;

  const handleCollect = async () => {
    setBusy(true);
    try {
      await api(`/payments/${payment.id}/collect`, {
        method: 'POST',
        body: JSON.stringify({
          paymentSubmethod: payment.payment_method === 'Pay at Restaurant' ? counterMode : undefined,
        }),
      });
      toast.success(`Payment ${payment.id} marked as collected.`);
      await onRefresh();
    } catch (err) {
      toast.error(err.message || 'Could not collect payment');
    } finally {
      setBusy(false);
    }
  };

  const handleRetry = async () => {
    setBusy(true);
    try {
      const res = await api(`/payments/${payment.id}/retry`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      onClose();
      onOpenCheckout({
        payment: res.payment,
        gateway: res.gateway,
        customerName: payment.customerName,
        customerPhone: payment.customerPhone,
      });
    } catch (err) {
      toast.error(err.message || 'Could not initiate payment retry');
    } finally {
      setBusy(false);
    }
  };

  const handleTestWebhook = async (eventType) => {
    setBusy(true);
    try {
      const res = await api('/payments/webhook/test-dispatch', {
        method: 'POST',
        body: JSON.stringify({ event: eventType, paymentId: payment.id }),
      });
      toast.success(`Signed webhook verified (${res.signaturePreview}) · status: ${res.status}`);
      await onRefresh();
    } catch (err) {
      toast.error(err.message || 'Webhook dispatch failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={onClose}
      size="lg"
      title={`Payment ${payment.id}`}
      subtitle={`Order ${payment.order_id} · ${payment.branchName}`}
      footer={
        <>
          {canCollect && (
            <button className="btn-primary" disabled={busy} onClick={handleCollect}>
              {busy ? <Spinner /> : <Banknote size={15} />} Mark Collected
            </button>
          )}
          {canRetry && (
            <button className="btn-primary" disabled={busy} onClick={handleRetry}>
              {busy ? <Spinner /> : <RefreshCw size={15} />} Retry Razorpay Checkout
            </button>
          )}
          {canIssueRefund && (
            <button className="btn-ghost border-red-200 text-red-700 hover:bg-red-50" disabled={busy} onClick={() => onOpenRefund(payment)}>
              <RotateCcw size={15} /> Issue Refund
            </button>
          )}
          <button className="btn-ghost" onClick={onClose}>Close</button>
        </>
      }
    >
      <div className="space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <div>
            <p className="text-xs text-slate-500">Payment Amount</p>
            <p className="text-2xl font-bold text-slate-900">{fmtINR(payment.amount)}</p>
            {payment.refunded_amount > 0 && (
              <p className="mt-0.5 text-xs text-slate-500">
                Refunded: <span className="font-semibold text-red-600">{fmtINR(payment.refunded_amount)}</span> · Remaining: <span className="font-semibold text-brand-700">{fmtINR(payment.refundable_amount)}</span>
              </p>
            )}
          </div>
          <div className="flex flex-col items-end gap-1.5">
            <StatusBadge status={payment.status} />
            <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500">
              <ShieldCheck size={13} className="text-brand-600" />
              {payment.gateway === 'razorpay' ? `Razorpay (${payment.gateway_mode})` : 'Offline Outlet Settlement'}
            </span>
          </div>
        </div>

        <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-3">
          <div><dt className="text-xs text-slate-500">Customer</dt><dd className="font-medium">{payment.customerName} ({payment.customerPhone})</dd></div>
          <div><dt className="text-xs text-slate-500">Customer ID</dt><dd className="font-mono text-xs">{payment.customer_id}</dd></div>
          <div><dt className="text-xs text-slate-500">Branch</dt><dd className="font-medium">{payment.branchName}</dd></div>
          <div><dt className="text-xs text-slate-500">Method</dt><dd className="font-medium">{payment.payment_method} · {payment.payment_submethod}</dd></div>
          <div><dt className="text-xs text-slate-500">Transaction ID</dt><dd className="font-mono text-xs">{payment.transaction_id || 'Pending settlement'}</dd></div>
          <div><dt className="text-xs text-slate-500">Gateway Ref</dt><dd className="font-mono text-xs break-all">{payment.gateway_reference || '—'}</dd></div>
          <div><dt className="text-xs text-slate-500">Gateway Order ID</dt><dd className="font-mono text-xs break-all">{payment.gateway_order_id || '—'}</dd></div>
          <div><dt className="text-xs text-slate-500">Gateway Payment ID</dt><dd className="font-mono text-xs break-all">{payment.gateway_payment_id || '—'}</dd></div>
          <div><dt className="text-xs text-slate-500">Created / Updated</dt><dd className="text-xs text-slate-600">{fmtDate(payment.created_at)}<br />{fmtDate(payment.updated_at)}</dd></div>
        </dl>

        {payment.failure_reason && (
          <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
            <span className="font-semibold">{payment.failure_code || 'FAILURE'}:</span> {payment.failure_reason}
          </div>
        )}

        {canCollect && payment.payment_method === 'Pay at Restaurant' && (
          <div className="rounded-xl border border-brand-200 bg-brand-50/50 p-3.5">
            <p className="text-xs font-semibold text-brand-900">Counter Collection Mode</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {['Cash', 'UPI', 'Card'].map((mode) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setCounterMode(mode)}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium ${counterMode === mode ? 'border-brand-700 bg-brand-700 text-white' : 'border-slate-200 bg-white text-slate-700'}`}
                >
                  {mode}
                </button>
              ))}
            </div>
          </div>
        )}

        {canRefund && payment.gateway === 'razorpay' && ['Pending', 'Failed', 'Cancelled'].includes(payment.status) && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
            <div className="flex items-center gap-2 text-xs text-slate-600">
              <Webhook size={15} className="text-brand-700" />
              <span>Verify signed Razorpay webhook handler on this test payment:</span>
            </div>
            <button type="button" disabled={busy} onClick={() => handleTestWebhook('payment.captured')} className="btn-ghost px-3 py-1.5 text-xs">
              <CheckCircle2 size={14} /> Dispatch Signed Capture Webhook
            </button>
          </div>
        )}

        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">Payment Attempts ({payment.attempts?.length || 0})</h4>
          <div className="overflow-hidden rounded-xl border border-slate-200">
            <table className="w-full text-xs">
              <thead className="bg-slate-50">
                <tr>
                  <th className="th">#</th>
                  <th className="th">Method</th>
                  <th className="th">Gateway Ref</th>
                  <th className="th">Status</th>
                  <th className="th">Time</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(payment.attempts || []).map((a) => (
                  <tr key={a.id}>
                    <td className="td font-semibold">#{a.attempt_number}</td>
                    <td className="td">{a.payment_method} ({a.payment_submethod})</td>
                    <td className="td font-mono text-[11px] text-slate-500">{a.gateway_payment_id || a.gateway_order_id || '—'}</td>
                    <td className="td">
                      <StatusBadge status={a.status} />
                      {a.error_description && <p className="mt-1 text-[11px] text-red-600">{a.error_description}</p>}
                    </td>
                    <td className="td text-slate-500">{fmtDate(a.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {payment.refunds?.length > 0 && (
          <div>
            <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">Refund History ({payment.refunds.length})</h4>
            <div className="overflow-hidden rounded-xl border border-slate-200">
              <table className="w-full text-xs">
                <thead className="bg-slate-50">
                  <tr>
                    <th className="th">Refund ID</th>
                    <th className="th">Type</th>
                    <th className="th">Amount</th>
                    <th className="th">Reason</th>
                    <th className="th">Issued By</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {payment.refunds.map((r) => (
                    <tr key={r.id}>
                      <td className="td font-semibold">{r.id}</td>
                      <td className="td">{r.refund_type}</td>
                      <td className="td font-semibold text-red-700">{fmtINR(r.amount)}</td>
                      <td className="td">{r.reason}</td>
                      <td className="td text-slate-500">{r.initiatedByName || r.initiated_by}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </Modal>
  );
}
