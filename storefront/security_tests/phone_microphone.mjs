// node storefront/security_tests/phone_microphone.mjs [other phone.html]
// Runs the real script of phone.html with a made-up phone and its own clock. After the end of a call nothing may be
// recorded or sent, whatever ended it. No browser, no real microphone: real phones still have to be tried.
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const file = process.argv[2] || new URL('../phone.html', import.meta.url);
const script = readFileSync(file, 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
const settle = async () => { for (let i = 0; i < 40; i++) await null; await new Promise(r => setImmediate(r)); };

// plan: {speaks, permission, encode, reply (ms), at: {second: phone => ...}, server(path, body, second) => [status, body] | null | 'never'}
async function call(plan) {
  let now = 0, timers = [], next = 1, phase = 0;
  const wait = (fn, ms, every) => { timers.push({id: next, fn, at: now + (ms || 0), every: every ? ms : 0}); return next++; };
  const drop = id => { timers = timers.filter(t => t.id !== id); };
  const make = () => { const own = {hidden: true, textContent: '', style: {}, children: [], dataset: {}, attributes: {}, setAttribute(k, v) { own.attributes[k] = String(v); }, removeAttribute() {},
    addEventListener() {}, append() {}, replaceChildren() {}, classList: {add() {}, remove() {}, toggle() {}}, firstChild: {remove() {}}}; return own; };
  const elements = {}, tracks = [], sent = [], recordings = [], listeners = {}, sockets = [];
  let asked = 0;
  const store = {avaraPhone: 'token'};
  const phone = {store, elements, sockets, listeners, get now() { return now / 1000; },
    freeze: seconds => { now += seconds * 1000; },   // the phone stops the page completely; everything due runs after it wakes
    tap: id => elements[id].onclick(), hide: () => { world.document.hidden = true; listeners.visibilitychange?.forEach(f => f()); },
    back: () => { world.document.hidden = false; listeners.visibilitychange?.forEach(f => f()); }, leave: () => listeners.pagehide?.forEach(f => f())};
  class MediaRecorder {
    constructor(stream) { this.stream = stream; this.state = 'inactive'; this.mimeType = 'audio/webm'; }
    start() { this.state = 'recording'; this.record = {from: now, to: null}; recordings.push(this.record); }
    stop() { this.state = 'inactive'; this.record.to = now; wait(() => { this.ondataavailable({data: 'words'}); this.onstop(); }, 0); }
  }
  class FileReader { readAsDataURL() { this.result = 'data:audio/webm;base64,AAAA'; wait(() => this.onload(), plan.encode || 0); } }
  class WebSocket { constructor() { this.readyState = 1; this.out = []; sockets.push(this); wait(() => this.onopen?.(), 0); } send(m) { this.out.push(m); } close() { this.readyState = 3; wait(() => this.onclose?.(), 0); } }
  const on = (name, f) => { (listeners[name] ||= []).push(f); };
  const world = {console, URLSearchParams, Uint8Array, TextEncoder, TextDecoder, crypto, atob, btoa, AbortController, MediaRecorder, FileReader, WebSocket, Notification: {},
    Blob: class { constructor(parts, o) { this.parts = parts; this.type = o.type; } }, Date: class extends Date { static now() { return now; } },
    setTimeout: (f, ms) => wait(f, ms), setInterval: (f, ms) => wait(f, ms, true), clearTimeout: drop, clearInterval: drop,
    location: {hash: '', protocol: 'https:', host: 'x', href: 'x'}, history: {replaceState() {}}, matchMedia: () => ({matches: false}), localStorage: store,
    navigator: {userAgent: '', mediaDevices: {getUserMedia: () => new Promise(done => { asked++; wait(() => {
      const track = {enabled: true, on: true, stop() { if (this.on) { this.on = false; this.off = now; } }}; tracks.push(track);
      done({getTracks: () => [track], getAudioTracks: () => [track]}); }, plan.permission || 0); })}},
    AudioContext: class { constructor() { this.state = 'running'; } createAnalyser() { return {fftSize: 8, getByteTimeDomainData(d) { phase++; d.fill(plan.speaks !== false && phase % 40 < 12 ? 200 : 128); }}; }
      createMediaStreamSource() { return {connect() {}, disconnect() {}}; } async close() { this.state = 'closed'; } },
    SpeechSynthesisUtterance: class {}, speechSynthesis: {cancel() {}, speak(line) { wait(() => line.onend?.(), 1000); }},
    document: {hidden: false, addEventListener: on, getElementById: id => elements[id] ||= make(), querySelectorAll: () => [], createElement: make},
    fetch: (path, options) => new Promise((done, fail) => {
      const body = options.body ? JSON.parse(options.body) : {}, name = path.split('/').pop() + (body.do ? ':' + body.do : '');
      const entry = {name, at: now / 1000, audio: !!body.audio}; sent.push(entry);
      options.signal?.addEventListener('abort', () => { entry.aborted = true; fail(new Error('aborted')); });
      const answer = plan.server?.(name, body, now / 1000, phone);
      if (answer === 'never') return;
      const [status, json] = answer || [200, name === 'call:answer' ? {say: 'Hello', seconds_left: 300, tasks: !!plan.tasks} : name === 'call:live' ? {left: 200} : name === 'say' ? {heard: 'hi', say: 'ok', end: false} : {ringing: null, booked: []}];
      wait(() => status ? done({ok: status < 300, status, json: async () => json}) : fail(new TypeError('Failed to fetch')), name === 'say' ? plan.reply || 50 : 50);
    })};
  world.window = world; world.addEventListener = on;
  vm.runInNewContext(script + '\n;globalThis.start = () => answer(1); globalThis.laptop = t => requestCallTask(t);', world);
  phone.world = world; world.hangUp = vm.runInContext('hangUp', world);
  await settle(); world.start(); await settle();
  for (const [s, act] of Object.entries(plan.at || {})) wait(() => { phone.fired = now / 1000; act(phone); }, s * 1000);
  while (now < 330_000 && timers.length) {
    const t = timers.reduce((a, b) => b.at < a.at ? b : a); now = Math.max(now, t.at);
    if (t.every) t.at = now + t.every; else drop(t.id);
    t.fn(); await settle(); if (sockets.length && now < 10_000) await new Promise(r => setTimeout(r, 3));   // real decryption needs real time
    if (!timers.some(x => x.every) && !timers.length) break;
  }
  const off = tracks.length ? Math.max(...tracks.map(t => t.on ? Infinity : t.off / 1000)) : 0;
  return {phone, off, asked, turns: sent.filter(s => s.audio).length, sent, recordings: recordings.map(r => ({from: r.from / 1000, to: r.to === null ? Infinity : r.to / 1000})),
    shown: Object.entries(elements).filter(([id, e]) => ['pair', 'home', 'incoming', 'talk', 'remote'].includes(id) && !e.hidden).map(([id]) => id), note: elements.note.textContent};
}
// after `second` (plus `grace`) the microphone is off for good and no words leave the phone
function silentAfter(name, r, second, grace = 0) {
  const end = second + grace + 0.001;
  console.log(name.padEnd(62), `microphone off ${(r.off - second).toFixed(2)} s after the event, ${r.turns} turns before`);
  assert.ok(r.off <= end, `${name}: microphone on until ${r.off}, the event was at ${second}`);
  assert.ok(r.recordings.every(x => x.to <= end), `${name}: recorded after the end`);
  assert.deepEqual(r.sent.filter(s => s.audio && s.at > end), [], `${name}: words sent after the end`);
  assert.equal(r.asked, 1, `${name}: the microphone was opened again`);
}
const gone = (from, status) => (name, body, s) => s >= from && !name.startsWith('call:end') ? [status, {detail: 'This phone is no longer connected.'}] : null;
let r;
r = await call({server: gone(30, 401)}); silentAfter('phone removed or computer signed out, person speaking', r, 30, 2); assert.deepEqual(r.shown, ['pair']); assert.match(r.note, /no longer connected/);
r = await call({speaks: false, server: gone(6, 401)}); silentAfter('the same, nobody speaking', r, 6, 2);
r = await call({server: gone(30, 409)}); silentAfter('call ended by the server', r, 30, 2); assert.deepEqual(r.shown, ['home']);
r = await call({server: (n, b, s) => s >= 30 ? [0] : null}); silentAfter('no internet', r, 30, 5.5); assert.match(r.note, /connection to AVARA was lost|No connection/);
r = await call({server: (n, b, s) => s >= 30 ? 'never' : null}); silentAfter('server does not answer', r, 30, 5.5);
r = await call({server: (n, b, s) => s >= 30 ? [500, {}] : null}); silentAfter('server fault', r, 30, 5.5);
r = await call({at: {20: p => p.tap('end')}, server: (n, b, s) => s >= 20 ? 'never' : null}); silentAfter('hang up while the internet hangs', r, 20); assert.deepEqual(r.shown, ['home']);
r = await call({permission: 9000, at: {3: p => p.world.hangUp()}}); assert.equal(r.off, 9); assert.equal(r.recordings.length, 0); assert.ok(!r.sent.some(s => s.name === 'call:answer')); console.log('hung up while the phone was asking for the microphone');
r = await call({encode: 3000, server: (n, b, s, p) => null, at: {8: p => p.tap('end')}}); silentAfter('hang up while the words are being packed', r, 8);
r = await call({reply: 20000, at: {12: p => p.tap('end')}}); silentAfter('hang up while the server is thinking', r, 12); assert.ok(r.sent.some(s => s.audio && s.aborted));
r = await call({at: {15: p => p.leave()}}); silentAfter('page closed', r, 15);
r = await call({server: (n) => n === 'say' ? [200, {heard: 'bye', say: 'Bye!', end: true}] : null}); { const said = r.sent.find(s => s.audio).at; silentAfter('goodbye', r, said, 0.1); }
r = await call({server: (n) => n === 'say' ? [503, {detail: 'busy'}] : null}); assert.equal(r.turns, 3); assert.ok(r.off < 60); console.log('three "busy" answers in a row end the call');
r = await call({}); assert.ok(r.turns > 10); assert.ok(r.off >= 299 && r.off <= 301); assert.ok(r.sent.some(s => s.name === 'call:end')); console.log(`normal call: ${r.turns} turns, ended after ${r.off} s`);
for (const [name, plan] of [['speaking', {}], ['packing the words', {encode: 3000}], ['the server is thinking', {reply: 20000}]]) {
  r = await call({...plan, at: {20: p => p.freeze(60)}}); silentAfter('phone froze the page for 60 s while ' + name, r, 80, 0.5);
}
// muted or page left: nothing is recorded until the person taps
for (const [name, act] of [['mute', p => p.tap('mute')], ['page left and opened again', p => { p.hide(); p.back(); }]]) {
  r = await call({encode: 700, at: {20: act, 60: p => p.tap('mute')}});
  assert.deepEqual(r.recordings.filter(x => x.to > 20.001 && x.from < 60), [], name); assert.deepEqual(r.sent.filter(s => s.audio && s.at > 20.001 && s.at < 60), [], name);
  assert.ok(r.recordings.some(x => x.from >= 60), name + ': talking works again after the tap'); console.log(name + ': silent at once, on again only after a tap');
}
r = await call({at: {20: p => p.tap('mute')}, server: gone(40, 401)}); silentAfter('muted, then the phone is removed', r, 40, 2);
// the laptop signs out while the call uses it (sealed message of AVARA 1.3.5), or just disappears
const key = new Uint8Array(32), b64 = b => Buffer.from(b).toString('base64url');
const seal = async m => { const iv = crypto.getRandomValues(new Uint8Array(12)), k = await crypto.subtle.importKey('raw', key, 'AES-GCM', false, ['encrypt']);
  return b64(Buffer.concat([iv, Buffer.from(await crypto.subtle.encrypt({name: 'AES-GCM', iv, additionalData: new TextEncoder().encode('avara-remote pc')}, k, new TextEncoder().encode(JSON.stringify(m))))])); };
const hello = await seal({hello: 1, s: 's1', n: 1}), bye = await seal({end: 'signed out on the PC', s: 's1', n: 2}), other = await seal({end: 'stopped on the PC', s: 's1', n: 2});
if (!process.argv[2]) for (const [name, message, ends] of [['laptop signed out during its call', {t: 'x', d: bye}, true], ['laptop stopped the session', {t: 'x', d: other}, false], ['laptop disappeared', {t: 'peer', on: false}, false]]) {
  r = await call({server: n => n === 'say' ? 'never' : null, at: {
    1: p => { p.store.avaraKey = b64(key); p.world.browserCallTaskConsent = true; vm.runInContext('browserCallTaskConsent = true', p.world); p.world.laptop('open notes'); },
    2: p => p.sockets[0].onmessage({data: JSON.stringify({t: 'x', d: hello})}), 4: p => p.sockets[0].onmessage({data: JSON.stringify(message)})}});
  assert.equal(r.phone.sockets.length, 1);
  if (ends) silentAfter(name, r, 4, 0.1);
  else { assert.deepEqual(r.recordings.filter(x => x.to > 4.1), [], name); assert.match(r.note + r.phone.elements.mute.attributes['aria-pressed'], /true/, name); console.log(name + ': silent until a tap'); }
}
console.log('ok');
