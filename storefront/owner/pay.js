/* AVARA Pay section of the Owner command centre. Server text is only ever written with textContent. */
(() => {
  'use strict';
  let root, ownerCsrf = '', payCsrf = '', reviewer = '', filter = 'under_review', search = '', imageUrls = [];

  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const money = p => new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR', maximumFractionDigits: 2, minimumFractionDigits: 0}).format(p / 100);
  const when = t => t ? new Date(t * 1000).toLocaleString('en-IN') : '—';

  async function call(path, body) {
    const headers = {Accept: 'application/json'};
    if (body !== undefined) Object.assign(headers, {'Content-Type': 'application/json', 'X-CSRF-Token': ownerCsrf, 'X-Pay-CSRF': payCsrf});
    const r = await fetch(path, {method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store', headers, body: body === undefined ? undefined : JSON.stringify(body)});
    let d = {}; try { d = await r.json(); } catch { /* not JSON */ }
    if (!r.ok) { const e = new Error(typeof d.detail === 'string' ? d.detail : 'Check the values and try again.'); e.status = r.status; throw e; }
    return d;
  }

  function panel(title, ...children) {
    const p = el('section', 'panel'), head = el('div', 'panel-head');
    head.append(el('h2', '', title)); p.append(head, ...children); p.style.marginTop = '16px';
    return p;
  }

  function field(form, label, attrs = {}) {
    const wrap = el('label', '', label), input = el(attrs.options ? 'select' : 'input');
    wrap.style.cssText = 'display:grid;gap:4px;margin:8px 0;font-size:13px';
    if (attrs.options) attrs.options.forEach(([v, t]) => { const o = el('option', '', t); o.value = v; input.append(o); });
    Object.entries(attrs).forEach(([k, v]) => { if (k !== 'options') input.setAttribute(k, v); });
    if (attrs.type === 'checkbox') input.style.cssText = 'width:22px;height:22px;justify-self:start;align-self:flex-start';
    else input.style.cssText = 'min-height:40px;background:#0d1310;color:inherit;border:1px solid #28312d;border-radius:8px;padding:6px 10px';
    wrap.append(input); form.append(wrap);
    return input;
  }

  function button(text, fn, out) {
    const b = el('button', 'btn', text); b.type = 'button';
    b.onclick = async () => { b.disabled = true; try { await fn(); } catch (e) { if (out) out.textContent = e.message; else alert(e.message); } finally { b.disabled = false; } };
    return b;
  }

  const code = form => field(form, 'Authenticator code (a new one for every action)', {inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 6});

  function signInPanel() {
    const note = el('p'); note.setAttribute('role', 'status');
    const login = el('div'), email = field(login, 'Reviewer email', {type: 'email', autocomplete: 'username'}),
      password = field(login, 'Password', {type: 'password', autocomplete: 'current-password'}), totp = code(login);
    login.append(button('Sign in as reviewer', async () => {
      const d = await call('/api/pay/reviewer/login', {email: email.value, password: password.value, totp: totp.value});
      reviewer = d.email; payCsrf = d.csrf; await draw();
    }, note));

    const enrol = el('details'); enrol.append(el('summary', '', 'First time here? Enrol this reviewer'));
    const mail = field(enrol, 'Your reviewer email', {type: 'email'});
    enrol.append(button('1. Email me a code', async () => { note.textContent = (await call('/api/pay/reviewer/enroll-code', {email: mail.value})).message; }, note));
    const emailed = field(enrol, 'Code from the email'), chosen = field(enrol, 'New password (at least 12 characters)', {type: 'password', autocomplete: 'new-password'});
    const secretBox = el('p'); secretBox.style.wordBreak = 'break-all';
    enrol.append(button('2. Set password', async () => {
      const d = await call('/api/pay/reviewer/enroll', {email: mail.value, code: emailed.value, password: chosen.value});
      secretBox.textContent = 'Add this key to your authenticator app (time-based, 6 digits). It is shown once: ' + d.secret;
      const a = el('a', '', ' Open in authenticator'); a.href = d.uri; secretBox.append(a);
    }, note), secretBox);
    const first = field(enrol, 'First code from the app', {inputmode: 'numeric', maxlength: 6});
    enrol.append(button('3. Confirm', async () => { note.textContent = (await call('/api/pay/reviewer/confirm', {email: mail.value, totp: first.value})).message; secretBox.textContent = ''; }, note));
    return panel('Reviewer sign-in', el('p', '', 'Payment decisions need a named reviewer, not just the Owner key.'), login, note, enrol);
  }

  async function screenshot(id, holder) {
    const r = await fetch('/api/owner/pay/evidence/' + encodeURIComponent(id), {credentials: 'same-origin', cache: 'no-store'});
    if (!r.ok) throw new Error('The screenshot could not be opened.');
    const url = URL.createObjectURL(await r.blob()), img = el('img'); imageUrls.push(url);
    img.src = url; img.alt = 'Payment screenshot sent by the customer'; img.style.cssText = 'max-width:100%;max-height:70vh;display:block;margin:10px 0;border-radius:8px';
    holder.replaceChildren(img);
  }

  function detail(item, target) {
    const out = el('p'); out.setAttribute('role', 'status');
    const box = el('div');
    const facts = [['Customer', `${item.customer_name} · ${item.customer_email}`], ['Plan', item.plan], ['Expected amount', money(item.amount_paise)],
      ['Order', `${item.reference} (app order #${item.order_id}, ${item.order_status})`], ['Submitted', when(item.submitted_at) + (item.late ? ' · LATE (after the order expired)' : '')],
      ['Status', item.state.replaceAll('_', ' ') + (item.reason ? ' — ' + item.reason : '')]];
    facts.forEach(([k, v]) => { const line = el('p'); line.append(el('strong', '', k + ': '), document.createTextNode(v)); box.append(line); });
    if (item.account_changed && item.state === 'under_review') box.append(el('p', 'notice', 'WARNING: the buyer is no longer signed in on the computer in this order. Approval is blocked until they sign in there again; or reject and refund.'));
    item.evidence.forEach(e => {
      const holder = el('div'), line = el('p', '', `UTR ${e.utr} · ${e.state} · ${when(e.submitted_at)}` + (e.duplicate_image ? ' · WARNING: same picture used on another order' : '') + (e.disputed ? ' · held for dispute' : ''));
      box.append(line);
      if (!e.deleted) holder.append(button('View screenshot', () => screenshot(e.id, holder), out));
      else holder.append(el('em', '', 'Screenshot deleted on schedule.'));
      box.append(holder);
    });
    const done = async (path, body) => { out.textContent = (await call(path, body)).message; await draw(out.textContent); };
    const base = `/api/owner/pay/orders/${item.order_id}/`;
    if (item.state === 'under_review') {
      const form = el('div');
      form.append(el('h3', '', 'Check your bank first. A screenshot is not proof.'));
      const utr = field(form, 'UTR exactly as your bank shows it', {inputmode: 'numeric', maxlength: 12});
      const amount = field(form, 'Amount your bank received, in rupees', {type: 'number', min: '1', step: '0.01'});
      const type = field(form, 'This customer is', {options: [['', 'Choose…'], ['external', 'A real customer'], ['internal_founder', 'A founder'], ['internal_test', 'A test account']]});
      const checked = field(form, 'I saw this credit in the merchant account', {type: 'checkbox'});
      const reason = field(form, 'Reason (for reject or correction; the customer reads it)', {maxlength: 500});
      const totp = code(form);
      form.append(button('Approve and activate', () => {
        if (!type.value) throw new Error('Choose who this customer is.');
        return done(base + 'approve', {utr: utr.value.trim(), amount_paise: Math.round(Number(amount.value) * 100), account_type: type.value, bank_checked: checked.checked, totp: totp.value});
      }, out), ' ', button('Request correction', () => done(base + 'request-correction', {reason: reason.value, totp: totp.value}), out),
        ' ', button('Reject', () => done(base + 'reject', {reason: reason.value, totp: totp.value}), out));
      box.append(form);
    }
    if (item.state === 'approved' || item.state === 'rejected') {
      const form = el('details'); form.append(el('summary', '', 'Record a refund already sent from the bank'));
      const amount = field(form, 'Refunded amount in rupees', {type: 'number', min: '1', step: '0.01'});
      const reference = field(form, 'Bank reference of the refund', {maxlength: 35});
      const reason = field(form, 'Reason', {maxlength: 500}), totp = code(form);
      form.append(button('Record refund', () => done(base + 'refund', {amount_paise: Math.round(Number(amount.value) * 100), bank_reference: reference.value.trim(), reason: reason.value, totp: totp.value}), out),
        el('p', '', 'This does not change the plan. Pause or cancel it under Plans if it should end.'));
      box.append(form);
    }
    if (item.evidence.some(e => !e.deleted)) {
      const form = el('details'); form.append(el('summary', '', 'Dispute hold'));
      const totp = code(form);
      form.append(button('Keep screenshots', () => done(base + 'dispute?disputed=true', {totp: totp.value}), out), ' ',
        button('Release hold', () => done(base + 'dispute?disputed=false', {totp: totp.value}), out));
      box.append(form);
    }
    box.append(out);
    target.replaceChildren(panel('Review ' + item.reference, box));
    target.scrollIntoView({behavior: 'smooth'});
  }

  async function queuePanel() {
    const controls = el('div', 'controls');
    const state = field(controls, 'Status', {options: [['under_review', 'Waiting for review'], ['correction_requested', 'Correction requested'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['awaiting_upload', 'Awaiting upload'], ['', 'All']]});
    const query = field(controls, 'Search', {type: 'search', placeholder: 'Reference, name or email'});
    state.value = filter; query.value = search;
    controls.append(button('Apply', async () => { filter = state.value; search = query.value; await draw(); }));
    const data = await call(`/api/owner/pay/queue?state=${encodeURIComponent(filter)}&q=${encodeURIComponent(search)}`);
    const wrap = el('div', 'table-wrap'), table = el('table'), head = el('tr'), target = el('div');
    ['Order', 'Customer', 'Plan', 'Amount', 'Status', 'Submitted', ''].forEach(t => head.append(el('th', '', t)));
    table.append(head);
    data.items.forEach(item => {
      const tr = el('tr');
      [item.reference, item.customer_email, item.plan, money(item.amount_paise), item.state.replaceAll('_', ' ') + (item.late ? ' (late)' : ''), when(item.submitted_at)]
        .forEach(v => tr.append(el('td', '', v)));
      const td = el('td'); td.append(button('Open', () => detail(item, target))); tr.append(td); table.append(tr);
    });
    wrap.append(table);
    const download = el('a', 'btn', 'Export CSV'); download.href = '/api/owner/pay/export.csv'; download.style.cssText = 'color:inherit;text-decoration:none;display:inline-flex;align-items:center;width:max-content;margin-top:12px';
    return [panel('Payments', controls, data.items.length ? wrap : el('div', 'empty', 'Nothing here.'), download), target];
  }

  function settingsPanel(summary) {
    const box = el('details'); box.append(el('summary', '', 'Merchant QR, cleanup and reviewers'));
    const out = el('p'); out.setAttribute('role', 'status');
    box.append(el('p', '', summary.merchant ? `Live: ${summary.merchant.name} · ${summary.merchant.vpa}` : 'No live merchant QR.'));
    const name = field(box, 'Payee name, as the UPI app shows it'), vpa = field(box, 'Merchant UPI ID'),
      file = field(box, 'QR picture from your bank', {type: 'file', accept: 'image/png,image/jpeg,image/webp'}), totp = code(box);
    box.append(button('Save merchant QR', async () => {
      if (!file.files[0]) throw new Error('Choose the QR picture.');
      const data = await new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(String(r.result).split(',')[1]); r.onerror = reject; r.readAsDataURL(file.files[0]); });
      out.textContent = (await call('/api/owner/pay/settings', {payee_name: name.value, vpa: vpa.value.trim(), qr_base64: data, totp: totp.value})).message;
    }, out));
    box.append(el('h3', '', 'Screenshot cleanup'), button('Preview (deletes nothing)', async () => {
      const d = await call('/api/owner/pay/cleanup?apply=false', {});
      out.textContent = `Due: ${d.expired_screenshots} old screenshots, ${d.unfinished_uploads} unfinished uploads.`;
    }, out), ' ', button('Delete what is due', async () => {
      if (!confirm('Permanently delete the screenshots that are past their date?')) return;
      const d = await call('/api/owner/pay/cleanup?apply=true', {});
      out.textContent = `Deleted: ${d.expired_screenshots} old, ${d.unfinished_uploads} unfinished.`;
    }, out));
    box.append(el('h3', '', 'Reviewers'));
    const who = field(box, 'Reviewer email to revoke', {type: 'email'});
    box.append(button('Revoke access', async () => { out.textContent = (await call('/api/owner/pay/reviewers/revoke', {email: who.value})).message; }, out), out);
    return panel('Settings', box);
  }

  async function draw(message = '') {
    imageUrls.forEach(URL.revokeObjectURL); imageUrls = [];
    const s = await call('/api/owner/pay/summary');
    const grid = el('div', 'grid');
    [['Verified revenue (net)', money(s.net_paise), `Gross ${money(s.gross_paise)} · refunds ${money(s.refund_paise)}`],
      ['Paying customers', s.paying_customers, 'External, verified, not fully refunded'],
      ['Active paid plans', s.active_paid, 'Bought through AVARA Pay'],
      ['Waiting for review', s.pending, money(s.pending_paise)],
      ['Approved / rejected', `${s.approved} / ${s.rejected}`, 'All AVARA Pay orders']].forEach(([label, value, note]) => {
      const card = el('article', 'metric'); card.append(el('label', '', label), el('strong', '', String(value)), el('small', '', note)); grid.append(card);
    });
    const status = el('p', '', `Checkout ${s.enabled ? 'ON' : 'OFF'} · uploads ${s.uploads ? 'ON' : 'OFF'}` + (s.failed_emails ? ` · ${s.failed_emails} emails could not be sent` : '') + (message ? ' · ' + message : ''));
    try { const me = await call('/api/owner/pay/reviewer'); reviewer = me.email; payCsrf = me.csrf; } catch (e) { if (e.status !== 401) throw e; reviewer = ''; payCsrf = ''; }
    const parts = [status, grid];
    if (!reviewer) parts.push(signInPanel());
    else parts.push(el('p', '', 'Reviewing as ' + reviewer), button('End reviewer session', async () => { await call('/api/pay/reviewer/logout', {}); reviewer = ''; await draw(); }), ...await queuePanel());
    parts.push(settingsPanel(s));
    root.replaceChildren(...parts);
  }

  window.AvaraPay = {
    async render(container, csrf) {
      root = container; ownerCsrf = csrf;
      try { await draw(); } catch (e) { root.replaceChildren(el('div', 'empty', e.message)); }
    }
  };
})();
