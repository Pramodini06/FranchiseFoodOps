import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ClipboardList, Plus, Receipt, Truck, Utensils } from 'lucide-react';
import { api } from '../api';
import { useAuth } from '../context/AuthContext';
import { useData } from '../context/DataContext';
import { useScope } from '../hooks';
import { useToast } from '../context/ToastContext';
import Modal from '../components/ui/Modal';
import { EmptyState, Field, PageHeader } from '../components/ui/misc';

const today = () => new Date().toISOString().slice(0, 10);
const TABS = [
  ['recipes', 'Recipes', Utensils], ['suppliers', 'Suppliers', Truck], ['purchases', 'Purchases', ClipboardList],
  ['expenses', 'Expenses', Receipt], ['feedback', 'Customer feedback', ClipboardList]
];

export default function Supply() {
  const { role } = useAuth();
  const { branches, menu, inventory, refresh } = useData();
  const { scopeBranches, ids } = useScope();
  const toast = useToast();
  const [tab, setTab] = useState('recipes');
  const [searchParams] = useSearchParams();
  const [records, setRecords] = useState({ recipes: [], suppliers: [], purchases: [], expenses: [], feedback: [] });
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState('');

  const load = useCallback(async () => {
    setLoadError('');
    try {
      const [recipes, suppliers, purchases, expenses, feedback] = await Promise.all([
        api('/recipes'), api('/suppliers'), api('/purchases'), api('/expenses'), api('/feedback')
      ]);
      setRecords({ recipes, suppliers, purchases, expenses, feedback });
    } catch (error) { setLoadError(error.message || 'Could not load operations data.'); }
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { const requested = searchParams.get('tab'); if (TABS.some(([key]) => key === requested)) setTab(requested); }, [searchParams]);

  const branchName = (id) => branches.find((branch) => branch.id === id)?.name || 'Unknown outlet';
  const branchInventory = useMemo(() => inventory.filter((item) => ids.includes(item.branchId)), [inventory, ids]);
  const suppliers = records.suppliers.filter((item) => ids.includes(item.branchId));
  const scopedMenu = menu.filter((item) => item.branches.some((id) => ids.includes(id)));
  const startForm = () => {
    const branchId = scopeBranches[0]?.id || '';
    if (tab === 'recipes') setForm({ branchId, menuItemId: scopedMenu.find((item) => item.branches.includes(branchId))?.id || '', ingredientName: '', quantityPerServing: '0.1', unit: 'kg' });
    if (tab === 'suppliers') setForm({ name: '', contact: '', phone: '', email: '', branchId, status: 'Active' });
    if (tab === 'purchases') setForm({ branchId, supplierId: suppliers.find((s) => s.branchId === branchId)?.id || '', inventoryId: branchInventory.find((i) => i.branchId === branchId)?.id || '', quantity: '1', unitCost: '0' });
    if (tab === 'expenses') setForm({ branchId, category: 'Utilities', description: '', amount: '', spentOn: today() });
    if (tab === 'feedback') setForm({ branchId, customer: '', rating: '5', comment: '' });
  };

  const save = async () => {
    if (!form) return;
    setBusy(true);
    try {
      if (tab === 'recipes') {
        const current = records.recipes.find((recipe) => recipe.menuItemId === form.menuItemId && recipe.branchId === form.branchId);
        const ingredients = [...(current?.ingredients || []), { ingredientName: form.ingredientName, quantityPerServing: Number(form.quantityPerServing), unit: form.unit }];
        await api(`/recipes/${form.menuItemId}/${form.branchId}`, { method: 'PUT', body: JSON.stringify({ menuItemId: form.menuItemId, ingredients }) });
      } else if (tab === 'suppliers') await api('/suppliers', { method: 'POST', body: JSON.stringify(form) });
      else if (tab === 'purchases') await api('/purchases', { method: 'POST', body: JSON.stringify({ supplierId: form.supplierId, branchId: form.branchId, lines: [{ inventoryId: form.inventoryId, quantity: Number(form.quantity), unitCost: Number(form.unitCost) }] }) });
      else if (tab === 'expenses') await api('/expenses', { method: 'POST', body: JSON.stringify({ ...form, amount: Number(form.amount) }) });
      else if (tab === 'feedback') await api('/feedback', { method: 'POST', body: JSON.stringify({ ...form, rating: Number(form.rating) }) });
      toast.success(`${tab === 'feedback' ? 'Feedback' : tab.slice(0, -1)} saved.`);
      setForm(null);
      await load();
      if (tab === 'purchases' || tab === 'expenses' || tab === 'feedback') await refresh();
    } catch (error) { toast.error(error.message || 'Could not save this record.'); }
    finally { setBusy(false); }
  };

  const receive = async (purchase) => {
    try { await api(`/purchases/${purchase.id}/receive`, { method: 'POST' }); await Promise.all([load(), refresh()]); toast.success('Purchase received and stock updated.'); }
    catch (error) { toast.error(error.message || 'Could not receive this purchase.'); }
  };

  const title = TABS.find(([key]) => key === tab)?.[1] || 'Operations';
  const entries = records[tab] || [];
  return <>
    <PageHeader title="Operations & supply" subtitle="Recipes, suppliers, purchasing, expenses and customer feedback" actions={<button className="btn-primary" onClick={startForm}><Plus size={16} /> Add {tab === 'recipes' ? 'ingredient' : tab === 'feedback' ? 'feedback' : tab.slice(0, -1)}</button>} />
    <div className="mb-5 flex flex-wrap gap-2">{TABS.map(([key, label, Icon]) => <button key={key} onClick={() => setTab(key)} className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-sm font-medium ${tab === key ? 'border-brand-300 bg-brand-50 text-brand-800' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'}`}><Icon size={15} />{label}</button>)}</div>
    {loadError && <div className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800">{loadError}</div>}
    <section className="card overflow-hidden">
      {tab === 'recipes' && <div className="overflow-x-auto"><table className="w-full min-w-[760px]"><thead><tr><th className="th">Menu item</th><th className="th">Outlet</th><th className="th">Ingredients per serving</th><th className="th">Action</th></tr></thead><tbody className="divide-y divide-slate-100">{records.recipes.map((recipe) => <tr key={`${recipe.menuItemId}:${recipe.branchId}`}><td className="td font-semibold">{recipe.menuName}</td><td className="td">{recipe.branchName}</td><td className="td">{recipe.ingredients.map((line) => `${line.ingredientName}: ${line.quantityPerServing} ${line.unit}`).join(' · ')}</td><td className="td"><button className="btn-ghost text-xs" onClick={() => setForm({ branchId: recipe.branchId, menuItemId: recipe.menuItemId, ingredientName: '', quantityPerServing: '0.1', unit: recipe.ingredients[0]?.unit || 'kg' })}>Add ingredient</button></td></tr>)}</tbody></table>{!records.recipes.length && <EmptyState title="No recipes configured" text="Add menu item recipes to enable automatic stock deduction when orders are completed." />}</div>}
      {tab === 'suppliers' && <div className="overflow-x-auto"><table className="w-full min-w-[700px]"><thead><tr><th className="th">Supplier</th><th className="th">Contact</th><th className="th">Phone</th><th className="th">Email</th><th className="th">Outlet</th></tr></thead><tbody className="divide-y divide-slate-100">{suppliers.map((item) => <tr key={item.id}><td className="td font-semibold">{item.name}</td><td className="td">{item.contact}</td><td className="td">{item.phone}</td><td className="td">{item.email || '—'}</td><td className="td">{branchName(item.branchId)}</td></tr>)}</tbody></table>{!suppliers.length && <EmptyState title="No suppliers yet" text="Add suppliers to prepare and receive stock purchases." />}</div>}
      {tab === 'purchases' && <div className="overflow-x-auto"><table className="w-full min-w-[760px]"><thead><tr><th className="th">Purchase</th><th className="th">Supplier</th><th className="th">Outlet</th><th className="th">Items</th><th className="th">Status</th><th className="th">Action</th></tr></thead><tbody className="divide-y divide-slate-100">{records.purchases.map((item) => <tr key={item.id}><td className="td font-semibold">{item.id}</td><td className="td">{item.supplierName}</td><td className="td">{branchName(item.branchId)}</td><td className="td">{item.lines.map((line) => `${line.itemName}: ${line.quantity} ${line.unit}`).join(' · ')}</td><td className="td">{item.status}</td><td className="td">{item.status === 'Draft' && <button className="btn-primary px-3 py-1.5 text-xs" onClick={() => receive(item)}>Receive stock</button>}</td></tr>)}</tbody></table>{!records.purchases.length && <EmptyState title="No purchase orders" text="Create a draft purchase, then receive it to add stock to inventory." />}</div>}
      {tab === 'expenses' && <div className="overflow-x-auto"><table className="w-full min-w-[650px]"><thead><tr><th className="th">Date</th><th className="th">Outlet</th><th className="th">Category</th><th className="th">Description</th><th className="th">Amount</th></tr></thead><tbody className="divide-y divide-slate-100">{records.expenses.map((item) => <tr key={item.id}><td className="td">{item.spent_on}</td><td className="td">{branchName(item.branchId)}</td><td className="td">{item.category}</td><td className="td">{item.description}</td><td className="td font-semibold">₹{Number(item.amount).toLocaleString('en-IN')}</td></tr>)}</tbody></table>{!records.expenses.length && <EmptyState title="No expenses recorded" text="Track operating expenses by outlet." />}</div>}
      {tab === 'feedback' && <div className="overflow-x-auto"><table className="w-full min-w-[650px]"><thead><tr><th className="th">Date</th><th className="th">Outlet</th><th className="th">Customer</th><th className="th">Rating</th><th className="th">Comment</th><th className="th">Status</th></tr></thead><tbody className="divide-y divide-slate-100">{records.feedback.map((item) => <tr key={item.id}><td className="td">{new Date(item.created_at).toLocaleDateString()}</td><td className="td">{branchName(item.branchId)}</td><td className="td">{item.customer}</td><td className="td font-semibold">{item.rating}/5</td><td className="td">{item.comment}</td><td className="td">{item.status}</td></tr>)}</tbody></table>{!records.feedback.length && <EmptyState title="No customer feedback" text="Record comments from customers and review low ratings in Monitoring." />}</div>}
    </section>

    <Modal open={!!form} onClose={() => setForm(null)} size="md" title={tab === 'recipes' ? 'Add recipe ingredient' : `Add ${title.toLowerCase()}`} subtitle="Saved to the operations database" footer={<><button className="btn-ghost" onClick={() => setForm(null)}>Cancel</button><button className="btn-primary" disabled={busy} onClick={save}>{busy ? 'Saving…' : 'Save'}</button></>}>
      {form && <div className="grid gap-4 sm:grid-cols-2">
        {tab === 'recipes' && <><Field label="Outlet"><select className="input" value={form.branchId} onChange={(e) => { const branchId = e.target.value; setForm({ ...form, branchId, menuItemId: menu.find((item) => item.branches.includes(branchId))?.id || '' }); }}>{scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field><Field label="Menu item"><select className="input" value={form.menuItemId} onChange={(e) => setForm({ ...form, menuItemId: e.target.value })}>{menu.filter((item) => item.branches.includes(form.branchId)).map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field><Field label="Ingredient"><select className="input" value={form.ingredientName} onChange={(e) => { const item = branchInventory.find((stock) => stock.branchId === form.branchId && stock.name === e.target.value); setForm({ ...form, ingredientName: e.target.value, unit: item?.unit || form.unit }); }}>{[...new Set(branchInventory.filter((item) => item.branchId === form.branchId).map((item) => item.name))].map((name) => <option key={name}>{name}</option>)}</select></Field><Field label="Quantity per serving"><input className="input" type="number" step="0.01" min="0.01" value={form.quantityPerServing} onChange={(e) => setForm({ ...form, quantityPerServing: e.target.value })} /></Field><Field label="Unit"><input className="input" value={form.unit} onChange={(e) => setForm({ ...form, unit: e.target.value })} /></Field><p className="text-xs text-slate-500 sm:col-span-2">Ingredient name and unit must match an inventory item at the outlet for completed orders to deduct stock.</p></>}
        {tab === 'suppliers' && <><Field label="Supplier name"><input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field><Field label="Contact person"><input className="input" value={form.contact} onChange={(e) => setForm({ ...form, contact: e.target.value })} /></Field><Field label="Phone"><input className="input" value={form.phone} onChange={(e) => setForm({ ...form, phone: e.target.value })} /></Field><Field label="Email"><input className="input" type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field><Field label="Outlet"><select className="input" value={form.branchId} onChange={(e) => setForm({ ...form, branchId: e.target.value })}>{scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field></>}
        {tab === 'purchases' && <><Field label="Outlet"><select className="input" value={form.branchId} onChange={(e) => { const id = e.target.value; setForm({ ...form, branchId: id, supplierId: suppliers.find((s) => s.branchId === id)?.id || '', inventoryId: branchInventory.find((i) => i.branchId === id)?.id || '' }); }}>{scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field><Field label="Supplier"><select className="input" value={form.supplierId} onChange={(e) => setForm({ ...form, supplierId: e.target.value })}>{suppliers.filter((s) => s.branchId === form.branchId).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></Field><Field label="Inventory item"><select className="input" value={form.inventoryId} onChange={(e) => setForm({ ...form, inventoryId: e.target.value })}>{branchInventory.filter((i) => i.branchId === form.branchId).map((i) => <option key={i.id} value={i.id}>{i.name} ({i.unit})</option>)}</select></Field><Field label="Quantity"><input className="input" type="number" min="0.01" step="0.1" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} /></Field><Field label="Unit cost (₹)"><input className="input" type="number" min="0" step="0.01" value={form.unitCost} onChange={(e) => setForm({ ...form, unitCost: e.target.value })} /></Field></>}
        {tab === 'expenses' && <><Field label="Outlet"><select className="input" value={form.branchId} onChange={(e) => setForm({ ...form, branchId: e.target.value })}>{scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field><Field label="Category"><select className="input" value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value })}>{['Utilities','Rent','Payroll','Supplies','Repairs','Marketing','Other'].map((x) => <option key={x}>{x}</option>)}</select></Field><Field label="Description"><input className="input" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field><Field label="Amount (₹)"><input className="input" type="number" min="0.01" step="0.01" value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} /></Field><Field label="Date"><input className="input" type="date" value={form.spentOn} onChange={(e) => setForm({ ...form, spentOn: e.target.value })} /></Field></>}
        {tab === 'feedback' && <><Field label="Outlet"><select className="input" value={form.branchId} onChange={(e) => setForm({ ...form, branchId: e.target.value })}>{scopeBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field><Field label="Customer"><input className="input" value={form.customer} onChange={(e) => setForm({ ...form, customer: e.target.value })} /></Field><Field label="Rating"><select className="input" value={form.rating} onChange={(e) => setForm({ ...form, rating: e.target.value })}>{[5,4,3,2,1].map((x) => <option key={x} value={x}>{x} / 5</option>)}</select></Field><Field label="Comment"><textarea className="input min-h-24" value={form.comment} onChange={(e) => setForm({ ...form, comment: e.target.value })} /></Field></>}
      </div>}
    </Modal>
  </>;
}
