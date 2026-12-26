/* AVARA Owner on the phone: sign-in, navigation and the read-only lists. Payments, cash and customers are in /owner/pay.js.
   Nothing is stored on the phone; leaving the app clears the screen. */
(() => {
  'use strict';
  const $ = s => document.querySelector(s), pay = window.AvaraPay;
  const TABS = {home: 'home', payments: 'payments', review: 'payments', cash: 'payments', customers: 'customers', customer: 'customers', activity: 'activity'};
  const TITLES = {home: 'Business overview', payments: 'Payments', customers: 'Customers', activity: 'Activity', more: 'More', plans: 'Subscriptions', orders: 'Orders', history: 'Payment history', numbers: 'Growth and usage', early: 'Early Access', archive: 'Archive', support: 'Support'};
  const WAIT = 20000; // milliseconds without an answer before saying there is no connection
  let csrf = '', here = ['home'], trail = [], signedIn = false;

  function leave() { pay?.clear(); $('#view').replaceChildren(); }
  function showLogin(message = '') {
    leave(); csrf = ''; here = ['home']; trail = []; signedIn = false;
    $('#app').hidden = $('#tabs').hidden = $('#top-actions').hidden = $('#privacy-cover').hidden = $('#checking').hidden = true; $('#login').hidden = false; $('#login-message').textContent = message;
  }
  const expired = () => showLogin('You were signed out. Sign in again.');
  function enter(session) {
    csrf = session.csrf; signedIn = true; pay.connect(csrf, {phone: true, onExpired: expired});
    $('#login').hidden = $('#checking').hidden = true; $('#login-message').textContent = ''; $('#app').hidden = $('#tabs').hidden = $('#top-actions').hidden = false; open();
  }
  async function api(path, method = 'GET') {
    let r;
    try { r = await fetch(path, {method, credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(WAIT), headers: method === 'GET' ? {Accept: 'application/json'} : {Accept: 'application/json', 'X-CSRF-Token': csrf}}); }
    catch { throw new Error('No connection. Check your internet and try again.'); }
    if (r.status === 401) { const was = signedIn; showLogin(was ? 'You were signed out. Sign in again.' : ''); throw new Error(''); }
    if (!r.ok) throw new Error('This could not be loaded. Try again.');
    return r.json();
  }

  // ---------------------------------------------------------------- navigation: the phone's own Back works too

  function open() {
    const [name, arg] = here, fresh = document.createElement('div'); leave(); $('#view').append(fresh); $('#main').scrollTop = 0;
    const own = ['review', 'cash', 'customer'].includes(name); // these draw their own title and Back
    $('#page-head').hidden = own; $('#page-title').textContent = TITLES[name] || ''; $('#page-back').hidden = !MORE.some(m => m[0] === name);
    document.querySelectorAll('#tabs [data-tab]').forEach(b => { if (b.dataset.tab === (TABS[name] || 'more')) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
    ({home: () => pay.home(fresh, go), payments: () => pay.payments(fresh, go), review: () => pay.review(fresh, go, arg, back), cash: () => pay.cash(fresh, go, arg, back),
      customers: () => pay.customers(fresh, go), customer: () => pay.customer(fresh, go, arg, back), more: () => more(fresh)}[name] || (() => list(fresh, name)))();
  }
  function go(name, arg) { trail.push(here); history.pushState(null, ''); here = [name, arg]; open(); }
  const back = () => history.back();
  addEventListener('popstate', () => { if (!signedIn) return; here = trail.pop() || ['home']; if ($('#privacy-cover').hidden) open(); });

  // ---------------------------------------------------------------- read-only lists

  const MORE = [['plans', 'Subscriptions', 'Active, trial and ended plans'], ['orders', 'Orders', 'Plans customers asked for'], ['history', 'Payment history', 'Received and refunded money'], ['numbers', 'Growth and usage', 'Growth, trials, renewals and usage'],
    ['support', 'Support', 'What customers wrote'], ['early', 'Early Access', 'Registrations'], ['archive', 'Archive', 'Records put away']];
  function more(root) {
    const {el, box, button} = pay.kit, rows = box('ap-list'), note = el('p', 'ap-problem');
    MORE.forEach(([name, title, text]) => { const b = el('button', 'ap-row'); b.type = 'button'; b.append(box('', el('strong', '', title), el('span', 'ap-muted', text)), pay.kit.icon('next')); b.onclick = () => go(name); rows.append(b); });
    root.classList.add('ap'); root.append(rows, button(window.isSecureContext && window.PublicKeyCredential ? `Set up ${pay.unlock} on this device` : 'Set up payment approvals', '', async () => pay.setupDevice(), note, 'face'), button('Add another device', '', async () => pay.setupDevice(null, {add: true}), note), button('Sign out', 'danger', signOut, note), note,
      el('p', 'ap-muted', 'Payment QR, refunds, plan changes and other advanced settings are on the Owner page on your computer.'));
  }
  async function signOut() { await api('/api/owner/mobile/logout', 'POST'); showLogin('Signed out.'); }

  const LISTS = {
    activity: ['/api/owner/mobile/activity', d => d.entries, (x, k) => [k.actionName(x.action), k.when(x.at)], 'Nothing has happened yet.'],
    plans: ['/api/owner/mobile/installations', d => d.installations, (x, k) => [x.plan, `${x.type_label || ''}${x.platform ? ' · ' + x.platform : ''}`, AvaraTime.describe({...x, state: x.status}).text, x.status], 'No subscriptions yet.'],
    orders: ['/api/owner/mobile/orders', d => d.orders, (x, k) => [x.plan, k.when(x.created), '', x.status], 'No orders yet.'],
    support: ['/api/owner/mobile/feedback', d => d.feedback, x => [x.name, x.body, '', x.status], 'No messages yet.'],
    archive: ['/api/owner/mobile/archive', d => d.archives, (x, k) => [String(x.type || 'record').replaceAll('_', ' '), k.when(x.archived_at)], 'The archive is empty.'],
    early: ['/api/owner/mobile/early-access', d => d.registrations, (x, k) => [x.email, `${x.preferred_plan || 'No plan chosen'} · ${k.when(x.created_at)}`, '', x.status], 'No registrations yet.', true],
    history: ['/api/owner/mobile/payments?limit=25', d => d.events, (x, k) => [(x.event_type === 'refund' ? '− ' : '') + k.money(x.amount_paise), k.when(x.occurred_at), '', x.event_type === 'refund' ? 'Refund' : 'Received'], 'No payments yet.', true]
  };
  const good = state => ['active', 'approved', 'Received'].includes(state) ? 'good' : ['pending', 'new'].includes(state) ? 'wait' : '';

  function list(root, name, page = 1) {
    const k = pay.kit; if (name === 'numbers') return numbers(root);
    const [path, pick, line, none, paged] = LISTS[name];
    return k.show(root, () => api(path + (paged ? `${path.includes('?') ? '&' : '?'}page=${page}` : '')), d => {
      const rows = (pick(d) || []).map(x => { const [title, text, extra, state] = line(x, k), n = k.box('ap-row', k.box('', k.el('strong', '', title || '—'), text ? k.el('span', 'ap-muted', text) : null, extra ? k.el('span', 'ap-muted', extra) : null)); if (state) n.append(k.chip(state[0].toUpperCase() + state.slice(1), good(state))); return n; });
      root.replaceChildren(k.box('ap-list', ...(rows.length ? rows : [k.empty(none)])));
      const pages = paged && d.total ? Math.ceil(d.total / (d.per_page || 25)) : 1;
      if (pages > 1) { const older = k.button('Older', '', () => list(root, name, page + 1)), newer = k.button('Newer', '', () => list(root, name, page - 1)); older.disabled = page >= pages; newer.disabled = page <= 1; root.append(k.box('ap-pager', newer, k.el('span', 'ap-muted', `${page} of ${pages}`), older)); }
    }, !paged);
  }
  function numbers(root, days = 30) {
    const k = pay.kit;
    return k.show(root, () => api('/api/owner/mobile/overview?days=' + days), d => {
      const m = d.metrics || {}, bar = k.box('ap-tabs'), joined = (d.growth || []).reduce((n, x) => n + x.count, 0), facts = rows => k.box('ap-card', ...rows.map(([a, b]) => k.fact(a, b ?? '—')));
      [[7, '7 days'], [30, '30 days'], [90, '90 days'], [365, '1 year']].forEach(([n, text]) => { const b = k.el('button', '', text); b.type = 'button'; b.setAttribute('aria-pressed', String(n === days)); b.onclick = () => numbers(root, n); bar.append(b); });
      root.replaceChildren(bar, facts([['New customers', joined], ['All accounts', m.accounts], ['Active plans', m.active], ['On AVARA Free', m.free], ['On trial', m.trials], ['Computers used in 30 days', m.installations], ['Renewals in 30 days', m.renewals_30d], ['Feedback to read', m.pending_reviews]]),
        k.el('h3', '', 'Features used'), d.usage?.features?.length ? facts(d.usage.features.map(f => [f.feature.replaceAll('_', ' '), f.count])) : k.empty('No usage recorded in this period.'));
    });
  }

  // ---------------------------------------------------------------- sign-in, and hiding the screen when the app is left

  document.querySelectorAll('#tabs [data-tab]').forEach(b => b.addEventListener('click', () => { if (here[0] === b.dataset.tab) open(); else go(b.dataset.tab); }));
  $('#page-back').addEventListener('click', back);
  $('#bell').addEventListener('click', () => go('payments'));
  $('#gear').addEventListener('click', () => { if (here[0] !== 'more') go('more'); });
  addEventListener('avara-waiting', e => { $('#bell').classList.toggle('on', e.detail > 0); $('#bell').setAttribute('aria-label', e.detail ? `${e.detail} payments waiting` : 'No payments waiting'); });
  if (pay) $('#face-login').append(pay.signInButton('mobile', enter, $('#login-message')));
  $('#login-form').addEventListener('submit', async e => {
    e.preventDefault(); const field = $('#owner-key'), send = $('#login-form button'), key = field.value.trim(); field.value = ''; send.disabled = true; $('#login-message').textContent = 'Signing in…';
    try {
      const r = await fetch('/api/owner/mobile/login', {method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(WAIT), headers: {'Content-Type': 'application/json', Accept: 'application/json'}, body: JSON.stringify({key})}), d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Check the key and try again.'); enter(d);
    } catch (err) { $('#login-message').textContent = err instanceof TypeError || err.name === 'TimeoutError' ? 'No connection. Check your internet and try again.' : err.message; } finally { send.disabled = false; }
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden && signedIn && !pay.busy()) { leave(); $('#app').hidden = $('#tabs').hidden = $('#top-actions').hidden = true; $('#privacy-cover').hidden = false; $('#resume-message').textContent = ''; } });
  $('#resume').addEventListener('click', async () => { pay.prefetch(); try { const session = await api('/api/owner/mobile/session'); $('#privacy-cover').hidden = true; enter(session); } catch (e) { $('#resume-message').textContent = e.message; } });
  if ('serviceWorker' in navigator) addEventListener('load', () => navigator.serviceWorker.register('/owner/app/sw.js', {scope: '/owner/app/'}).catch(() => {}), {once: true});
  function check() { // api() shows the sign-in form when nobody is signed in; no answer is not a sign-out
    const slow = setTimeout(() => { $('#checking-message').textContent = 'The server is waking up. This can take up to a minute.'; }, 4000); pay.prefetch();
    api('/api/owner/mobile/session').then(enter).catch(e => { if (e.message) { $('#checking-message').textContent = e.message; setTimeout(check, 4000); } }).finally(() => clearTimeout(slow));
  }
  if (pay) check(); else showLogin('No connection. Open the app again when you are online.');
})();
