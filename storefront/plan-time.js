/* Remaining plan time, the same on every AVARA page. Uses only the server's expiry timestamp and the server's clock:
   never a usage timestamp, and never a rounded-up day (a 7-day trial reads "6 days ..." one second after it starts). */
(root => {
  'use strict';
  const UNITS = [['day', 86400], ['hour', 3600], ['minute', 60]];
  const live = new Set();
  let offset = 0, timer = null;  // server clock minus this device's clock, in seconds

  const serverNow = () => Date.now() / 1000 + offset;
  function sync(serverTime) { if (Number(serverTime) > 0) offset = Number(serverTime) - Date.now() / 1000; }

  function duration(seconds) {
    let left = Math.floor(seconds);
    if (left < 60) return 'less than 1 minute';
    const parts = [];
    for (const [name, size] of UNITS) {
      const n = Math.floor(left / size); left -= n * size;
      if (n || (parts.length && name === 'hour')) parts.push(`${n} ${name}${n === 1 ? '' : 's'}`);
    }
    return parts.join(' ');
  }

  /* plan: {state, plan_id, starts_at, expires_at, paused_at}. A paused plan stands still at the moment it was paused,
     because resuming adds the paused time back to the expiry. */
  function describe(plan, now = serverNow()) {
    const expires = Number(plan.expires_at) || 0, starts = Number(plan.starts_at) || 0;
    if (plan.state === 'cancelled') return {state: 'cancelled', text: 'Cancelled', left: 0, elapsed: null};
    const paused = plan.state === 'paused', at = paused && plan.paused_at ? Number(plan.paused_at) : now;
    const left = Math.max(0, expires - at), total = expires - starts;
    const elapsed = starts && total > 0 ? Math.min(1, Math.max(0, (at - starts) / total)) : null;
    if (paused) return {state: 'paused', text: left ? `Paused with ${duration(left)} left` : 'Paused', left, elapsed};
    if (left <= 0 || plan.state === 'expired') {
      return {state: 'expired', text: plan.plan_id === 'free' ? 'Expired · AVARA Free renews when the app is next opened' : 'Expired', left: 0, elapsed: 1};
    }
    return {state: plan.state || 'active', text: duration(left) + ' left', left, elapsed};
  }

  const date = t => t ? new Date(t * 1000).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric',
    hour: 'numeric', minute: '2-digit'}) + ' IST' : 'Unavailable';

  function tick() {
    for (const entry of live) {
      if (entry.seen && !entry.node.isConnected) { live.delete(entry); continue; }
      entry.seen ||= entry.node.isConnected;
      entry.paint();
    }
    if (!live.size) { clearInterval(timer); timer = null; }
  }

  /* A line of text and a bar that keep themselves right. onState runs whenever the state changes, e.g. active -> expired. */
  function countdown(plan, {bar = true, onState} = {}) {
    const node = document.createElement('div'), text = document.createElement('span');
    node.className = 'plan-time'; node.append(text);
    let track, fill, shown, state;
    if (bar) {
      track = document.createElement('div'); fill = document.createElement('i'); track.append(fill); node.append(track);
      track.style.cssText = 'height:6px;border-radius:6px;background:#26332c;overflow:hidden;margin-top:5px';
      fill.style.cssText = 'display:block;height:100%;background:#8bd0a2';
      track.setAttribute('role', 'progressbar'); track.setAttribute('aria-label', 'Plan time used');
      track.setAttribute('aria-valuemin', '0'); track.setAttribute('aria-valuemax', '100');
    }
    const paint = () => {
      const now = describe(plan);
      if (now.text !== shown) text.textContent = shown = now.text;
      if (track) {
        track.hidden = now.elapsed === null;
        const pct = ((now.elapsed || 0) * 100).toFixed(1);
        if (fill.style.width !== pct + '%') { fill.style.width = pct + '%'; track.setAttribute('aria-valuenow', String(Math.round(pct))); }
        fill.style.background = now.state === 'expired' ? '#e6a4a4' : now.state === 'active' && now.left < 86400 ? '#e4c98d' : '#8bd0a2';
      }
      if (now.state !== state) { const first = state === undefined; state = now.state; if (!first && onState) onState(state); }
    };
    paint(); live.add({node, paint, seen: false});
    timer ||= setInterval(tick, 1000);
    return node;
  }
  if (root.document) document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });

  root.AvaraTime = {sync, describe, duration, countdown, date};
})(globalThis);
