import { useEffect, useMemo, useState } from 'react';
import { Banknote, Building2, CreditCard, Landmark, Minus, Plus, Smartphone, Trash2 } from 'lucide-react';
import Modal from '../ui/Modal';
import { Field, Spinner } from '../ui/misc';
import { useData } from '../../context/DataContext';
import { useScope } from '../../hooks';
import { TAX_RATE, calcTotals, fmtINR } from '../../utils/format';
import { PAYMENT_METHOD_OPTIONS, isOnlineGatewayPayment } from '../../data/payments';

const METHOD_ICONS = {
  UPI: Smartphone,
  Card: CreditCard,
  'Net Banking': Landmark,
  'Cash on Delivery': Banknote,
  'Pay at Restaurant': Building2,
};

const EMPTY = {
  customer: '',
  phone: '',
  branchId: '',
  type: 'Dine-in',
  payment: 'UPI',
  paymentSubmethod: 'Google Pay',
  collectImmediately: false,
  lines: [],
};

export default function OrderFormModal({ open, onClose, onSave }) {
  const { menu } = useData();
  const { scopeBranches } = useScope();
  const branches = scopeBranches.filter((b) => b.status === 'Active');
  const [f, setF] = useState(EMPTY);
  const [er, setEr] = useState({});
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (open) {
      setF({
        ...EMPTY,
        branchId: branches[0]?.id || '',
        lines: [{ itemId: '', qty: 1 }],
      });
      setEr({});
      setSaving(false);
    }
  }, [open]); // eslint-disable-line

  const selectedMethodMeta = PAYMENT_METHOD_OPTIONS.find((m) => m.key === f.payment) || PAYMENT_METHOD_OPTIONS[0];
  const options = useMemo(() => menu.filter((m) => m.available && m.branches.includes(f.branchId)), [menu, f.branchId]);
  const resolved = f.lines
    .filter((l) => l.itemId)
    .map((l) => {
      const m = menu.find((x) => x.id === l.itemId);
      return m ? { itemId: m.id, name: m.name, price: m.price, qty: l.qty } : null;
    })
    .filter(Boolean);
  const totals = calcTotals(resolved);
  const setLine = (i, patch) => setF({ ...f, lines: f.lines.map((l, j) => (j === i ? { ...l, ...patch } : l)) });

  const selectMethod = (key) => {
    const meta = PAYMENT_METHOD_OPTIONS.find((m) => m.key === key) || PAYMENT_METHOD_OPTIONS[0];
    setF((prev) => ({
      ...prev,
      payment: key,
      paymentSubmethod: meta.submethods[0],
      collectImmediately: key === 'Pay at Restaurant' ? prev.collectImmediately : false,
    }));
  };

  const submit = async () => {
    const e = {};
    if (!f.customer.trim()) e.customer = 'Customer name is required';
    if (!/^\d{10}$/.test(f.phone)) e.phone = 'Enter a 10-digit phone number';
    if (!f.branchId) e.branchId = 'Select a branch';
    if (resolved.length === 0) e.lines = 'Add at least one food item';
    setEr(e);
    if (Object.keys(e).length) return;
    setSaving(true);
    try {
      await onSave({
        customer: f.customer.trim(),
        phone: f.phone,
        branchId: f.branchId,
        type: f.type,
        payment: f.payment,
        paymentSubmethod: f.paymentSubmethod,
        collectImmediately: f.payment === 'Pay at Restaurant' && f.paymentSubmethod === 'Cash' ? f.collectImmediately : false,
        lines: resolved,
      });
    } finally {
      setSaving(false);
    }
  };

  const onlineGateway = isOnlineGatewayPayment(f.payment, f.paymentSubmethod);

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title="Create new order & checkout"
      subtitle="Order ID and payment record are created automatically"
      footer={
        <>
          <button className="btn-ghost" disabled={saving} onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={saving} onClick={submit}>
            {saving && <Spinner />}
            {onlineGateway ? `Proceed to Pay · ${fmtINR(totals.total)}` : `Place order · ${fmtINR(totals.total)}`}
          </button>
        </>
      }
    >
      <div className="grid gap-6 lg:grid-cols-5">
        <div className="space-y-4 lg:col-span-3">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Customer name *" error={er.customer}>
              <input className="input" value={f.customer} onChange={(e) => setF({ ...f, customer: e.target.value })} placeholder="Customer full name" />
            </Field>
            <Field label="Phone *" error={er.phone}>
              <input className="input" inputMode="numeric" maxLength={10} value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value.replace(/\D/g, '') })} placeholder="10-digit mobile" />
            </Field>
            <Field label="Branch *" error={er.branchId}>
              <select className="input" value={f.branchId} onChange={(e) => setF({ ...f, branchId: e.target.value, lines: [{ itemId: '', qty: 1 }] })}>
                {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
            <Field label="Order type">
              <select
                className="input"
                value={f.type}
                onChange={(e) => {
                  const nextType = e.target.value;
                  setF((prev) => ({
                    ...prev,
                    type: nextType,
                    ...(nextType === 'Delivery' && prev.payment === 'Pay at Restaurant'
                      ? { payment: 'Cash on Delivery', paymentSubmethod: 'Cash on Delivery' }
                      : {}),
                  }));
                }}
              >
                {['Dine-in', 'Takeaway', 'Delivery'].map((t) => <option key={t}>{t}</option>)}
              </select>
            </Field>
          </div>

          <div>
            <div className="mb-2 flex items-center justify-between">
              <p className="label !mb-0">Food items *</p>
              <button type="button" className="flex items-center gap-1 text-xs font-semibold text-brand-600" onClick={() => setF({ ...f, lines: [...f.lines, { itemId: '', qty: 1 }] })}>
                <Plus size={14} /> Add item
              </button>
            </div>
            <div className="space-y-2">
              {f.lines.map((l, i) => (
                <div key={i} className="flex items-center gap-2">
                  <select className="input flex-1" value={l.itemId} onChange={(e) => setLine(i, { itemId: e.target.value })}>
                    <option value="">Select item…</option>
                    {options.map((m) => <option key={m.id} value={m.id}>{m.emoji} {m.name} — {fmtINR(m.price)}</option>)}
                  </select>
                  <div className="flex items-center rounded-lg border border-slate-200">
                    <button type="button" className="icon-btn" onClick={() => setLine(i, { qty: Math.max(1, l.qty - 1) })}><Minus size={14} /></button>
                    <span className="w-7 text-center text-sm font-semibold">{l.qty}</span>
                    <button type="button" className="icon-btn" onClick={() => setLine(i, { qty: Math.min(20, l.qty + 1) })}><Plus size={14} /></button>
                  </div>
                  <button type="button" className="icon-btn hover:!text-red-600" disabled={f.lines.length === 1} onClick={() => setF({ ...f, lines: f.lines.filter((_, j) => j !== i) })}><Trash2 size={15} /></button>
                </div>
              ))}
            </div>
            {er.lines && <p className="mt-1 text-xs text-red-600">{er.lines}</p>}
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5">
            <p className="label mb-2">Payment method *</p>
            <div className="grid gap-2 sm:grid-cols-2">
              {PAYMENT_METHOD_OPTIONS.map((m) => {
                const MIcon = METHOD_ICONS[m.key] || CreditCard;
                const active = f.payment === m.key;
                return (
                  <button
                    key={m.key}
                    type="button"
                    onClick={() => selectMethod(m.key)}
                    className={`flex items-start gap-2.5 rounded-xl border p-2.5 text-left transition ${
                      active ? 'border-brand-600 bg-brand-50/70 ring-1 ring-brand-500' : 'border-slate-200 bg-white hover:border-slate-300'
                    }`}
                  >
                    <span className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${active ? 'bg-brand-700 text-white' : 'bg-slate-100 text-slate-600'}`}>
                      <MIcon size={15} />
                    </span>
                    <span className="min-w-0">
                      <span className="block text-xs font-semibold text-slate-900">{m.label}</span>
                      <span className="block text-[11px] text-slate-500">{m.description}</span>
                    </span>
                  </button>
                );
              })}
            </div>

            {selectedMethodMeta.submethods.length > 1 && (
              <div className="mt-3 border-t border-slate-200 pt-3">
                <p className="mb-1.5 text-xs font-semibold text-slate-600">
                  {f.payment === 'UPI' ? 'Select UPI app' : f.payment === 'Card' ? 'Select card network' : f.payment === 'Net Banking' ? 'Select bank' : 'Counter settlement mode'}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {selectedMethodMeta.submethods.map((sub) => (
                    <button
                      key={sub}
                      type="button"
                      onClick={() => setF({ ...f, paymentSubmethod: sub })}
                      className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                        f.paymentSubmethod === sub
                          ? 'border-brand-600 bg-brand-700 text-white'
                          : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                      }`}
                    >
                      {sub}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {f.payment === 'Pay at Restaurant' && f.paymentSubmethod === 'Cash' && (
              <label className="mt-3 flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700">
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-brand-700"
                  checked={f.collectImmediately}
                  onChange={(e) => setF({ ...f, collectImmediately: e.target.checked })}
                />
                Mark counter cash as collected immediately
              </label>
            )}
          </div>
        </div>

        <div className="h-fit rounded-xl bg-slate-50 p-4 lg:col-span-2">
          <h4 className="text-sm font-semibold">Order summary</h4>
          <ul className="mt-3 space-y-2 text-sm">
            {resolved.length === 0 && <li className="text-slate-400">No items added yet.</li>}
            {resolved.map((l) => (
              <li key={l.itemId} className="flex justify-between gap-2">
                <span className="text-slate-600">{l.qty}× {l.name}</span>
                <span className="font-medium">{fmtINR(l.qty * l.price)}</span>
              </li>
            ))}
          </ul>
          <div className="mt-4 space-y-1.5 border-t border-dashed border-slate-300 pt-3 text-sm">
            <p className="flex justify-between text-slate-600"><span>Subtotal</span><span>{fmtINR(totals.subtotal)}</span></p>
            <p className="flex justify-between text-slate-600"><span>GST ({TAX_RATE * 100}%)</span><span>{fmtINR(totals.tax)}</span></p>
            <p className="flex justify-between border-t border-slate-200 pt-2 text-base font-bold"><span>Total</span><span className="text-brand-700">{fmtINR(totals.total)}</span></p>
          </div>
          <div className="mt-4 rounded-lg border border-brand-200 bg-brand-50/60 p-3 text-xs text-brand-900">
            <p className="font-semibold">Selected Checkout</p>
            <p className="mt-0.5">{f.payment} · {f.paymentSubmethod}</p>
            <p className="mt-1 text-[11px] text-brand-700">
              {onlineGateway ? 'Opens Razorpay Test Checkout after order placement.' : 'Saved as Pending until cash is collected.'}
            </p>
          </div>
        </div>
      </div>
    </Modal>
  );
}
