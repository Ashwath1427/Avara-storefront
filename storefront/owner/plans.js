/* Subscription controls shared by the Owner pages. The server works out every change; this only shows it and asks. */
(() => {
  'use strict';
  const T = window.AvaraTime;
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = String(text); return n; };
  const inr = n => '₹' + Number(n).toLocaleString('en-IN');
  const STATES = {active: 'Active', expired: 'Expired', paused: 'Paused', cancelled: 'Cancelled'};
  const boxStyle = 'min-height:44px;background:#0d1310;color:inherit;border:1px solid #35463c;border-radius:8px;padding:6px 10px;max-width:100%;font:inherit';

  /* "Pro · Trial · Active" plus a countdown that turns to Expired by itself. */
  function summary(item) {
    const box = el('div'), line = el('div'), tag = (text, colour) => { const n = el('span', '', text); n.style.cssText = `display:inline-block;border:1px solid ${colour}66;color:${colour};border-radius:99px;padding:2px 9px;font-size:12px;margin:0 6px 4px 0`; return n; };
    const colours = {active: '#9bd7a9', expired: '#e6a4a4', paused: '#e4c98d', cancelled: '#b9c3bd'};
    const paint = state => line.replaceChildren(el('strong', '', item.plan_name + '  '), tag(item.type_label, item.type === 'paid' ? '#9bd7a9' : '#c8d1cc'), tag(STATES[state] || state, colours[state] || '#c8d1cc'));
    paint(T.describe(item).state);
    box.append(line, T.countdown(item, {onState: paint}));
    box.append(el('div', 'meta', (item.state === 'cancelled' ? 'Was due to end ' : 'Ends ') + T.date(item.expires_at)));
    return box;
  }

  /* api(path, method, body) -> data. done(message) runs after a change. */
  function controls(item, plans, api, done) {
    const box = el('div'), out = el('p', 'meta'); out.setAttribute('role', 'status');
    const path = '/api/owner/entitlements/' + item.id;
    const button = (text, cls, run) => {
      const b = el('button', 'btn ' + cls, text); b.type = 'button';
      b.onclick = async () => { b.disabled = true; out.textContent = ''; try { await run(b); } catch (e) { out.textContent = e.message; } finally { if (!b.dataset.off) b.disabled = false; } };
      return b;
    };
    const act = async (action, extra = {}) => done((await api(path, 'POST', {action, version: item.version, ...extra})).message);
    const ask = (action, question, extra) => async () => { if (confirm(question)) await act(action, extra && extra()); };
    const who = `#${item.id} (${item.plan_name}${item.customer_name ? ', ' + item.customer_name : ''})`;
    const state = T.describe(item).state;
    if (state === 'cancelled') { box.append(el('p', 'meta', 'Cancelled for good. The customer can choose a plan in AVARA; approve that order to start again.')); return box; }

    const row = el('div', 'actions'); row.style.cssText = 'display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:flex-start';
    if (state === 'active') row.append(button('Pause', 'secondary', ask('pause', `Pause ${who}? AVARA locks within about 30 seconds. You can resume it later.`)));
    if (state === 'paused') row.append(button('Resume', '', ask('resume', `Resume ${who}? AVARA unlocks and the paused time is added back.`)));
    const days = el('input'); days.type = 'number'; days.min = '1'; days.max = '400'; days.value = '30'; days.style.cssText = boxStyle + ';width:84px'; days.setAttribute('aria-label', 'Days to add');
    row.append(days, button('Extend', 'secondary', () => ask('extend', `Give ${who} ${days.value} more days${item.type === 'trial' ? ' of the TRIAL' : ''}? No payment is recorded.`, () => ({days: Number(days.value)}))()));
    row.append(button('Cancel plan', 'danger', ask('cancel', `Cancel ${who} for good? This cannot be undone: the customer would need a new order and your approval.`)));
    box.append(row);

    if (state === 'active' || state === 'paused') {
      const change = el('div'), select = el('select'), review = el('div');
      change.style.cssText = 'display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px';
      select.style.cssText = boxStyle; select.setAttribute('aria-label', 'New plan for ' + who);
      const first = el('option', '', 'Select new plan'); first.value = ''; select.append(first);
      plans.filter(p => p.id !== item.plan_id).forEach(p => { const o = el('option', '', `${p.name} (${inr(p.price_inr)})`); o.value = p.id; select.append(o); });
      const open = button('Change plan', 'secondary', async () => { const chosen = select.value; const preview = await api(path + '/plan-change?plan_id=' + encodeURIComponent(chosen)); if (select.value === chosen) showPreview(preview, review, select); });
      const gate = () => { open.disabled = !select.value; if (select.value) delete open.dataset.off; else open.dataset.off = '1'; };
      select.onchange = () => { gate(); review.replaceChildren(); }; gate();
      change.append(select, open); box.append(change, review);
    } else box.append(el('p', 'meta', 'Expired. The plan cannot be changed; the customer can choose a plan in AVARA and you approve that order.'));
    box.append(out);

    function showPreview(p, target, select) {
      const card = el('section'); card.style.cssText = 'border:1px solid #8a6d2d;border-radius:10px;padding:14px;margin-top:10px'; card.setAttribute('aria-label', 'Confirm plan change');
      card.append(el('strong', '', 'Check this change' + (item.customer_name ? ' for ' + item.customer_name : '')));
      const table = el('table'); table.style.cssText = 'width:100%;border-collapse:collapse;margin:8px 0;font-size:13px';
      const line = (cells, tag = 'td') => { const tr = el('tr'); cells.forEach((c, i) => { const cell = el(i ? tag : 'th', '', c); cell.style.cssText = 'text-align:left;padding:6px 8px 6px 0;border-bottom:1px solid #26332c;white-space:normal'; tr.append(cell); }); table.append(tr); };
      line(['', 'Now', 'After'], 'th');
      line(['Plan', `${p.current.name} · ${p.type_label}`, `${p.proposed.name} · list price ${inr(p.proposed.price_inr)}`]);
      line(['Ends', T.date(p.current.expires_at), p.proposed.expires_at === p.current.expires_at ? 'No change' : T.date(p.proposed.expires_at)]);
      p.allowances.forEach(a => line([a.label, a.before, a.after === a.before ? 'No change' : a.after]));
      const wrap = el('div'); wrap.style.overflowX = 'auto'; wrap.append(table); card.append(wrap);
      p.notes.forEach(n => card.append(el('p', 'meta', n)));
      const label = el('label', 'meta', 'Reason (kept in the audit log) '), reason = el('input'); reason.maxLength = 300; reason.style.cssText = boxStyle + ';width:100%;margin:4px 0 10px'; label.append(reason);
      const go = button(`Confirm change to ${p.proposed.name}`, '', async () => {
        if (reason.value.trim().length < 3) { reason.focus(); throw new Error('Write a short reason first.'); }
        await act('change_plan', {plan_id: p.proposed.id, version: p.version, reason: reason.value.trim()});
      });
      card.append(label, go, ' ', button('Keep the current plan', 'secondary', async () => { select.value = ''; select.onchange(); }));
      target.replaceChildren(card); reason.focus();
    }
    return box;
  }
  window.AvaraPlans = {summary, controls};
})();
