/* AVARA Pay section, shared by the Owner command centre and the Owner phone app. Server text is only ever written with textContent. */
(() => {
  'use strict';
  let root, ownerCsrf = '', phone = false, onExpired = null, filter = 'under_review', search = '', imageUrls = [];

  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const money = p => new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR', maximumFractionDigits: 2, minimumFractionDigits: 0}).format(p / 100);
  const when = t => t ? new Date(t * 1000).toLocaleString('en-IN') : '—';

  async function call(path, body) {
    const headers = {Accept: 'application/json'};
    if (body !== undefined) Object.assign(headers, {'Content-Type': 'application/json', 'X-CSRF-Token': ownerCsrf});
    const r = await fetch(path, {method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store', headers, body: body === undefined ? undefined : JSON.stringify(body)});
    let d = {}; try { d = await r.json(); } catch { /* not JSON */ }
    if (!r.ok) { const e = new Error(typeof d.detail === 'string' ? d.detail : 'Check the values and try again.'); e.status = r.status; e.confirm = d.confirm; if (r.status === 401 && onExpired) onExpired(); throw e; }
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

  // ---- confirming a decision: Face ID, fingerprint or Windows Hello, else the approval password

  const bytes = text => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const text64 = buffer => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const keys = list => (list || []).map(k => ({...k, id: bytes(k.id)}));
  const canPasskey = origin => Boolean(window.PublicKeyCredential && navigator.credentials && origin === location.origin);
  const plainer = e => e.name === 'NotAllowedError' ? new Error('Nothing was confirmed. Try again, or set up this device under “Set up this device”.') : e;

  async function askPasskey(options) {
    const c = await navigator.credentials.get({publicKey: {...options, challenge: bytes(options.challenge), allowCredentials: keys(options.allowCredentials)}}).catch(e => { throw plainer(e); });
    return {id: c.id, rawId: text64(c.rawId), type: c.type, clientExtensionResults: {}, response: {clientDataJSON: text64(c.response.clientDataJSON),
      authenticatorData: text64(c.response.authenticatorData), signature: text64(c.response.signature), userHandle: c.response.userHandle ? text64(c.response.userHandle) : null}};
  }

  async function makePasskey(options) {
    const c = await navigator.credentials.create({publicKey: {...options, challenge: bytes(options.challenge), user: {...options.user, id: bytes(options.user.id)}, excludeCredentials: keys(options.excludeCredentials)}})
      .catch(e => { throw e.name === 'InvalidStateError' ? new Error('This device already has a passkey for that person.') : plainer(e); });
    return {id: c.id, rawId: text64(c.rawId), type: c.type, clientExtensionResults: {}, response: {clientDataJSON: text64(c.response.clientDataJSON), attestationObject: text64(c.response.attestationObject)}};
  }

  function modal(title, ...children) {
    const box = el('dialog', 'pay-dialog'), heading = el('h2', '', title);
    box.setAttribute('aria-label', title); box.append(heading, ...children);
    box.style.cssText = 'width:min(440px,calc(100vw - 32px));max-height:85vh;overflow:auto;background:#101612;color:inherit;border:1px solid #28312d;border-radius:16px;padding:20px';
    box.addEventListener('close', () => box.remove());
    document.body.append(box); box.showModal();
    return box;
  }

  /* Sends a decision. The server checks it, then asks who is confirming: the same request goes again with the proof. */
  async function decide(path, body, what) {
    let need;
    try { return await call(path, body); } catch (e) { if (e.status !== 428) throw e; need = e.confirm; }
    if (!need.people.length) { setupDialog(); throw new Error('Nobody is set up to approve payments yet. Set up this device first.'); }
    const passkey = need.publicKey && canPasskey(need.origin), typed = need.people.filter(p => !p.passkeys);
    if (!passkey && !typed.length) throw new Error(need.origin && need.origin !== location.origin ? `Open ${need.origin} to use your passkey.` : 'This browser cannot use your passkey.');
    return new Promise((resolve, reject) => {
      const note = el('p'), form = el('form'); note.setAttribute('role', 'status'); form.method = 'dialog';
      const box = modal('Confirm it’s you', el('p', '', what), form, note);
      let finished = null;
      const send = async confirm => { finished = await call(path, {...body, confirm}); box.close(); };
      if (passkey) form.append(button('Use Face ID, fingerprint or PIN', async () => {
        if (!need.publicKey) { // a challenge works once, so a second try needs a new one
          try { finished = await call(path, body); box.close(); return; } catch (e) { if (e.status !== 428) throw e; need = e.confirm; }
        }
        const options = need.publicKey; need.publicKey = null;
        await send({challenge_id: need.challenge_id, credential: await askPasskey(options)});
      }, note));
      if (typed.length) {
        const who = typed.length > 1 ? field(form, 'You are', {options: typed.map(p => [p.email, p.email])}) : {value: typed[0].email};
        if (typed.length === 1) form.append(el('p', '', 'Deciding as ' + who.value));
        const password = field(form, 'Approval password', {type: 'password', autocomplete: 'current-password'});
        const go = button('Confirm', () => send({email: who.value, password: password.value}), note);
        form.addEventListener('submit', e => { e.preventDefault(); if (!go.disabled) go.click(); });
        form.append(go); password.focus();
      }
      form.append(' ', button('Cancel', () => box.close(), note));
      box.addEventListener('close', () => finished ? resolve(finished) : reject(new Error('Not confirmed. Nothing was changed.')));
    });
  }

  function setupDialog() {
    const note = el('p'), box = el('div'); note.setAttribute('role', 'status');
    const mail = field(box, 'Your authorised email', {type: 'email', autocomplete: 'email'});
    box.append(button('1. Email me a code', async () => { note.textContent = (await call('/api/owner/pay/setup/code', {email: mail.value})).message; }, note));
    const emailed = field(box, 'Code from the email', {autocomplete: 'one-time-code', autocapitalize: 'off'});
    const last = el('div'), who = () => ({email: mail.value, code: emailed.value});
    const finish = async extra => { note.textContent = (await call('/api/owner/pay/setup/finish', {...who(), ...extra})).message; last.replaceChildren(); };
    box.append(button('2. Check the code', async () => {
      const d = await call('/api/owner/pay/setup/start', who());
      if (d.publicKey && canPasskey(d.origin)) {
        last.replaceChildren(el('p', '', 'This device will ask for Face ID, fingerprint or PIN at every payment decision.'),
          button('3. Save the passkey', async () => {
            const start = d.challenge_id ? {...d} : await call('/api/owner/pay/setup/start', who()); d.challenge_id = '';
            await finish({challenge_id: start.challenge_id, credential: await makePasskey(start.publicKey)});
          }, note));
      } else if (d.has_passkey) note.textContent = d.origin ? `You already use a passkey. Open ${d.origin} on this device to add it.` : 'You already use a passkey.';
      else {
        last.replaceChildren();
        const chosen = field(last, 'Approval password (at least 12 characters)', {type: 'password', autocomplete: 'new-password', minlength: 12});
        last.append(button('3. Save the password', () => finish({password: chosen.value}), note));
      }
    }, note), last);
    const open = modal('Set up this device', el('p', '', 'Once per device. Only people on the approver list in the hosting settings can finish this.'), box, note);
    open.append(button('Close', () => open.close(), note));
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
    const done = async (path, body, what) => { out.textContent = (await decide(path, body, what)).message; await draw(out.textContent); };
    const who = `${money(item.amount_paise)} from ${item.customer_name} (${item.reference})`;
    const base = `/api/owner/pay/orders/${item.order_id}/`;
    if (item.state === 'under_review') {
      const form = el('div');
      form.append(el('h3', '', 'Check your bank first. A screenshot is not proof.'));
      const utr = field(form, 'UTR exactly as your bank shows it', {inputmode: 'numeric', maxlength: 12});
      const amount = field(form, 'Amount your bank received, in rupees', {type: 'number', min: '1', step: '0.01'});
      const type = field(form, 'This customer is', {options: [['', 'Choose…'], ['external', 'A real customer'], ['internal_founder', 'A founder'], ['internal_test', 'A test account']]});
      const checked = field(form, 'I saw this credit in the merchant account', {type: 'checkbox'});
      const reason = field(form, 'Reason (for reject or correction; the customer reads it)', {maxlength: 500});
      form.append(button('Approve and activate', () => {
        if (!type.value) throw new Error('Choose who this customer is.');
        if (!checked.checked) throw new Error('Tick the box only after you saw the money in the merchant account.');
        return done(base + 'approve', {utr: utr.value.trim(), amount_paise: Math.round(Number(amount.value) * 100), account_type: type.value, bank_checked: checked.checked}, `Approve ${who} and activate ${item.plan}.`);
      }, out), ' ', button('Request correction', () => done(base + 'request-correction', {reason: reason.value}, `Ask for a correction: ${who}.`), out),
        ' ', button('Reject', () => done(base + 'reject', {reason: reason.value}, `Reject ${who}.`), out));
      box.append(form);
    }
    if (!phone && (item.state === 'approved' || item.state === 'rejected')) {
      const form = el('details'); form.append(el('summary', '', 'Record a refund already sent from the bank'));
      const amount = field(form, 'Refunded amount in rupees', {type: 'number', min: '1', step: '0.01'});
      const reference = field(form, 'Bank reference of the refund', {maxlength: 35});
      const reason = field(form, 'Reason', {maxlength: 500});
      form.append(button('Record refund', () => done(base + 'refund', {amount_paise: Math.round(Number(amount.value) * 100), bank_reference: reference.value.trim(), reason: reason.value}, `Record a refund of ₹${amount.value}: ${who}.`), out),
        el('p', '', 'This does not change the plan. Pause or cancel it under Plans if it should end.'));
      box.append(form);
    }
    if (!phone && item.evidence.some(e => !e.deleted)) {
      const form = el('details'); form.append(el('summary', '', 'Dispute hold'));
      form.append(button('Keep screenshots', () => done(base + 'dispute?disputed=true', {}, `Keep the screenshots: ${who}.`), out), ' ',
        button('Release hold', () => done(base + 'dispute?disputed=false', {}, `Release the screenshots: ${who}.`), out));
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
    const target = el('div');
    if (phone) return [panel('Payments', controls, ...(data.items.length ? data.items.map(item => {
      const c = el('article', 'data-card');
      c.append(el('h3', '', `${money(item.amount_paise)} · ${item.plan}`), el('p', '', `${item.customer_name} · ${item.customer_email}`),
        el('p', '', `${item.reference} · ${item.state.replaceAll('_', ' ')}${item.late ? ' (late)' : ''} · ${when(item.submitted_at)}`), button('Open', () => detail(item, target)));
      return c;
    }) : [el('div', 'empty-card', 'Nothing here.')])), target];
    const wrap = el('div', 'table-wrap'), table = el('table'), head = el('tr');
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
    const box = el('details'); box.append(el('summary', '', 'Merchant QR, cleanup and people'));
    const out = el('p'); out.setAttribute('role', 'status');
    box.append(el('p', '', summary.merchant ? `Live: ${summary.merchant.name} · ${summary.merchant.vpa}` : 'No live merchant QR.'));
    const name = field(box, 'Payee name, as the UPI app shows it'), vpa = field(box, 'Merchant UPI ID'),
      file = field(box, 'QR picture from your bank', {type: 'file', accept: 'image/png,image/jpeg,image/webp'});
    box.append(button('Save merchant QR', async () => {
      if (!file.files[0]) throw new Error('Choose the QR picture.');
      const data = await new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(String(r.result).split(',')[1]); r.onerror = reject; r.readAsDataURL(file.files[0]); });
      out.textContent = (await decide('/api/owner/pay/settings', {payee_name: name.value, vpa: vpa.value.trim(), qr_base64: data}, `Change the merchant QR to ${name.value} (${vpa.value.trim()}).`)).message;
    }, out));
    box.append(el('h3', '', 'Screenshot cleanup'), button('Preview (deletes nothing)', async () => {
      const d = await call('/api/owner/pay/cleanup?apply=false', {});
      out.textContent = `Due: ${d.expired_screenshots} old screenshots, ${d.unfinished_uploads} unfinished uploads.`;
    }, out), ' ', button('Delete what is due', async () => {
      const d = await decide('/api/owner/pay/cleanup?apply=true', {}, 'Permanently delete the screenshots that are past their date.');
      out.textContent = `Deleted: ${d.expired_screenshots} old, ${d.unfinished_uploads} unfinished.`;
    }, out));
    box.append(el('h3', '', 'People who can approve'),
      ...(summary.approvers.length ? summary.approvers.map(p => el('p', '', `${p.email} · ${p.passkeys ? p.passkeys + ' passkey' + (p.passkeys > 1 ? 's' : '') : 'approval password'}`)) : [el('p', '', 'Nobody yet.')]));
    const who = field(box, 'Email to remove', {type: 'email'});
    box.append(button('Remove access', async () => { out.textContent = (await call('/api/owner/pay/reviewers/revoke', {email: who.value})).message; }, out), out);
    return panel('Settings', box);
  }

  async function draw(message = '') {
    imageUrls.forEach(URL.revokeObjectURL); imageUrls = [];
    const setup = button('Set up this device', setupDialog);
    if (phone) { const status = el('p', 'message', message); status.setAttribute('role', 'status'); root.replaceChildren(status, ...await queuePanel(), setup); return; }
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
    const parts = [status, grid, ...await queuePanel(), setup];
    parts.push(settingsPanel(s));
    root.replaceChildren(...parts);
  }

  window.AvaraPay = {
    async render(container, csrf, options = {}) {
      root = container; ownerCsrf = csrf; phone = Boolean(options.phone); onExpired = options.onExpired || null;
      try { await draw(); } catch (e) { root.replaceChildren(el('div', 'empty', e.message)); }
    },
    clear() { // the phone app hides private data whenever it leaves the screen
      imageUrls.forEach(URL.revokeObjectURL); imageUrls = [];
      document.querySelectorAll('dialog.pay-dialog').forEach(d => d.close());
    }
  };
})();
