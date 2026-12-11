import { useCallback, useEffect, useState } from 'react';
import { Activity, AlertTriangle, Bot, RefreshCw, ShieldAlert } from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { api } from '../api';
import { useToast } from '../context/ToastContext';
import Modal from '../components/ui/Modal';
import { PageHeader, EmptyState, Field } from '../components/ui/misc';

const tone = { critical: 'border-red-200 bg-red-50 text-red-800', warning: 'border-amber-200 bg-amber-50 text-amber-900', info: 'border-brand-200 bg-brand-50 text-brand-900' };
const icon = { critical: ShieldAlert, warning: AlertTriangle, info: Activity };

export default function Monitoring() {
  const [signals, setSignals] = useState([]);
  const [generatedAt, setGeneratedAt] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [purchaseTarget, setPurchaseTarget] = useState(null);
  const [suppliers, setSuppliers] = useState([]);
  const [supplierId, setSupplierId] = useState('');
  const [unitCost, setUnitCost] = useState('');
  const toast = useToast();
  const navigate = useNavigate();
  const load = useCallback(async () => {
    setBusy(true); setError('');
    try { const result = await api('/monitoring/recommendations'); setSignals(result.signals || []); setGeneratedAt(result.generatedAt || ''); }
    catch (e) { setError(e.message || 'Could not load monitoring signals.'); }
    finally { setBusy(false); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const preparePurchase = async (signal) => {
    try {
      const available = (await api('/suppliers')).filter((supplier) => supplier.branchId === signal.branchId);
      if (!available.length) { toast.info('Add a supplier for this outlet before drafting a purchase.'); navigate('/supply'); return; }
      setSuppliers(available); setSupplierId(available[0].id); setUnitCost(''); setPurchaseTarget(signal);
    } catch (e) { toast.error(e.message || 'Could not load suppliers.'); }
  };
  const createPurchase = async () => {
    if (!purchaseTarget || !supplierId || Number(unitCost) < 0) return;
    setBusy(true);
    try {
      await api('/purchases', { method: 'POST', body: JSON.stringify({ supplierId, branchId: purchaseTarget.branchId, lines: [{ inventoryId: purchaseTarget.action.inventoryId, quantity: purchaseTarget.action.suggestedQuantity, unitCost: Number(unitCost) }] }) });
      toast.success('Purchase draft created. Review it before receiving stock.'); setPurchaseTarget(null); navigate('/supply?tab=purchases');
    } catch (e) { toast.error(e.message || 'Could not create purchase draft.'); }
    finally { setBusy(false); }
  };
  return <>
    <PageHeader title="Agentic Franchise Operations" subtitle="Demand planning and early warnings for your permitted outlets" actions={<button className="btn-ghost" onClick={load} disabled={busy}><RefreshCw size={15} className={busy ? 'animate-spin' : ''} /> Refresh signals</button>} />
    <div className="mb-5 flex items-start gap-3 rounded-xl border border-brand-200 bg-brand-50/70 p-4 text-brand-950"><Bot size={20} className="mt-0.5 shrink-0" /><div><p className="text-sm font-semibold">Demand Planning Agent · rules-based</p><p className="mt-1 text-xs leading-5">It estimates next-week ingredient demand from the last 28 days of saved orders and branch recipes, then compares the estimate with live stock. It also flags low stock, sales drops and poor feedback. Recommendations support review; they do not place orders or change operations automatically. No external language model is connected.</p></div></div>
    {error && <div role="alert" className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</div>}
    <div className="mb-4 flex items-center justify-between text-xs text-slate-500"><span>{signals.length} current signal{signals.length === 1 ? '' : 's'}</span><span>{generatedAt ? `Updated ${new Date(generatedAt).toLocaleString()}` : ''}</span></div>
    {signals.length ? <><h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-slate-500">Agent recommendations and operational signals</h2><div className="space-y-3">{signals.map((signal) => { const Icon = icon[signal.severity] || Activity; return <article key={signal.id} className="card p-4 sm:p-5"><div className="flex flex-wrap items-start justify-between gap-3"><div className="flex min-w-0 items-start gap-3"><span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border ${tone[signal.severity] || tone.info}`}><Icon size={17} /></span><div><div className="flex flex-wrap items-center gap-2"><h2 className="font-semibold text-slate-900">{signal.title}</h2><span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">{signal.type}</span></div><p className="mt-1 text-xs text-slate-500">{signal.branch}</p><p className="mt-3 text-sm text-slate-700">{signal.evidence}</p><p className="mt-2 text-sm font-medium text-brand-800">Recommended review: {signal.recommendation}</p></div></div>{signal.action?.type === 'reorder' ? <button className="btn-primary shrink-0 text-xs" onClick={() => preparePurchase(signal)}>Draft purchase</button> : <Link className="btn-ghost shrink-0 text-xs" to={signal.action?.type === 'expiry' ? '/expiry' : signal.type === 'Customer feedback' ? '/supply?tab=feedback' : '/analytics'}>{signal.action?.type === 'expiry' ? 'Review expiry' : 'Review records'}</Link>}</div></article>; })}</div></> : !error ? <div className="card"><EmptyState title={busy ? 'Checking operational signals…' : 'No signals need review'} text="The demand planner checks recipe-linked sales from the last 28 days alongside current stock. The monitor also checks feedback and recent sales comparisons." /></div> : null}
    <Modal open={!!purchaseTarget} onClose={() => setPurchaseTarget(null)} title="Prepare a purchase draft" subtitle={`${purchaseTarget?.title} · suggested quantity ${purchaseTarget?.action?.suggestedQuantity}`} footer={<><button className="btn-ghost" onClick={() => setPurchaseTarget(null)}>Cancel</button><button className="btn-primary" disabled={busy || !supplierId || unitCost === ''} onClick={createPurchase}>{busy ? 'Creating…' : 'Create draft'}</button></>}>
      {purchaseTarget && <div className="grid gap-4 sm:grid-cols-2"><Field label="Supplier"><select className="input" value={supplierId} onChange={(e) => setSupplierId(e.target.value)}>{suppliers.map((supplier) => <option key={supplier.id} value={supplier.id}>{supplier.name}</option>)}</select></Field><Field label="Estimated unit cost (₹)"><input className="input" type="number" min="0" step="0.01" value={unitCost} onChange={(e) => setUnitCost(e.target.value)} /></Field><p className="text-xs text-slate-500 sm:col-span-2">This creates a draft purchase for review. It does not send an order to the supplier or change stock until you receive it.</p></div>}
    </Modal>
  </>;
}
