"""Every sensitive Owner action in a real browser: refused with the sign-in alone, refused when the device does not verify the person,
done once with a fresh passkey, and refused when the same confirmation is sent again. Synthetic data on the throwaway preview (needs playwright).
    python storefront/owner_pwa_tests/e2e_fresh_passkey.py EMPTY-FOLDER"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT, out, base, bad = Path(__file__).resolve().parents[2], Path(sys.argv[1]).resolve(), 'http://localhost:8796', []
NOISE = {'rate_limits', 'pay_challenges', 'owner_sessions', 'audit_log', 'sqlite_sequence'}


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail != '' and not ok else ''), flush=True)
    bad.extend([] if ok else [name])


def sql(query, args=()):
    con = sqlite3.connect(out / 'avara-pay-preview' / 'preview.sqlite', timeout=20)
    try:
        rows = con.execute(query, args).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


def everything():
    rows = {t: sql(f'SELECT * FROM "{t}"') for (t,) in sql("SELECT name FROM sqlite_master WHERE type='table'") if t not in NOISE}
    return {t: found for t, found in rows.items() if found}  # a table that was only created, still empty, is no change


def walk(page, log):
    page.set_default_timeout(15000)
    page.goto(base + '/owner/admin')
    page.fill('#owner-key', re.search(r'owner key: (\S+)', log())[1])
    page.keyboard.press('Enter')
    page.wait_for_selector('#dashboard:not([hidden])')
    cdp = page.context.new_cdp_session(page)
    cdp.send('WebAuthn.enable')
    device = cdp.send('WebAuthn.addVirtualAuthenticator', {'options': {'protocol': 'ctap2', 'transport': 'internal', 'hasResidentKey': True,
                      'hasUserVerification': True, 'isUserVerified': True, 'automaticPresenceSimulation': True}})['authenticatorId']
    verified = lambda ok: cdp.send('WebAuthn.setUserVerified', {'authenticatorId': device, 'isUserVerified': ok})  # noqa: E731
    page.evaluate('() => { AvaraPay.setupDevice(); }')
    page.get_by_label('Your authorised email').fill('reviewer@example.test')
    page.get_by_role('button', name='Email me a code').click()
    page.get_by_label('Code from the email').wait_for()
    for _ in range(50):  # the practice email is printed just after the answer
        if 'Setup code: ' in log():
            break
        time.sleep(.2)
    page.get_by_label('Code from the email').fill(re.findall(r'Setup code: (\w+)', log())[-1])
    page.get_by_role('button', name='Continue', exact=True).click()
    page.get_by_role('button', name=re.compile('^(Turn on|Create the passkey)')).click()
    page.locator('dialog .ap-good', has_text='can now approve').wait_for()
    page.get_by_role('button', name='Close').click()

    one = lambda query: sql(query)[0][0]  # noqa: E731
    now, inst = int(time.time()), one('SELECT installation_id FROM entitlements ORDER BY id LIMIT 1')
    plan = one("SELECT id FROM entitlements WHERE state='active' ORDER BY id LIMIT 1")
    for n in range(2):  # app orders without a payment under way: those are decided in AVARA Pay
        for table, change in (('activation_codes', {'code_hash': f'synthetic-{n}'}), ('license_orders', {'code_hash': f'synthetic-{n}', 'id': 950 + n})):
            names = [c[1] for c in sql(f'PRAGMA table_info({table})')]
            row = dict(zip(names, sql(f"SELECT * FROM {table} WHERE status='pending' ORDER BY created DESC LIMIT 1")[0])) | change
            sql(f"INSERT INTO {table}({','.join(names)}) VALUES ({','.join('?' * len(names))})", tuple(row[name] for name in names))
    waiting = [r[0] for r in sql("SELECT id FROM license_orders WHERE status='pending' AND id>=950 ORDER BY id DESC")]
    def add(table, **given):
        """A made-up row; columns that must have a value get the time."""
        columns = sql(f'PRAGMA table_info({table})')
        row = {c[1]: now for c in columns if c[3] and c[4] is None and not c[5]} | given
        sql(f"INSERT INTO {table}({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    add('early_access_registrations', name='Synthetic', email='early@example.test', email_key='early@example.test', preferred_plan='free', operating_system='windows', email_consent=1)
    add('email_log', to_email='a@example.test', kind='owner_message', subject='Synthetic', status='failed')
    add('asp_partners', id='alpha', display_name='Alpha', password_hash='x', active=1)
    add('asp_referrals', name='Synthetic', email='ref@example.test', email_key='ref@example.test', plan='pro', status='pending')
    sql("INSERT INTO asp_referral_owners SELECT id,'alpha' FROM asp_referrals")
    buyer = one("SELECT id FROM users WHERE email='customer1@example.test'")
    add('orders', id=901, user_id=buyer, plan='Pro', addon='None', terms_version='1', status='approved')   # a running plan of the older website
    add('orders', id=902, user_id=buyer, plan='Pro', addon='None', terms_version='1', status='rejected')
    if not sql("SELECT 1 FROM sqlite_master WHERE name='installations'"):
        page.evaluate("() => api('/api/admin/orders')")
    add('installations', code='SYNTHETIC', order_id=901, plan='pro', expires=now + 86400, state='active')
    page.evaluate("(id) => api('/api/owner/emails/bin', 'POST', {ids: [id]})", one("SELECT id FROM email_log WHERE subject='Synthetic'"))
    spare = one("SELECT id FROM users WHERE email='customer22@example.test'")

    sys.path.insert(0, str(ROOT))
    from storefront.shared_free import SCHEMA
    for statement in SCHEMA.split(';'):  # the website makes these tables on first use
        sql(statement)
    add('free_devices', device_key='synthetic')
    add('free_device_accounts', device_key='synthetic', user_id=spare)
    unlinked, computer = sql(f"SELECT id,installation_id FROM entitlements WHERE id<>{plan} AND installation_id IS NOT NULL ORDER BY id DESC LIMIT 1")[0]  # bought on the website, computer without an account
    sql('UPDATE entitlements SET legacy_order_id=901 WHERE id=?', (unlinked,))
    sql('UPDATE app_installations SET user_id=NULL WHERE id=?', (computer,))
    email = page.evaluate("() => api('/api/owner/update-emails/preview')")

    # (method, path, body, answers that are right once the passkey was accepted; not 200 where the made-up data has nothing to change)
    actions = [
        ('POST', f'/api/owner/entitlements/{plan}', {'action': 'extend', 'days': 30}, {200}),
        ('POST', '/api/admin/order/901/subscription', {'action': 'renew'}, {200}),
        ('POST', '/api/admin/order/902/delete', {}, {200}),
        ('POST', '/api/admin/order/902/restore', {}, {200}),
        ('POST', f'/api/owner/license-orders/{waiting[0]}/reject', {'reason': 'Synthetic'}, {200}),
        ('POST', '/api/owner/archives', {'source_type': 'app_order', 'record_id': str(waiting[0]), 'reason': 'Synthetic'}, {200}),
        ('POST', '/api/owner/archives/ARCHIVE/restore', {}, {200}),
        ('POST', '/api/owner/ai/computer', {'installation_id': inst, 'add': True}, {200}),
        ('POST', '/api/owner/ai/list', {'email': 'customer1@example.test', 'list': 'unlimited', 'add': True}, {200}),
        ('PATCH', f"/api/owner/asp/referrals/{one('SELECT id FROM asp_referrals')}", {'status': 'joined'}, {200}),
        ('PUT', '/api/owner/asp/settings', {'join_target': 7, 'income_target_paise': 700, 'basic_commission_paise': 70, 'pro_commission_paise': 77}, {200}),
        ('POST', '/api/owner/reward-lock/reset', {}, {200}),
        ('POST', '/api/owner/free-computers/release', {'user_id': spare, 'reason': 'Synthetic'}, {200}),
        ('POST', '/api/owner/accounts/link-plan', {'entitlement_id': unlinked}, {200}),
        ('POST', f'/api/owner/license-orders/{waiting[1]}/hold', {'reason': 'Synthetic'}, {200}),
        ('POST', '/api/owner/email', {'email': 'customer1@example.test', 'subject': 'Synthetic', 'message': 'Synthetic'}, {200}),
        ('POST', '/api/owner/email-switches', {'kind': 'update_released', 'on': True}, {200}),
        ('POST', '/api/owner/email-switches', {'kind': 'update_released', 'on': False}, {200}),
        ('POST', '/api/owner/emails/bin/empty', {}, {200}),
        ('POST', '/api/owner/early-access/1/retry', {'targets': ['customer_email']}, {200, 503}),  # 503: no email account on the practice website; sending is in security_tests
        ('POST', '/api/owner/update-emails/send', {'version': email['version'], 'preview': email['confirm']}, {200}),
        ('POST', '/api/admin/releases/publish-catalog', {}, {409}),  # refused before the question: this folder has no installer; the rest is in security_tests
        ('POST', '/api/owner/accounts/delete', {'ids': [spare], 'typed': 'DELETE', 'paid_confirmed': True}, {200}),
    ]
    known = {(m, re.sub(r'{[^}]+}', 'X', p)) for m, p in json.loads((out / 'routes.json').read_text())}
    raw = """async ([method, path, body]) => { const r = await fetch(path, {method, headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: JSON.stringify(body)});
             return [r.status, await r.text()]; }"""
    run = """([method, path, body]) => api(path, method, body).then(d => [200, JSON.stringify(d)], e => [e.status || 0, e.message])"""
    sent = []
    page.on('request', lambda r: sent.append((r.method, r.url[len(base):], r.post_data)) if r.post_data and '"confirm":{' in r.post_data else None)
    for method, path, body, right in actions:
        if 'ARCHIVE' in path:
            path = path.replace('ARCHIVE', str(one('SELECT id FROM owner_archives')))
        if not any(m == method and re.fullmatch(p.replace('X', '[^/]+'), path) for m, p in known):
            check(f'{method} {path} exists', False)
            continue
        sql('DELETE FROM rate_limits')
        before, step = everything(), [method, path, body]
        status, text = page.evaluate(raw, step)
        check(f'{method} {path}: the sign-in alone changes nothing', status in ({428} if right != {409} else right) and everything() == before, (status, text[:150]))
        verified(False)
        sent.clear()
        page.evaluate("s => { window.answer = null; %s }" % ("(" + run + ")(s).then(a => { window.answer = a; })"), step)
        box = page.locator('dialog', has_text='Confirm it’s you')
        page.wait_for_function("() => window.answer || [...document.querySelectorAll('dialog')].some(d => d.open)")
        refused = page.evaluate('window.answer')
        check(f'{method} {path}: a device that does not verify the person changes nothing', (box.count() == 1 or refused and refused[0] != 200) and everything() == before, refused)
        if box.count():
            box.get_by_role('button', name='Cancel').click()
        verified(True)
        sql('DELETE FROM rate_limits')
        sent.clear()
        status, text = page.evaluate(run, step)
        check(f'{method} {path}: works with a fresh passkey', status in right and len(sent) == (right != {409}), (status, text[:200], len(sent)))
        print(f'     answer {status}', flush=True)
        if 'update-emails' in path:  # they go out in the background
            mails = -1
            while mails != (mails := one('SELECT COUNT(*) FROM email_log')):
                time.sleep(3)
            check('every practice customer got one update email', sql("SELECT to_email FROM email_log WHERE kind='update_released' GROUP BY to_email HAVING COUNT(*)>1") == [] and mails > 1, mails)
        if sent:
            after = everything()
            status, text = page.evaluate(raw, [method, path, json.loads(sent[0][2])])
            check(f'{method} {path}: the same confirmation does not work twice', status not in right - {404} and status != 200 and everything() == after, (status, text[:150]))

    # the main Owner page: a real click on Extend
    page.goto(base + '/owner')
    page.locator('#nav .nav-item').first.wait_for()
    page.on('dialog', lambda d: d.accept())
    page.locator('#nav .nav-group', has_text='ADVANCED').click()
    page.locator('#nav').get_by_role('button', name='Plans', exact=True).click()
    page.locator('tr[data-clickable]').first.click()
    page.locator('.drawer', has_text='Manage this subscription').wait_for()
    before, sent[:] = sql('SELECT id,expires_at FROM entitlements ORDER BY id'), []
    page.locator('.drawer').get_by_role('button', name='Extend').click()
    page.locator('.drawer').wait_for(state='detached', timeout=15000)
    after = sql('SELECT id,expires_at FROM entitlements ORDER BY id')
    check('main Owner page: Extend asks for the passkey and works', len(sent) == 1 and sum(a != b for a, b in zip(before, after)) == 1, (len(sent), before, after))


out.mkdir(parents=True, exist_ok=True)
env = {**os.environ, 'TEMP': str(out), 'TMP': str(out), 'TMPDIR': str(out), 'PYTHONIOENCODING': 'utf-8'}
code = "import json,sys; from storefront import server; json.dump([(m, r.path) for r in server.app.routes for m in (getattr(r, 'methods', None) or [])], open(sys.argv[1], 'w'))"
subprocess.run([sys.executable, '-c', code, str(out / 'routes.json')], cwd=ROOT, env={**env, 'AVARA_STORE_DB': str(out / 'routes.sqlite')}, check=True)
with open(out / 'preview.txt', 'w', encoding='utf-8') as file:
    site = subprocess.Popen([sys.executable, '-u', '-m', 'storefront.preview_pay', '--port', '8796'], cwd=ROOT, env=env, stdout=file, stderr=subprocess.STDOUT)
    try:
        read = lambda: (out / 'preview.txt').read_text(encoding='utf-8', errors='replace')  # noqa: E731
        for _ in range(120):
            if 'Uvicorn running' in read() or site.poll() is not None:
                break
            time.sleep(.5)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            walk(browser.new_context(viewport={'width': 1366, 'height': 850}).new_page(), read)
            browser.close()
    finally:
        site.terminate()
        site.wait(10)
print(f'{len(bad)} failed' if bad else 'ALL PASSED')
sys.exit(bool(bad))
