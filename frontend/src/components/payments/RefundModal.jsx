import { useEffect, useState } from 'react';
import Modal from '../ui/Modal';
import { Field, Spinner } from '../ui/misc';
import { api } from '../../api';
import { fmtINR } from '../../utils/format';
import { useToast } from '../../context/ToastContext';

const REASONS = [
  'Customer cancelled order',
  'Menu item unavailable / out of stock',
  'Duplicate charge adjustment',
  'Quality or delivery issue',
  'Other',
];

export default function RefundModal({ open, payment, onClose, onRefunded }) {
  const toast = useToast();
  const [refundType, setRefundType] = useState('Full');
  const [amount, setAmount] = useState('');
  const [reasonChoice, setReasonChoice] = useState(REASONS[0]);
  const [customReason, setCustomReason] = useState('');
  const [notes, setNotes] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const maxRefundable = Number(payment?.refundable_amount ?? 0);

  useEffect(() => {
    if (open && payment) {
      setRefundType('Full');
      setAmount(String(maxRefundable));
      setReasonChoice(REASONS[0]);
      setCustomReason('');
      setNotes('');
      setError('');
      setBusy(false);
    }
  }, [open, payment, maxRefundable]);

  if (!open || !payment) return null;

  const submit = async () => {
    const reqAmount = refundType === 'Full' ? maxRefundable : Number(amount);
    const finalReason = reasonChoice === 'Other' ? customReason.trim() : reasonChoice;
    if (!reqAmount || reqAmount <= 0) {
      setError('Enter a valid refund amount greater than zero.');
      return;
    }
    if (reqAmount > maxRefundable) {
      setError(`Refund cannot exceed remaining balance of ${fmtINR(maxRefundable)}.`);
      return;
    }
    if (finalReason.length < 3) {
      setError('Provide a refund reason (at least 3 characters).');
      return;
    }

    setBusy(true);
    setError('');
    try {
      const res = await api(`/payments/${payment.id}/refund`, {
        method: 'POST',
        body: JSON.stringify({
          amount: reqAmount,
          reason: finalReason,
          notes: notes.trim(),
          idempotencyKey: `ref-${payment.id}-${reqAmount}-${Date.now()}`,
        }),
      });
      toast.success(`Refund ${res.refund.id} processed (${fmtINR(res.refund.amount)}).`);
      await onRefunded?.(res);
      onClose();
    } catch (err) {
      setError(err.message || 'Refund failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={busy ? () => {} : onClose}
      size="sm"
      title={`Issue Refund · ${payment.id}`}
      subtitle={`Order ${payment.order_id} · Max refundable ${fmtINR(maxRefundable)}`}
      footer={
        <>
          <button className="btn-ghost" disabled={busy} onClick={onClose}>Cancel</button>
          <button className="btn-danger" disabled={busy} onClick={submit}>
            {busy && <Spinner />} Confirm Refund
          </button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-2">
          {['Full', 'Partial'].map((type) => (
            <button
              key={type}
              type="button"
              onClick={() => {
                setRefundType(type);
                setAmount(type === 'Full' ? String(maxRefundable) : '');
              }}
              className={`rounded-xl border px-3 py-2.5 text-sm font-semibold transition ${
                refundType === type
                  ? 'border-brand-600 bg-brand-50 text-brand-800 ring-1 ring-brand-500'
                  : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
              }`}
            >
              {type} Refund
            </button>
          ))}
        </div>

        <Field label={`Refund amount (₹) · Max ${fmtINR(maxRefundable)}`}>
          <input
            className="input"
            type="number"
            min="1"
            max={maxRefundable}
            step="0.01"
            disabled={refundType === 'Full'}
            value={refundType === 'Full' ? maxRefundable : amount}
            onChange={(e) => setAmount(e.target.value)}
          />
        </Field>

        <Field label="Refund reason *">
          <select className="input" value={reasonChoice} onChange={(e) => setReasonChoice(e.target.value)}>
            {REASONS.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        </Field>

        {reasonChoice === 'Other' && (
          <Field label="Specify reason *">
            <input
              className="input"
              placeholder="Enter refund reason"
              value={customReason}
              onChange={(e) => setCustomReason(e.target.value)}
            />
          </Field>
        )}

        <Field label="Internal notes (optional)">
          <textarea
            className="input min-h-20"
            placeholder="Audit note or customer reference"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
          />
        </Field>

        {error && <p className="rounded-lg bg-red-50 px-3 py-2 text-xs font-medium text-red-700">{error}</p>}
      </div>
    </Modal>
  );
}
