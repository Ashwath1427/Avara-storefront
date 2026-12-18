"""Drive the Owner PWA in a real browser against a throwaway local store. Run: py storefront/owner_pwa_tests/e2e_owner_pwa.py .  (needs playwright)"""
import os, secrets, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

tree = Path(sys.argv[1])
key = 'synthetic-' + secrets.token_hex(20)
tmp = Path(tempfile.mkdtemp())
env = {k: v for k, v in os.environ.items() if not k.startswith(('AVARA', 'BREVO', 'SUPABASE', 'DATABASE'))}
env.update(AVARA_STORE_DB=str(tmp / 's.db'), AVARA_STORE_ADMIN_KEY=key)
server = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'storefront.server:app', '--port', '8791'],
                          cwd=tree, env=env, stdout=subprocess.DEVNULL, stderr=(tmp / 'log').open('w'))
base = 'http://localhost:8791'
failures = []
def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail and not ok else ''))
    if not ok: failures.append(name)
try:
    for _ in range(100):
        try: urllib.request.urlopen(base + '/owner/app/'); break
        except OSError: time.sleep(.2)
    with sync_playwright() as p:
        browser = getattr(p, os.environ.get('PWA_BROWSER', 'chromium')).launch()
        ctx = browser.new_context(viewport={'width': 390, 'height': 844})
        page = ctx.new_page(); errors = []; calls = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('request', lambda r: calls.append((r.method, r.url.replace(base, ''))) if '/api/' in r.url else None)
        page.on('response', lambda r: r.request.method == 'GET' and r.status == 200 and check('no-store ' + r.url.replace(base, ''), 'no-store' in r.headers.get('cache-control', ''), r.headers.get('cache-control'))
                if '/api/owner/' in r.url or '/api/admin/' in r.url else None)
        page.goto(base + '/owner/app/'); page.wait_for_selector('#owner-key')
        page.fill('#owner-key', key); page.click('#login-form button'); page.wait_for_selector('.stats', timeout=10000)
        check('owner signs in and sees overview', page.is_visible('.stats'))
        for tab, needed in (('customers', '#customer-search'), ('installations', '#install-search'),
                            ('activity', '#activity-results'), ('more', '.tool-button'), ('overview', '.stats')):
            errors.clear(); page.click(f'#tabs [data-tab={tab}]'); page.wait_for_timeout(1200)
            check('owner tab ' + tab, page.locator(needed).count() > 0 and not errors, errors[:1] or 'missing ' + needed)
        page.click('#tabs [data-tab=more]'); page.wait_for_timeout(300)
        for tool in ('codes', 'asp', 'reviews', 'ai', 'calls', 'emails', 'subscriptions'):
            if page.locator(f'[data-tool={tool}]').count():
                page.click(f'[data-tool={tool}]'); page.wait_for_timeout(900)
                check('owner tool ' + tool, page.locator('#tool-results .skeleton').count() == 0)
                page.click('.subhead button'); page.wait_for_timeout(200)
            else:
                check('owner tool ' + tool, False, 'button missing')
        writes = sorted({c for c in calls if c[0] != 'GET'})
        check('only sign-in writes so far', writes == [('POST', '/api/owner/login')], writes)
        stored = page.evaluate("async()=>{let out=[];for(const n of await caches.keys())for(const r of await (await caches.open(n)).keys())out.push(new URL(r.url).pathname);return out}")
        check('service worker cached no API data', stored and not [u for u in stored if u.startswith('/api/')], stored)
        check('service worker controls /owner/app/', page.evaluate('navigator.serviceWorker.ready.then(r=>r.scope)').endswith('/owner/app/'))
        check('nothing in web storage', page.evaluate('localStorage.length+sessionStorage.length') == 0)
        page.click('#tabs [data-tab=customers]'); page.fill('#customer-search', 'someone@example.test'); page.wait_for_timeout(900)
        hide = "s=>{Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>s});document.dispatchEvent(new Event('visibilitychange'))}"
        page.evaluate(hide, 'hidden')
        check('background clears data and search', page.locator('#customer-results *').count() == 0 and page.input_value('#customer-search') == '')
        page.evaluate(hide, 'visible'); page.click('#resume'); page.wait_for_selector('.stats')
        page.click('#tabs [data-tab=customers]'); page.wait_for_timeout(900)
        check('tabs work after resume', page.locator('#customer-results *').count() > 0 and not errors, errors[:1])
        if page.is_visible('#signout'):
            page.click('#signout'); page.wait_for_timeout(800)
        check('sign out returns to login', page.is_visible('#owner-key'))
        check('owner data refused after sign out', page.evaluate("fetch('/api/owner/entitlements').then(r=>r.status)") == 401)
        ctx.set_offline(True); page.reload(); page.wait_for_timeout(1500)
        check('offline shows the shell without any data', page.locator('#customer-results *, #install-results *, .stats').count() == 0)
        browser.close()
finally:
    server.terminate()
print(f'{len(failures)} failures')
sys.exit(1 if failures else 0)
