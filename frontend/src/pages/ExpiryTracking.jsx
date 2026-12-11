import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  ArrowDownToLine,
  ArrowUp,
  ArrowUpDown,
  Bell,
  Boxes,
  CalendarClock,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  FileText,
  Layers,
  MinusCircle,
  Plus,
  Printer,
  Search,
  Trash2,
} from 'lucide-react';
import { api, apiDownload } from '../api';
import { useData } from '../context/DataContext';
import { useToast } from '../context/ToastContext';
import { usePagination, useScope } from '../hooks';
import { fmtINR } from '../utils/format';
import StatCard from '../components/ui/StatCard';
import StatusBadge from '../components/ui/StatusBadge';
import Pagination from '../components/ui/Pagination';
import Modal from '../components/ui/Modal';
import { CardSkeleton, EmptyState, Field, PageHeader, Spinner, TableSkeleton } from '../components/ui/misc';

const ALERT_WINDOWS = [30, 15, 7, 3];
const CATEGORIES = ['Produce', 'Dairy', 'Protein', 'Grains', 'Pantry', 'Beverages', 'Packaging'];
const WASTAGE_REASONS = ['Expired', 'Damaged / Spoiled', 'Temperature Breach', 'Contaminated', 'Packaging Damaged', 'Quality Reject', 'Other'];

const SORT_OPTIONS = [
  { value: 'expiry_asc', label: 'Expiry Date: Soonest first (FEFO)' },
  { value: 'expiry_desc', label: 'Expiry Date: Latest first' },
  { value: 'qty_desc', label: 'Available Qty: High to Low' },
  { value: 'qty_asc', label: 'Available Qty: Low to High' },
  { value: 'received_desc', label: 'Received Date: Newest first' },
  { value: 'ingredient_asc', label: 'Ingredient (A–Z)' },
  { value: 'batch_asc', label: 'Batch Number (A–Z)' },
];

const TABS = [
  ['batches', 'Batch Inventory', Layers],
  ['wastage', 'Wastage Log', Trash2],
  ['reports', 'Branch Expiry Reports', FileText],
];

const localToday = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};

const addDaysIso = (days) => {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};

export default function ExpiryTracking() {
  const { inventory, refresh: refreshGlobal } = useData();
  const { scopeBranches } = useScope();
  const toast = useToast();

  const [tab, setTab] = useState('batches');
  const [loading, setLoading] = useState(true);
  const [alertDays, setAlertDays] = useState(15);
  const [overview, setOverview] = useState(null);
  const [batches, setBatches] = useState([]);
  const [wastage, setWastage] = useState([]);
  const [ingredients, setIngredients] = useState([]);
  const [suppliers, setSuppliers] = useState([]);

  // Filters & sorting
  const [search, setSearch] = useState('');
  const [branchFilter, setBranchFilter] = useState('All');
  const [statusFilter, setStatusFilter] = useState('All');
  const [sortBy, setSortBy] = useState('expiry_asc');
  const [wastageSearch, setWastageSearch] = useState('');
  const [wastageBranch, setWastageBranch] = useState('All');
  const [reportBranch, setReportBranch] = useState('All');
  const [exporting, setExporting] = useState('');

  // Modals
  const [addOpen, setAddOpen] = useState(false);
  const [batchForm, setBatchForm] = useState(null);
  const [fefoOpen, setFefoOpen] = useState(false);
  const [fefoForm, setFefoForm] = useState({ branchId: '', inventoryId: '', quantity: '', reason: 'Kitchen consumption' });
  const [deductBatch, setDeductBatch] = useState(null);
  const [deductQty, setDeductQty] = useState('');
  const [deductReason, setDeductReason] = useState('Kitchen usage');
  const [wastageTarget, setWastageTarget] = useState(null);
  const [wastageForm, setWastageForm] = useState({ quantity: '', reason: 'Expired', unitCost: '', notes: '' });
  const [busy, setBusy] = useState(false);

  const loadAll = useCallback(async (overrideAlertDays = null) => {
    setLoading(true);
    try {
      const settingsRes = overrideAlertDays ? { alertDays: overrideAlertDays } : await api('/expiry/settings');
      const days = settingsRes.alertDays || 15;
      if (!overrideAlertDays) setAlertDays(days);

      const qsBatch = new URLSearchParams({ alertDays: String(days), sortBy });
      if (search.trim()) qsBatch.set('search', search.trim());
      if (branchFilter !== 'All') qsBatch.set('branchId', branchFilter);
      if (statusFilter !== 'All') qsBatch.set('expiryStatus', statusFilter);

      const qsWastage = new URLSearchParams();
      if (wastageSearch.trim()) qsWastage.set('search', wastageSearch.trim());
      if (wastageBranch !== 'All') qsWastage.set('branchId', wastageBranch);

      const ovBranch = tab === 'reports' ? reportBranch : branchFilter;
      const [ov, batList, wstList, ingList, supList] = await Promise.all([
        api(`/expiry/overview?alertDays=${days}&branchId=${encodeURIComponent(ovBranch)}`),
        api(`/expiry/batches?${qsBatch.toString()}`),
        api(`/expiry/wastage?${qsWastage.toString()}`),
        api('/expiry/ingredients'),
        api('/suppliers'),
      ]);
      setOverview(ov);
      setBatches(batList);
      setWastage(wstList);
      setIngredients(ingList);
      setSuppliers(supList);
    } catch (err) {
      toast.error(err.message || 'Could not load expiry tracking data');
    } finally {
      setLoading(false);
    }
  }, [sortBy, search, branchFilter, statusFilter, wastageSearch, wastageBranch, reportBranch, tab]); // eslint-disable-line

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const changeAlertDays = async (days) => {
    setAlertDays(days);
    try {
      await api('/expiry/settings', { method: 'PUT', body: JSON.stringify({ alertDays: days }) });
      await Promise.all([loadAll(days), refreshGlobal()]);
      toast.info(`Expiry alert window updated to ${days} days.`);
    } catch (err) {
      toast.error(err.message || 'Could not update alert threshold');
    }
  };

  const syncRefresh = async () => {
    await Promise.all([loadAll(alertDays), refreshGlobal()]);
  };

  const openAddBatch = () => {
    const defaultBranch = scopeBranches[0]?.id || '';
    const branchIngs = ingredients.filter((i) => i.branchId === defaultBranch);
    const firstIng = branchIngs[0] || null;
    const branchSups = suppliers.filter((s) => s.branchId === defaultBranch);
    setBatchForm({
      branchId: defaultBranch,
      ingredientKey: firstIng ? `${firstIng.name}::${firstIng.unit}` : '',
      inventoryId: firstIng?.inventoryId || '',
      ingredientName: firstIng?.name || '',
      category: firstIng?.category || 'Produce',
      unit: firstIng?.unit || 'kg',
      minimum: String(firstIng?.minimum ?? 5),
      supplierId: branchSups[0]?.id || '',
      batchNumber: `BAT-${new Date().toISOString().slice(2, 7).replace('-', '')}-${Math.random().toString(36).slice(2, 6).toUpperCase()}`,
      receivedDate: localToday(),
      expiryDate: addDaysIso(14),
      quantity: '',
      unitCost: '0',
      notes: '',
    });
    setAddOpen(true);
  };

  const handleBranchChangeInBatchForm = (branchId) => {
    const branchIngs = ingredients.filter((i) => i.branchId === branchId);
    const firstIng = branchIngs[0] || null;
    const branchSups = suppliers.filter((s) => s.branchId === branchId);
    setBatchForm((prev) => ({
      ...prev,
      branchId,
      ingredientKey: firstIng ? `${firstIng.name}::${firstIng.unit}` : '',
      inventoryId: firstIng?.inventoryId || '',
      ingredientName: firstIng?.name || '',
      category: firstIng?.category || 'Produce',
      unit: firstIng?.unit || 'kg',
      minimum: String(firstIng?.minimum ?? 5),
      supplierId: branchSups[0]?.id || '',
    }));
  };

  const handleIngredientSelect = (key) => {
    const found = ingredients.find((i) => i.branchId === batchForm.branchId && `${i.name}::${i.unit}` === key);
    if (!found) return;
    setBatchForm((prev) => ({
      ...prev,
      ingredientKey: key,
      inventoryId: found.inventoryId || '',
      ingredientName: found.name,
      category: found.category,
      unit: found.unit,
      minimum: String(found.minimum ?? 5),
    }));
  };

  const saveBatch = async () => {
    if (!batchForm) return;
    if (!batchForm.branchId || !batchForm.ingredientName.trim() || !batchForm.batchNumber.trim() || Number(batchForm.quantity) <= 0) {
      toast.error('Select branch, ingredient, batch number, and positive quantity.');
      return;
    }
    if (batchForm.expiryDate < batchForm.receivedDate) {
      toast.error('Expiry date cannot be earlier than received date.');
      return;
    }
    setBusy(true);
    try {
      await api('/expiry/batches', {
        method: 'POST',
        body: JSON.stringify({
          branchId: batchForm.branchId,
          inventoryId: batchForm.inventoryId || null,
          ingredientName: batchForm.ingredientName.trim(),
          category: batchForm.category,
          unit: batchForm.unit.trim(),
          batchNumber: batchForm.batchNumber.trim(),
          supplierId: batchForm.supplierId || null,
          receivedDate: batchForm.receivedDate,
          expiryDate: batchForm.expiryDate,
          quantity: Number(batchForm.quantity),
          unitCost: Number(batchForm.unitCost || 0),
          minimum: Number(batchForm.minimum || 5),
          notes: batchForm.notes.trim(),
          idempotencyKey: `bat-${batchForm.branchId}-${batchForm.batchNumber.trim()}-${Date.now()}`,
        }),
      });
      toast.success(`Batch ${batchForm.batchNumber} added and Inventory synchronized.`);
      setAddOpen(false);
      await syncRefresh();
    } catch (err) {
      toast.error(err.message || 'Could not add batch');
    } finally {
      setBusy(false);
    }
  };

  const openFefoModal = () => {
    const defaultBranch = scopeBranches[0]?.id || '';
    const branchInv = inventory.filter((i) => i.branchId === defaultBranch && i.quantity > 0);
    setFefoForm({
      branchId: defaultBranch,
      inventoryId: branchInv[0]?.id || '',
      quantity: '',
      reason: 'Kitchen consumption',
    });
    setFefoOpen(true);
  };

  const fefoPreviewBatches = useMemo(() => {
    if (!fefoForm.inventoryId) return [];
    return batches
      .filter((b) => b.inventory_id === fefoForm.inventoryId && b.status === 'Active' && b.available_quantity > 0 && !b.isExpired)
      .sort((a, b) => a.expiry_date.localeCompare(b.expiry_date));
  }, [batches, fefoForm.inventoryId]);

  const submitFefoDeduct = async () => {
    if (!fefoForm.inventoryId || Number(fefoForm.quantity) <= 0) {
      toast.error('Choose an ingredient and enter a positive quantity.');
      return;
    }
    setBusy(true);
    try {
      const res = await api('/expiry/fefo-deduct', {
        method: 'POST',
        body: JSON.stringify({
          inventoryId: fefoForm.inventoryId,
          quantity: Number(fefoForm.quantity),
          reason: fefoForm.reason.trim() || 'FEFO kitchen consumption',
          idempotencyKey: `fefo-${fefoForm.inventoryId}-${Date.now()}`,
        }),
      });
      toast.success(`Deducted ${res.deducted} via FEFO across ${res.batches.length} batch(es). Inventory synced.`);
      setFefoOpen(false);
      await syncRefresh();
    } catch (err) {
      toast.error(err.message || 'FEFO deduction failed');
    } finally {
      setBusy(false);
    }
  };

  const submitSingleDeduct = async () => {
    if (!deductBatch || Number(deductQty) <= 0) {
      toast.error('Enter a valid quantity to deduct.');
      return;
    }
    setBusy(true);
    try {
      await api(`/expiry/batches/${deductBatch.id}/deduct`, {
        method: 'POST',
        body: JSON.stringify({
          quantity: Number(deductQty),
          reason: deductReason.trim() || 'Kitchen usage',
          idempotencyKey: `ded-${deductBatch.id}-${Date.now()}`,
        }),
      });
      toast.success(`Deducted ${deductQty} ${deductBatch.unit} from ${deductBatch.batch_number}. Inventory synced.`);
      setDeductBatch(null);
      await syncRefresh();
    } catch (err) {
      toast.error(err.message || 'Could not deduct batch stock');
    } finally {
      setBusy(false);
    }
  };

  const openWastageModal = (batch) => {
    setWastageTarget(batch);
    setWastageForm({
      quantity: String(batch.available_quantity),
      reason: batch.isExpired ? 'Expired' : 'Damaged / Spoiled',
      unitCost: String(batch.unit_cost || 0),
      notes: '',
    });
  };

  const submitWastage = async () => {
    if (!wastageTarget || Number(wastageForm.quantity) <= 0) {
      toast.error('Enter a valid wastage quantity.');
      return;
    }
    setBusy(true);
    try {
      const res = await api(`/expiry/batches/${wastageTarget.id}/wastage`, {
        method: 'POST',
        body: JSON.stringify({
          quantity: Number(wastageForm.quantity),
          reason: wastageForm.reason,
          unitCost: Number(wastageForm.unitCost || 0),
          notes: wastageForm.notes.trim(),
          idempotencyKey: `wst-${wastageTarget.id}-${Date.now()}`,
        }),
      });
      toast.success(`Wastage recorded (${res.wastage.id}). Inventory synchronized.`);
      setWastageTarget(null);
      await syncRefresh();
    } catch (err) {
      toast.error(err.message || 'Could not record wastage');
    } finally {
      setBusy(false);
    }
  };

  const handleExport = async (format) => {
    setExporting(format);
    try {
      const qs = new URLSearchParams({ format, branchId: reportBranch, alertDays: String(alertDays) });
      await apiDownload(`/expiry/reports/export?${qs.toString()}`, `foodops-expiry-report.${format}`);
      toast.success(`Downloaded ${format.toUpperCase()} expiry report.`);
    } catch (err) {
      toast.error(err.message || 'Export failed');
    } finally {
      setExporting('');
    }
  };

  const toggleHeaderSort = (ascKey, descKey) => {
    setSortBy((prev) => (prev === ascKey ? descKey : ascKey));
  };

  const sortArrow = (ascKey, descKey) => {
    if (sortBy === ascKey) return <ArrowUp size={12} className="text-brand-700" />;
    if (sortBy === descKey) return <ArrowDown size={12} className="text-brand-700" />;
    return <ArrowUpDown size={12} className="opacity-40" />;
  };

  const pgBatches = usePagination(batches, 10);
  const pgWastage = usePagination(wastage, 10);
  const cards = overview?.cards;
  const alerts = overview?.alerts || [];

  const branchIngredientsForForm = useMemo(
    () => (batchForm ? ingredients.filter((i) => i.branchId === batchForm.branchId) : []),
    [ingredients, batchForm],
  );
  const branchSuppliersForForm = useMemo(
    () => (batchForm ? suppliers.filter((s) => s.branchId === batchForm.branchId) : []),
    [suppliers, batchForm],
  );
  const selectedIngMeta = useMemo(
    () => (batchForm ? branchIngredientsForForm.find((i) => `${i.name}::${i.unit}` === batchForm.ingredientKey) : null),
    [branchIngredientsForForm, batchForm],
  );

  return (
    <>
      <div className="print:hidden">
        <PageHeader
          title="Expiry Date Tracking"
          subtitle="Synchronized batch shelf-life monitoring, FEFO deduction, wastage & expiry alerts"
          actions={
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-ghost" onClick={openFefoModal}>
                <ArrowDownToLine size={15} /> FEFO Deduct
              </button>
              <button type="button" className="btn-primary" onClick={openAddBatch}>
                <Plus size={16} /> Add batch
              </button>
            </div>
          }
        />

        {loading && !overview ? (
          <div className="mb-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {[1, 2, 3, 4].map((i) => <CardSkeleton key={i} />)}
          </div>
        ) : (
          <div className="mb-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              icon={Layers}
              tone="brand"
              label="Total Batches"
              value={cards?.totalBatches?.count ?? 0}
              hint={`${cards?.totalBatches?.activeCount ?? 0} with remaining stock`}
            />
            <StatCard
              icon={AlertTriangle}
              tone="amber"
              label="Expired Stock"
              value={cards?.expiredStock?.count ?? 0}
              hint={`${cards?.expiredStock?.quantity ?? 0} total units blocked from use`}
            />
            <StatCard
              icon={CalendarClock}
              tone="sky"
              label={`Expiring Soon (≤${alertDays}d)`}
              value={cards?.expiringSoon?.count ?? 0}
              hint={`${cards?.expiringSoon?.quantity ?? 0} units within alert window`}
            />
            <StatCard
              icon={CheckCircle2}
              tone="emerald"
              label="Safe Stock"
              value={cards?.safeStock?.count ?? 0}
              hint={`${cards?.safeStock?.quantity ?? 0} units beyond ${alertDays} days`}
            />
          </div>
        )}

        <div className="card mb-5 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-50 text-brand-700">
                <Bell size={16} />
              </span>
              <div>
                <p className="text-sm font-semibold text-slate-900">
                  Expiry Alerts ({alerts.length})
                </p>
                <p className="text-xs text-slate-500">
                  Configurable alert threshold — shows expired and batches expiring within {alertDays} days
                </p>
              </div>
            </div>
            <div className="flex items-center gap-1 rounded-lg bg-slate-100 p-1">
              {ALERT_WINDOWS.map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => changeAlertDays(d)}
                  className={`rounded-md px-3 py-1 text-xs font-semibold transition ${
                    alertDays === d ? 'bg-white text-brand-700 shadow-sm' : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {d} days
                </button>
              ))}
            </div>
          </div>

          {alerts.length > 0 ? (
            <div className="mt-3 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
              {alerts.slice(0, 6).map((a) => (
                <div
                  key={a.id}
                  className={`flex items-center justify-between gap-3 rounded-xl border px-3 py-2.5 text-xs ${
                    a.isExpired ? 'border-red-200 bg-red-50/60' : a.daysRemaining <= 3 ? 'border-amber-300 bg-amber-50/70' : 'border-amber-200 bg-amber-50/30'
                  }`}
                >
                  <div className="min-w-0">
                    <p className="truncate font-semibold text-slate-900">
                      {a.ingredient_name} · <span className="font-mono text-[11px]">{a.batch_number}</span>
                    </p>
                    <p className="mt-0.5 text-slate-600">
                      {a.branchShort || a.branchName} · {a.available_quantity} {a.unit} ·{' '}
                      <span className={a.isExpired ? 'font-semibold text-red-700' : 'font-semibold text-amber-800'}>
                        {a.isExpired ? `Expired ${Math.abs(a.daysRemaining)}d ago` : a.daysRemaining === 0 ? 'Expires today' : `${a.daysRemaining}d left`}
                      </span>
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => openWastageModal(a)}
                    className="btn-ghost shrink-0 border-slate-200 bg-white px-2.5 py-1 text-[11px] text-red-700 hover:bg-red-50"
                  >
                    Wastage
                  </button>
                </div>
              ))}
            </div>
          ) : (
            <p className="mt-3 text-xs text-slate-500">No batches are expired or expiring within {alertDays} days.</p>
          )}
        </div>

        <div className="mb-5 flex flex-wrap gap-2">
          {TABS.map(([key, label, Icon]) => (
            <button
              key={key}
              type="button"
              onClick={() => setTab(key)}
              className={`flex items-center gap-2 rounded-lg border px-3.5 py-2 text-sm font-medium transition ${
                tab === key
                  ? 'border-brand-300 bg-brand-50 text-brand-800 shadow-sm'
                  : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
              }`}
            >
              <Icon size={15} />
              {label}
            </button>
          ))}
        </div>
      </div>

      {tab === 'batches' && (
        <div className="card">
          <div className="grid gap-3 border-b border-slate-100 p-4 md:grid-cols-2 lg:grid-cols-5">
            <div className="relative lg:col-span-2">
              <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                className="input pl-9"
                placeholder="Search batch number, ingredient, supplier…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
            <select className="input" aria-label="Filter by expiry status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="All">All expiry statuses</option>
              <option value="Expired">Expired</option>
              <option value="Expiring Soon">Expiring Soon (≤{alertDays}d)</option>
              <option value="Safe">Safe</option>
              <option value="Closed">Depleted / Wastage</option>
            </select>
            {scopeBranches.length > 1 ? (
              <select className="input" aria-label="Filter by branch" value={branchFilter} onChange={(e) => setBranchFilter(e.target.value)}>
                <option value="All">All branches</option>
                {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            ) : (
              <div className="hidden lg:block" />
            )}
            <select className="input" aria-label="Sort batches" value={sortBy} onChange={(e) => setSortBy(e.target.value)}>
              {SORT_OPTIONS.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
            </select>
          </div>

          {loading ? (
            <TableSkeleton rows={8} />
          ) : batches.length === 0 ? (
            <EmptyState title="No batches found" text="Add a stock batch or adjust your search and filter criteria." />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[1040px]">
                <thead className="bg-slate-50">
                  <tr>
                    <th className="th"><button type="button" onClick={() => setSortBy('batch_asc')} className="inline-flex items-center gap-1 hover:text-slate-800">Batch No {sortArrow('batch_asc', '')}</button></th>
                    <th className="th"><button type="button" onClick={() => setSortBy('ingredient_asc')} className="inline-flex items-center gap-1 hover:text-slate-800">Ingredient {sortArrow('ingredient_asc', '')}</button></th>
                    <th className="th">Branch / Supplier</th>
                    <th className="th">Received</th>
                    <th className="th"><button type="button" onClick={() => toggleHeaderSort('expiry_asc', 'expiry_desc')} className="inline-flex items-center gap-1 hover:text-slate-800">Expiry Date {sortArrow('expiry_asc', 'expiry_desc')}</button></th>
                    <th className="th">Status</th>
                    <th className="th"><button type="button" onClick={() => toggleHeaderSort('qty_asc', 'qty_desc')} className="inline-flex items-center gap-1 hover:text-slate-800">Available Qty {sortArrow('qty_asc', 'qty_desc')}</button></th>
                    <th className="th text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {pgBatches.slice.map((b) => (
                    <tr key={b.id} className="hover:bg-slate-50">
                      <td className="td font-mono text-xs font-semibold text-slate-900">{b.batch_number}</td>
                      <td className="td">
                        <p className="font-semibold text-slate-900">{b.ingredient_name}</p>
                        <p className="text-xs text-slate-400">{b.category} · Synced Inv: {b.inventoryTotalQuantity} {b.unit}</p>
                      </td>
                      <td className="td">
                        <p className="text-slate-800">{b.branchShort || b.branchName}</p>
                        <p className="text-xs text-slate-400">{b.supplierName || 'No supplier'}</p>
                      </td>
                      <td className="td text-xs text-slate-600">{b.received_date}</td>
                      <td className="td text-xs">
                        <p className="font-semibold text-slate-900">{b.expiry_date}</p>
                        <p className={b.isExpired ? 'text-red-600' : b.daysRemaining <= alertDays ? 'text-amber-700' : 'text-slate-400'}>
                          {b.available_quantity <= 0 ? 'Closed' : b.isExpired ? `Expired ${Math.abs(b.daysRemaining)}d ago` : b.daysRemaining === 0 ? 'Today' : `${b.daysRemaining} days left`}
                        </p>
                      </td>
                      <td className="td"><StatusBadge status={b.expiryStatus} /></td>
                      <td className="td">
                        <p className="font-semibold text-slate-900">{b.available_quantity} {b.unit}</p>
                        <p className="text-[11px] text-slate-400">of {b.initial_quantity} {b.unit}</p>
                      </td>
                      <td className="td">
                        <div className="flex justify-end gap-1.5">
                          {b.available_quantity > 0 && !b.isExpired && b.status === 'Active' && (
                            <button
                              type="button"
                              className="btn-ghost px-2.5 py-1 text-xs"
                              onClick={() => {
                                setDeductBatch(b);
                                setDeductQty('');
                                setDeductReason('Kitchen usage');
                              }}
                            >
                              <MinusCircle size={13} /> Deduct
                            </button>
                          )}
                          {b.available_quantity > 0 && (
                            <button
                              type="button"
                              className="btn-ghost border-red-200 px-2.5 py-1 text-xs text-red-700 hover:bg-red-50"
                              onClick={() => openWastageModal(b)}
                            >
                              <Trash2 size={13} /> Wastage
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {!loading && <Pagination {...pgBatches} onChange={pgBatches.setPage} />}
        </div>
      )}

      {tab === 'wastage' && (
        <div className="space-y-5">
          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard icon={Trash2} tone="amber" label="Wastage Records" value={overview?.wastageSummary?.count ?? wastage.length} />
            <StatCard icon={Boxes} tone="sky" label="Total Wasted Units" value={overview?.wastageSummary?.totalQuantity ?? 0} />
            <StatCard icon={AlertTriangle} tone="brand" label="Total Wastage Cost" value={fmtINR(overview?.wastageSummary?.totalCost ?? 0)} />
          </div>

          <div className="card">
            <div className="flex flex-col gap-3 border-b border-slate-100 p-4 sm:flex-row">
              <div className="relative flex-1">
                <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  className="input pl-9"
                  placeholder="Search wastage ID, batch number, ingredient or reason…"
                  value={wastageSearch}
                  onChange={(e) => setWastageSearch(e.target.value)}
                />
              </div>
              {scopeBranches.length > 1 && (
                <select className="input sm:w-52" value={wastageBranch} onChange={(e) => setWastageBranch(e.target.value)}>
                  <option value="All">All branches</option>
                  {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
              )}
            </div>

            {wastage.length === 0 ? (
              <EmptyState title="No wastage records" text="Marked expired or damaged batch stock will appear here." />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[920px]">
                  <thead className="bg-slate-50">
                    <tr>
                      <th className="th">Wastage ID</th>
                      <th className="th">Batch / Ingredient</th>
                      <th className="th">Branch</th>
                      <th className="th">Quantity</th>
                      <th className="th">Total Cost</th>
                      <th className="th">Reason</th>
                      <th className="th">Recorded By</th>
                      <th className="th">Date</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {pgWastage.slice.map((w) => (
                      <tr key={w.id} className="hover:bg-slate-50">
                        <td className="td font-mono text-xs font-semibold text-slate-900">{w.id}</td>
                        <td className="td">
                          <p className="font-semibold text-slate-900">{w.ingredient_name}</p>
                          <p className="font-mono text-xs text-slate-400">{w.batch_number}</p>
                        </td>
                        <td className="td text-slate-600">{w.branchShort || w.branchName}</td>
                        <td className="td font-medium">{w.quantity} {w.unit}</td>
                        <td className="td font-semibold text-red-700">{fmtINR(w.total_cost)}</td>
                        <td className="td">
                          <p className="font-medium text-slate-800">{w.reason}</p>
                          {w.notes && <p className="text-xs text-slate-400">{w.notes}</p>}
                        </td>
                        <td className="td text-slate-600">{w.recordedByName || 'System'}</td>
                        <td className="td text-xs text-slate-500">{w.created_at.slice(0, 16).replace('T', ' ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <Pagination {...pgWastage} onChange={pgWastage.setPage} />
          </div>
        </div>
      )}

      {tab === 'reports' && (
        <div className="space-y-5">
          <div className="card flex flex-wrap items-end justify-between gap-3 p-4 print:hidden">
            <div className="flex flex-wrap items-end gap-3">
              {scopeBranches.length > 1 && (
                <Field label="Branch scope">
                  <select className="input min-w-52" value={reportBranch} onChange={(e) => setReportBranch(e.target.value)}>
                    <option value="All">All authorized branches</option>
                    {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                </Field>
              )}
              <div className="text-xs text-slate-500 pb-2">
                Alert threshold: <strong>{alertDays} days</strong>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-ghost text-xs" disabled={!!exporting} onClick={() => handleExport('pdf')}>
                <Download size={14} /> {exporting === 'pdf' ? 'Exporting PDF…' : 'Export PDF'}
              </button>
              <button type="button" className="btn-ghost text-xs" disabled={!!exporting} onClick={() => handleExport('xlsx')}>
                <FileSpreadsheet size={14} /> {exporting === 'xlsx' ? 'Exporting Excel…' : 'Export Excel'}
              </button>
              <button type="button" className="btn-primary text-xs" onClick={() => window.print()}>
                <Printer size={14} /> Print Report
              </button>
            </div>
          </div>

          <div className="card overflow-hidden print:border-0 print:shadow-none">
            <div className="border-b border-slate-100 px-5 py-4">
              <h3 className="text-base font-bold text-slate-900">Branch-wise Expiry &amp; Wastage Report</h3>
              <p className="text-xs text-slate-500">Synchronized batch inventory summary across your authorized outlets</p>
            </div>
            {overview?.branchReport?.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[820px]">
                  <thead className="bg-slate-50">
                    <tr>
                      <th className="th">Branch</th>
                      <th className="th text-right">Total Batches</th>
                      <th className="th text-right">Expired</th>
                      <th className="th text-right">Expiring Soon</th>
                      <th className="th text-right">Safe</th>
                      <th className="th text-right">Eligible Qty</th>
                      <th className="th text-right">Expired Qty</th>
                      <th className="th text-right">Wastage Qty</th>
                      <th className="th text-right">Wastage Cost</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {overview.branchReport.map((row) => (
                      <tr key={row.branchId} className="hover:bg-slate-50">
                        <td className="td font-semibold text-slate-900">{row.branchName}</td>
                        <td className="td text-right">{row.totalBatches}</td>
                        <td className="td text-right font-semibold text-red-700">{row.expiredBatches}</td>
                        <td className="td text-right font-semibold text-amber-700">{row.expiringSoonBatches}</td>
                        <td className="td text-right font-semibold text-emerald-700">{row.safeBatches}</td>
                        <td className="td text-right">{row.eligibleQuantity}</td>
                        <td className="td text-right text-red-600">{row.expiredQuantity}</td>
                        <td className="td text-right">{row.wastageQuantity}</td>
                        <td className="td text-right font-semibold text-red-700">{fmtINR(row.wastageCost)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState title="No branch expiry data" />
            )}
          </div>
        </div>
      )}

      {/* Add Batch Modal */}
      <Modal
        open={addOpen}
        onClose={() => !busy && setAddOpen(false)}
        size="lg"
        title="Add Stock Batch"
        subtitle="Ingredients are fetched from Inventory, Menu & Recipes. Adding a batch updates Inventory atomically."
        footer={
          <>
            <button className="btn-ghost" disabled={busy} onClick={() => setAddOpen(false)}>Cancel</button>
            <button className="btn-primary" disabled={busy} onClick={saveBatch}>
              {busy && <Spinner />} Save Batch &amp; Sync Inventory
            </button>
          </>
        }
      >
        {batchForm && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Branch *">
              <select className="input" value={batchForm.branchId} onChange={(e) => handleBranchChangeInBatchForm(e.target.value)}>
                {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
            <Field label="Ingredient (from Inventory & Recipes) *">
              <select
                className="input"
                value={batchForm.ingredientKey}
                onChange={(e) => handleIngredientSelect(e.target.value)}
              >
                <option value="">Select ingredient…</option>
                {branchIngredientsForForm.map((ing) => (
                  <option key={`${ing.name}::${ing.unit}`} value={`${ing.name}::${ing.unit}`}>
                    {ing.name} ({ing.unit}) · {ing.sources.join(' + ')}
                  </option>
                ))}
              </select>
            </Field>
            {selectedIngMeta?.menuItems?.length > 0 && (
              <div className="rounded-lg border border-brand-100 bg-brand-50/50 px-3 py-2 text-xs text-brand-900 sm:col-span-2">
                Used in Menu Recipes: <strong>{selectedIngMeta.menuItems.join(', ')}</strong> · Current Inventory: <strong>{selectedIngMeta.availableQuantity} {selectedIngMeta.unit}</strong>
              </div>
            )}
            <Field label="Batch Number *">
              <input className="input font-mono" value={batchForm.batchNumber} onChange={(e) => setBatchForm({ ...batchForm, batchNumber: e.target.value })} placeholder="e.g. BAT-2612-001" />
            </Field>
            <Field label="Supplier">
              <select className="input" value={batchForm.supplierId} onChange={(e) => setBatchForm({ ...batchForm, supplierId: e.target.value })}>
                <option value="">No supplier / Direct</option>
                {branchSuppliersForForm.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </Field>
            <Field label="Received Date *">
              <input type="date" className="input" value={batchForm.receivedDate} onChange={(e) => setBatchForm({ ...batchForm, receivedDate: e.target.value })} />
            </Field>
            <Field label="Expiry Date *">
              <input type="date" className="input" value={batchForm.expiryDate} onChange={(e) => setBatchForm({ ...batchForm, expiryDate: e.target.value })} />
            </Field>
            <Field label={`Quantity (${batchForm.unit}) *`}>
              <input type="number" min="0.01" step="0.01" className="input" value={batchForm.quantity} onChange={(e) => setBatchForm({ ...batchForm, quantity: e.target.value })} placeholder="Enter batch quantity" />
            </Field>
            <Field label="Unit Cost (₹)">
              <input type="number" min="0" step="0.01" className="input" value={batchForm.unitCost} onChange={(e) => setBatchForm({ ...batchForm, unitCost: e.target.value })} />
            </Field>
            <Field label="Category">
              <select className="input" value={batchForm.category} onChange={(e) => setBatchForm({ ...batchForm, category: e.target.value })}>
                {CATEGORIES.map((c) => <option key={c}>{c}</option>)}
              </select>
            </Field>
            <Field label="Notes (optional)">
              <input className="input" value={batchForm.notes} onChange={(e) => setBatchForm({ ...batchForm, notes: e.target.value })} placeholder="Storage temp, invoice ref, etc." />
            </Field>
          </div>
        )}
      </Modal>

      {/* FEFO Deduction Modal */}
      <Modal
        open={fefoOpen}
        onClose={() => !busy && setFefoOpen(false)}
        size="md"
        title="FEFO Stock Deduction"
        subtitle="First Expiry, First Out — automatically skips expired batches and updates Inventory"
        footer={
          <>
            <button className="btn-ghost" disabled={busy} onClick={() => setFefoOpen(false)}>Cancel</button>
            <button className="btn-primary" disabled={busy || !fefoForm.inventoryId} onClick={submitFefoDeduct}>
              {busy && <Spinner />} Deduct via FEFO
            </button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Branch">
              <select
                className="input"
                value={fefoForm.branchId}
                onChange={(e) => {
                  const bid = e.target.value;
                  const first = inventory.find((i) => i.branchId === bid && i.quantity > 0);
                  setFefoForm({ ...fefoForm, branchId: bid, inventoryId: first?.id || '' });
                }}
              >
                {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
            <Field label="Inventory Item">
              <select className="input" value={fefoForm.inventoryId} onChange={(e) => setFefoForm({ ...fefoForm, inventoryId: e.target.value })}>
                <option value="">Select item…</option>
                {inventory.filter((i) => i.branchId === fefoForm.branchId).map((i) => (
                  <option key={i.id} value={i.id}>{i.name} ({i.quantity} {i.unit} eligible)</option>
                ))}
              </select>
            </Field>
            <Field label="Quantity to Deduct *">
              <input type="number" min="0.01" step="0.01" className="input" value={fefoForm.quantity} onChange={(e) => setFefoForm({ ...fefoForm, quantity: e.target.value })} />
            </Field>
            <Field label="Reason">
              <input className="input" value={fefoForm.reason} onChange={(e) => setFefoForm({ ...fefoForm, reason: e.target.value })} />
            </Field>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            <p className="mb-2 text-xs font-semibold text-slate-700">FEFO Deduction Queue (Soonest-Expiring Non-Expired Batches First)</p>
            {fefoPreviewBatches.length ? (
              <ul className="space-y-1.5 text-xs">
                {fefoPreviewBatches.map((b, idx) => (
                  <li key={b.id} className="flex items-center justify-between rounded-lg bg-white px-3 py-1.5">
                    <span><strong className="text-brand-700">#{idx + 1}</strong> · <span className="font-mono">{b.batch_number}</span> (exp {b.expiry_date})</span>
                    <span className="font-semibold">{b.available_quantity} {b.unit}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-red-600">No non-expired eligible batches available for this item.</p>
            )}
          </div>
        </div>
      </Modal>

      {/* Single Batch Deduct Modal */}
      <Modal
        open={!!deductBatch}
        onClose={() => !busy && setDeductBatch(null)}
        size="sm"
        title={`Deduct Batch · ${deductBatch?.batch_number || ''}`}
        subtitle={deductBatch ? `${deductBatch.ingredient_name} · Available: ${deductBatch.available_quantity} ${deductBatch.unit}` : ''}
        footer={
          <>
            <button className="btn-ghost" disabled={busy} onClick={() => setDeductBatch(null)}>Cancel</button>
            <button className="btn-primary" disabled={busy} onClick={submitSingleDeduct}>
              {busy && <Spinner />} Confirm Deduction
            </button>
          </>
        }
      >
        {deductBatch && (
          <div className="space-y-4">
            <Field label={`Quantity (${deductBatch.unit}) *`}>
              <input type="number" min="0.01" max={deductBatch.available_quantity} step="0.01" className="input" value={deductQty} onChange={(e) => setDeductQty(e.target.value)} />
            </Field>
            <Field label="Reason">
              <input className="input" value={deductReason} onChange={(e) => setDeductReason(e.target.value)} />
            </Field>
          </div>
        )}
      </Modal>

      {/* Mark Wastage Modal */}
      <Modal
        open={!!wastageTarget}
        onClose={() => !busy && setWastageTarget(null)}
        size="sm"
        title={`Mark Wastage · ${wastageTarget?.batch_number || ''}`}
        subtitle={wastageTarget ? `${wastageTarget.ingredient_name} · Remaining: ${wastageTarget.available_quantity} ${wastageTarget.unit}` : ''}
        footer={
          <>
            <button className="btn-ghost" disabled={busy} onClick={() => setWastageTarget(null)}>Cancel</button>
            <button className="btn-danger" disabled={busy} onClick={submitWastage}>
              {busy && <Spinner />} Record Wastage
            </button>
          </>
        }
      >
        {wastageTarget && (
          <div className="space-y-4">
            <Field label={`Wastage Quantity (${wastageTarget.unit}) *`}>
              <input
                type="number"
                min="0.01"
                max={wastageTarget.available_quantity}
                step="0.01"
                className="input"
                value={wastageForm.quantity}
                onChange={(e) => setWastageForm({ ...wastageForm, quantity: e.target.value })}
              />
            </Field>
            <Field label="Reason *">
              <select className="input" value={wastageForm.reason} onChange={(e) => setWastageForm({ ...wastageForm, reason: e.target.value })}>
                {WASTAGE_REASONS.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
            </Field>
            <Field label={`Unit Cost (₹ per ${wastageTarget.unit})`}>
              <input
                type="number"
                min="0"
                step="0.01"
                className="input"
                value={wastageForm.unitCost}
                onChange={(e) => setWastageForm({ ...wastageForm, unitCost: e.target.value })}
              />
            </Field>
            <Field label="Notes (optional)">
              <textarea
                className="input min-h-16"
                value={wastageForm.notes}
                onChange={(e) => setWastageForm({ ...wastageForm, notes: e.target.value })}
                placeholder="Condition or disposal details"
              />
            </Field>
          </div>
        )}
      </Modal>
    </>
  );
}
