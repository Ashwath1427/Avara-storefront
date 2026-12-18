(() => {
  const style = document.createElement('style');
  style.textContent = `
    .secret-lock{border:1px solid var(--line);border-radius:50%;background:transparent;color:var(--muted);width:34px;height:34px;cursor:pointer;margin:12px;vertical-align:middle}.secret-lock:hover,.secret-lock:focus-visible{color:var(--cyan);border-color:var(--cyan)}
    #reward-dialog{width:min(540px,calc(100% - 28px));max-height:90vh;overflow:auto;background:var(--panel);color:var(--text);border:1px solid var(--cyan);border-radius:22px;padding:28px;box-shadow:0 20px 100px #0009}#reward-dialog::backdrop{background:#020610d9;backdrop-filter:blur(8px)}.reward-top{display:flex;justify-content:space-between;align-items:center;gap:12px}.reward-close{background:transparent;border:1px solid var(--line);color:var(--text);border-radius:8px;padding:8px 12px;cursor:pointer}.lock-seal{font-size:44px;margin:12px 0;text-align:center;color:var(--cyan)}.reward-clues{display:grid;gap:12px;padding:0;margin:22px 0 24px;list-style:none;counter-reset:hint}.reward-clues li{counter-increment:hint;position:relative;border:1px solid var(--line);border-left:3px solid var(--cyan);border-radius:14px;padding:14px 18px 16px;background:linear-gradient(135deg,#ffffff08,#ffffff02);font-size:16px;line-height:1.55;font-variant-numeric:tabular-nums}.reward-clues li::before{content:'HINT ' counter(hint);display:block;margin-bottom:6px;color:var(--cyan);font:700 11px/1 monospace;letter-spacing:.22em}.reward-code{display:block;font:700 clamp(13px,3vw,18px)/1.6 monospace;overflow-wrap:anywhere;color:var(--cyan);border:1px dashed var(--cyan);border-radius:12px;padding:16px;margin:20px 0}.reward-receipt{border:1px solid var(--line);border-radius:14px;padding:18px;margin:18px 0}.reward-actions{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:18px}#reward-form label{display:block;margin-bottom:8px;color:var(--muted);font:700 11px/1 monospace;letter-spacing:.2em;text-transform:uppercase}#reward-pin{display:block;width:100%;box-sizing:border-box;padding:16px 12px 16px calc(12px + .55em);border:1px solid var(--line);border-radius:14px;background:#00000059;color:var(--text);font:700 30px/1 monospace;letter-spacing:.55em;text-align:center;transition:border-color .15s,box-shadow .15s}#reward-pin::placeholder{color:#ffffff33}#reward-pin:focus{outline:none;border-color:var(--cyan);box-shadow:0 0 0 4px var(--accent-soft),0 0 28px #8be9ff26}#reward-form .reward-actions{margin-top:16px}#reward-unlock{width:100%;justify-content:center;padding:14px;font-size:17px}#reward-feedback{min-height:24px;margin:16px 0 4px;text-align:center;color:var(--muted);font-size:15px}#reward-refresh{display:block;margin:0 auto;border:0;background:transparent;color:var(--muted);text-decoration:underline;text-underline-offset:3px;font-size:14px}#reward-refresh:hover,#reward-refresh:focus-visible{color:var(--cyan)}#reward-dialog [hidden]{display:none!important}@media(max-width:420px){#reward-dialog{padding:20px}#reward-pin{font-size:24px;letter-spacing:.4em}.reward-clues li{font-size:15px}}`;
  document.head.append(style);
  const entry = document.createElement('button');
  entry.type = 'button'; entry.className = 'secret-lock'; entry.id = 'discover-reward';
  entry.textContent = '\uD83D\uDD12'; entry.setAttribute('aria-label', 'Open the sealed number lock'); entry.title = 'A sealed lock';
  document.querySelector('footer').append(entry);
  const dialog = document.createElement('dialog'); dialog.id = 'reward-dialog'; dialog.setAttribute('aria-labelledby', 'reward-title');
  dialog.innerHTML = `
    <div class="reward-top"><span class="eyebrow">YOU FOUND SOMETHING</span><button type="button" class="reward-close" id="reward-close">Close</button></div>
    <div class="lock-seal" aria-hidden="true">&#128274;</div><h2 id="reward-title">The sealed number lock</h2>
    <p class="fine">Two hints. Six digits. Crack the code. Each code opens once, for the first correct answer, then a new code is set. One reward per account.</p>
    <form id="reward-form" hidden><ol class="reward-clues" id="reward-clues"></ol><label for="reward-pin">Your six-digit code</label><input id="reward-pin" inputmode="numeric" autocomplete="off" pattern="[0-9]{6}" maxlength="6" minlength="6" required placeholder="······"><div class="reward-actions"><button class="btn" id="reward-unlock" type="submit">Break the seal</button></div></form>
    <section id="reward-receipt" class="reward-receipt" hidden aria-label="Reward claim receipt"><div class="eyebrow">AVARA PLUS &middot; 1 MONTH FREE</div><h3>You opened the lock!</h3><code class="reward-code" id="reward-code"></code><p id="reward-account" class="fine"></p><p id="reward-date" class="fine"></p><p><strong>To claim:</strong> take a screenshot of this entire receipt and email it with your code from the account email shown above.</p><p id="reward-contact"></p><p class="fine">Pending owner verification and approval. Your free month starts when the owner activates Plus. This code is tied to your account and cannot grant another reward.</p><div class="reward-actions"><a class="btn" id="reward-email">Email screenshot to claim</a><button class="reward-close" id="reward-copy" type="button">Copy code</button></div><p class="fine">Attach your screenshot in your email app before sending. No email is sent automatically. Reopen this lock any time to recover your receipt.</p></section>
    <p id="reward-feedback" role="status" aria-live="polite"></p><button type="button" class="reward-close" id="reward-refresh">Reload lock / saved receipt</button>`;
  document.body.append(dialog);
  const el = id => document.getElementById(id);
  let lockId = null;
  const feedback = message => { el('reward-feedback').textContent = message; };
  function show(data) {
    const claim = data.claim;
    el('reward-form').hidden = !!claim; el('reward-receipt').hidden = !claim; el('reward-pin').value = '';
    if (claim) {
      lockId = null;
      el('reward-code').textContent = claim.code;
      el('reward-account').textContent = 'Account: ' + claim.account_email;
      el('reward-date').textContent = 'Issued: ' + new Date(claim.created * 1000).toLocaleString();
      el('reward-contact').textContent = 'Send to: ' + claim.contact_email;
      el('reward-email').href = 'mailto:' + encodeURIComponent(claim.contact_email) + '?subject=' + encodeURIComponent('AVARA Plus free month claim: ' + claim.code) + '&body=' + encodeURIComponent('Hello, I opened the AVARA number lock.\n\nCode: ' + claim.code + '\nAccount: ' + claim.account_email + '\nReward: 1 month of AVARA Plus free\n\nI am attaching my screenshot for verification.');
      feedback('Your claim is saved. Email the screenshot to request approval.');
    } else {
      lockId = data.lock_id; const list = el('reward-clues'); list.replaceChildren();
      (data.clues || []).forEach(clue => { const item = document.createElement('li'); item.textContent = clue; list.append(item); });
      feedback('The seal is intact. Work out all six digits from the two hints.'); el('reward-pin').focus();
    }
  }
  async function load() {
    el('reward-form').hidden = true; el('reward-receipt').hidden = true; lockId = null;
    feedback('Checking the seal...'); el('reward-refresh').disabled = true;
    try {
      const response = await fetch('/api/reward', {cache: 'no-store'}); const data = await response.json();
      if (response.status === 401) { el('reward-feedback').innerHTML = 'The hints appear after you sign in. <a href="/account.html">Sign in or create a free account</a>, then reopen this lock.'; return; }
      if (!response.ok) throw new Error(data.detail || 'Could not load the lock.');
      show(data);
    } catch (error) { feedback(error.message || 'Could not reach AVARA. Open this page through its server.'); }
    finally { el('reward-refresh').disabled = false; }
  }
  entry.onclick = () => { dialog.showModal(); load(); };
  el('reward-close').onclick = () => dialog.close(); el('reward-refresh').onclick = load;
  el('reward-form').addEventListener('submit', async event => {
    event.preventDefault(); if (!lockId) return;
    const button = el('reward-unlock'); button.disabled = true; feedback('Checking your combination...');
    try {
      const response = await fetch('/api/reward/unlock', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({lock_id: lockId, pin: el('reward-pin').value})});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Enter exactly six digits.');
      show(data);
    } catch (error) { feedback(error.message || 'Connection interrupted. Reload to check for a saved receipt before retrying.'); }
    finally { button.disabled = false; }
  });
  el('reward-copy').onclick = async () => {
    try { await navigator.clipboard.writeText(el('reward-code').textContent); feedback('Code copied. Include it with your screenshot.'); }
    catch { feedback('Select and copy the code shown on your receipt.'); }
  };
})();
