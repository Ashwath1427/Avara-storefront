/* The Owner screens both apps share: home, payments, cash, customers and payment settings. Server text is only ever
   written with textContent. Every decision is made by the server; these screens only ask. */
(() => {
  'use strict';
  let csrf = '', phone = false, onExpired = null, info = null, ticket = 0, timer = null, confirming = false, imageUrls = [];

  // ---------------------------------------------------------------- small building blocks

  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = String(text); return n; };
  const box = (cls, ...children) => { const n = el('div', cls); n.append(...children.filter(Boolean)); return n; };
  const money = paise => new Intl.NumberFormat('en-IN', {style: 'currency', currency: 'INR', maximumFractionDigits: 2, minimumFractionDigits: 0}).format(paise / 100);
  const when = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit'}) : '—';
  const STATES = {under_review: 'Awaiting verification', approved: 'Approved', rejected: 'Rejected', correction_requested: 'Waiting for customer', awaiting_upload: 'Not paid yet', cancelled: 'Cancelled', expired: 'Expired'};
  const ICONS = {
    wallet: 'M3 7h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h12v3 M16 13h2', cash: 'M2 6h20v12H2z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6 M6 12h.01 M18 12h.01',
    people: 'M16 20v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M22 20v-1a4 4 0 0 0-3-3.9 M16 3.1a4 4 0 0 1 0 7.8', help: 'M4 13v-1a8 8 0 0 1 16 0v1 M4 13h3v6H5a1 1 0 0 1-1-1z M20 13h-3v6h2a1 1 0 0 0 1-1z M18 19a4 4 0 0 1-4 3h-2',
    back: 'M19 12H5 M11 6l-6 6 6 6', image: 'M4 4h16v16H4z M4 16l5-5 5 5 2-2 4 4 M15 9h.01', search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M20 20l-4-4', next: 'M9 6l6 6-6 6', check: 'M5 13l4 4L19 7',
    face: 'M4 8V6a2 2 0 0 1 2-2h2 M16 4h2a2 2 0 0 1 2 2v2 M20 16v2a2 2 0 0 1-2 2h-2 M8 20H6a2 2 0 0 1-2-2v-2 M9 10h.01 M15 10h.01 M9 15a4 4 0 0 0 6 0'};
  function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS(svg.namespaceURI, 'path');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('class', 'ap-icon'); svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', ICONS[name]); svg.append(path); return svg;
  }

  async function call(path, body, method = body === undefined ? 'GET' : 'POST') {
    const headers = {Accept: 'application/json'};
    if (body !== undefined) Object.assign(headers, {'Content-Type': 'application/json', 'X-CSRF-Token': csrf});
    let r;
    try { r = await fetch(path, {method, credentials: 'same-origin', cache: 'no-store', headers, body: body === undefined ? undefined : JSON.stringify(body)}); }
    catch { throw new Error('No connection. Check your internet and try again.'); }
    if (r.ok && r.headers.get('content-type')?.startsWith('text/html')) return r.text();
    let d = {}; try { d = await r.json(); } catch { /* not JSON */ }
    if (!r.ok) {
      const e = new Error(typeof d.detail === 'string' ? d.detail : r.status === 422 ? 'Check what you entered and try again.' : 'The server did not answer. Try again in a moment.');
      Object.assign(e, {status: r.status, confirm: d.confirm, repeat: d.repeat, stale: d.stale});
      if (r.status === 401 && onExpired) onExpired();
      throw e;
    }
    return d;
  }

  /* A button that cannot be pressed twice. Problems appear in `out`, next to it. */
  function button(text, cls, run, out, symbol) {
    const b = el('button', 'ap-btn ' + cls); b.type = 'button';
    if (symbol) b.append(icon(symbol));
    b.append(el('span', '', text));
    b.onclick = async () => {
      if (out) out.textContent = '';
      b.disabled = true; b.setAttribute('aria-busy', 'true');
      try { await run(); } catch (e) { if (out) { out.textContent = e.message; out.scrollIntoView({block: 'nearest'}); } }
      finally { b.disabled = false; b.removeAttribute('aria-busy'); }
    };
    return b;
  }
  const notice = () => { const n = el('p', 'ap-problem'); n.setAttribute('role', 'alert'); return n; };

  function field(label, attrs = {}) {
    const wrap = el('label', 'ap-field'), input = el('input');
    Object.entries(attrs).forEach(([k, v]) => input.setAttribute(k, v));
    wrap.append(el('span', '', label), input); wrap.input = input;
    return wrap;
  }
  function tick(label, type = 'checkbox', name) {
    const wrap = el('label', 'ap-tick'), input = el('input'); input.type = type; if (name) input.name = name;
    wrap.append(input, el('span', '', label)); wrap.input = input;
    return wrap;
  }
  const chip = (text, tone) => el('span', 'ap-chip ' + (tone || ''), text);
  const stateChip = item => item.cash_due ? chip('Cash to collect', 'wait') : chip(item.refunded_paise ? (item.refunded_paise >= item.amount_paise ? 'Refunded' : 'Part refunded') : STATES[item.state] || item.state,
    item.state === 'approved' && !item.refunded_paise ? 'good' : item.state === 'rejected' ? 'bad' : ['under_review', 'correction_requested'].includes(item.state) ? 'wait' : '');
  const fact = (label, value) => { const n = el('div', 'ap-fact'); n.append(el('span', '', label)); n.append(value instanceof Node ? value : el('strong', '', value)); return n; };
  const empty = text => el('p', 'ap-empty', text);
  function heading(title, back) {
    const n = el('div', 'ap-head');
    if (back) { const b = el('button', 'ap-back'); b.type = 'button'; b.setAttribute('aria-label', 'Back'); b.append(icon('back')); b.onclick = back; n.append(b); }
    n.append(el('h2', '', title)); return n;
  }

  // ---------------------------------------------------------------- one screen at a time

  function leave() { ticket++; clearTimeout(timer); timer = null; imageUrls.forEach(URL.revokeObjectURL); imageUrls = []; }
  function begin(root) {
    leave(); const mine = ticket, wait = box('ap-skeleton', el('i'), el('i'), el('i'));
    wait.setAttribute('role', 'status'); wait.setAttribute('aria-label', 'Loading'); root.replaceChildren(wait); root.classList.add('ap');
    return () => mine === ticket;
  }
  /* Draws a screen, offers a retry when it fails, and with `live` redraws it when the server's answer changed. */
  async function show(root, load, paint, live = false) {
    const alive = begin(root); let last = '';
    const refresh = async () => {
      const data = await load(); if (!alive()) return;
      const now = JSON.stringify({...data, server_time: 0});
      if (now !== last) { last = now; window.AvaraTime?.sync(data.server_time); paint(data, alive); }
    };
    const again = () => { if (live && alive()) timer = setTimeout(async () => { if (!document.hidden) await refresh().catch(() => {}); again(); }, 20000); };
    try { await refresh(); again(); }
    catch (e) { if (alive()) { const card = box('ap-card', el('p', '', e.message)); card.append(button('Try again', '', () => show(root, load, paint, live))); root.replaceChildren(card); } }
  }
  let early = null; // Home asked for while the session is still being checked; shown only after the sign-in is known to be valid
  const prefetch = () => { early = {at: Date.now(), answer: call('/api/owner/pay/home').catch(() => null)}; };
  const loadInfo = async () => { const asked = early && Date.now() - early.at < 15000 ? early.answer : null; early = null; info = await asked || await call('/api/owner/pay/home'); dispatchEvent(new CustomEvent('avara-waiting', {detail: info.waiting})); return info; };

  const ACTIONS = {account_created: 'Customer account created', app_account_created: 'Customer account created', app_signed_out: 'Customer signed out', owner_login: 'Owner signed in on a computer', owner_logout: 'Owner signed out', owner_mobile_login: 'Owner signed in on a phone', owner_passkey_login: 'Owner signed in with a passkey', owner_passkey_login_failed: 'A passkey sign-in was refused', owner_mobile_logout: 'Owner signed out on a phone',
    pay_approved: 'Payment approved', pay_rejected: 'Payment rejected', pay_cash_recorded: 'Cash payment recorded', pay_cash_chosen: 'Customer chose to pay in cash', pay_upi_chosen: 'Customer chose to pay by UPI', pay_checkout_created: 'Customer started a payment', pay_checkout_cancelled: 'Customer cancelled a payment', pay_evidence_submitted: 'Customer sent a payment for review', pay_evidence_viewed: 'Payment screenshot opened', pay_correction_requested: 'Correction requested from customer',
    pay_refund_recorded: 'Refund recorded', pay_merchant_qr_changed: 'Payment QR changed', pay_reviewer_code_sent: 'Device setup code sent', pay_reviewer_enrolled: 'Device set up for approvals', pay_reviewer_revoked: 'Approval access removed', pay_recovery_started: 'Device recovery started', pay_recovery_cancelled: 'Device recovery cancelled', pay_recovery_refused: 'Wrong recovery code entered', pay_device_removed: 'Device removed', pay_export: 'Payments downloaded', license_order_approved: 'Order approved', license_order_rejected: 'Order rejected',
    free_week_started: 'AVARA Free started', pro_trial_started: 'Pro trial started', installation_linked: 'Computer linked to a customer', installation_auto_linked: 'Computer linked to a customer', owner_record_archived: 'Record archived', owner_record_restored: 'Record restored', retention_cleanup: 'Old screenshots deleted'};
  const actionName = a => Object.hasOwn(ACTIONS, a) ? ACTIONS[a] : String(a || 'Activity').replaceAll('_', ' ').replace(/^./, x => x.toUpperCase());

  // ---------------------------------------------------------------- confirming: Face ID, fingerprint, Windows Hello, or the approval password

  const bytes = text => Uint8Array.from(atob(text.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const text64 = buffer => btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  const keys = list => (list || []).map(k => ({...k, id: bytes(k.id)}));
  const canPasskey = origin => Boolean(window.PublicKeyCredential && navigator.credentials && origin === location.origin);
  const ua = navigator.userAgent, touch = navigator.maxTouchPoints > 1; // an iPad calls itself a Mac, but a Mac has no touch screen
  const [machine, unlock] = [[/iPhone|iPod/.test(ua), 'iPhone', 'Face ID'], [/iPad/.test(ua) || /Macintosh/.test(ua) && touch, 'iPad', 'Touch ID or Face ID'], [/Macintosh/.test(ua), 'Mac', 'Touch ID'],
    [/Android/.test(ua), 'Android', 'fingerprint or face'], [/Windows/.test(ua), 'Windows PC', 'Windows Hello'], [true, 'Computer', 'a passkey']].find(x => x[0]).slice(1);
  const browser = [[/Edg/, 'Edge'], [/OPR/, 'Opera'], [/Firefox|FxiOS/, 'Firefox'], [/Chrome|CriOS/, 'Chrome'], [/Safari/, 'Safari']].find(x => x[0].test(ua))?.[1], device = browser ? `${machine}, ${browser}` : machine;
  const plainer = e => e.name === 'NotAllowedError' ? Object.assign(new Error('Nothing was confirmed. Try again.'), {cancelled: true}) : e;

  const prompted = async asking => { confirming = true; try { return await asking; } finally { confirming = false; } };
  async function askPasskey(options) {
    const c = await prompted(navigator.credentials.get({publicKey: {...options, challenge: bytes(options.challenge), allowCredentials: keys(options.allowCredentials)}})).catch(e => { throw plainer(e); });
    return {id: c.id, rawId: text64(c.rawId), type: c.type, clientExtensionResults: {}, response: {clientDataJSON: text64(c.response.clientDataJSON),
      authenticatorData: text64(c.response.authenticatorData), signature: text64(c.response.signature), userHandle: c.response.userHandle ? text64(c.response.userHandle) : null}};
  }
  async function makePasskey(options) {
    const c = await prompted(navigator.credentials.create({publicKey: {...options, challenge: bytes(options.challenge), user: {...options.user, id: bytes(options.user.id)}, excludeCredentials: keys(options.excludeCredentials)}}))
      .catch(e => { throw e.name === 'InvalidStateError' ? new Error('This device is already set up.') : plainer(e); });
    return {id: c.id, rawId: text64(c.rawId), type: c.type, clientExtensionResults: {}, response: {clientDataJSON: text64(c.response.clientDataJSON), attestationObject: text64(c.response.attestationObject)}};
  }

  /* Signing in with the passkey saved on this device instead of typing the key. role: 'full' (desktop) or 'mobile' (phone app). */
  async function signIn(role) {
    const need = await call('/api/owner/passkey/start', {role});
    if (!canPasskey(need.origin)) throw new Error(`Open ${need.origin} to sign in with ${unlock}.`);
    const credential = await askPasskey(need.publicKey).catch(e => { throw e.cancelled ? new Error('Nothing was confirmed. First time on this device? Sign in with the key, then choose “Set up this device” in Settings or More.') : e; });
    return call('/api/owner/passkey/finish', {role, challenge_id: need.challenge_id, credential});
  }
  const signInButton = (role, entered, out) => window.isSecureContext && window.PublicKeyCredential ?
    button('Sign in with ' + unlock, 'primary', async () => entered(await signIn(role)), out, 'face') : '';

  function modal(title, ...children) {
    const n = el('dialog', 'ap ap-dialog'); n.setAttribute('aria-label', title);
    n.append(el('h2', '', title), ...children); n.addEventListener('close', () => n.remove());
    document.body.append(n); n.showModal(); return n;
  }

  /* Sends a decision. The server checks it first, then asks who is confirming: the same request goes again with the proof. */
  async function decide(path, body, what, method) {
    let need;
    try { return await call(path, body, method); } catch (e) { if (e.status !== 428) throw e; need = e.confirm; }
    if (!need.people.length) { setupDevice().catch(() => {}); throw new Error('Set up this device first, then try again.'); }
    const passkey = need.publicKey && canPasskey(need.origin), typed = need.people.filter(p => !p.passkeys);
    if (!passkey && !typed.length) throw new Error(need.origin && need.origin !== location.origin ? `Open ${need.origin} to confirm with your passkey.` : 'This browser cannot use your passkey.');
    const prove = async options => call(path, {...body, confirm: {challenge_id: need.challenge_id, credential: await askPasskey(options)}}, method);
    if (passkey && !typed.length) { // straight to Face ID; some browsers insist on a fresh tap, then the box below appears
      const options = need.publicKey; need.publicKey = null;
      try { return await prove(options); } catch (e) { if (!e.cancelled) throw e; }
    }
    return new Promise((resolve, reject) => {
      const note = notice(), form = el('form'); form.method = 'dialog';
      const dialog = modal('Confirm it’s you', el('p', 'ap-muted', what), form, note);
      let finished = null;
      const send = async run => { finished = await run(); dialog.close(); };
      if (passkey) form.append(button('Use ' + unlock, 'primary', () => send(async () => {
        if (!need.publicKey) { // a challenge works once, so another try needs a new one
          try { return await call(path, body, method); } catch (e) { if (e.status !== 428) throw e; need = e.confirm; }
        }
        const options = need.publicKey; need.publicKey = null;
        return prove(options);
      }), note, 'face'));
      if (typed.length) {
        let who = {value: typed[0].email};
        if (typed.length > 1) { who = el('select'); typed.forEach(p => { const o = el('option', '', p.email); o.value = p.email; who.append(o); }); who.setAttribute('aria-label', 'You are'); form.append(box('ap-field', who)); }
        const password = field('Approval password', {type: 'password', autocomplete: 'current-password'});
        const go = button('Confirm', passkey ? '' : 'primary', () => send(() => call(path, {...body, confirm: {email: who.value, password: password.input.value}}, method)), note);
        form.addEventListener('submit', e => { e.preventDefault(); if (!go.disabled) go.click(); });
        form.append(password, go); if (!passkey) password.input.focus();
      }
      form.append(button('Cancel', 'quiet', async () => dialog.close()));
      dialog.addEventListener('close', () => finished ? resolve(finished) : reject(new Error('Not confirmed. Nothing was changed.')));
    });
  }

  /* Only a passkey confirms it. Lost devices are a matter for recover(). */
  function removeAccess(email, done) {
    const note = notice(), open = modal('Remove access', el('p', 'ap-muted', `${email} can no longer approve payments or sign in with a passkey. All their devices stop working at once.`));
    const finish = async asking => { await asking; open.close(); done(); };
    open.append(button('Remove access', 'danger', () => finish(decide('/api/owner/pay/reviewers/revoke', {email}, `Remove every device of ${email}.`)), note), note, button('Cancel', 'quiet', async () => open.close()));
  }

  /* Every device is lost: a written code starts a day of waiting. Any device that still works can cancel it from Home. */
  function recover(done) {
    const note = notice(), mail = field('Your authorised email', {type: 'email', autocomplete: 'email', inputmode: 'email'}), code = field('Written recovery code', {autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', maxlength: 64});
    const open = modal('Lost every device?', el('p', 'ap-muted', 'Enter one of the recovery codes you wrote on paper. Nothing can be approved or changed until it is over. 24 hours after the warning emails are sent, you finish the recovery with a new device, and the lost ones stop working. Still have one device? Use “Add another device” there instead.'), mail, code, button('Start recovery', 'danger', async () => {
      const answer = await call('/api/owner/pay/recovery/start', {email: mail.input.value, recovery_code: code.input.value}); open.close(); info = null; done(answer.message);
    }, note), note, button('Close', 'quiet', () => open.close()));
  }
  function recoveryCard(d, done) {
    if (!d.recovery) return null;
    const r = d.recovery, out = notice(), ready = r.ready_at && r.ready_at <= d.server_time, agreed = r.supervised_at <= d.server_time;
    const mailed = {sent: ready ? `Finish it by ${when(r.expires)}.` : `It can be finished from ${when(r.ready_at)}.`, waiting: 'The warning emails are not sent yet. The 24 hours start when they are.', failed: 'The warning emails could not be sent, so an emailed code cannot finish it.'}[r.notices];
    return box('ap-card', el('h3', '', 'Device recovery is open'), el('p', '', `For ${r.email}. Nothing can be approved or changed until it is finished or cancelled. ${mailed}`),
      r.notices === 'sent' ? null : el('p', 'ap-muted', `If the emails cannot be sent: the holder of the hosting account can agree to this recovery instead. Request number ${r.request}. It can then be finished from ${when(r.supervised_at)} until ${when(r.expires)}.`),
      ready ? button('Finish the recovery on this device', 'primary', async () => setupDevice(done, {recovery: true}), out) : null,
      agreed && r.notices !== 'sent' ? button('Finish with the supervisor’s code', '', async () => setupDevice(done, {supervised: true, email: r.email}), out) : null,
      button('Cancel recovery', 'danger', async () => { await decide('/api/owner/pay/recovery/cancel', {}, 'Cancel the recovery. Your devices keep working and every other device is signed out.'); info = null; done(); }, out), out);
  }

  /* The first passkey needs the emailed code. After that a trusted device confirms each new one: how = {add, email} is that device's half.
     how = {recovery} finishes a recovery, {supervised} with a code from the hosting account's holder instead of an email. Leaving the phone app for the mailbox closes this box, so a code can also be entered later. */
  async function setupDevice(done, how = {}) {
    const first = (await loadInfo()).first_device, {add, supervised, recovery = supervised} = how;
    const note = notice(), good = el('p', 'ap-good'), steps = el('div'); good.setAttribute('role', 'status');
    const mail = field('Your authorised email', {type: 'email', autocomplete: 'email', inputmode: 'email', value: how.email || ''}), guide = el('ol', 'ap-muted ap-steps');
    if (!add && !first && !recovery) ['On a device that is already set up, open the Owner page. Go to Advanced, Settings and choose “Add another device”. In the phone app it is under More.', 'Confirm there. A code is emailed to the authorised address.', 'Enter that code here within 30 minutes.'].forEach(text => guide.append(el('li', '', text)));
    const open = modal(add ? 'Add another device' : recovery ? 'Finish the recovery' : 'Set up this device', guide.children.length ? guide : el('p', 'ap-muted', add ? 'Confirm with the passkey on this device. Then a code is emailed, and you enter it on the new device.' : supervised ? 'Enter the code the holder of the hosting account gave you. Then this device replaces the lost ones.' : recovery ? 'Enter the same written code again. We email a second code, and then this device replaces the lost ones.' : 'Once per device. We email a code to the authorised address, then this device can sign in and approve payments.'), mail, steps, good, note);
    const finish = async (proof, extra) => {
      good.textContent = (await call('/api/owner/pay/setup/finish', {...proof, ...extra})).message; steps.replaceChildren(); mail.hidden = guide.hidden = true; info = null; if (done) done();
    };
    const send = async (extra = {}) => { good.textContent = (await decide('/api/owner/pay/setup/code', {email: mail.input.value, ...extra}, 'Let one more device sign in and approve payments.')).message; };
    const enterCode = () => {
      const code = field(supervised ? 'Supervisor’s code' : 'Code from the email', {autocomplete: 'one-time-code', autocapitalize: 'off', spellcheck: 'false'});
      steps.replaceChildren(code, button('Continue', 'primary', async () => {
        const proof = {email: mail.input.value, code: code.input.value}; let d = await call('/api/owner/pay/setup/start', proof); good.textContent = '';
        if (d.publicKey && canPasskey(d.origin)) {
          guide.hidden = true;
          steps.replaceChildren(el('p', '', `From now on, payments on this device are confirmed with ${unlock}.`), button('Turn on ' + unlock, 'primary', async () => {
            d = d || await call('/api/owner/pay/setup/start', proof); const start = d; d = null;
            await finish(proof, {challenge_id: start.challenge_id, credential: await makePasskey(start.publicKey), device});
          }, note, 'face'));
        } else if (d.has_passkey) throw new Error(d.origin ? `You already use a passkey. Open ${d.origin} on this device to add it.` : 'You already use a passkey.');
        else {
          const chosen = field('Choose an approval password (12 characters or more)', {type: 'password', autocomplete: 'new-password', minlength: 12});
          steps.replaceChildren(el('p', '', 'Face ID and Windows Hello need the secure website address, so use a password here.'), chosen, button('Save password', 'primary', () => finish(proof, {password: chosen.input.value}), note));
        }
      }, note)); (mail.input.value ? code : mail).input.focus();
    };
    if (add) steps.append(button('Confirm and email the code', 'primary', async () => { await send(); mail.hidden = true; steps.replaceChildren(el('p', '', 'Now open the Owner page or app on the new device, choose to set up that device and enter the code.')); }, note));
    else if (supervised) enterCode();
    else if (recovery) { const written = field('Written recovery code', {autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', maxlength: 64}); steps.append(written, button('Email me a code', 'primary', async () => { if (!written.input.value.trim()) throw new Error('Enter the written recovery code.'); await send({recovery_code: written.input.value}); enterCode(); }, note), button('I already have the emailed code', '', async () => enterCode(), note)); }
    else if (first) steps.append(button('Email me a code', 'primary', async () => { await send(); enterCode(); }, note), button('I already have a code', '', async () => enterCode(), note));
    else enterCode();
    open.append(button('Close', 'quiet', () => open.close()));
  }

  async function openReceipt(number) {
    const frame = el('iframe', 'ap-receipt'); frame.setAttribute('sandbox', ''); frame.title = 'Receipt ' + number;
    frame.srcdoc = await call('/api/owner/pay/receipt/' + encodeURIComponent(number));
    const d = modal('Receipt', frame); d.classList.add('wide'); d.append(button('Close', '', () => d.close()));
  }

  function success(root, title, answer, done) {
    info = null; if (!root.isConnected) return;
    leave(); const out = notice(), mark = box('ap-done', icon('check'));
    root.replaceChildren(box('ap-success', mark, el('h2', '', title), el('p', '', answer.message), answer.receipt ? el('p', 'ap-muted', 'Receipt ' + answer.receipt) : null,
      answer.receipt ? button('View receipt', '', () => openReceipt(answer.receipt), out) : null, button('Done', 'primary', async () => done()), out));
    root.querySelector('h2').tabIndex = -1; root.querySelector('h2').focus();
  }

  // ---------------------------------------------------------------- home

  function practiceNote() { return info?.practice ? el('p', 'ap-practice', 'Practice data. Nothing here is real business.') : null; }

  function home(root, go) {
    root.classList.add('ap-full');
    return show(root, loadInfo, d => {
      const stat = (label, value, note, target) => { const b = el('button', 'ap-stat'); b.type = 'button'; b.append(el('span', '', label), el('strong', '', value), el('small', '', note)); b.onclick = () => go(target); return b; };
      const quick = (symbol, text, target) => { const b = el('button', 'ap-quick'); b.type = 'button'; b.append(icon(symbol), el('span', '', text)); b.onclick = () => go(target); return b; };
      const title = el('div', 'ap-title'); title.append(el('h3', '', 'Needs your attention')); if (d.waiting) title.append(chip(d.waiting + ' pending', 'wait'));
      const tasks = d.items.map(item => { const card = box('ap-card', box('ap-line', el('strong', '', item.plan + ' subscription'), el('strong', 'ap-amount', money(item.amount_paise))), el('p', 'ap-muted', `${item.customer_name} · ${item.cash_due ? 'Wants to pay in cash' : 'UPI · Awaiting verification'}`)); card.append(item.cash_due ? button('Record cash', 'primary', async () => go('cash', cashFor(item)), null, 'cash') : button('Review payment', 'primary', async () => go('review', item.reference))); return card; });
      if (d.failed_emails) tasks.push(box('ap-card', el('p', '', `${d.failed_emails} customer email${d.failed_emails > 1 ? 's' : ''} could not be sent. Check the email service.`)));
      if (!d.approvers) { const problem = notice(); tasks.unshift(box('ap-card', el('p', '', 'This device cannot approve payments yet.'), button('Set up this device', 'primary', async () => setupDevice(() => home(root, go)), problem), problem)); }
      root.replaceChildren(...[practiceNote(), recoveryCard(d, () => home(root, go)), box('ap-stats',
        stat('Revenue', money(d.revenue_paise), money(d.revenue_30d_paise) + ' in the last 30 days', 'payments'), stat('Paying customers', d.paying_customers, 'Real customers only', 'customers'),
        stat('Active subscriptions', d.active_paid, `plus ${d.active_other} free or trial`, 'plans'), stat('Pending payments', d.waiting, d.waiting ? 'Waiting for you' : 'All checked', 'payments')),
        el('h3', '', 'Quick actions'), box('ap-quicks', quick('wallet', 'Review payments', 'payments'), quick('cash', 'Record cash', 'cash'), quick('people', 'Find customer', 'customers'), quick('help', 'Support', 'support')),
        title, ...(tasks.length ? tasks : [empty('Nothing is waiting. New payments appear here by themselves.')])].filter(Boolean));
    }, true);
  }

  // ---------------------------------------------------------------- payments

  const cashFor = item => ({id: item.user_id, plan: item.plan_id, computer: item.installation_id});

  function paymentRow(item, open) {
    const b = el('button', 'ap-row'); b.type = 'button';
    b.append(box('', el('strong', '', item.customer_name || item.customer_email), el('span', 'ap-muted', `${item.plan} · ${item.method === 'cash' ? 'Cash' : 'UPI'} · ${when(item.submitted_at || item.created)}`), stateChip(item)), box('ap-right', el('strong', 'ap-amount', money(item.amount_paise)), icon('next')));
    b.onclick = () => open(item.reference); return b;
  }

  function payments(root, go, state = 'under_review', q = '') {
    const list = el('div', 'ap-list'), bar = el('div', 'ap-tabs'); let typing = null;
    const load = () => call(`/api/owner/pay/queue?state=${encodeURIComponent(state)}&q=${encodeURIComponent(q)}`);
    return show(root, load, (d, alive) => {
      const fill = data => list.replaceChildren(...(data.items.length ? data.items.map(i => paymentRow(i, ref => go('review', ref))) : [empty(q ? 'No payment matches.' : state === 'under_review' ? 'No payment is waiting.' : 'Nothing here yet.')]));
      fill(d); if (list.isConnected) return; // a background refresh keeps the search box as it is
      const find = field('Search', {type: 'search', placeholder: 'Name, email or order number', value: q}); find.classList.add('ap-search');
      find.input.oninput = () => { clearTimeout(typing); typing = setTimeout(async () => { q = find.input.value.trim(); try { const found = await load(); if (alive()) fill(found); } catch (e) { if (alive()) list.replaceChildren(empty(e.message)); } }, 300); };
      [['under_review', 'Waiting'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['', 'All']].forEach(([value, text]) => {
        const b = el('button', '', text); b.type = 'button'; b.setAttribute('aria-pressed', String(value === state)); b.onclick = () => payments(root, go, value, q); bar.append(b);
      });
      root.replaceChildren(button('Record cash payment', '', async () => go('cash'), null, 'cash'), bar, find, list);
    }, true);
  }

  function review(root, go, reference, back) {
    const load = async () => {
      if (!info) await loadInfo();
      const item = (await call('/api/owner/pay/queue?q=' + encodeURIComponent(reference))).items.find(i => i.reference === reference);
      if (!item) throw new Error('This payment was not found.');
      return item;
    };
    return show(root, load, item => {
      const base = `/api/owner/pay/orders/${item.order_id}/`, who = `${money(item.amount_paise)} from ${item.customer_name} (${item.reference})`, out = notice();
      const top = box('ap-hero', el('span', 'ap-muted', item.state === 'under_review' ? 'Expected payment' : 'Payment'), el('strong', '', money(item.amount_paise)), el('span', '', `AVARA ${item.plan} · ${item.term_days} days`), stateChip(item));
      const facts = box('ap-facts', fact('Customer', item.customer_name), fact('Email', item.customer_email), fact('Method', item.method === 'cash' ? 'Cash' : 'UPI'), fact('Order', item.reference), fact(item.cash_due ? 'Asked for cash' : 'Sent', when(item.submitted_at || item.created) + (item.late ? ' (late)' : '')));
      if (item.decided_at) facts.append(fact('Decided', `${when(item.decided_at)} by ${item.decided_by}`));
      if (item.reason) facts.append(fact('Reason given', item.reason));
      if (item.refunded_paise) facts.append(fact('Refunded', money(item.refunded_paise)));
      const parts = [heading(item.state === 'under_review' ? 'Review payment' : 'Payment details', back), top, facts];
      item.evidence.forEach(e => {
        facts.append(fact('Customer’s UTR', e.utr + (e.state === 'replaced' ? ' (replaced)' : '')));
        if (e.duplicate_image) parts.push(el('p', 'ap-warning', 'Warning: the same picture was used on another order.'));
        const holder = el('div');
        if (e.deleted) parts.push(el('p', 'ap-muted', 'The screenshot was deleted on schedule.'));
        else { const b = button('View payment screenshot', 'ap-wide', async () => {
          if (holder.firstChild) { holder.replaceChildren(); return; }
          const r = await fetch('/api/owner/pay/evidence/' + encodeURIComponent(e.id), {credentials: 'same-origin', cache: 'no-store'});
          if (!r.ok) throw new Error('The screenshot could not be opened. Try again.');
          const url = URL.createObjectURL(await r.blob()), img = el('img', 'ap-shot'); imageUrls.push(url); img.src = url; img.alt = 'Payment screenshot sent by the customer'; holder.append(img);
        }, out, 'image'); b.append(icon('next')); parts.push(b, holder); }
      });
      if (item.account_changed && item.state === 'under_review') parts.push(el('p', 'ap-warning', 'The customer is signed out on the computer in this order. Ask them to sign in to AVARA there first, or reject and refund.'));

      if (item.cash_due) parts.push(el('p', 'ap-muted', 'Not paid yet. Record it only after you have the money.'), button('Record cash', 'primary', async () => go('cash', cashFor(item)), out, 'cash'), out);
      if (item.state === 'under_review') {
        const utr = field('Bank transaction reference', {inputmode: 'numeric', maxlength: 12, placeholder: 'Enter the UTR your bank shows', autocomplete: 'off'});
        const amount = field('Actual amount received', {inputmode: 'decimal', placeholder: 'Enter the amount your bank shows', autocomplete: 'off'});
        const checked = tick('I verified the payment in my bank account.'), test = testTick(item.account_type);
        const ready = info.passkey_origin && canPasskey(info.passkey_origin);
        const reason = (title, path, choices) => async () => {
          const note = notice(), text = field('What should the customer read?', {maxlength: 500}), quick = el('div', 'ap-choices');
          choices.forEach(c => { const b = el('button', '', c); b.type = 'button'; b.onclick = () => { text.input.value = c; }; quick.append(b); });
          const d = modal(title, el('p', 'ap-muted', who), quick, text);
          d.append(button(title, path === 'reject' ? 'danger' : 'primary', async () => {
            if (text.input.value.trim().length < 5) throw new Error('Write a short reason first.');
            const answer = await decide(base + path, {reason: text.input.value.trim()}, `${title}: ${who}.`); d.close(); success(root, path === 'reject' ? 'Payment rejected' : 'Correction requested', answer, () => back());
          }, note), button('Cancel', 'quiet', async () => d.close()), note);
        };
        parts.push(utr, amount, checked, test, button(ready ? 'Approve with ' + unlock : 'Approve payment', 'primary', async () => {
          const typed = amount.input.value.replace(/[₹,\s]/g, '');
          if (!/^\d{12}$/.test(utr.input.value.trim())) throw new Error('Enter the 12-digit UTR from your bank.');
          if (!/^\d+(\.\d{1,2})?$/.test(typed)) throw new Error('Enter the amount your bank shows.');
          if (!checked.input.checked) throw new Error('Tick the box only after you saw the money in your bank account.');
          const answer = await decide(base + 'approve', {utr: utr.input.value.trim(), amount_paise: Math.round(Number(typed) * 100), account_type: test.kind(), bank_checked: true}, `Approve ${who} and activate ${item.plan}.`);
          success(root, answer.plan ? 'Payment approved' : 'Nothing to do', answer, () => back());
        }, out, ready ? 'face' : null), out, box('ap-pair', button('Request correction', '', reason('Request correction', 'request-correction', ['The screenshot is not readable.', 'The UTR does not match our bank.', 'The amount is different.']), out), button('Reject', 'danger', reason('Reject', 'reject', ['No payment reached our bank account.', 'The amount is wrong.', 'This payment was already used.']), out)));
      } else {
        if (item.receipt) parts.push(button('View receipt', '', () => openReceipt(item.receipt), out));
        if (item.state === 'correction_requested') parts.push(el('p', 'ap-muted', 'The customer has been asked to send it again. It comes back to you by itself.'));
        if (!phone && ['approved', 'rejected'].includes(item.state)) parts.push(refunds(item, base, who, () => review(root, go, reference, back)));
        parts.push(out);
      }
      root.replaceChildren(...parts); root.scrollIntoView?.({block: 'start'});
    });
  }

  function testTick(known) {
    const fixed = String(known || '').startsWith('internal_'), t = tick(known === 'internal_founder' ? 'Founder account (not counted as revenue)' : 'This is a test account (not counted as revenue)');
    t.classList.add('small'); t.input.checked = fixed; t.input.disabled = fixed;
    t.kind = () => fixed ? known : t.input.checked ? 'internal_test' : 'external';
    return t;
  }

  function refunds(item, base, who, again) {
    const more = el('details', 'ap-card'), out = notice(), amount = field('Refunded amount', {inputmode: 'decimal'}), reason = field('Reason', {maxlength: 500});
    const reference = field(item.method === 'cash' ? 'Your note number for this refund (letters and digits)' : 'Bank reference of the refund', {maxlength: 35});
    more.append(el('summary', '', 'Refund or dispute'), el('p', 'ap-muted', 'Send the money back first, then record it here. The plan is not changed.'), amount, reference, reason, button('Record refund', '', async () => {
      const typed = amount.input.value.replace(/[₹,\s]/g, ''); if (!/^\d+(\.\d{1,2})?$/.test(typed)) throw new Error('Enter the refunded amount.');
      await decide(base + 'refund', {amount_paise: Math.round(Number(typed) * 100), bank_reference: reference.input.value.trim(), reason: reason.input.value}, `Record a refund of ₹${typed}: ${who}.`); again();
    }, out));
    if (item.evidence.some(e => !e.deleted)) {
      const held = item.evidence.some(e => e.disputed);
      more.append(button(held ? 'Let the screenshot be deleted on schedule' : 'Keep the screenshot for a dispute', '', async () => { await decide(`${base}dispute?disputed=${!held}`, {}, `${held ? 'Release' : 'Keep'} the screenshot: ${who}.`); again(); }, out));
    }
    more.append(out); return more;
  }

  // ---------------------------------------------------------------- customers

  const planLine = c => c.plan ? `${c.plan.name} · ${window.AvaraTime ? AvaraTime.describe(c.plan).text : c.plan.state}` : c.computers.length ? 'No plan yet' : 'Not signed in on a computer yet';
  function customerRow(c, open) {
    const b = el('button', 'ap-row'); b.type = 'button';
    b.append(box('', el('strong', '', c.name || c.email), el('span', 'ap-muted', c.email), el('span', 'ap-muted', planLine(c))), icon('next')); b.onclick = () => open(c); return b;
  }
  /* A search box and its results. `paint` draws one page of customers. */
  function finder(q, paint) {
    const find = field('Find a customer', {type: 'search', placeholder: 'Search name or email', value: q, autocomplete: 'off'}); find.classList.add('ap-search');
    let typing = null, asked = 0;
    const run = async (page = 1) => { const mine = ++asked; try { const d = await call('/api/owner/pay/customers', {q: find.input.value.trim(), page}); if (mine === asked) { window.AvaraTime?.sync(d.server_time); paint(d, run); } } catch (e) { if (mine === asked) paint({error: e.message}); } };
    find.input.oninput = () => { clearTimeout(typing); typing = setTimeout(run, 300); };
    find.run = run; return find;
  }

  async function customers(root, go, q = '') {
    begin(root); const list = el('div', 'ap-list');
    const find = finder(q, (d, run) => {
      if (d.error) { list.replaceChildren(empty(d.error)); return; }
      list.replaceChildren(el('p', 'ap-muted', `${d.total} customer${d.total === 1 ? '' : 's'}`), ...(d.customers.length ? d.customers.map(c => customerRow(c, x => go('customer', x.id))) : [empty('No customer matches.')]));
      const pages = Math.ceil(d.total / d.per_page);
      if (pages > 1) { const back = button('Previous', '', () => run(d.page - 1)), next = button('Next', '', () => run(d.page + 1)); back.disabled = d.page <= 1; next.disabled = d.page >= pages; list.append(box('ap-pager', back, el('span', 'ap-muted', `${d.page} of ${pages}`), next)); }
    });
    root.replaceChildren(find, list); await find.run();
  }

  function customer(root, go, id, back) {
    return show(root, () => call('/api/owner/pay/customers/' + encodeURIComponent(id)), c => {
      const parts = [heading(c.name || 'Customer', back), el('p', 'ap-muted', c.email + (String(c.account_type || '').startsWith('internal_') ? ' · not counted as revenue' : ''))];
      parts.push(button('Record cash payment', 'primary', async () => go('cash', c.id), null, 'cash'), el('h3', '', 'Subscription'));
      c.computers.forEach(pc => {
        const card = box('ap-card', box('ap-line', el('strong', '', pc.plan ? pc.plan.name : 'No plan'), pc.plan ? chip(pc.plan.state[0].toUpperCase() + pc.plan.state.slice(1), pc.plan.state === 'active' ? 'good' : '') : null));
        if (pc.plan && window.AvaraTime) card.append(AvaraTime.countdown(pc.plan), el('p', 'ap-muted', 'Ends ' + AvaraTime.date(pc.plan.expires_at)));
        card.append(el('p', 'ap-muted', `${computerName(pc)} · last used ${when(pc.last_seen)}`)); parts.push(card);
      });
      if (!c.computers.length) parts.push(empty('Not signed in to AVARA on a computer yet.'));
      parts.push(el('h3', '', 'Payments'), ...(c.payments.length ? c.payments.map(p => paymentRow({...p, customer_name: p.reference}, ref => go('review', ref))) : [empty('No payments yet.')]));
      root.replaceChildren(...parts);
    }, true);
  }
  const computerName = pc => ({windows: 'Windows computer', mac: 'Mac', linux: 'Linux computer'})[pc.platform] || 'Computer';

  // ---------------------------------------------------------------- cash

  const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');

  /* `from` is a customer, or the cash order a customer asked for. */
  function cash(root, go, from, back) {
    const asked = from && typeof from === 'object' ? from : {id: from}, customerId = asked.id;
    let chosen = null, plan = null, requestId = newId(), again = false;
    const load = async () => { const d = await loadInfo(); return {plans: d.plans, cash: d.cash_enabled, customer: customerId ? await call('/api/owner/pay/customers/' + encodeURIComponent(customerId)) : null}; };
    return show(root, load, (d, alive) => {
      const out = notice(), who = el('div'), results = el('div', 'ap-list'), plans = el('fieldset', 'ap-plans'), got = tick('I have received the cash.'), testBox = el('div'), dates = el('div'), ready = info.passkey_origin && canPasskey(info.passkey_origin);
      const changed = () => { requestId = newId(); again = false; out.textContent = ''; got.input.checked = false; showDates(); }; // another sale, so another record
      let test = testTick(null), computer = null, after = null, asking = 0;
      const target = () => computer ? computer.value : chosen.computers.length ? chosen.computers[0].id : '';
      const showDates = async () => { // what this payment changes, calculated by the server
        const mine = ++asking; after = null; dates.replaceChildren();
        if (!chosen || !plan || !chosen.computers.length) return;
        try {
          const found = await call('/api/owner/pay/cash/preview?' + new URLSearchParams({user_id: chosen.id, plan_id: plan.id, installation_id: target()}));
          if (mine !== asking) return;
          after = found;
          dates.replaceChildren(box('ap-card ap-facts', fact('Plan on this computer now', after.current ? `${after.current.name}, ${after.current.state === 'paused' ? 'paused, ends' : 'until'} ${when(after.current.expires)}` : 'None'), fact('After this payment', `${after.plan} until ${when(after.expires)}`)));
        } catch (e) { if (mine === asking) dates.replaceChildren(el('p', 'ap-warning', e.message)); }
      };
      const pick = c => {
        chosen = c; changed(); computer = null; test = testTick(c.account_type); testBox.replaceChildren(test);
        const card = box('ap-card', box('ap-line', el('strong', '', c.name || c.email), button('Change', 'quiet', async () => { chosen = null; changed(); ask(); })), el('p', 'ap-muted', c.email), el('p', 'ap-muted', planLine(c)));
        if (!c.computers.length) card.append(el('p', 'ap-warning', 'Ask this customer to sign in to AVARA on their computer first. There is nothing to activate yet.'));
        if (c.computers.length > 1) {
          computer = el('select'); c.computers.forEach(pc => { const o = el('option', '', `${computerName(pc)}${pc.plan ? ' · ' + pc.plan.name : ''} · last used ${when(pc.last_seen)}`); o.value = pc.id; computer.append(o); });
          if (c.computers.some(pc => pc.id === asked.computer)) computer.value = asked.computer;
          computer.onchange = changed; const label = el('label', 'ap-field'); label.append(el('span', '', 'Activate on'), computer); card.append(label);
        }
        who.replaceChildren(card); showDates();
      };
      const find = finder('', data => { if (alive() && !chosen) results.replaceChildren(...(data.error ? [empty(data.error)] : !find.input.value.trim() ? [] : data.customers.length ? data.customers.slice(0, 6).map(c => customerRow(c, pick)) : [empty('No customer matches.')])); });
      find.firstChild.textContent = 'Select customer';
      const ask = () => { find.input.value = ''; results.replaceChildren(); who.replaceChildren(find, results); testBox.replaceChildren(test = testTick(null)); };
      plans.append(el('legend', '', 'Select subscription'));
      d.plans.forEach(p => { const row = tick('', 'radio', 'ap-plan'); row.classList.add('ap-plan'); row.lastChild.replaceChildren(el('strong', '', p.name), el('strong', 'ap-amount', money(p.price_inr * 100))); row.input.onchange = () => { plan = p; changed(); }; if (p.id === asked.plan) { plan = p; row.input.checked = true; } plans.append(row); });
      if (d.customer) pick(d.customer); else ask();
      dates.setAttribute('aria-live', 'polite');
      root.replaceChildren(...[heading('Record cash payment', back), practiceNote(), d.cash ? null : el('p', 'ap-warning', 'Recording cash is switched off (AVARA_PAY_CASH on Render).'), who, plans, dates, got, testBox,
        button(ready ? `Confirm with ${unlock} and activate` : 'Confirm and activate', 'primary', async () => {
          if (!chosen) throw new Error('Select the customer first.');
          if (!plan) throw new Error('Select the subscription they paid for.');
          if (!got.input.checked) throw new Error('Tick the box after you have received the cash.');
          if (!after) throw new Error('The new end date is not shown yet. Try again in a moment.');
          try {
            const answer = await decide('/api/owner/pay/cash', {user_id: chosen.id, plan_id: plan.id, amount_paise: plan.price_inr * 100, installation_id: target(), account_type: test.kind(), cash_received: true, again, seen_version: after.seen_version, request_id: requestId},
              `Record ${money(plan.price_inr * 100)} in cash from ${chosen.name || chosen.email} and give ${plan.name} until ${when(after.expires)}.`);
            success(root, answer.plan ? 'Cash payment recorded' : 'Already recorded', answer, () => back());
          } catch (e) {
            if (e.stale) changed(); // shows the plan as it is now; it needs a new tick and a new passkey
            if (!e.repeat) throw e;
            const second = modal('Already recorded today', el('p', '', e.message)); // the next press is a deliberate second sale
            second.append(button('They paid a second time', '', async () => { again = true; second.close(); out.textContent = 'Press Confirm once more to record the second payment.'; }), button('Do not record again', 'primary', async () => second.close()));
          }
        }, out, ready ? 'face' : null), out, el('p', 'ap-muted', 'No UPI reference or screenshot is needed for cash.')].filter(Boolean));
    });
  }

  // ---------------------------------------------------------------- payment settings (desktop only)

  function settings(root) {
    return show(root, async () => { const [d, s] = await Promise.all([loadInfo(), call('/api/owner/pay/summary')]); return {...s, practice: d.practice, recovery: d.recovery, server_time: d.server_time}; }, s => {
      const card = (title, ...children) => box('ap-card', el('h3', '', title), ...children), again = () => settings(root), access = notice(), lost = el('details'), told = el('p', 'ap-good');
      told.setAttribute('role', 'status'); lost.append(el('summary', '', 'Lost every device?'), button('Use a written recovery code', 'danger', async () => recover(message => { told.textContent = message; setTimeout(again, 2500); }), access), told);
      const out = notice(), good = el('p', 'ap-good'), preview = el('div'); good.setAttribute('role', 'status');
      const file = field('Choose the QR picture from your bank or UPI app', {type: 'file', accept: 'image/png,image/jpeg,image/webp'});
      file.input.onchange = async () => {
        preview.replaceChildren(); out.textContent = good.textContent = ''; const picked = file.input.files[0]; if (!picked) return;
        try {
          const data = await new Promise((resolve, reject) => { const r = new FileReader(); r.onload = () => resolve(String(r.result)); r.onerror = () => reject(new Error('The picture could not be read.')); r.readAsDataURL(picked); });
          const qr_base64 = data.split(',')[1], found = await call('/api/owner/pay/settings/check', {qr_base64});
          if (file.input.files[0] !== picked) return;
          const img = el('img', 'ap-qr'); img.src = data; img.alt = 'The chosen QR';
          const name = field('Name customers see', {maxlength: 80, value: found.payee_name}), sure = tick('This is my UPI ID, and money should go there.');
          preview.append(img, box('ap-facts', fact('Money goes to', found.vpa)), name, sure, button('Save QR', 'primary', async () => {
            if (name.input.value.trim().length < 2) throw new Error('Enter the name customers should see.');
            if (!sure.input.checked) throw new Error('Check the UPI ID, then tick the box.');
            good.textContent = (await decide('/api/owner/pay/settings', {payee_name: name.input.value.trim(), vpa: found.vpa, qr_base64}, `Send customer payments to ${found.vpa}.`)).message; setTimeout(again, 2500);
          }, out));
        } catch (e) { out.textContent = e.message; }
      };
      const qr = s.merchant, live = box('', ...(qr ? [fact('Saved QR', `${qr.name} · ${qr.vpa}`), fact('Saved on', when(qr.created)), el('p', 'ap-muted', qr.live ? (s.enabled ? 'Customers see this QR.' : 'Ready. Customers see it when online payments are turned on.') : 'Your QR is saved. You do not need to upload it again. Customers cannot see it until it is also confirmed in Render.')] : [fact('Saved QR', 'No QR is set up')]));
      if (qr && !qr.live) { const pin = el('details'), code = el('code', '', qr.sha256); code.style.overflowWrap = 'anywhere'; pin.append(el('summary', '', 'Render value for AVARA_PAY_QR_SHA256'), code); live.append(pin); }
      const people = s.approvers.map(p => { const row = box('ap-line', box('', el('strong', '', p.email), el('span', 'ap-muted', p.passkeys ? `${p.passkeys} device${p.passkeys > 1 ? 's' : ''} can sign in and approve` : 'Uses an approval password'))), bad = notice();
        if (s.approvers.some(x => x.email !== p.email && x.passkeys) || !p.passkeys) row.append(button('Remove access', 'danger', async () => removeAccess(p.email, () => { info = null; again(); }), bad));
        const list = p.devices.map(d => { const line = box('ap-line', box('', el('strong', '', d.name), el('span', 'ap-muted', `Added ${when(d.created)} · ${d.last_used ? 'last used ' + when(d.last_used) : 'not used yet'}`)));
          if (p.devices.length > 1) line.append(button('Remove', 'danger', async () => { await decide('/api/owner/pay/devices/revoke', {device: d.id}, `Remove ${d.name}. Every other device is signed out.`); info = null; again(); }, bad)); return line; });
        return box('ap-person', row, ...list, bad); });
      const advanced = el('details', 'ap-card'), note = el('p', 'ap-muted'); note.setAttribute('role', 'status');
      const download = el('a', 'ap-btn', 'Download payments (CSV)'); download.href = '/api/owner/pay/export.csv';
      advanced.append(el('summary', '', 'Advanced'), el('p', 'ap-muted', `Approved ${s.approved} · rejected ${s.rejected} · emails not sent ${s.failed_emails} · screenshot uploads ${s.uploads ? 'on' : 'off'}`), download,
        button('Count old screenshots', '', async () => { const d = await call('/api/owner/pay/cleanup?apply=false', {}); note.textContent = `${d.expired_screenshots} old screenshots and ${d.unfinished_uploads} unfinished uploads can be deleted.`; }, note),
        button('Delete old screenshots now', 'danger', async () => { const d = await decide('/api/owner/pay/cleanup?apply=true', {}, 'Permanently delete the screenshots that are past their date.'); note.textContent = `Deleted ${d.expired_screenshots} old screenshots and ${d.unfinished_uploads} unfinished uploads.`; }, note), note);
      root.replaceChildren(...[practiceNote(), recoveryCard(s, again), card('Payment QR', fact('Online payments', s.enabled ? 'On' : 'Off'), live, file, preview, out, good),
        card('Who can approve payments', ...(people.length ? people : [el('p', 'ap-muted', 'Nobody yet.')]), button('Set up this device', '', async () => setupDevice(again), access), people.length ? button('Add another device', '', async () => setupDevice(again, {add: true, email: s.approvers.length === 1 ? s.approvers[0].email : ''}), access) : '', access, el('p', 'ap-muted', 'Set up each of your devices once: Windows PC, Mac, iPhone or Android. A device that is already set up must confirm each new one, so set up at least two.'), people.length && !s.recovery ? lost : ''), advanced].filter(Boolean));
    });
  }

  window.AvaraPay = {
    connect(token, options = {}) { csrf = token; phone = Boolean(options.phone); onExpired = options.onExpired || null; info = null; },
    kit: {el, box, icon, button, chip, fact, empty, show, money, when, actionName},
    decide, home, payments, review, customers, customer, cash, settings, setupDevice, signInButton, prefetch, leave, unlock,
    busy: () => confirming, // Face ID may cover the page for a moment; that is not leaving the app
    clear() { leave(); info = null; document.querySelectorAll('dialog.ap-dialog').forEach(d => d.close()); }
  };
})();
