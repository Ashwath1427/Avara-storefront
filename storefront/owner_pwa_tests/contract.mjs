// Run: node --test storefront/owner_pwa_tests/contract.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const file = name => fs.readFileSync(new URL('../owner/app/' + name, import.meta.url), 'utf8');

test('service worker caches the shell only and never API requests', () => {
  const sw = file('sw.js');
  assert.ok(sw.includes("u.pathname.startsWith('/api/')") && sw.includes("r.method!=='GET'"));
  assert.doesNotMatch(sw, /cache\.put\s*\(/);
});

test('owner client stores nothing and builds no HTML from data', () => {
  for (const js of [file('app.js'), file('../pay.js')]) {
    assert.doesNotMatch(js, /localStorage|sessionStorage|indexedDB|Authorization\s*:|innerHTML|insertAdjacentHTML|document\.write/i);
  }
});

test('owner phone app itself only signs in and out; money goes through the shared, confirmed screens', () => {
  const js = file('app.js');
  assert.deepEqual([...js.matchAll(/\bapi\(\s*'([^']+)'\s*,\s*'(POST|PUT|PATCH|DELETE)'/g)].map(m => m[1]), ['/api/owner/mobile/logout']);
  assert.deepEqual([...js.matchAll(/method\s*:\s*'(POST|PUT|PATCH|DELETE)'/g)].map(m => m[1]), ['POST']); // the sign-in fetch
  assert.match(js, /fetch\('\/api\/owner\/mobile\/login', \{method: 'POST'/);
  const direct = [...file('../pay.js').matchAll(/\bcall\('([^']+)', /g)].map(m => m[1]); // everything else must use decide()
  assert.deepEqual([...new Set(direct)].sort(), ['/api/owner/passkey/finish', '/api/owner/passkey/start', '/api/owner/pay/cleanup?apply=false', '/api/owner/pay/customers', '/api/owner/pay/reviewers/revoke',
    '/api/owner/pay/settings/check', '/api/owner/pay/setup/code', '/api/owner/pay/setup/finish', '/api/owner/pay/setup/start']);
});
