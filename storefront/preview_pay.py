"""Local AVARA Pay preview on synthetic data. Nothing here can reach production, a bank or an email service.

    python -m storefront.preview_pay            (this computer only, http://localhost:8790)
    python -m storefront.preview_pay --lan IP   (also reachable from a phone on the same Wi-Fi, for upload testing)

Every run starts from an empty database in %TEMP%/avara-pay-preview. The QR shown for payment is NOT a payment QR.
"""
import argparse
import base64
import hashlib
import io
import os
import secrets
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--lan', metavar='IP', help="this computer's Wi-Fi address")
parser.add_argument('--port', type=int, default=8790)
args = parser.parse_args()

if os.getenv('RENDER') or os.getenv('AVARA_STORE_DATABASE_URL'):
    sys.exit('Refusing to run: a hosting or database setting is present. The preview only uses its own temporary files.')

# Starts from nothing: whatever keys, addresses or provider settings this computer has, the practice website never sees them.
KEEP = {'PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'LOCALAPPDATA', 'LANG', 'LC_ALL'}
for name in list(os.environ):
    if name.upper() not in KEEP and not name.upper().startswith('PYTHON'):
        del os.environ[name]

folder = Path(tempfile.gettempdir()) / 'avara-pay-preview'
shutil.rmtree(folder, ignore_errors=True)
folder.mkdir()
base = f'http://{args.lan or "localhost"}:{args.port}'
owner_key, mobile_key = secrets.token_urlsafe(24), secrets.token_urlsafe(40)
os.environ.update({
    'AVARA_STORE_DB': str(folder / 'preview.sqlite'), 'AVARA_PAY_LOCAL_DIR': str(folder / 'private'),
    'AVARA_STORE_ADMIN_KEY': owner_key, 'AVARA_OWNER_MOBILE_KEY': mobile_key, 'AVARA_OWNER_DATA_MODE': 'synthetic',
    'AVARA_TICKET_SIGNING_KEY': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    'AVARA_STORE_SECURE_COOKIE': '0', 'AVARA_PAY_ENABLED': '1', 'AVARA_PAY_CASH': '1', 'AVARA_PAY_SECRET': secrets.token_urlsafe(40),
    'AVARA_PAY_REVIEWERS': 'reviewer@example.test', 'AVARA_STORE_PUBLIC_URL': base,
})

import qrcode  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from storefront import licensing, pay, server  # noqa: E402
from storefront.owner_recovery_codes import make  # noqa: E402

recovery_codes, os.environ['AVARA_OWNER_RECOVERY_HASHES'] = make(3)


def practice_email(to: str, subject: str, body: str, _transport: str) -> None:
    """The mailbox of the practice website is this window. Nothing is sent."""
    print(f'\n--- Practice email, not sent. To {to}: {subject}\n{body}\n---', flush=True)


def no_internet(*_args, **_kwargs):
    raise OSError('The practice website never contacts another computer.')


server.email_transport, server._send_text_email, urllib.request.urlopen = lambda: 'practice', practice_email, no_internet

PASSWORD = 'synthetic-password'
REVIEWER_PASSWORD = 'synthetic-reviewer-password'


def picture(text: str) -> bytes:
    image = Image.new('RGB', (420, 760), (245, 250, 247))
    ImageDraw.Draw(image).multiline_text((40, 200), f'SYNTHETIC SCREENSHOT\nnot a real payment\n\n{text}', fill=(20, 60, 40))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def client() -> TestClient:
    return TestClient(server.app, base_url='http://testserver')


def check(response):
    assert response.status_code == 200, response.text
    return response.json()


with server.db() as con:
    for plan in licensing.DEFAULT_PLANS:
        con.execute('INSERT OR IGNORE INTO plans(id,name,tier,price_inr,term_days,six_month,active,sort,legacy_label) '
                    'VALUES (?,?,?,?,?,?,1,?,?)', (plan['id'], plan['name'], plan['tier'], plan['price_inr'], plan['term_days'],
                                                   int(plan['six_month']), plan['sort'], plan['legacy_label']))
    code = io.BytesIO()
    qrcode.make('AVARA PREVIEW - THIS IS NOT A PAYMENT QR', box_size=8).save(code, 'PNG')
    digest = hashlib.sha256(code.getvalue()).hexdigest()
    pay.storage('POST', f'merchant/{digest}.png', code.getvalue(), 'image/png')
    con.execute('INSERT INTO pay_settings(version,payee_name,vpa,qr_object,qr_sha256,created,created_by) VALUES (1,?,?,?,?,?,?)',
                ('PREVIEW ONLY - do not pay', 'preview@invalid', f'merchant/{digest}.png', digest, int(time.time()), 'preview'))
    salt = secrets.token_bytes(16)
    con.execute("INSERT INTO pay_reviewers(email,salt,password,state,updated) VALUES (?,?,?,'active',?)",
                ('reviewer@example.test', salt, server._hash_password(REVIEWER_PASSWORD, salt), int(time.time())))


def customer(n: int, name: str, plan: str):
    token, now = hashlib.sha256(f'preview-{n}'.encode()).hexdigest(), int(time.time())
    with server.db() as con:
        salt = secrets.token_bytes(16)
        user = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?) RETURNING id',
                           (name, f'customer{n}@example.test', salt, server._hash_password(PASSWORD, salt))).fetchone()[0]
        server.upsert_installation(con, token, 'windows', '1.3.4', now)
        con.execute('UPDATE app_installations SET user_id=? WHERE id=?', (user, licensing.installation_id(token)))
    check(client().post('/api/v2/installations/register',
                        json={'token': token, 'plan_id': plan, 'platform': 'windows', 'app_version': '1.3.4'}))
    web = client()
    check(web.post('/api/login', json={'email': f'customer{n}@example.test', 'password': PASSWORD}))
    with server.db() as con:
        order = con.execute("SELECT id FROM license_orders WHERE installation_id=? AND status='pending'",
                            (licensing.installation_id(token),)).fetchone()[0]
    return web, order


def submit(web, order: int, utr: str):
    check(web.post(f'/api/pay/orders/{order}/start'))
    token = check(web.post(f'/api/pay/orders/{order}/upload-link'))['url'].split('#')[1]
    check(client().post('/api/pay/upload', content=picture(f'UTR {utr}'),
                        headers={'X-Pay-Token': token, 'X-Pay-Utr': utr, 'X-Upload-Id': f'preview-{order:06d}'}))


web1, first = customer(1, 'Demo Customer', 'pro')
check(web1.post(f'/api/pay/orders/{first}/start'))  # waiting to be paid: try the two QRs with this one
for n in range(11, 23):                             # spare unpaid orders for phone testing
    web, order = customer(n, f'Demo Phone Test {n}', 'pro')
    check(web.post(f'/api/pay/orders/{order}/start'))
web2, second = customer(2, 'Demo Customer B', 'six_month_basic')
submit(web2, second, '222222222222')                # waiting for your review
web3, third = customer(3, 'Demo Customer C', 'basic')
submit(web3, third, '333333333333')                 # already approved
owner = client()
csrf = check(owner.post('/api/owner/login', json={'key': owner_key}))['csrf']
check(owner.post(f'/api/owner/pay/orders/{third}/approve', headers={'X-CSRF-Token': csrf}, json={
    'utr': '333333333333', 'amount_paise': 15000, 'account_type': 'external', 'bank_checked': True,
    'confirm': {'email': 'reviewer@example.test', 'password': REVIEWER_PASSWORD}}))

# One of every other kind of subscription, so labels, countdowns and Change plan can be tried.
DAY, now = 86400, int(time.time())
for n, (name, plan, state, age, left) in enumerate([
        ('Demo Free', server.FREE_PLAN, 'active', 4 * DAY, 26 * DAY), ('Demo Trial, day 2', server.PRO_TRIAL, 'active', DAY - 600, 6 * DAY + 600),
        ('Demo Trial, ends in 2 minutes', server.PRO_TRIAL, 'active', 7 * DAY - 120, 120),
        ('Demo Granted', licensing.DEFAULT_PLANS[1], 'active', 5 * DAY, 25 * DAY), ('Demo Paused', licensing.DEFAULT_PLANS[0], 'paused', 10 * DAY, 20 * DAY),
        ('Demo Expired', licensing.DEFAULT_PLANS[0], 'active', 31 * DAY, -DAY), ('Demo Cancelled', licensing.DEFAULT_PLANS[1], 'cancelled', 10 * DAY, 20 * DAY)], 4):
    with server.db() as con:
        salt, token = secrets.token_bytes(16), hashlib.sha256(f'preview-{n}'.encode()).hexdigest()
        user = con.execute('INSERT INTO users(name,email,salt,password) VALUES (?,?,?,?) RETURNING id',
                           (name, f'customer{n}@example.test', salt, server._hash_password(PASSWORD, salt))).fetchone()[0]
        server.upsert_installation(con, token, 'windows' if n % 2 else 'mac', '1.3.4', now)
        con.execute('UPDATE app_installations SET user_id=? WHERE id=?', (user, licensing.installation_id(token)))
        if plan not in licensing.DEFAULT_PLANS:
            server._upsert_hidden_plan(con, plan)
        con.execute('INSERT INTO entitlements(installation_id,plan_id,tier,six_month,state,starts_at,expires_at,paused_at,updated_at) '
                    'VALUES (?,?,?,?,?,?,?,?,?)', (licensing.installation_id(token), plan['id'], plan['tier'], int(plan.get('six_month', 0)), state,
                                                   now - age, now + left, now - 3600 if state in ('paused', 'cancelled') else None, now))

print(f'''
AVARA Pay preview (synthetic data only)

  Customer      {base}/account   then {base}/pay
                customer1@example.test (to pay), customer2 (in review), customer3 (approved),
                customer4 to customer10 (Free, trials, granted, paused, expired, cancelled),
                customer11 to customer22 (spare unpaid orders for phone testing)
                password: {PASSWORD}
  Owner         {base}/owner   > AVARA Pay
                owner key: {owner_key}
  Owner phone   {base}/owner/app/   (payment review; everything else read-only)
                phone key: {mobile_key}
  Recovery      written codes: {' '.join(recovery_codes)}
  Approvals     approval password: {REVIEWER_PASSWORD}   (asked for at each decision, on either page)
''', flush=True)

if __name__ == '__main__':
    uvicorn.run(server.app, host='0.0.0.0' if args.lan else '127.0.0.1', port=args.port, log_level='warning')
