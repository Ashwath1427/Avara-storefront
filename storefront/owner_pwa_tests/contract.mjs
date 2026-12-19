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
  const js = file('app.js');
  assert.doesNotMatch(js, /localStorage|sessionStorage|indexedDB|Authorization\s*:|\.innerHTML\s*=/i);
});

test('owner client is read-only apart from sign-in and sign-out', () => {
  const js = file('app.js');
  assert.deepEqual([...js.matchAll(/\bapi\(\s*'([^']+)'\s*,\s*'(POST|PUT|PATCH|DELETE)'/g)].map(m => m[1]),
    ['/api/owner/mobile/customers/search', '/api/owner/mobile/logout']); // a search (POST keeps the text out of logs) and sign-out
  assert.deepEqual([...js.matchAll(/method\s*:\s*'(POST|PUT|PATCH|DELETE)'/g)].map(m => m[1]), ['POST']); // the sign-in fetch
  assert.match(js, /fetch\('\/api\/owner\/mobile\/login',\{method:'POST'/);
});
