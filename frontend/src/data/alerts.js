import { stockStatus } from './operations';

const localDate = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
const orderDate = (order) => {
  const parsed = new Date(order.date);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
};
const timeLabel = (value) => {
  const date = value instanceof Date ? value : orderDate({ date: value });
  if (!date) return 'Time unavailable';
  return date.toLocaleString('en-IN', { hour: 'numeric', minute: '2-digit' });
};

export function buildOperationalAlerts({
  branches = [],
  orders = [],
  attendance = [],
  inventory = [],
  expiryBatches = [],
  expiryAlertDays = 15,
  transfers = [],
  scopedBranchIds = [],
  date = new Date(),
  hasLiveData = false,
  includeBusinessAlerts = true,
  includeInventoryAlerts = true
}) {
  const alerts = [];
  const branchNames = new Map(branches.map((branch) => [branch.id, branch.name]));
  const orderSource = hasLiveData ? 'Saved order data' : 'Sample order data';
  const today = localDate(date);
  const yesterdayDate = new Date(date);
  yesterdayDate.setDate(yesterdayDate.getDate() - 1);
  const yesterday = localDate(yesterdayDate);

  if (includeInventoryAlerts) {
    inventory.forEach((item) => {
      const status = stockStatus(item);
      if (status === 'In stock') return;
      const empty = status === 'Out of stock';
      alerts.push({
        id: `stock:${item.id}`,
        type: status,
        severity: empty ? 'critical' : 'warning',
        title: `${item.name} ${empty ? 'is out of stock' : 'is below minimum'}`,
        branch: branchNames.get(item.branchId) || 'Unassigned outlet',
        branchId: item.branchId,
        time: 'Current inventory level',
        detail: `${item.quantity} ${item.unit} available · minimum ${item.minimum} ${item.unit}.`,
        source: hasLiveData ? 'Saved inventory data' : 'Preview only',
        to: '/inventory'
      });
    });

    expiryBatches.forEach((batch) => {
      if (batch.status !== 'Active' || Number(batch.available_quantity) <= 0) return;
      const days = Number(batch.daysRemaining);
      if (Number.isNaN(days)) return;
      const branchLabel = batch.branchName || branchNames.get(batch.branch_id) || 'Unassigned outlet';
      if (days < 0) {
        alerts.push({
          id: `expiry:expired:${batch.id}`,
          type: 'Expired stock',
          severity: 'critical',
          title: `${batch.ingredient_name} (${batch.batch_number}) has expired`,
          branch: branchLabel,
          branchId: batch.branch_id,
          time: `Expired ${batch.expiry_date}`,
          detail: `${batch.available_quantity} ${batch.unit} expired ${Math.abs(days)} day(s) ago and cannot be used in orders. Mark as wastage.`,
          source: 'Saved batch expiry data',
          to: '/expiry'
        });
      } else if (days <= expiryAlertDays) {
        alerts.push({
          id: `expiry:soon:${batch.id}:${expiryAlertDays}`,
          type: days <= 3 ? 'Expiring urgently' : 'Expiring soon',
          severity: days <= 3 ? 'critical' : 'warning',
          title: days === 0
            ? `${batch.ingredient_name} (${batch.batch_number}) expires today`
            : `${batch.ingredient_name} (${batch.batch_number}) expires in ${days} day${days === 1 ? '' : 's'}`,
          branch: branchLabel,
          branchId: batch.branch_id,
          time: `Expires ${batch.expiry_date}`,
          detail: `${batch.available_quantity} ${batch.unit} remaining (alert window: ${expiryAlertDays} days). Prioritize via FEFO or log wastage.`,
          source: 'Saved batch expiry data',
          to: '/expiry'
        });
      }
    });

    transfers.forEach((tr) => {
      const srcName = tr.sourceBranchShort || tr.sourceBranchName || tr.source_branch_id;
      const dstName = tr.destinationBranchShort || tr.destinationBranchName || tr.destination_branch_id;
      const route = `${srcName} → ${dstName}`;
      const stampLabel = tr.updated_at ? timeLabel(tr.updated_at) : 'Saved transfer';
      const qtySummary = `${tr.requested_qty} ${tr.unit}`;
      const targetUrl = `/inventory?tab=transfers&transferId=${encodeURIComponent(tr.id)}`;
      const isAllowed = (targets) => !scopedBranchIds.length || targets.some((bid) => scopedBranchIds.includes(bid));

      if (tr.status === 'Pending' && isAllowed([tr.destination_branch_id])) {
        alerts.push({
          id: `transfer:${tr.id}:Pending`,
          type: 'Transfer request',
          severity: 'warning',
          title: `${tr.id} · ${tr.ingredient_name} (${qtySummary}) · Pending`,
          branch: route,
          branchId: tr.destination_branch_id,
          time: stampLabel,
          detail: `New request from ${srcName} to ${dstName} for ${qtySummary} of ${tr.ingredient_name} (${tr.reason}).`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      } else if (tr.status === 'Approved' && isAllowed([tr.source_branch_id])) {
        alerts.push({
          id: `transfer:${tr.id}:Approved`,
          type: 'Transfer approved',
          severity: 'info',
          title: `${tr.id} · ${tr.ingredient_name} (${qtySummary}) · Approved`,
          branch: route,
          branchId: tr.source_branch_id,
          time: stampLabel,
          detail: `Approved for dispatch from ${srcName} to ${dstName}: ${qtySummary} of ${tr.ingredient_name}.`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      } else if (tr.status === 'Rejected' && isAllowed([tr.source_branch_id])) {
        alerts.push({
          id: `transfer:${tr.id}:Rejected`,
          type: 'Transfer rejected',
          severity: 'warning',
          title: `${tr.id} · ${tr.ingredient_name} (${qtySummary}) · Rejected`,
          branch: route,
          branchId: tr.source_branch_id,
          time: stampLabel,
          detail: `${srcName} → ${dstName}: ${tr.rejection_reason || 'Transfer request rejected.'}`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      } else if (tr.status === 'Dispatched' && isAllowed([tr.destination_branch_id])) {
        alerts.push({
          id: `transfer:${tr.id}:Dispatched`,
          type: 'Transfer dispatched',
          severity: 'info',
          title: `${tr.id} · ${tr.ingredient_name} (${tr.dispatched_qty} ${tr.unit}) · Dispatched`,
          branch: route,
          branchId: tr.destination_branch_id,
          time: stampLabel,
          detail: `${tr.dispatched_qty} ${tr.unit} of ${tr.ingredient_name} dispatched from ${srcName} to ${dstName}.`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      } else if (tr.status === 'Partially Received' && isAllowed([tr.source_branch_id, tr.destination_branch_id])) {
        const hasMismatch = Number(tr.discrepancy_qty) > 0;
        alerts.push({
          id: `transfer:${tr.id}:Partially Received:${tr.received_qty}:${tr.discrepancy_qty}`,
          type: hasMismatch ? 'Partial receipt & mismatch' : 'Partial receipt',
          severity: 'warning',
          title: `${tr.id} · ${tr.ingredient_name} (${tr.received_qty}/${tr.dispatched_qty} ${tr.unit}) · Partially Received`,
          branch: route,
          branchId: tr.destination_branch_id,
          time: stampLabel,
          detail: `${srcName} → ${dstName}: ${tr.received_qty} ${tr.unit} received, ${tr.in_transit_qty} ${tr.unit} in transit${hasMismatch ? `, ${tr.discrepancy_qty} ${tr.unit} mismatch` : ''}.`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      } else if (tr.status === 'Received') {
        if (Number(tr.discrepancy_qty) > 0 && isAllowed([tr.source_branch_id, tr.destination_branch_id])) {
          alerts.push({
            id: `transfer:${tr.id}:Discrepancy:${tr.discrepancy_qty}`,
            type: 'Transfer discrepancy',
            severity: 'critical',
            title: `${tr.id} · ${tr.ingredient_name} (${tr.received_qty}/${tr.dispatched_qty} ${tr.unit}) · Received (Mismatch)`,
            branch: route,
            branchId: tr.destination_branch_id,
            time: stampLabel,
            detail: `${srcName} → ${dstName}: ${tr.received_qty} ${tr.unit} received vs ${tr.dispatched_qty} ${tr.unit} dispatched (${tr.discrepancy_qty} ${tr.unit} discrepancy: ${tr.discrepancy_reason || 'noted'}).`,
            source: 'Stock transfer workflow',
            to: targetUrl
          });
        } else if (Number(tr.discrepancy_qty) === 0 && isAllowed([tr.source_branch_id])) {
          alerts.push({
            id: `transfer:${tr.id}:Received`,
            type: 'Goods received',
            severity: 'info',
            title: `${tr.id} · ${tr.ingredient_name} (${tr.received_qty} ${tr.unit}) · Received`,
            branch: route,
            branchId: tr.source_branch_id,
            time: stampLabel,
            detail: `${dstName} confirmed receipt of ${tr.received_qty} ${tr.unit} of ${tr.ingredient_name} from ${srcName}.`,
            source: 'Stock transfer workflow',
            to: targetUrl
          });
        }
      } else if (tr.status === 'Cancelled' && isAllowed([tr.source_branch_id, tr.destination_branch_id])) {
        alerts.push({
          id: `transfer:${tr.id}:Cancelled`,
          type: 'Transfer cancelled',
          severity: 'warning',
          title: `${tr.id} · ${tr.ingredient_name} (${qtySummary}) · Cancelled`,
          branch: route,
          branchId: tr.source_branch_id,
          time: stampLabel,
          detail: `Transfer of ${qtySummary} of ${tr.ingredient_name} (${srcName} → ${dstName}) was cancelled prior to dispatch.`,
          source: 'Stock transfer workflow',
          to: targetUrl
        });
      }
    });
  }

  attendance.forEach((record) => {
    if (!['Absent', 'Late'].includes(record.status)) return;
    const absent = record.status === 'Absent';
    alerts.push({
      id: `attendance:${record.status.toLowerCase()}:${today}:${record.id}`,
      type: absent ? 'Staff absent' : 'Late arrival',
      severity: absent ? 'warning' : 'info',
      title: absent ? `${record.name} is marked absent` : `${record.name} arrived late`,
      branch: record.branchName || branchNames.get(record.branchId) || 'Unassigned outlet',
      branchId: record.branchId,
      time: absent ? 'Saved attendance record' : `${record.checkIn} · saved attendance record`,
      detail: absent ? 'Review today’s attendance record and arrange shift coverage if needed.' : `Scheduled ${record.scheduledStart}; checked in at ${record.checkIn}.`,
      source: 'Saved attendance data',
      to: '/attendance'
    });
  });

  if (!includeBusinessAlerts) {
    return alerts.sort((a, b) => ({ critical: 0, warning: 1, info: 2 }[a.severity] - { critical: 0, warning: 1, info: 2 }[b.severity]));
  }

  branches.forEach((branch) => {
    if (branch.status !== 'Active') {
      alerts.push({
        id: `branch:${branch.id}:${branch.status}`,
        type: 'Outlet attention',
        severity: 'warning',
        title: `${branch.name} is ${String(branch.status).toLowerCase()}`,
        branch: branch.name,
        branchId: branch.id,
        time: 'Current branch record',
        detail: 'Check the outlet status and confirm whether operations need follow-up.',
        source: hasLiveData ? 'Saved branch data' : 'Sample branch data',
        to: '/branches'
      });
    } else if (Number(branch.rating) > 0 && Number(branch.rating) <= 4.2) {
      alerts.push({
        id: `rating:${branch.id}`,
        type: 'Outlet performance',
        severity: 'info',
        title: `${branch.name} has a lower customer rating`,
        branch: branch.name,
        branchId: branch.id,
        time: 'Current branch record',
        detail: `Customer rating is ${Number(branch.rating).toFixed(1)} / 5. Review recent feedback with the branch team.`,
        source: hasLiveData ? 'Saved branch data' : 'Sample branch data',
        to: '/analytics'
      });
    }
  });

  branches.forEach((branch) => {
    const branchOrders = orders.filter((order) => order.branchId === branch.id);
    const cancelled = branchOrders.filter((order) => order.status === 'Cancelled').length;
    if (branchOrders.length >= 5 && cancelled >= 2 && cancelled / branchOrders.length >= 0.2) {
      alerts.push({
        id: `cancellations:${branch.id}`,
        type: 'Order cancellations',
        severity: 'warning',
        title: `${branch.name} has a high cancellation share`,
        branch: branch.name,
        branchId: branch.id,
        time: 'Current order set',
        detail: `${cancelled} of ${branchOrders.length} loaded orders are cancelled (${Math.round(cancelled / branchOrders.length * 100)}%).`,
        source: orderSource,
        to: '/orders'
      });
    }

    const branchDaySales = (day) => branchOrders.filter((order) => {
      const parsed = orderDate(order);
      return order.status !== 'Cancelled' && parsed && localDate(parsed) === day;
    });
    const currentDay = branchDaySales(today);
    const previousDay = branchDaySales(yesterday);
    const currentSales = currentDay.reduce((sum, order) => sum + Number(order.total || 0), 0);
    const previousSales = previousDay.reduce((sum, order) => sum + Number(order.total || 0), 0);
    if (currentDay.length >= 2 && previousDay.length >= 2 && previousSales > 0 && currentSales <= previousSales * 0.6) {
      alerts.push({
        id: `sales-dip:${branch.id}:${today}`,
        type: 'Unusually low sales',
        severity: 'warning',
        title: `${branch.name} sales are below yesterday`,
        branch: branch.name,
        branchId: branch.id,
        time: 'Today',
        detail: `Saved order revenue is down ${Math.round((1 - currentSales / previousSales) * 100)}% versus yesterday. Compare orders before taking action.`,
        source: orderSource,
        to: '/analytics'
      });
    }
  });

  return alerts.sort((a, b) => ({ critical: 0, warning: 1, info: 2 }[a.severity] - { critical: 0, warning: 1, info: 2 }[b.severity]));
}
