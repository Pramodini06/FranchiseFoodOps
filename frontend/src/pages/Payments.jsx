import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Banknote,
  CheckCircle2,
  Clock,
  CreditCard,
  Download,
  Eye,
  FileSpreadsheet,
  FileText,
  IndianRupee,
  Landmark,
  Printer,
  RefreshCw,
  RotateCcw,
  Search,
  Smartphone,
  Wallet,
} from 'lucide-react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { api, apiDownload } from '../api';
import { useAuth } from '../context/AuthContext';
import { useData } from '../context/DataContext';
import { useToast } from '../context/ToastContext';
import { usePagination, useScope } from '../hooks';
import { PAYMENT_METHOD_OPTIONS, PAYMENT_STATUS_LIST } from '../data/payments';
import { fmtDate, fmtINR, fmtShort } from '../utils/format';
import StatCard from '../components/ui/StatCard';
import StatusBadge from '../components/ui/StatusBadge';
import Pagination from '../components/ui/Pagination';
import Modal from '../components/ui/Modal';
import { CardSkeleton, EmptyState, Field, PageHeader, TableSkeleton } from '../components/ui/misc';
import PaymentDetailModal from '../components/payments/PaymentDetailModal';
import RefundModal from '../components/payments/RefundModal';
import RazorpayCheckoutModal from '../components/payments/RazorpayCheckoutModal';

const TABS = [
  ['overview', 'Payment Overview', IndianRupee],
  ['transactions', 'Transactions', CreditCard],
  ['methods', 'Payment Methods', Wallet],
  ['refunds', 'Refund Management', RotateCcw],
  ['reports', 'Payment Reports', FileText],
];

const REPORT_TYPES = [
  { key: 'daily', label: 'Daily Collection' },
  { key: 'weekly', label: 'Weekly Collection' },
  { key: 'monthly', label: 'Monthly Collection' },
  { key: 'branch', label: 'Branch-wise Report' },
  { key: 'method', label: 'Payment Method Report' },
  { key: 'failed', label: 'Failed Payments Report' },
  { key: 'refund', label: 'Refund Report' },
];

const TX_SORT_OPTIONS = [
  { value: 'date:desc', label: 'Date: Newest first' },
  { value: 'date:asc', label: 'Date: Oldest first' },
  { value: 'amount:desc', label: 'Amount: High to Low' },
  { value: 'amount:asc', label: 'Amount: Low to High' },
  { value: 'status:asc', label: 'Status (A–Z)' },
  { value: 'method:asc', label: 'Method (A–Z)' },
  { value: 'branch:asc', label: 'Branch (A–Z)' },
  { value: 'customer:asc', label: 'Customer (A–Z)' },
  { value: 'id:asc', label: 'Payment ID' },
];

const REFUND_SORT_OPTIONS = [
  { value: 'date:desc', label: 'Date: Newest first' },
  { value: 'date:asc', label: 'Date: Oldest first' },
  { value: 'amount:desc', label: 'Amount: High to Low' },
  { value: 'amount:asc', label: 'Amount: Low to High' },
  { value: 'type:asc', label: 'Refund Type' },
  { value: 'branch:asc', label: 'Branch (A–Z)' },
];

const METHOD_COLORS = ['#2f6243', '#3f7353', '#6c9677', '#bd9144', '#7d729d'];
const tipStyle = { borderRadius: 12, border: '1px solid #e5e9e1', fontSize: 12 };

export default function Payments() {
  const { roleKey } = useAuth();
  const { refresh: refreshGlobal } = useData();
  const { scopeBranches } = useScope();
  const toast = useToast();

  const [tab, setTab] = useState('overview');
  const [loading, setLoading] = useState(true);
  const [config, setConfig] = useState(null);
  const [overviewRange, setOverviewRange] = useState('daily');
  const [overviewBranch, setOverviewBranch] = useState('All');
  const [overview, setOverview] = useState(null);

  const [payments, setPayments] = useState([]);
  const [refunds, setRefunds] = useState([]);

  // Transaction filters & sorting
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('All');
  const [methodFilter, setMethodFilter] = useState('All');
  const [branchFilter, setBranchFilter] = useState('All');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [txSortBy, setTxSortBy] = useState('date');
  const [txSortDir, setTxSortDir] = useState('desc');

  // Refund filters & sorting
  const [refundSearch, setRefundSearch] = useState('');
  const [refundBranch, setRefundBranch] = useState('All');
  const [refSortBy, setRefSortBy] = useState('date');
  const [refSortDir, setRefSortDir] = useState('desc');

  // Reports state
  const [reportType, setReportType] = useState('daily');
  const [reportBranch, setReportBranch] = useState('All');
  const [reportFrom, setReportFrom] = useState('');
  const [reportTo, setReportTo] = useState('');
  const [reportData, setReportData] = useState(null);
  const [exporting, setExporting] = useState('');

  // Modals
  const [detailPayment, setDetailPayment] = useState(null);
  const [refundTarget, setRefundTarget] = useState(null);
  const [pickRefundOpen, setPickRefundOpen] = useState(false);
  const [pickPaymentId, setPickPaymentId] = useState('');
  const [checkoutSession, setCheckoutSession] = useState(null);

  const canRefund = config?.permissions?.canRefund ?? roleKey !== 'staff';
  const canExport = config?.permissions?.canExport ?? roleKey !== 'staff';

  const loadCore = useCallback(async () => {
    setLoading(true);
    try {
      const qsTx = new URLSearchParams();
      if (search.trim()) qsTx.set('search', search.trim());
      if (statusFilter !== 'All') qsTx.set('status', statusFilter);
      if (methodFilter !== 'All') qsTx.set('method', methodFilter);
      if (branchFilter !== 'All') qsTx.set('branchId', branchFilter);
      if (dateFrom) qsTx.set('dateFrom', dateFrom);
      if (dateTo) qsTx.set('dateTo', dateTo);
      qsTx.set('sortBy', txSortBy);
      qsTx.set('sortDir', txSortDir);

      const qsRef = new URLSearchParams();
      if (refundSearch.trim()) qsRef.set('search', refundSearch.trim());
      if (refundBranch !== 'All') qsRef.set('branchId', refundBranch);
      qsRef.set('sortBy', refSortBy);
      qsRef.set('sortDir', refSortDir);

      const [cfg, ov, txList, refList] = await Promise.all([
        api('/payments/config'),
        api(`/payments/overview?range=${overviewRange}&branchId=${encodeURIComponent(overviewBranch)}`),
        api(`/payments?${qsTx.toString()}`),
        api(`/refunds?${qsRef.toString()}`),
      ]);
      setConfig(cfg);
      setOverview(ov);
      setPayments(txList);
      setRefunds(refList);
    } catch (err) {
      toast.error(err.message || 'Could not load payment records');
    } finally {
      setLoading(false);
    }
  }, [overviewRange, overviewBranch, search, statusFilter, methodFilter, branchFilter, dateFrom, dateTo, txSortBy, txSortDir, refundSearch, refundBranch, refSortBy, refSortDir]); // eslint-disable-line

  useEffect(() => {
    loadCore();
  }, [loadCore]);

  const loadReport = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ reportType, branchId: reportBranch });
      if (reportFrom) qs.set('dateFrom', reportFrom);
      if (reportTo) qs.set('dateTo', reportTo);
      const data = await api(`/payments/reports?${qs.toString()}`);
      setReportData(data);
    } catch (err) {
      toast.error(err.message || 'Could not load report');
    }
  }, [reportType, reportBranch, reportFrom, reportTo]); // eslint-disable-line

  useEffect(() => {
    if (tab === 'reports') loadReport();
  }, [tab, loadReport]);

  const refreshAll = async () => {
    await Promise.all([loadCore(), refreshGlobal()]);
    if (detailPayment) {
      try {
        setDetailPayment(await api(`/payments/${detailPayment.id}`));
      } catch {
        setDetailPayment(null);
      }
    }
    if (tab === 'reports') await loadReport();
  };

  const openDetail = async (paymentId) => {
    try {
      const detail = await api(`/payments/${paymentId}`);
      setDetailPayment(detail);
    } catch (err) {
      toast.error(err.message || 'Could not open payment details');
    }
  };

  const quickCollect = async (payment) => {
    try {
      await api(`/payments/${payment.id}/collect`, { method: 'POST', body: JSON.stringify({}) });
      toast.success(`Payment ${payment.id} marked as collected.`);
      await refreshAll();
    } catch (err) {
      toast.error(err.message || 'Could not collect payment');
    }
  };

  const quickRetry = async (payment) => {
    try {
      const res = await api(`/payments/${payment.id}/retry`, { method: 'POST', body: JSON.stringify({}) });
      setCheckoutSession({
        payment: res.payment,
        gateway: res.gateway,
        customerName: payment.customerName,
        customerPhone: payment.customerPhone,
      });
    } catch (err) {
      toast.error(err.message || 'Could not retry payment');
    }
  };

  const handleExport = async (format) => {
    setExporting(format);
    try {
      const qs = new URLSearchParams({ reportType, format, branchId: reportBranch });
      if (reportFrom) qs.set('dateFrom', reportFrom);
      if (reportTo) qs.set('dateTo', reportTo);
      await apiDownload(`/payments/reports/export?${qs.toString()}`, `foodops-payment-${reportType}.${format}`);
      toast.success(`Downloaded ${format.toUpperCase()} report.`);
    } catch (err) {
      toast.error(err.message || 'Export failed');
    } finally {
      setExporting('');
    }
  };

  const toggleTxSort = (field) => {
    if (txSortBy === field) {
      setTxSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
    } else {
      setTxSortBy(field);
      setTxSortDir(field === 'date' || field === 'amount' ? 'desc' : 'asc');
    }
  };

  const toggleRefSort = (field) => {
    if (refSortBy === field) {
      setRefSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
    } else {
      setRefSortBy(field);
      setRefSortDir(field === 'date' || field === 'amount' ? 'desc' : 'asc');
    }
  };

  const renderSortIcon = (activeField, activeDir, field) => {
    if (activeField !== field) return <ArrowUpDown size={12} className="opacity-40" />;
    return activeDir === 'asc' ? <ArrowUp size={12} className="text-brand-700" /> : <ArrowDown size={12} className="text-brand-700" />;
  };

  const pgTx = usePagination(payments, 10);
  const pgRef = usePagination(refunds, 10);

  const refundablePayments = useMemo(
    () => payments.filter((p) => ['Success', 'Partially Refunded'].includes(p.status) && p.refundable_amount > 0),
    [payments],
  );

  const cards = overview?.cards;
  const fullRefundCount = refunds.filter((r) => r.refund_type === 'Full').length;
  const partialRefundCount = refunds.filter((r) => r.refund_type === 'Partial').length;
  const refundVolume = refunds.reduce((s, r) => s + Number(r.amount || 0), 0);

  return (
    <>
      <div className="print:hidden">
        <PageHeader
          title="Payment Management"
          subtitle="Track collections, Razorpay test transactions, refunds and financial reports"
          actions={
            <div className="flex flex-wrap gap-2">
              {canRefund && refundablePayments.length > 0 && (
                <button
                  className="btn-ghost"
                  onClick={() => {
                    setPickPaymentId(refundablePayments[0]?.id || '');
                    setPickRefundOpen(true);
                  }}
                >
                  <RotateCcw size={15} /> Issue refund
                </button>
              )}
              <Link to="/orders" className="btn-primary">
                <CreditCard size={15} /> New order checkout
              </Link>
            </div>
          }
        />

        <div className="mb-5 flex flex-wrap gap-2">
          {TABS.map(([key, label, Icon]) => (
            <button
              key={key}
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

      {tab === 'overview' && (
        <div className="space-y-6">
          {loading && !overview ? (
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {[1, 2, 3, 4, 5, 6].map((i) => <CardSkeleton key={i} />)}
            </div>
          ) : (
            <>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                <StatCard
                  icon={CreditCard}
                  tone="brand"
                  label="Total Payments"
                  value={cards?.totalPayments?.count ?? 0}
                  hint={`Total initiated value ${fmtINR(cards?.totalPayments?.amount ?? 0)}`}
                />
                <StatCard
                  icon={CheckCircle2}
                  tone="emerald"
                  label="Successful Payments"
                  value={fmtINR(cards?.successfulPayments?.amount ?? 0)}
                  hint={`${cards?.successfulPayments?.count ?? 0} settled transaction(s)`}
                />
                <StatCard
                  icon={Clock}
                  tone="amber"
                  label="Pending Payments"
                  value={fmtINR(cards?.pendingPayments?.amount ?? 0)}
                  hint={`${cards?.pendingPayments?.count ?? 0} awaiting settlement`}
                />
                <StatCard
                  icon={AlertTriangle}
                  tone="violet"
                  label="Failed Payments"
                  value={cards?.failedPayments?.count ?? 0}
                  hint={`Failed volume ${fmtINR(cards?.failedPayments?.amount ?? 0)}`}
                />
                <StatCard
                  icon={RotateCcw}
                  tone="sky"
                  label="Total Refunds"
                  value={fmtINR(cards?.totalRefunds?.amount ?? 0)}
                  hint={`${cards?.totalRefunds?.count ?? 0} processed refund(s)`}
                />
                <StatCard
                  icon={IndianRupee}
                  tone="emerald"
                  label="Today's Collection"
                  value={fmtINR(cards?.todaysCollection?.amount ?? 0)}
                  hint={`${cards?.todaysCollection?.count ?? 0} successful today`}
                />
              </div>

              <div className="grid gap-6 xl:grid-cols-3">
                <div className="card p-5 xl:col-span-2">
                  <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <h3 className="font-semibold">Payment Collection Trends</h3>
                      <p className="text-xs text-slate-500">Collected vs refunded volume from database records ({overviewRange})</p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {scopeBranches.length > 1 && (
                        <select className="input py-1.5 text-xs" value={overviewBranch} onChange={(e) => setOverviewBranch(e.target.value)}>
                          <option value="All">All branches</option>
                          {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.short || b.name}</option>)}
                        </select>
                      )}
                      <div className="flex rounded-lg bg-slate-100 p-1">
                        {['daily', 'weekly', 'monthly'].map((r) => (
                          <button
                            key={r}
                            onClick={() => setOverviewRange(r)}
                            className={`rounded-md px-3 py-1 text-xs font-medium capitalize transition ${overviewRange === r ? 'bg-white text-brand-700 shadow-sm' : 'text-slate-500'}`}
                          >
                            {r}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                  <div className="h-72">
                    <ResponsiveContainer>
                      <AreaChart data={overview?.trends || []} margin={{ left: -10, right: 8 }}>
                        <defs>
                          <linearGradient id="payCollected" x1="0" y1="0" x2="0" y2="1">
                            <stop offset="5%" stopColor="#3f7353" stopOpacity={0.28} />
                            <stop offset="95%" stopColor="#3f7353" stopOpacity={0} />
                          </linearGradient>
                        </defs>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
                        <XAxis dataKey="label" tick={{ fontSize: 12 }} axisLine={false} tickLine={false} />
                        <YAxis tickFormatter={fmtShort} tick={{ fontSize: 12 }} axisLine={false} tickLine={false} />
                        <Tooltip formatter={(v, name) => [fmtINR(v), name]} contentStyle={tipStyle} />
                        <Area type="monotone" dataKey="collected" name="Collected" stroke="#2f6243" strokeWidth={2.5} fill="url(#payCollected)" />
                        <Area type="monotone" dataKey="refunded" name="Refunded" stroke="#a6675d" strokeWidth={2} fill="transparent" />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                <div className="card p-5">
                  <h3 className="font-semibold">Payment Methods</h3>
                  <p className="mb-2 text-xs text-slate-500">Collected revenue share by method</p>
                  {overview?.methodBreakdown?.some((m) => m.amount > 0) ? (
                    <>
                      <div className="h-52">
                        <ResponsiveContainer>
                          <PieChart>
                            <Pie
                              data={overview.methodBreakdown.filter((m) => m.amount > 0)}
                              dataKey="amount"
                              nameKey="method"
                              innerRadius={48}
                              outerRadius={78}
                              paddingAngle={3}
                            >
                              {overview.methodBreakdown.filter((m) => m.amount > 0).map((entry, idx) => (
                                <Cell key={entry.method} fill={METHOD_COLORS[idx % METHOD_COLORS.length]} />
                              ))}
                            </Pie>
                            <Tooltip formatter={(v) => [fmtINR(v), 'Collected']} contentStyle={tipStyle} />
                          </PieChart>
                        </ResponsiveContainer>
                      </div>
                      <ul className="mt-2 space-y-2 text-xs">
                        {overview.methodBreakdown.map((m, idx) => (
                          <li key={m.method} className="flex items-center justify-between">
                            <span className="flex items-center gap-2">
                              <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: METHOD_COLORS[idx % METHOD_COLORS.length] }} />
                              <span className="font-medium text-slate-700">{m.method}</span>
                            </span>
                            <span className="font-semibold text-slate-900">{fmtINR(m.amount)} ({m.successCount})</span>
                          </li>
                        ))}
                      </ul>
                    </>
                  ) : (
                    <EmptyState title="No settled payments yet" text="Complete a payment to view method breakdown." />
                  )}
                </div>
              </div>

              <div className="card p-5">
                <div className="mb-4">
                  <h3 className="font-semibold">Branch-wise Collection</h3>
                  <p className="text-xs text-slate-500">Gross collected vs refunded across your authorized branches</p>
                </div>
                {overview?.branchCollection?.length ? (
                  <div className="h-64">
                    <ResponsiveContainer>
                      <BarChart data={overview.branchCollection} layout="vertical" margin={{ left: 12, right: 16 }}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" horizontal={false} />
                        <XAxis type="number" tickFormatter={fmtShort} tick={{ fontSize: 11 }} axisLine={false} tickLine={false} />
                        <YAxis type="category" dataKey="name" width={96} tick={{ fontSize: 12 }} axisLine={false} tickLine={false} />
                        <Tooltip formatter={(v, name) => [fmtINR(v), name]} contentStyle={tipStyle} cursor={{ fill: '#eff4ef' }} />
                        <Bar dataKey="collected" name="Collected" fill="#3f7353" radius={[0, 6, 6, 0]} barSize={18} />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                ) : (
                  <EmptyState title="No branch collection data" />
                )}
              </div>
            </>
          )}
        </div>
      )}

      {tab === 'transactions' && (
        <div className="card">
          <div className="flex flex-col gap-3 border-b border-slate-100 p-4">
            <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-5">
              <div className="relative lg:col-span-2">
                <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  className="input pl-9"
                  placeholder="Search Payment ID, Order ID, Txn ID, customer…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
              <select className="input" aria-label="Filter by status" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="All">All statuses</option>
                {PAYMENT_STATUS_LIST.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <select className="input" aria-label="Filter by method" value={methodFilter} onChange={(e) => setMethodFilter(e.target.value)}>
                <option value="All">All methods</option>
                {PAYMENT_METHOD_OPTIONS.map((m) => <option key={m.key} value={m.key}>{m.key}</option>)}
              </select>
              <select
                className="input"
                aria-label="Sort transactions"
                value={`${txSortBy}:${txSortDir}`}
                onChange={(e) => {
                  const [f, d] = e.target.value.split(':');
                  setTxSortBy(f);
                  setTxSortDir(d);
                }}
              >
                {TX_SORT_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              {scopeBranches.length > 1 && (
                <select className="input w-full sm:w-52" aria-label="Filter by branch" value={branchFilter} onChange={(e) => setBranchFilter(e.target.value)}>
                  <option value="All">All branches</option>
                  {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
              )}
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-slate-500">From</span>
                <input type="date" aria-label="From date" className="input w-auto" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
              </div>
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-slate-500">To</span>
                <input type="date" aria-label="To date" className="input w-auto" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
              </div>
              {(search || statusFilter !== 'All' || methodFilter !== 'All' || branchFilter !== 'All' || dateFrom || dateTo) && (
                <button
                  type="button"
                  className="btn-ghost px-3 py-1.5 text-xs"
                  onClick={() => {
                    setSearch('');
                    setStatusFilter('All');
                    setMethodFilter('All');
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
            <TableSkeleton rows={8} />
          ) : payments.length === 0 ? (
            <EmptyState title="No payments found" text="Try adjusting your search or filter criteria." />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[1040px]">
                <thead className="bg-slate-50">
                  <tr>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('id')} className="inline-flex items-center gap-1 hover:text-slate-800">Payment ID {renderSortIcon(txSortBy, txSortDir, 'id')}</button></th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('customer')} className="inline-flex items-center gap-1 hover:text-slate-800">Order / Customer {renderSortIcon(txSortBy, txSortDir, 'customer')}</button></th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('branch')} className="inline-flex items-center gap-1 hover:text-slate-800">Branch {renderSortIcon(txSortBy, txSortDir, 'branch')}</button></th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('method')} className="inline-flex items-center gap-1 hover:text-slate-800">Method {renderSortIcon(txSortBy, txSortDir, 'method')}</button></th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('amount')} className="inline-flex items-center gap-1 hover:text-slate-800">Amount {renderSortIcon(txSortBy, txSortDir, 'amount')}</button></th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('status')} className="inline-flex items-center gap-1 hover:text-slate-800">Status {renderSortIcon(txSortBy, txSortDir, 'status')}</button></th>
                    <th className="th">Transaction Ref</th>
                    <th className="th"><button type="button" onClick={() => toggleTxSort('date')} className="inline-flex items-center gap-1 hover:text-slate-800">Date {renderSortIcon(txSortBy, txSortDir, 'date')}</button></th>
                    <th className="th text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {pgTx.slice.map((p) => {
                    const canCollect = p.status === 'Pending' && ['cod', 'pay_at_restaurant'].includes(p.payment_channel) && p.orderStatus !== 'Cancelled';
                    const canRetry = ['Failed', 'Cancelled', 'Pending'].includes(p.status) && p.gateway === 'razorpay' && p.orderStatus !== 'Cancelled';
                    const canRef = canRefund && ['Success', 'Partially Refunded'].includes(p.status) && p.refundable_amount > 0;
                    return (
                      <tr key={p.id} className="hover:bg-slate-50">
                        <td className="td font-semibold text-slate-900">
                          <p>{p.id}</p>
                          <p className="text-[11px] font-normal text-slate-400">{p.attemptCount || 1} attempt(s)</p>
                        </td>
                        <td className="td">
                          <p className="font-medium text-slate-800">{p.order_id} · {p.customerName}</p>
                          <p className="text-xs text-slate-400">{p.customerPhone} · {p.orderType}</p>
                        </td>
                        <td className="td text-slate-600">{p.branchShort || p.branchName}</td>
                        <td className="td">
                          <p className="font-medium text-slate-800">{p.payment_method}</p>
                          <p className="text-xs text-slate-400">{p.payment_submethod}</p>
                        </td>
                        <td className="td">
                          <p className="font-semibold text-slate-900">{fmtINR(p.amount)}</p>
                          {p.refunded_amount > 0 && <p className="text-[11px] text-red-600">-{fmtINR(p.refunded_amount)} refunded</p>}
                        </td>
                        <td className="td"><StatusBadge status={p.status} /></td>
                        <td className="td font-mono text-xs text-slate-500">
                          <p className="max-w-[170px] truncate">{p.transaction_id || p.gateway_reference || '—'}</p>
                        </td>
                        <td className="td text-xs text-slate-500">{fmtDate(p.created_at)}</td>
                        <td className="td">
                          <div className="flex justify-end gap-1">
                            {canCollect && (
                              <button className="icon-btn text-emerald-700 hover:bg-emerald-50" title="Collect Cash" onClick={() => quickCollect(p)}>
                                <Banknote size={16} />
                              </button>
                            )}
                            {canRetry && (
                              <button className="icon-btn text-brand-700 hover:bg-brand-50" title="Retry Payment" onClick={() => quickRetry(p)}>
                                <RefreshCw size={15} />
                              </button>
                            )}
                            {canRef && (
                              <button className="icon-btn text-red-600 hover:bg-red-50" title="Issue Refund" onClick={() => setRefundTarget(p)}>
                                <RotateCcw size={15} />
                              </button>
                            )}
                            <button className="icon-btn" title="View Details" onClick={() => openDetail(p.id)}>
                              <Eye size={16} />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          {!loading && <Pagination {...pgTx} onChange={pgTx.setPage} />}
        </div>
      )}

      {tab === 'methods' && (
        <div className="space-y-6">
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {PAYMENT_METHOD_OPTIONS.map((m) => {
              const Icon = m.key === 'UPI' ? Smartphone : m.key === 'Net Banking' ? Landmark : m.key === 'Cash on Delivery' ? Banknote : CreditCard;
              const stat = overview?.methodBreakdown?.find((x) => x.method === m.key) || { count: 0, successCount: 0, amount: 0 };
              const subStats = (overview?.submethodBreakdown || []).filter((s) => s.method === m.key);
              return (
                <div key={m.key} className="card p-5">
                  <div className="flex items-start justify-between">
                    <div className="flex items-center gap-3">
                      <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-brand-50 text-brand-700">
                        <Icon size={20} />
                      </span>
                      <div>
                        <h3 className="font-semibold text-slate-900">{m.label}</h3>
                        <p className="text-xs text-slate-500">{m.description}</p>
                      </div>
                    </div>
                    <span className="rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700">Active</span>
                  </div>
                  <div className="mt-4 grid grid-cols-2 gap-3 rounded-xl bg-slate-50 p-3 text-xs">
                    <div>
                      <p className="text-slate-500">Collected</p>
                      <p className="mt-0.5 text-base font-bold text-slate-900">{fmtINR(stat.amount)}</p>
                    </div>
                    <div>
                      <p className="text-slate-500">Success / Total</p>
                      <p className="mt-0.5 text-base font-bold text-slate-900">{stat.successCount} / {stat.count}</p>
                    </div>
                  </div>
                  <div className="mt-4 space-y-1.5">
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Supported Options</p>
                    {m.submethods.map((sub) => {
                      const sRow = subStats.find((x) => x.submethod === sub);
                      return (
                        <div key={sub} className="flex items-center justify-between rounded-lg border border-slate-100 px-3 py-1.5 text-xs">
                          <span className="font-medium text-slate-700">{sub}</span>
                          <span className="text-slate-500">{sRow ? `${sRow.successCount} txns · ${fmtINR(sRow.amount)}` : '0 txns'}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="card p-5">
            <h3 className="font-semibold text-slate-900">Razorpay Payment Gateway Configuration</h3>
            <p className="mt-1 text-xs text-slate-500">Credentials are loaded exclusively from server environment variables. Sensitive card and UPI credentials are never persisted.</p>
            <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3"><dt className="text-xs text-slate-500">Gateway Mode</dt><dd className="mt-0.5 font-semibold">{config?.gateway?.label || 'Razorpay Test Mode'}</dd></div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3"><dt className="text-xs text-slate-500">Public Test Key</dt><dd className="mt-0.5 font-mono text-xs">{config?.gateway?.keyId || 'rzp_test_...'}</dd></div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3"><dt className="text-xs text-slate-500">Signature Verification</dt><dd className="mt-0.5 font-semibold text-emerald-700">HMAC-SHA256 Enforced</dd></div>
              <div className="rounded-xl border border-slate-100 bg-slate-50 p-3"><dt className="text-xs text-slate-500">Webhook Endpoint</dt><dd className="mt-0.5 font-mono text-xs">/api/payments/webhook</dd></div>
            </dl>
          </div>
        </div>
      )}

      {tab === 'refunds' && (
        <div className="space-y-5">
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard icon={RotateCcw} tone="sky" label="Total Refunds" value={refunds.length} />
            <StatCard icon={IndianRupee} tone="brand" label="Refunded Volume" value={fmtINR(refundVolume)} />
            <StatCard icon={CheckCircle2} tone="emerald" label="Full Refunds" value={fullRefundCount} />
            <StatCard icon={CreditCard} tone="amber" label="Partial Refunds" value={partialRefundCount} />
          </div>

          <div className="card">
            <div className="flex flex-col gap-3 border-b border-slate-100 p-4 sm:flex-row sm:items-center">
              <div className="relative flex-1">
                <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  className="input pl-9"
                  placeholder="Search refund ID, payment ID, order ID, customer or reason…"
                  value={refundSearch}
                  onChange={(e) => setRefundSearch(e.target.value)}
                />
              </div>
              {scopeBranches.length > 1 && (
                <select className="input sm:w-52" value={refundBranch} onChange={(e) => setRefundBranch(e.target.value)}>
                  <option value="All">All branches</option>
                  {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
              )}
              <select
                className="input sm:w-48"
                aria-label="Sort refunds"
                value={`${refSortBy}:${refSortDir}`}
                onChange={(e) => {
                  const [f, d] = e.target.value.split(':');
                  setRefSortBy(f);
                  setRefSortDir(d);
                }}
              >
                {REFUND_SORT_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
              {canRefund && refundablePayments.length > 0 && (
                <button
                  className="btn-primary shrink-0"
                  onClick={() => {
                    setPickPaymentId(refundablePayments[0]?.id || '');
                    setPickRefundOpen(true);
                  }}
                >
                  <RotateCcw size={15} /> Issue Refund
                </button>
              )}
            </div>

            {!canRefund && (
              <div className="border-b border-amber-100 bg-amber-50 px-4 py-2.5 text-xs text-amber-800">
                Refund initiation is restricted to Branch Managers, Franchise Owners, and Super Admins.
              </div>
            )}

            {refunds.length === 0 ? (
              <EmptyState title="No refunds recorded" text="Full or partial refunds issued on eligible payments will appear here." />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[960px]">
                  <thead className="bg-slate-50">
                    <tr>
                      <th className="th"><button type="button" onClick={() => toggleRefSort('id')} className="inline-flex items-center gap-1 hover:text-slate-800">Refund ID {renderSortIcon(refSortBy, refSortDir, 'id')}</button></th>
                      <th className="th">Payment / Order</th>
                      <th className="th">Customer</th>
                      <th className="th"><button type="button" onClick={() => toggleRefSort('branch')} className="inline-flex items-center gap-1 hover:text-slate-800">Branch {renderSortIcon(refSortBy, refSortDir, 'branch')}</button></th>
                      <th className="th"><button type="button" onClick={() => toggleRefSort('type')} className="inline-flex items-center gap-1 hover:text-slate-800">Type {renderSortIcon(refSortBy, refSortDir, 'type')}</button></th>
                      <th className="th"><button type="button" onClick={() => toggleRefSort('amount')} className="inline-flex items-center gap-1 hover:text-slate-800">Amount {renderSortIcon(refSortBy, refSortDir, 'amount')}</button></th>
                      <th className="th">Reason</th>
                      <th className="th">Issued By</th>
                      <th className="th"><button type="button" onClick={() => toggleRefSort('date')} className="inline-flex items-center gap-1 hover:text-slate-800">Date {renderSortIcon(refSortBy, refSortDir, 'date')}</button></th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {pgRef.slice.map((r) => (
                      <tr key={r.id} className="hover:bg-slate-50">
                        <td className="td font-semibold text-slate-900">
                          <p>{r.id}</p>
                          <p className="font-mono text-[11px] font-normal text-slate-400">{r.gateway_refund_id || '—'}</p>
                        </td>
                        <td className="td">
                          <button className="font-semibold text-brand-700 hover:underline" onClick={() => openDetail(r.payment_id)}>
                            {r.payment_id}
                          </button>
                          <p className="text-xs text-slate-400">{r.order_id}</p>
                        </td>
                        <td className="td">{r.customerName}</td>
                        <td className="td text-slate-600">{r.branchShort || r.branchName}</td>
                        <td className="td">
                          <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold ${r.refund_type === 'Full' ? 'bg-slate-100 text-slate-700' : 'bg-violet-50 text-violet-700'}`}>
                            {r.refund_type}
                          </span>
                        </td>
                        <td className="td font-semibold text-red-700">{fmtINR(r.amount)}</td>
                        <td className="td max-w-[220px]">
                          <p className="truncate font-medium text-slate-800">{r.reason}</p>
                          {r.notes && <p className="truncate text-xs text-slate-400">{r.notes}</p>}
                        </td>
                        <td className="td text-slate-600">{r.initiatedByName}</td>
                        <td className="td text-xs text-slate-500">{fmtDate(r.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <Pagination {...pgRef} onChange={pgRef.setPage} />
          </div>
        </div>
      )}

      {tab === 'reports' && (
        <div className="space-y-5">
          <div className="card p-4 print:hidden">
            <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-5">
              <Field label="Report type">
                <select className="input" value={reportType} onChange={(e) => setReportType(e.target.value)}>
                  {REPORT_TYPES.map((rt) => <option key={rt.key} value={rt.key}>{rt.label}</option>)}
                </select>
              </Field>
              <Field label="Branch">
                <select className="input" value={reportBranch} onChange={(e) => setReportBranch(e.target.value)}>
                  <option value="All">All authorized branches</option>
                  {scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </select>
              </Field>
              <Field label="From date">
                <input type="date" className="input" value={reportFrom} onChange={(e) => setReportFrom(e.target.value)} />
              </Field>
              <Field label="To date">
                <input type="date" className="input" value={reportTo} onChange={(e) => setReportTo(e.target.value)} />
              </Field>
              <div className="flex flex-wrap items-end gap-2">
                {canExport && (
                  <>
                    <button className="btn-ghost px-3 py-2 text-xs" disabled={!!exporting} onClick={() => handleExport('pdf')}>
                      <Download size={14} /> {exporting === 'pdf' ? 'PDF…' : 'PDF'}
                    </button>
                    <button className="btn-ghost px-3 py-2 text-xs" disabled={!!exporting} onClick={() => handleExport('xlsx')}>
                      <FileSpreadsheet size={14} /> {exporting === 'xlsx' ? 'Excel…' : 'Excel'}
                    </button>
                    <button className="btn-ghost px-3 py-2 text-xs" disabled={!!exporting} onClick={() => handleExport('csv')}>
                      <FileText size={14} /> {exporting === 'csv' ? 'CSV…' : 'CSV'}
                    </button>
                  </>
                )}
                <button className="btn-primary px-3 py-2 text-xs" onClick={() => window.print()}>
                  <Printer size={14} /> Print
                </button>
              </div>
            </div>
          </div>

          <div className="card overflow-hidden print:border-0 print:shadow-none">
            <div className="border-b border-slate-100 px-5 py-4">
              <h3 className="text-base font-bold text-slate-900">{reportData?.title || 'Payment Report'}</h3>
              <p className="text-xs text-slate-500">{reportData?.subtitle || 'Loading saved database records…'}</p>
            </div>
            {reportData?.rows?.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px]">
                  <thead className="bg-slate-50">
                    <tr>
                      {reportData.columns.map((col) => <th key={col.key} className="th">{col.label}</th>)}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {reportData.rows.map((row, idx) => (
                      <tr key={idx} className="hover:bg-slate-50">
                        {reportData.columns.map((col) => (
                          <td key={col.key} className="td text-sm">
                            {col.label.includes('₹') ? fmtINR(Number(row[col.key] || 0)) : String(row[col.key] ?? '—')}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState title="No report records" text="No transactions match the selected report filters." />
            )}
          </div>
        </div>
      )}

      <PaymentDetailModal
        payment={detailPayment}
        canRefund={canRefund}
        onClose={() => setDetailPayment(null)}
        onRefresh={refreshAll}
        onOpenCheckout={(session) => setCheckoutSession(session)}
        onOpenRefund={(p) => setRefundTarget(p)}
      />

      <RefundModal
        open={!!refundTarget}
        payment={refundTarget}
        onClose={() => setRefundTarget(null)}
        onRefunded={refreshAll}
      />

      <RazorpayCheckoutModal
        open={!!checkoutSession}
        session={checkoutSession}
        onClose={() => setCheckoutSession(null)}
        onCompleted={refreshAll}
      />

      <Modal
        open={pickRefundOpen}
        onClose={() => setPickRefundOpen(false)}
        size="sm"
        title="Select Payment to Refund"
        subtitle="Only successful payments with remaining refundable balance are listed"
        footer={
          <>
            <button className="btn-ghost" onClick={() => setPickRefundOpen(false)}>Cancel</button>
            <button
              className="btn-primary"
              disabled={!pickPaymentId}
              onClick={() => {
                const chosen = refundablePayments.find((p) => p.id === pickPaymentId);
                setPickRefundOpen(false);
                if (chosen) setRefundTarget(chosen);
              }}
            >
              Continue to Refund
            </button>
          </>
        }
      >
        <Field label="Eligible payment">
          <select className="input" value={pickPaymentId} onChange={(e) => setPickPaymentId(e.target.value)}>
            {refundablePayments.map((p) => (
              <option key={p.id} value={p.id}>
                {p.id} · {p.order_id} · {p.customerName} ({fmtINR(p.refundable_amount)} refundable)
              </option>
            ))}
          </select>
        </Field>
      </Modal>
    </>
  );
}
