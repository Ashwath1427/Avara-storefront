'use strict';
const $ = id => document.getElementById(id);
const all = css => [...document.querySelectorAll(css)];
const store = window.localStorage;   // avaraPhone and avaraKey belong to /phone: this phone's connection to one computer
const VIEWS = ['home', 'chat', 'calls', 'remote', 'account'];
let me = null, chat = [], busy = false, camera = null;

const note = text => { $('note').textContent = text || ''; };
async function api(path, body, headers = {}) {
  let r;
  try {
    r = await fetch(path, {method: body ? 'POST' : 'GET', cache: 'no-store', credentials: 'same-origin', body: body && JSON.stringify(body),
      headers: {...(body ? {'Content-Type': 'application/json'} : {}), ...headers}});
  } catch { throw new Error('No connection. Check the internet and try again.'); }
  if (r.ok) return r;
  const detail = (await r.json().catch(() => ({}))).detail;
  throw Object.assign(new Error(typeof detail === 'string' ? detail : 'Something went wrong. Try again.'), {status: r.status});
}

// ---------------------------------------------------------------- signing in and out
function signedOut(text) {
  me = null; chat = []; $('talk').replaceChildren();
  $('shell').hidden = true; $('sign-in').hidden = false; $('login-note').textContent = text || '';
}
$('login').onsubmit = async event => {
  event.preventDefault();
  const button = $('login').querySelector('button');
  button.disabled = true; $('login-note').textContent = '';
  try {
    await api('/api/login', {email: $('email').value.trim(), password: $('password').value});
    $('password').value = '';
    await load();
  } catch (error) { $('login-note').textContent = error.message; }
  finally { button.disabled = false; }
};
async function forgetPhone() {   // this phone's calls and remote link end with the sign-in, on the server too
  if (store.avaraPhone) await api('/api/phone/remove', {}, {Authorization: 'Bearer ' + store.avaraPhone}).catch(error => { if (error.status !== 401) throw error; });
  for (const key of ['avaraPhone', 'avaraKey']) store.removeItem(key);
}
$('sign-out').onclick = async () => {
  if (!confirm('Sign out? This phone also stops getting AVARA calls.')) return;
  try {
    await forgetPhone();
    await api('/api/logout', {});
    store.removeItem('avaraChat'); store.removeItem('avaraUser');
    signedOut('Signed out.');
  } catch (error) { note(error.message); }
};
$('others').onclick = async () => {
  try {
    const {ended} = await (await api('/api/app/sign-out-others', {})).json();
    note(ended ? `Signed out ${ended} other ${ended === 1 ? 'place' : 'places'}.` : 'You are not signed in anywhere else.');
  } catch (error) { note(error.message); }
};

// ---------------------------------------------------------------- the dashboard
const day = seconds => new Date(seconds * 1000).toLocaleDateString([], {day: 'numeric', month: 'short', year: 'numeric'});
const platform = name => ({windows: 'Windows computer', mac: 'Mac'})[name] || 'Computer';
async function load() {
  try { me = await (await api('/api/app/home')).json(); }
  catch (error) {
    if (error.status === 401) return signedOut(store.avaraUser ? 'Please sign in again.' : '');
    if (!me) {
      $('sign-in').hidden = true; $('shell').hidden = false; open('home');
      $('plan-note').textContent = $('usage').textContent = 'Not loaded yet.';
    }
    return note(error.message);
  }
  if (store.avaraUser !== String(me.id)) {   // another account on this phone never sees the last one's chat or computer
    const other = store.avaraUser;
    store.removeItem('avaraChat');
    if (other) { await forgetPhone().catch(() => {}); store.removeItem('avaraPhone'); store.removeItem('avaraKey'); }
    store.avaraUser = me.id;
  }
  try { chat = JSON.parse(store.avaraChat || '[]'); } catch { chat = []; }
  const first = me.name.split(' ')[0], hour = new Date().getHours();
  $('hello').textContent = `Good ${hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : 'evening'}, ${first}`;
  $('today').textContent = new Date().toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'long'});
  $('confirm').hidden = !me.confirm;
  const p = me.plan, left = p && Math.ceil((p.expires - Date.now() / 1000) / 86400);
  const title = p ? `AVARA ${p.name.replace(/^AVARA /, '')}` : 'No plan yet';
  const about = (!p ? 'Sign in to AVARA on your computer and choose a plan there.'
    : p.state === 'paused' ? 'Paused. Contact the AVARA team to resume it.'
    : p.state === 'expired' ? `Ended on ${day(p.expires)}. Choose a plan in AVARA on your computer.`
    : p.id === 'free' ? 'Active' : `Active until ${day(p.expires)} · ${left} ${left === 1 ? 'day' : 'days'} left`)
    + (me.pending ? ` Order waiting for approval: ${me.pending.name}, ₹${me.pending.price_inr.toLocaleString('en-IN')}.` : '');
  for (const id of ['plan', 'plan2']) { $(id).textContent = title; $(id + '-note').textContent = about; }
  usage();
  $('who').textContent = me.name;
  $('computer').textContent = me.computer ? platform(me.computer.platform) + (me.computer.version ? ` · AVARA ${me.computer.version}` : '') : 'No computer yet';
  $('sign-in').hidden = true;
  if ($('shell').hidden) { $('shell').hidden = false; open(VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : 'home'); }
  drawChat();
  return linked();
}
function usage() {
  const ai = me.ai;
  $('usage').textContent = !ai.on ? ai.why : ai.limit === null ? `${ai.used} used · no limit` : `${Math.max(0, ai.limit - ai.used)} of ${ai.limit} left`;
  $('usage-bar').hidden = !ai.on || ai.limit === null;
  if (ai.on && ai.limit) $('usage-bar').value = ai.used / ai.limit;
}
async function linked() {
  let on = !!store.avaraPhone, booked = [], state = on ? 'Connected' : 'Not connected yet';
  if (on) try { booked = (await (await api('/api/phone/me', null, {Authorization: 'Bearer ' + store.avaraPhone})).json()).booked; }
  catch (error) {
    if (error.status === 401) { store.removeItem('avaraPhone'); store.removeItem('avaraKey'); on = false; state = 'Not connected any more. Connect again.'; }
    else state = 'Connected before; could not check now.';
  }
  const keyed = on && !!store.avaraKey;
  all('.link-title').forEach(e => { e.textContent = on ? 'This phone is connected' : 'This phone is not connected'; });
  all('.link-state').forEach(e => { e.textContent = on && !keyed && state === 'Connected' ? 'Connected for calls only' : state; });
  all('.connect').forEach(e => { e.hidden = on; });
  all('.linked').forEach(e => { e.hidden = !on || (e.matches('.keyed') && !keyed) || (e.matches('.unkeyed') && keyed); });
  all('.booked').forEach(list => list.replaceChildren(...(booked.length ? booked : [null]).map(call => {
    const li = document.createElement('li');
    li.textContent = call ? new Date(call.due_at * 1000).toLocaleString([], {weekday: 'short', hour: 'numeric', minute: '2-digit'}) + ' · '
      + (call.note || (call.kind === 'wake' ? 'Wake-up call' : 'Call')) : 'None booked. Ask AVARA on your computer to call you.';
    return li;
  })));
}
function open(name) {
  for (const id of VIEWS) $(id).hidden = id !== name;
  all('nav button').forEach(b => b.dataset.open === name ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current'));
  note(''); history.replaceState(null, '', name === 'home' ? '/app/' : '#' + name);
  scrollTo(0, name === 'chat' ? document.body.scrollHeight : 0);
}
all('[data-open]').forEach(b => { b.onclick = () => { open(b.dataset.open); $(b.dataset.open).querySelector('h1').focus({preventScroll: true}); }; });

// ---------------------------------------------------------------- chat
function write(box, text) {   // plain text; only real web links become links
  box.replaceChildren();
  let at = 0;
  for (const m of text.matchAll(/\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)/g)) {
    const a = document.createElement('a');
    a.textContent = m[1]; a.href = m[2]; a.target = '_blank'; a.rel = 'noopener noreferrer';
    box.append(text.slice(at, m.index).replace(/\*\*(.+?)\*\*/g, '$1'), a); at = m.index + m[0].length;
  }
  box.append(text.slice(at).replace(/\*\*(.+?)\*\*/g, '$1'));
}
function bubble(who, text) {
  const box = document.createElement('div');
  box.className = 'msg ' + who; write(box, text); $('talk').append(box);
  return box;
}
function drawChat() { if (busy) return; $('talk').replaceChildren(); chat.forEach(m => bubble(m.me ? 'me' : '', m.text)); }
$('clear').onclick = () => { if (busy) return; chat = []; store.removeItem('avaraChat'); drawChat(); };
$('text').onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && matchMedia('(hover: hover)').matches) { event.preventDefault(); $('ask').requestSubmit(); } };
$('ask').onsubmit = async event => {
  event.preventDefault();
  const message = $('text').value.trim(), owner = me?.id;
  if (!message || busy) return;
  busy = true; $('send').disabled = true; note('');
  const mine = bubble('me', message), answer = bubble('', 'Thinking…');
  $('text').value = ''; answer.scrollIntoView({block: 'end'});
  let text = '', done = null;
  try {
    const history = chat.slice(-8).map(m => (m.me ? 'User: ' : 'AVARA: ') + m.text.replace(/\n+Sources \(checked [^]*$/, '').slice(0, 1400));
    const turn = [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
    const reader = (await api('/api/app/chat', {turn, message, history})).body.getReader(), decoder = new TextDecoder();
    for (let rest = '', part; !(part = await reader.read()).done;) {
      const lines = (rest + decoder.decode(part.value, {stream: true})).split('\n');
      rest = lines.pop();
      for (const line of lines.filter(Boolean)) {
        const got = JSON.parse(line);
        if (got.error) throw new Error(got.error);
        if (got.t) { text += got.t; write(answer, text); }
        if (got.done) done = got;
      }
    }
    if (!done || !text.trim()) throw new Error('The answer was cut off. Please ask again.');
    if (me?.id !== owner) return;   // signed out while it was answering
    chat = [...chat, {me: true, text: message}, {text}].slice(-40);
    store.avaraChat = JSON.stringify(chat);
    Object.assign(me.ai, {used: done.used, limit: done.limit}); usage();
  } catch (error) {
    mine.remove(); answer.remove();
    if (error.status === 401) return signedOut('Please sign in again.');
    $('text').value = message; note(error instanceof TypeError ? 'The connection dropped. Please ask again.' : error.message);
  } finally { busy = false; $('send').disabled = false; }
};

// ---------------------------------------------------------------- connecting to the computer
function stopCamera() { camera?.getTracks().forEach(t => t.stop()); camera = null; $('camera').hidden = true; $('camera').srcObject = null; }
all('.connect, .connect-again').forEach(b => { b.onclick = () => { $('scan-note').textContent = ''; $('scan').showModal(); }; });
$('scan').onclose = stopCamera;
$('scan-close').onclick = () => $('scan').close();
$('typed').onsubmit = event => {
  event.preventDefault();
  const code = $('code').value.toUpperCase().replace(/[^A-Z0-9]/g, '');
  if (code.length === 8) location.href = '/phone#c=' + code; else $('scan-note').textContent = 'The code has 8 letters and numbers.';
};
function scanned(value) {   // only this site's own pairing address; anything else is ignored
  let url; try { url = new URL(value); } catch { return false; }
  const hash = new URLSearchParams(url.hash.slice(1));
  if (url.origin !== location.origin || url.pathname !== '/phone' || !/^[A-Za-z0-9-]{8,12}$/.test(hash.get('c') || '')) return false;
  stopCamera(); location.href = '/phone' + url.hash;
  return true;
}
const scanner = () => window.jsQR ? null : new Promise((ok, bad) => {
  const script = document.createElement('script');
  script.src = '/app/jsQR.js'; script.onload = ok; script.onerror = () => bad(new Error('Could not load the scanner. Check the internet.'));
  document.head.append(script);
});
$('use-camera').onclick = async () => {
  $('scan-note').textContent = '';
  try {
    await scanner(); stopCamera();
    const stream = await navigator.mediaDevices.getUserMedia({video: {facingMode: 'environment'}})
      .catch(() => { throw new Error('The camera is not allowed. Allow it for AVARA, or type the code.'); });
    if (!$('scan').open) return stream.getTracks().forEach(t => t.stop());
    camera = stream; $('camera').srcObject = stream; $('camera').hidden = false; await $('camera').play();
    const canvas = document.createElement('canvas'), context = canvas.getContext('2d', {willReadFrequently: true});
    while (camera === stream) {
      const size = Math.min(1, 840 / Math.max($('camera').videoWidth, $('camera').videoHeight, 1));
      canvas.width = $('camera').videoWidth * size; canvas.height = $('camera').videoHeight * size;
      if (canvas.width && canvas.height) {
        context.drawImage($('camera'), 0, 0, canvas.width, canvas.height);
        const found = window.jsQR(context.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height)?.data;
        if (found && !scanned(found)) $('scan-note').textContent = 'That is not the code from AVARA › Phone.';
      }
      await new Promise(r => setTimeout(r, 250));
    }
  } catch (error) { $('scan-note').textContent = error.message; stopCamera(); }
};

// ---------------------------------------------------------------- installing, updates, internet
const installed = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const iphone = /iPhone|iPad/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
if (iphone && !installed) { $('install').hidden = false; $('install-how').textContent = 'Tap Share, then Add to Home Screen. Calls only ring from there.'; }
let installer = null;
addEventListener('beforeinstallprompt', event => { event.preventDefault(); installer = event; $('install').hidden = false; $('install-how').textContent = 'Opens like an app, and stays signed in.'; });
addEventListener('appinstalled', () => { $('install').hidden = true; });
$('install').onclick = () => installer?.prompt();
const online = () => { $('offline').hidden = navigator.onLine; };
addEventListener('online', () => { online(); load(); }); addEventListener('offline', online); online();
document.addEventListener('visibilitychange', () => { if (document.hidden) stopCamera(); else if (!busy && !$('shell').hidden) load(); });
navigator.serviceWorker?.register('/app/sw.js', {scope: '/app/'}).catch(() => {});
load();
