import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  ArrowRight,
  CheckCircle2,
  Clock,
  Eye,
  PackageCheck,
  Plus,
  Search,
  Send,
  Truck,
  XCircle,
} from 'lucide-react';
import { api } from '../../api';
import { useData } from '../../context/DataContext';
import { useToast } from '../../context/ToastContext';
import { usePagination, useScope } from '../../hooks';
import { fmtDate } from '../../utils/format';
import StatCard from '../ui/StatCard';
import StatusBadge from '../ui/StatusBadge';
import Pagination from '../ui/Pagination';
import Modal from '../ui/Modal';
import { CardSkeleton, EmptyState, Field, Spinner, TableSkeleton } from '../ui/misc';

const TRANSFER_STATUSES = [
  'Pending',
  'Approved',
  'Rejected',
  'Dispatched',
  'Partially Received',
  'Received',
  'Cancelled',
];

const TRANSFER_REASONS = [
  'Low stock replenishment',
  'Urgent kitchen demand',
  'Surplus stock balancing',
  'Event / catering surge',
  'Other',
];

export default function StockTransfersPanel({ openNewSignal = 0 }) {
  const { refresh: refreshGlobal } = useData();
  const { scopeBranches } = useScope();
  const toast = useToast();
  const [searchParams, setSearchParams] = useSearchParams();

  const [loading, setLoading] = useState(true);
  const [overview, setOverview] = useState(null);
  const [transfers, setTransfers] = useState([]);
  const [options, setOptions] = useState({ branches: [], authorizedBranchIds: [], inventory: [] });

  // Filters
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('All');
  const [branchFilter, setBranchFilter] = useState('All');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');

  // Create request modal
  const [createOpen, setCreateOpen] = useState(false);
  const [reqForm, setReqForm] = useState({
    sourceBranchId: '',
    destinationBranchId: '',
    sourceInventoryId: '',
    quantity: '',
    reasonChoice: TRANSFER_REASONS[0],
    customReason: '',
    remarks: '',
  });
  const [ingQuery, setIngQuery] = useState('');
  const [busy, setBusy] = useState(false);

  // Detail & action modals
  const [detail, setDetail] = useState(null);
  const [actionMode, setActionMode] = useState(''); // '' | 'reject' | 'dispatch' | 'receive'
  const [rejectReason, setRejectReason] = useState('');
  const [dispatchForm, setDispatchForm] = useState({ vehicleRef: '', dispatchNote: '' });
  const [receiveForm, setReceiveForm] = useState({ receivedQty: '', discrepancyQty: '0', discrepancyReason: '', note: '' });

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams();
      if (search.trim()) qs.set('search', search.trim());
      if (statusFilter !== 'All') qs.set('status', statusFilter);
      if (branchFilter !== 'All') qs.set('branchId', branchFilter);
      if (dateFrom) qs.set('dateFrom', dateFrom);
      if (dateTo) qs.set('dateTo', dateTo);

      const [ov, list, opts] = await Promise.all([
        api(`/transfers/overview?branchId=${encodeURIComponent(branchFilter)}`),
        api(`/transfers?${qs.toString()}`),
        api('/transfers/options'),
      ]);
      setOverview(ov);
      setTransfers(list);
      setOptions(opts);
    } catch (err) {
      toast.error(err.message || 'Could not load stock transfers');
    } finally {
      setLoading(false);
    }
  }, [search, statusFilter, branchFilter, dateFrom, dateTo]); // eslint-disable-line

  useEffect(() => {
    loadData();
  }, [loadData]);

  const openCreateModal = useCallback(() => {
    const active = options.branches || [];
    const authIds = options.authorizedBranchIds || [];
    const defaultSrc = active.find((b) => authIds.includes(b.id) && options.inventory.some((i) => i.branchId === b.id))?.id
      || active.find((b) => options.inventory.some((i) => i.branchId === b.id))?.id
      || active[0]?.id
      || '';
    const defaultDst = active.find((b) => b.id !== defaultSrc && authIds.includes(b.id))?.id
      || active.find((b) => b.id !== defaultSrc)?.id
      || '';
    const firstInv = options.inventory.find((i) => i.branchId === defaultSrc);
    setReqForm({
      sourceBranchId: defaultSrc,
      destinationBranchId: defaultDst,
      sourceInventoryId: firstInv?.id || '',
      quantity: '',
      reasonChoice: TRANSFER_REASONS[0],
      customReason: '',
      remarks: '',
    });
    setIngQuery('');
    setCreateOpen(true);
  }, [options]);

  useEffect(() => {
    if (openNewSignal > 0) openCreateModal();
  }, [openNewSignal]); // eslint-disable-line

  const sourceInventoryList = useMemo(() => {
    const q = ingQuery.trim().toLowerCase();
    return options.inventory.filter(
      (i) => i.branchId === reqForm.sourceBranchId && (!q || `${i.name} ${i.category} ${i.unit}`.toLowerCase().includes(q)),
    );
  }, [options.inventory, reqForm.sourceBranchId, ingQuery]);

  const selectedSourceItem = useMemo(
    () => options.inventory.find((i) => i.id === reqForm.sourceInventoryId) || null,
    [options.inventory, reqForm.sourceInventoryId],
  );

  const syncAll = async (openTransferId = null) => {
    await Promise.all([loadData(), refreshGlobal()]);
    if (openTransferId) {
      try {
        setDetail(await api(`/transfers/${openTransferId}`));
      } catch {
        setDetail(null);
      }
    }
  };

  const submitRequest = async () => {
    const reason = reqForm.reasonChoice === 'Other' ? reqForm.customReason.trim() : reqForm.reasonChoice;
    const qty = Number(reqForm.quantity);
    if (!reqForm.sourceBranchId || !reqForm.destinationBranchId || reqForm.sourceBranchId === reqForm.destinationBranchId) {
      toast.error('Choose distinct source and destination branches.');
      return;
    }
    if (!reqForm.sourceInventoryId) {
      toast.error('Select an ingredient from source branch inventory.');
      return;
    }
    if (!qty || qty <= 0) {
      toast.error('Enter a valid transfer quantity greater than zero.');
      return;
    }
    if (selectedSourceItem && qty > selectedSourceItem.quantity) {
      toast.error(`Quantity exceeds available source stock (${selectedSourceItem.quantity} ${selectedSourceItem.unit}).`);
      return;
    }
    if (reason.length < 2) {
      toast.error('Provide a transfer reason.');
      return;
    }

    setBusy(true);
    try {
      const res = await api('/transfers', {
        method: 'POST',
        body: JSON.stringify({
          sourceBranchId: reqForm.sourceBranchId,
          destinationBranchId: reqForm.destinationBranchId,
          sourceInventoryId: reqForm.sourceInventoryId,
          quantity: qty,
          reason,
          remarks: reqForm.remarks.trim(),
          idempotencyKey: `trf-${reqForm.sourceBranchId}-${reqForm.destinationBranchId}-${reqForm.sourceInventoryId}-${Date.now()}`,
        }),
      });
      toast.success(`Transfer request ${res.transfer.id} submitted.`);
      setCreateOpen(false);
      await syncAll();
    } catch (err) {
      toast.error(err.message || 'Could not create transfer request');
    } finally {
      setBusy(false);
    }
  };

  const openDetail = useCallback(async (transferId) => {
    try {
      const d = await api(`/transfers/${transferId}`);
      setDetail(d);
      setActionMode('');
      setRejectReason('');
      setDispatchForm({ vehicleRef: '', dispatchNote: '' });
      setReceiveForm({
        receivedQty: String(d.in_transit_qty || 0),
        discrepancyQty: '0',
        discrepancyReason: '',
        note: '',
      });
    } catch (err) {
      toast.error(err.message || 'Could not load transfer details');
    }
  }, []); // eslint-disable-line

  useEffect(() => {
    const requestedId = searchParams.get('transferId');
    if (requestedId) {
      openDetail(requestedId);
    }
  }, [searchParams, openDetail]);

  const closeDetail = () => {
    setDetail(null);
    if (searchParams.get('transferId')) {
      setSearchParams({ tab: 'transfers' });
    }
  };

  const handleApprove = async () => {
    if (!detail) return;
    setBusy(true);
    try {
      await api(`/transfers/${detail.id}/approve`, { method: 'POST' });
      toast.success(`Transfer ${detail.id} approved.`);
      await syncAll(detail.id);
    } catch (err) {
      toast.error(err.message || 'Could not approve transfer');
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async () => {
    if (!detail || rejectReason.trim().length < 2) {
      toast.error('Enter a rejection reason.');
      return;
    }
    setBusy(true);
    try {
      await api(`/transfers/${detail.id}/reject`, {
        method: 'POST',
        body: JSON.stringify({ reason: rejectReason.trim() }),
      });
      toast.info(`Transfer ${detail.id} rejected.`);
      setActionMode('');
      await syncAll(detail.id);
    } catch (err) {
      toast.error(err.message || 'Could not reject transfer');
    } finally {
      setBusy(false);
    }
  };

  const handleDispatch = async () => {
    if (!detail) return;
    setBusy(true);
    try {
      await api(`/transfers/${detail.id}/dispatch`, {
        method: 'POST',
        body: JSON.stringify({
          vehicleRef: dispatchForm.vehicleRef.trim(),
          dispatchNote: dispatchForm.dispatchNote.trim(),
          idempotencyKey: `disp-${detail.id}-${Date.now()}`,
        }),
      });
      toast.success(`Transfer ${detail.id} dispatched. Source stock moved to In Transit.`);
      setActionMode('');
      await syncAll(detail.id);
    } catch (err) {
      toast.error(err.message || 'Could not dispatch transfer');
    } finally {
      setBusy(false);
    }
  };

  const handleReceive = async () => {
    if (!detail) return;
    const rec = Number(receiveForm.receivedQty || 0);
    const disc = Number(receiveForm.discrepancyQty || 0);
    if (rec <= 0 && disc <= 0) {
      toast.error('Enter received or discrepancy quantity.');
      return;
    }
    if (disc > 0 && !receiveForm.discrepancyReason.trim()) {
      toast.error('Enter a discrepancy reason.');
      return;
    }
    setBusy(true);
    try {
      const res = await api(`/transfers/${detail.id}/receive`, {
        method: 'POST',
        body: JSON.stringify({
          receivedQty: rec,
          discrepancyQty: disc,
          discrepancyReason: receiveForm.discrepancyReason.trim(),
          note: receiveForm.note.trim(),
          idempotencyKey: `rec-${detail.id}-${rec}-${disc}-${Date.now()}`,
        }),
      });
      toast.success(`Transfer ${detail.id} updated (${res.transfer.status}). Destination inventory synced.`);
      setActionMode('');
      await syncAll(detail.id);
    } catch (err) {
      toast.error(err.message || 'Could not confirm receipt');
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    if (!detail) return;
    setBusy(true);
    try {
      await api(`/transfers/${detail.id}/cancel`, { method: 'POST' });
      toast.info(`Transfer ${detail.id} cancelled.`);
      await syncAll(detail.id);
    } catch (err) {
      toast.error(err.message || 'Could not cancel transfer');
    } finally {
      setBusy(false);
    }
  };

  const pg = usePagination(transfers, 8);
  const cards = overview?.cards;

  return (
    <div className="space-y-5">
      {loading && !overview ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {[1, 2, 3, 4].map((i) => <CardSkeleton key={i} />)}
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard
            icon={Truck}
            tone="brand"
            label="Total Transfers"
            value={cards?.totalTransfers ?? 0}
            hint="All authorized branch transfers"
          />
          <StatCard
            icon={Clock}
            tone="amber"
            label="Pending Approval"
            value={cards?.pendingRequests ?? 0}
            hint={`${cards?.approvedReady ?? 0} approved awaiting dispatch`}
          />
          <StatCard
            icon={Send}
            tone="violet"
            label="In Transit"
            value={cards?.inTransit ?? 0}
            hint={`${cards?.inTransitUnits ?? 0} units currently in transit`}
          />
          <StatCard
            icon={PackageCheck}
            tone="emerald"
            label="Completed"
            value={cards?.completed ?? 0}
            hint={cards?.discrepancies ? `${cards.discrepancies} recorded discrepancy` : 'Batches & expiry preserved'}
          />
        </div>
      )}

      <div className="card">
        <div className="flex flex-col gap-3 border-b border-slate-100 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="grid flex-1 gap-3 md:grid-cols-2 lg:grid-cols-4">
              <div className="relative lg:col-span-2">
                <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  className="input pl-9"
                  placeholder="Search transfer ID, ingredient, branch, reason…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
              <select className="input" aria-label="Filter by transfer status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="All">All statuses</option>
                {TRANSFER_STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              {scopeBranches.length > 1 ? (
                <select className="input" aria-label="Filter by branch" value={branchFilter} onChange={(e) => setBranchFilter(e.target.value)}>
                  <option value="All">All branches</option>
                  {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
              ) : (
                <div className="hidden lg:block" />
              )}
            </div>
            <button type="button" className="btn-primary shrink-0" onClick={openCreateModal}>
              <Plus size={16} /> New transfer request
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-slate-500">From</span>
              <input type="date" aria-label="Transfer from date" className="input w-auto py-1.5 text-xs" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-slate-500">To</span>
              <input type="date" aria-label="Transfer to date" className="input w-auto py-1.5 text-xs" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
            </div>
            {(search || statusFilter !== 'All' || branchFilter !== 'All' || dateFrom || dateTo) && (
              <button
                type="button"
                className="btn-ghost px-3 py-1.5 text-xs"
                onClick={() => {
                  setSearch('');
                  setStatusFilter('All');
                  setBranchFilter('All');
                  setDateFrom('');
                  setDateTo('');
                }}
              >
                Clear filters
              </button>
            )}
          </div>
        </div>

        {loading ? (
          <TableSkeleton rows={6} />
        ) : transfers.length === 0 ? (
          <EmptyState title="No stock transfers yet" text="Create a transfer request to move eligible batch stock between branches." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[980px]">
              <thead className="bg-slate-50">
                <tr>
                  <th className="th">Transfer ID</th>
                  <th className="th">Ingredient</th>
                  <th className="th">Route</th>
                  <th className="th">Qty / In Transit</th>
                  <th className="th">Status</th>
                  <th className="th">Requested</th>
                  <th className="th text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pg.slice.map((t) => (
                  <tr key={t.id} className="hover:bg-slate-50">
                    <td className="td">
                      <p className="font-mono text-xs font-semibold text-slate-900">{t.id}</p>
                      <p className="text-[11px] text-slate-400">{t.requestedByName}</p>
                    </td>
                    <td className="td">
                      <p className="font-semibold text-slate-900">{t.ingredient_name}</p>
                      <p className="text-xs text-slate-400">{t.reason}</p>
                    </td>
                    <td className="td">
                      <p className="flex items-center gap-1.5 text-xs font-medium text-slate-800">
                        <span>{t.sourceBranchShort || t.sourceBranchName}</span>
                        <ArrowRight size={12} className="text-brand-600" />
                        <span>{t.destinationBranchShort || t.destinationBranchName}</span>
                      </p>
                    </td>
                    <td className="td text-xs">
                      <p className="font-semibold text-slate-900">{t.requested_qty} {t.unit}</p>
                      {t.in_transit_qty > 0 && <p className="text-violet-700">In transit: {t.in_transit_qty} {t.unit}</p>}
                      {t.discrepancy_qty > 0 && <p className="text-red-600">Discrepancy: {t.discrepancy_qty} {t.unit}</p>}
                    </td>
                    <td className="td"><StatusBadge status={t.status} /></td>
                    <td className="td text-xs text-slate-500">{fmtDate(t.created_at)}</td>
                    <td className="td text-right">
                      <button type="button" className="btn-ghost px-3 py-1.5 text-xs" onClick={() => openDetail(t.id)}>
                        <Eye size={14} /> View
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!loading && <Pagination {...pg} onChange={pg.setPage} />}
      </div>

      {/* Create Transfer Request Modal */}
      <Modal
        open={createOpen}
        onClose={() => !busy && setCreateOpen(false)}
        size="lg"
        title="New Stock Transfer Request"
        subtitle="Select branches and an eligible non-expired ingredient from Inventory"
        footer={
          <>
            <button className="btn-ghost" disabled={busy} onClick={() => setCreateOpen(false)}>Cancel</button>
            <button className="btn-primary" disabled={busy} onClick={submitRequest}>
              {busy && <Spinner />} Submit Transfer Request
            </button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Source Branch *">
              <select
                className="input"
                value={reqForm.sourceBranchId}
                onChange={(e) => {
                  const src = e.target.value;
                  const firstInv = options.inventory.find((i) => i.branchId === src);
                  const nextDst = reqForm.destinationBranchId === src
                    ? (options.branches.find((b) => b.id !== src)?.id || '')
                    : reqForm.destinationBranchId;
                  setReqForm((prev) => ({
                    ...prev,
                    sourceBranchId: src,
                    destinationBranchId: nextDst,
                    sourceInventoryId: firstInv?.id || '',
                    quantity: '',
                  }));
                  setIngQuery('');
                }}
              >
                {options.branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
            <Field label="Destination Branch *">
              <select
                className="input"
                value={reqForm.destinationBranchId}
                onChange={(e) => setReqForm((prev) => ({ ...prev, destinationBranchId: e.target.value }))}
              >
                {options.branches
                  .filter((b) => b.id !== reqForm.sourceBranchId)
                  .map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5">
            <Field label="Search & Select Ingredient from Source Inventory *">
              <div className="space-y-2">
                <div className="relative">
                  <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                  <input
                    className="input pl-8 py-2 text-xs"
                    placeholder="Type to filter ingredients at source branch…"
                    value={ingQuery}
                    onChange={(e) => setIngQuery(e.target.value)}
                  />
                </div>
                <select
                  className="input"
                  value={reqForm.sourceInventoryId}
                  onChange={(e) => setReqForm((prev) => ({ ...prev, sourceInventoryId: e.target.value }))}
                >
                  <option value="">Select ingredient…</option>
                  {sourceInventoryList.map((i) => (
                    <option key={i.id} value={i.id}>
                      {i.name} — {i.quantity} {i.unit} available ({i.batchCount} batch{i.batchCount === 1 ? '' : 'es'}{i.nextExpiryDate ? `, next exp ${i.nextExpiryDate}` : ''})
                    </option>
                  ))}
                </select>
              </div>
            </Field>
            {selectedSourceItem && (
              <p className="mt-2 text-xs text-brand-800">
                Available non-expired stock at source: <strong>{selectedSourceItem.quantity} {selectedSourceItem.unit}</strong>
                {selectedSourceItem.nextExpiryDate ? ` · FEFO will dispatch earliest batch expiring ${selectedSourceItem.nextExpiryDate}` : ''}
              </p>
            )}
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field label={`Transfer Quantity ${selectedSourceItem ? `(${selectedSourceItem.unit})` : ''} *`}>
              <input
                type="number"
                min="0.01"
                step="0.01"
                max={selectedSourceItem?.quantity || undefined}
                className="input"
                value={reqForm.quantity}
                onChange={(e) => setReqForm((prev) => ({ ...prev, quantity: e.target.value }))}
                placeholder="Enter quantity"
              />
            </Field>
            <Field label="Transfer Reason *">
              <select
                className="input"
                value={reqForm.reasonChoice}
                onChange={(e) => setReqForm((prev) => ({ ...prev, reasonChoice: e.target.value }))}
              >
                {TRANSFER_REASONS.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
            </Field>
            {reqForm.reasonChoice === 'Other' && (
              <Field label="Specify Reason *" className="sm:col-span-2">
                <input
                  className="input"
                  value={reqForm.customReason}
                  onChange={(e) => setReqForm((prev) => ({ ...prev, customReason: e.target.value }))}
                  placeholder="Enter reason for stock transfer"
                />
              </Field>
            )}
            <Field label="Remarks (optional)" className="sm:col-span-2">
              <textarea
                className="input min-h-16"
                value={reqForm.remarks}
                onChange={(e) => setReqForm((prev) => ({ ...prev, remarks: e.target.value }))}
                placeholder="Additional handling or schedule notes"
              />
            </Field>
          </div>
        </div>
      </Modal>

      {/* Transfer Detail & Workflow Actions Modal */}
      <Modal
        open={!!detail}
        onClose={() => !busy && closeDetail()}
        size="lg"
        title={detail ? `Transfer ${detail.id}` : ''}
        subtitle={detail ? `${detail.sourceBranchName} → ${detail.destinationBranchName} · ${detail.ingredient_name}` : ''}
        footer={
          detail && (
            <>
              {detail.permissions?.canCancel && !actionMode && (
                <button className="btn-ghost !text-red-600" disabled={busy} onClick={handleCancel}>
                  Cancel Request
                </button>
              )}
              {detail.permissions?.canReject && !actionMode && (
                <button className="btn-ghost border-red-200 text-red-700 hover:bg-red-50" disabled={busy} onClick={() => setActionMode('reject')}>
                  <XCircle size={15} /> Reject
                </button>
              )}
              {detail.permissions?.canApprove && !actionMode && (
                <button className="btn-primary" disabled={busy} onClick={handleApprove}>
                  {busy ? <Spinner /> : <CheckCircle2 size={15} />} Approve Request
                </button>
              )}
              {detail.permissions?.canDispatch && !actionMode && (
                <button className="btn-primary" disabled={busy} onClick={() => setActionMode('dispatch')}>
                  <Send size={15} /> Record Dispatch
                </button>
              )}
              {detail.permissions?.canReceive && !actionMode && (
                <button className="btn-primary" disabled={busy} onClick={() => setActionMode('receive')}>
                  <PackageCheck size={15} /> Confirm Receipt
                </button>
              )}
              <button className="btn-ghost" disabled={busy} onClick={closeDetail}>Close</button>
            </>
          )
        }
      >
        {detail && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
              <div>
                <p className="text-xs text-slate-500">Ingredient &amp; Requested Quantity</p>
                <p className="text-xl font-bold text-slate-900">{detail.ingredient_name} · {detail.requested_qty} {detail.unit}</p>
                <p className="mt-0.5 text-xs text-slate-500">{detail.reason}{detail.remarks ? ` · ${detail.remarks}` : ''}</p>
              </div>
              <StatusBadge status={detail.status} />
            </div>

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs">
                <p className="text-slate-500">Dispatched</p>
                <p className="mt-0.5 text-base font-bold text-slate-900">{detail.dispatched_qty} {detail.unit}</p>
              </div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs">
                <p className="text-slate-500">In Transit</p>
                <p className="mt-0.5 text-base font-bold text-violet-700">{detail.in_transit_qty} {detail.unit}</p>
              </div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs">
                <p className="text-slate-500">Received</p>
                <p className="mt-0.5 text-base font-bold text-emerald-700">{detail.received_qty} {detail.unit}</p>
              </div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3 text-xs">
                <p className="text-slate-500">Discrepancy</p>
                <p className={`mt-0.5 text-base font-bold ${detail.discrepancy_qty > 0 ? 'text-red-600' : 'text-slate-900'}`}>
                  {detail.discrepancy_qty} {detail.unit}
                </p>
              </div>
            </div>

            {detail.rejection_reason && (
              <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
                <strong>Rejection reason:</strong> {detail.rejection_reason}
              </div>
            )}
            {detail.discrepancy_reason && (
              <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
                <strong>Discrepancy note:</strong> {detail.discrepancy_reason}
              </div>
            )}

            {actionMode === 'reject' && (
              <div className="space-y-3 rounded-xl border border-red-200 bg-red-50/50 p-4">
                <Field label="Rejection Reason *">
                  <input className="input" value={rejectReason} onChange={(e) => setRejectReason(e.target.value)} placeholder="Explain why this request is rejected" />
                </Field>
                <div className="flex justify-end gap-2">
                  <button className="btn-ghost text-xs" onClick={() => setActionMode('')}>Cancel</button>
                  <button className="btn-danger text-xs" disabled={busy} onClick={handleReject}>{busy && <Spinner />} Confirm Rejection</button>
                </div>
              </div>
            )}

            {actionMode === 'dispatch' && (
              <div className="space-y-3 rounded-xl border border-brand-200 bg-brand-50/50 p-4">
                <p className="text-xs font-medium text-brand-900">
                  Dispatching deducts {detail.requested_qty} {detail.unit} from {detail.sourceBranchName} in FEFO order and tracks batches in transit.
                </p>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Vehicle / Courier Ref (optional)">
                    <input className="input" value={dispatchForm.vehicleRef} onChange={(e) => setDispatchForm({ ...dispatchForm, vehicleRef: e.target.value })} placeholder="e.g. KA-01-TR-4421" />
                  </Field>
                  <Field label="Dispatch Note (optional)">
                    <input className="input" value={dispatchForm.dispatchNote} onChange={(e) => setDispatchForm({ ...dispatchForm, dispatchNote: e.target.value })} placeholder="Chilled box seal #12" />
                  </Field>
                </div>
                <div className="flex justify-end gap-2">
                  <button className="btn-ghost text-xs" onClick={() => setActionMode('')}>Cancel</button>
                  <button className="btn-primary text-xs" disabled={busy} onClick={handleDispatch}>{busy && <Spinner />} Confirm Dispatch</button>
                </div>
              </div>
            )}

            {actionMode === 'receive' && (
              <div className="space-y-3 rounded-xl border border-emerald-200 bg-emerald-50/50 p-4">
                <p className="text-xs font-medium text-emerald-900">
                  Remaining in transit: <strong>{detail.in_transit_qty} {detail.unit}</strong>. Enter partial or full receipt; batch numbers &amp; expiry dates are preserved automatically.
                </p>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label={`Received Qty (${detail.unit}) *`}>
                    <input
                      type="number"
                      min="0"
                      max={detail.in_transit_qty}
                      step="0.01"
                      className="input"
                      value={receiveForm.receivedQty}
                      onChange={(e) => setReceiveForm({ ...receiveForm, receivedQty: e.target.value })}
                    />
                  </Field>
                  <Field label={`Discrepancy / Short Qty (${detail.unit})`}>
                    <input
                      type="number"
                      min="0"
                      max={detail.in_transit_qty}
                      step="0.01"
                      className="input"
                      value={receiveForm.discrepancyQty}
                      onChange={(e) => setReceiveForm({ ...receiveForm, discrepancyQty: e.target.value })}
                    />
                  </Field>
                  {Number(receiveForm.discrepancyQty) > 0 && (
                    <Field label="Discrepancy Reason *" className="sm:col-span-2">
                      <input
                        className="input"
                        value={receiveForm.discrepancyReason}
                        onChange={(e) => setReceiveForm({ ...receiveForm, discrepancyReason: e.target.value })}
                        placeholder="e.g. Damaged in transit / short weight"
                      />
                    </Field>
                  )}
                  <Field label="Receiving Remarks (optional)" className="sm:col-span-2">
                    <input
                      className="input"
                      value={receiveForm.note}
                      onChange={(e) => setReceiveForm({ ...receiveForm, note: e.target.value })}
                      placeholder="Inspection notes"
                    />
                  </Field>
                </div>
                <div className="flex justify-end gap-2">
                  <button className="btn-ghost text-xs" onClick={() => setActionMode('')}>Cancel</button>
                  <button className="btn-primary text-xs" disabled={busy} onClick={handleReceive}>{busy && <Spinner />} Confirm Receipt</button>
                </div>
              </div>
            )}

            {detail.batches?.length > 0 && (
              <div>
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Dispatched Batches &amp; Preserved Expiry Dates ({detail.batches.length})
                </h4>
                <div className="overflow-hidden rounded-xl border border-slate-200">
                  <table className="w-full text-xs">
                    <thead className="bg-slate-50">
                      <tr>
                        <th className="th">Batch No</th>
                        <th className="th">Expiry Date</th>
                        <th className="th text-right">Dispatched</th>
                        <th className="th text-right">Received</th>
                        <th className="th text-right">Discrepancy</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {detail.batches.map((b) => (
                        <tr key={b.id}>
                          <td className="td font-mono font-semibold">{b.batch_number}</td>
                          <td className="td">{b.expiry_date}</td>
                          <td className="td text-right">{b.dispatched_qty} {detail.unit}</td>
                          <td className="td text-right text-emerald-700 font-semibold">{b.received_qty} {detail.unit}</td>
                          <td className="td text-right text-red-600">{b.discrepancy_qty} {detail.unit}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            <div>
              <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-500">
                Transfer History ({detail.events?.length || 0})
              </h4>
              <ul className="space-y-2">
                {(detail.events || []).map((ev) => (
                  <li key={ev.id} className="flex items-start justify-between gap-3 rounded-lg border border-slate-100 bg-slate-50/70 px-3 py-2 text-xs">
                    <div>
                      <span className="font-semibold text-slate-900">{ev.event_type}</span> · <span className="text-slate-600">{ev.actor_name}</span>
                      {ev.note && <p className="mt-0.5 text-slate-500">{ev.note}</p>}
                    </div>
                    <span className="shrink-0 text-[11px] text-slate-400">{fmtDate(ev.created_at)}</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
