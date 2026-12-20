"""Walk through the Owner screens in a real browser on the throwaway preview (needs playwright).
First: python -u -m storefront.preview_pay --port 8795 > FOLDER/preview.txt   then: python storefront/owner_pwa_tests/e2e_owner_pwa.py FOLDER"""
import io
import re
import sys
from pathlib import Path

import qrcode
from PIL import Image
from playwright.sync_api import sync_playwright

out, base, bad = Path(sys.argv[1]), 'http://localhost:8795', []
log = lambda: (out / 'preview.txt').read_text(encoding='utf-8')
key = lambda label: re.search(label + r': (\S+)', log())[1]
(out / 'shots').mkdir(exist_ok=True)


def check(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail != '' and not ok else ''), flush=True)
    if not ok:
        bad.append(name)


# Elements that stick out sideways, touch targets that are too small, and buttons covered by something else.
LAYOUT = """() => {
  const W = document.documentElement.clientWidth, out = [], seen = n => { const r = n.getBoundingClientRect(); return r.width && r.height && getComputedStyle(n).visibility !== 'hidden'; };
  if (document.documentElement.scrollWidth > W + 1) out.push('page scrolls sideways');
  const main = document.querySelector('main'); if (main.scrollWidth > main.clientWidth + 1) out.push('main scrolls sideways');
  for (const n of document.querySelectorAll('main *, nav *, header *, dialog *')) { if (!seen(n) || n.closest('svg,.table-wrap,.nav')) continue; const r = n.getBoundingClientRect(); if (r.right > W + 1 || r.left < -1) out.push('sticks out: ' + n.tagName + '.' + n.className + ' ' + (n.textContent || '').slice(0, 30)); }
  for (const n of document.querySelectorAll('button, a.ap-btn, .ap-tick, input:not([type=checkbox]):not([type=radio]), select')) { if (!seen(n) || n.closest('.top,aside')) continue; const r = n.getBoundingClientRect(); if (r.height < 43.5) out.push('small target: ' + (n.textContent || n.id || n.type).slice(0, 30) + ' ' + Math.round(r.height)); }
  return [...new Set(out)].slice(0, 5); }"""


def look(page, name, full=False):
    page.evaluate('document.activeElement?.blur()')
    found = page.evaluate(LAYOUT)
    check('layout ' + name, not found, found)
    page.screenshot(path=str(out / 'shots' / (name.replace(' ', '_') + '.png')), full_page=full)


def watch(page, errors):
    page.on('pageerror', lambda e: errors.append('pageerror ' + str(e)))
    page.on('console', lambda m: errors.append(m.text) if m.type == 'error' and 'Failed to load resource' not in m.text else None)


def sign_in_phone(page):
    page.goto(base + '/owner/app/')
    page.fill('#owner-key', key('phone key'))
    page.get_by_role('button', name='Sign in with the key').click()
    page.wait_for_selector('.ap-stats')


def passkey(page):
    cdp = page.context.new_cdp_session(page)
    cdp.send('WebAuthn.enable')
    made = cdp.send('WebAuthn.addVirtualAuthenticator', {'options': {'protocol': 'ctap2', 'transport': 'internal', 'hasResidentKey': True,
                    'hasUserVerification': True, 'isUserVerified': True, 'automaticPresenceSimulation': True}})['authenticatorId']
    return lambda ok: cdp.send('WebAuthn.setUserVerified', {'authenticatorId': made, 'isUserVerified': ok})


def set_up(page, opener):
    opener.click()
    page.get_by_label('Your authorised email').fill('reviewer@example.test')
    page.get_by_role('button', name='Email me a code').click()
    page.get_by_label('Code from the email').wait_for()
    page.get_by_label('Code from the email').fill(re.findall(r'local setup code for \S+: (\w+)', log())[-1])
    page.get_by_role('button', name='Continue', exact=True).click()
    page.get_by_role('button', name=re.compile('^Turn on')).click()
    page.locator('dialog .ap-good', has_text='can now approve').wait_for()
    page.get_by_role('button', name='Close').click()


def tab(page, name):
    page.locator(f'#tabs [data-tab={name}]').click()


def tour(page, label):
    """Every phone screen once, for layout."""
    look(page, label + ' home')
    for name in ('payments', 'customers', 'activity', 'more'):
        tab(page, name)
        page.wait_for_selector('.ap-row, .ap-empty')
        look(page, f'{label} {name}')
    for name in ('Subscriptions', 'Orders', 'Payment history', 'Growth and usage', 'Support', 'Early Access', 'Archive'):
        tab(page, 'more')
        page.get_by_role('button', name=re.compile('^' + name)).click()
        page.locator('#view .ap-row, #view .ap-empty, #view .ap-card').first.wait_for()
        check(f'{label} title {name}', page.inner_text('#page-title') == name)
        look(page, f'{label} {name}')
        page.locator('#page-back').click()
        page.get_by_role('button', name='Sign out').wait_for()
    tab(page, 'customers')
    page.get_by_role('button', name=re.compile('Demo Trial, day 2')).click()
    page.get_by_role('button', name='Record cash payment').wait_for()
    look(page, label + ' customer')
    page.get_by_role('button', name='Record cash payment').click()
    page.get_by_text('Select subscription').wait_for()
    look(page, label + ' cash')


with sync_playwright() as p:
    chrome, errors = p.chromium.launch(), []
    iphone_ua = p.devices['iPhone 13']['user_agent']

    # ---- a small phone and Safari's engine: layout only, nothing is decided
    safari = p.webkit.launch()
    for label, engine, size, ua in (('safari', safari, (390, 844), iphone_ua), ('small', chrome, (320, 568), iphone_ua)):
        page = engine.new_context(viewport=dict(zip(('width', 'height'), size)), has_touch=True, is_mobile=True, device_scale_factor=2, user_agent=ua).new_page()
        watch(page, errors)
        page.goto(base + '/owner/app/')
        page.wait_for_selector('#login:not([hidden])')
        look(page, label + ' sign-in')
        sign_in_phone(page)
        tour(page, label)
        tab(page, 'home')
        page.get_by_role('button', name='Review payment', exact=True).click()
        page.get_by_label('Bank transaction reference').wait_for()
        look(page, label + ' review')
        page.context.close()
    safari.close()

    # ---- phone: review with a passkey, wrong amount, leaving the app
    ctx = chrome.new_context(viewport={'width': 412, 'height': 915}, has_touch=True, is_mobile=True, device_scale_factor=2, user_agent=p.devices['Pixel 7']['user_agent'])
    m = ctx.new_page()
    watch(m, errors)
    verified = passkey(m)
    sign_in_phone(m)
    stats = m.inner_text('.ap-stats')
    check('home shows the numbers', all(x in stats for x in ('Revenue', '₹150', 'Paying customers', 'Active subscriptions', 'Pending payments')), stats)
    tab(m, 'more')
    set_up(m, m.get_by_role('button', name=re.compile('^Set up')))
    m.get_by_role('button', name='Sign out').click()
    quick = m.get_by_role('button', name='Sign in with fingerprint or face')
    look(m, 'android sign-in')
    verified(False)
    quick.click()
    m.get_by_text('Nothing was confirmed').wait_for()
    check('no face, no sign-in', m.is_visible('#login') and not m.is_visible('#tabs'))
    verified(True)
    quick.click()
    m.wait_for_selector('.ap-stats')
    check('phone signs in without the key', m.is_visible('#tabs'))
    m.get_by_role('button', name='Review payment', exact=True).click()
    m.get_by_role('button', name='View payment screenshot').click()
    m.wait_for_selector('img.ap-shot')
    m.get_by_role('button', name='View payment screenshot').click()
    approve = m.get_by_role('button', name='Approve with fingerprint or face')
    approve.click()
    check('empty UTR refused', '12-digit UTR' in m.inner_text('#view .ap-problem'))
    m.get_by_label('Bank transaction reference').fill('222222222222')
    m.get_by_label('Actual amount received').fill('999')
    approve.click()
    check('bank box required', 'Tick the box' in m.locator('#view .ap-problem').last.inner_text())
    m.get_by_label('I verified the payment').check()
    approve.click()
    m.get_by_text('must be exactly').wait_for()
    check('wrong amount refused before any passkey', m.locator('dialog').count() == 0)
    look(m, 'android review')
    hide = "on=>{Object.defineProperty(document,'hidden',{configurable:true,get:()=>on});document.dispatchEvent(new Event('visibilitychange'))}"
    m.evaluate(hide, True)
    check('leaving the app clears the screen', m.locator('#view *').count() == 0 and m.is_visible('#privacy-cover') and not m.is_visible('#tabs'))
    m.evaluate(hide, False)
    m.get_by_role('button', name='Continue').click()
    m.get_by_label('Bank transaction reference').wait_for()
    check('coming back reopens the same payment', 'Demo Customer B' in m.inner_text('#view'))
    m.get_by_label('Bank transaction reference').fill('222222222222')
    m.get_by_label('Actual amount received').fill('₹1,000')
    m.get_by_label('I verified the payment').check()
    m.get_by_label('This is a test account').check()
    verified(False)
    m.get_by_role('button', name='Approve with fingerprint or face').click()
    m.locator('dialog').wait_for()
    m.get_by_role('button', name='Cancel').click()
    m.get_by_text('Nothing was changed').wait_for()
    check('no face, no approval', True)
    verified(True)
    m.get_by_role('button', name='Approve with fingerprint or face').click()
    m.get_by_role('heading', name='Payment approved').wait_for()
    look(m, 'android approved')
    m.get_by_role('button', name='View receipt').click()
    frame = m.frame_locator('iframe.ap-receipt')
    frame.get_by_text('NOT A REAL PAYMENT').first.wait_for()
    look(m, 'android receipt')
    m.get_by_role('button', name='Close').click()
    m.get_by_role('button', name='Done').click()
    m.get_by_text('Nothing is waiting').wait_for()
    check('test payment is not revenue', '₹150' in m.locator('.ap-stat').first.inner_text(), m.locator('.ap-stat').first.inner_text())

    # ---- phone: cash, while the customer is looking at their own page
    shopper = chrome.new_context().new_page()
    shopper.request.post(base + '/api/login', data={'email': 'customer5@example.test', 'password': 'synthetic-password'}, headers={'origin': base})
    shopper.goto(base + '/pay')
    shopper.wait_for_selector('#history')
    m.get_by_role('button', name='Record cash').click()
    confirm = m.get_by_role('button', name=re.compile('^Confirm with'))
    confirm.click()
    check('cash needs a customer', 'Select the customer' in m.locator('#view .ap-problem').inner_text())
    m.get_by_label('Select customer').fill('customer5@')
    m.get_by_role('button', name=re.compile('customer5@example.test')).click()
    confirm.click()
    check('cash needs a plan', 'Select the subscription' in m.locator('#view .ap-problem').inner_text())
    m.locator('.ap-plan', has_text='₹200').click()
    confirm.click()
    check('cash needs the tick', 'Tick the box' in m.locator('#view .ap-problem').inner_text())
    m.get_by_label('I have received the cash').check()
    look(m, 'android cash filled')
    confirm.click()
    m.get_by_role('heading', name='Cash payment recorded').wait_for()
    look(m, 'android cash done')
    m.get_by_role('button', name='View receipt').click()
    m.frame_locator('iframe.ap-receipt').get_by_text('Cash', exact=True).wait_for()
    m.get_by_role('button', name='Close').click()
    m.get_by_role('button', name='Done').click()
    m.locator('.ap-stat', has_text='₹350').first.wait_for()
    check('cash is in the revenue at once', True)
    shopper.locator('#history', has_text='Receipt').wait_for(timeout=20000)
    check('customer page updated by itself', 'Pro' in shopper.inner_text('#plans'))
    m.get_by_role('button', name='Record cash').click()
    m.get_by_label('Select customer').fill('customer5@')
    m.get_by_role('button', name=re.compile('customer5@example.test')).click()
    m.locator('.ap-plan', has_text='₹200').click()
    m.get_by_label('I have received the cash').check()
    confirm.click()
    m.get_by_role('heading', name='Already recorded today').wait_for()
    look(m, 'android cash repeat')
    m.get_by_role('button', name='Do not record again').click()
    m.go_back()
    m.wait_for_selector('.ap-stats')
    check('phone Back returns home', m.locator('.ap-stat', has_text='₹350').count() == 1)
    check('nothing kept on the phone', m.evaluate('localStorage.length+sessionStorage.length') == 0)

    # ---- desktop
    d = chrome.new_context(viewport={'width': 1366, 'height': 850}).new_page()
    watch(d, errors)
    d.goto(base + '/owner')
    d.fill('#key', key('owner key'))
    d.keyboard.press('Enter')
    d.wait_for_selector('.ap-stats')
    look(d, 'desktop home')
    nav = lambda name: d.locator('#nav').get_by_role('button', name=name, exact=True)
    check('desktop: four simple sections', d.locator('#nav .nav-item:visible').all_inner_texts() == ['Home', 'Payments', 'Customers', 'Activity'])
    nav('Payments').click()
    d.get_by_role('button', name='Approved', exact=True).click()
    d.locator('.ap-row', has_text='Demo Customer B').wait_for()
    look(d, 'desktop payments')
    d.locator('.ap-row', has_text='Demo Customer B').click()
    d.get_by_role('button', name='View receipt').wait_for()
    check('desktop: decided payment cannot be approved again', d.get_by_role('button', name=re.compile('^Approve')).count() == 0)
    look(d, 'desktop payment')
    d.get_by_role('button', name='Back', exact=True).click()
    d.locator('.ap-list').wait_for()
    nav('Customers').click()
    d.locator('.ap-row').first.wait_for()
    look(d, 'desktop customers')
    d.locator('#nav .nav-group', has_text='ADVANCED').click()
    for name in ('Plans', 'Orders', 'Support', 'Growth and usage', 'Payment ledger', 'Account directory', 'Devices', 'Usage', 'Early Access', 'Internal', 'Archive', 'Recycle bin', 'Activity'):
        nav(name).click()
        d.wait_for_function("n=>document.querySelector('#title').textContent===n&&!/^Loading/.test(document.querySelector('#content').innerText)&&document.querySelector('#freshness').textContent", arg=name)
        check('desktop section ' + name, d.inner_text('#notice') == '', d.inner_text('#notice'))
    nav('Plans').click()
    d.locator('tr[data-clickable]').first.click()
    check('desktop: change plan still there', 'Manage this subscription' in d.locator('.drawer').inner_text())
    d.keyboard.press('Escape')
    nav('Settings').click()
    for link, want in (('upi://pay?pa=avara.test@examplebank&pn=AVARA%20Test', None), ('https://example.test', 'not a UPI payment QR')):
        f = io.BytesIO()
        qrcode.make(link, box_size=8).save(f, 'PNG')
        d.get_by_label('Choose the QR picture').set_input_files({'name': 'qr.png', 'mimeType': 'image/png', 'buffer': f.getvalue()})
        if want:
            d.get_by_text(want).wait_for()
            check('desktop: wrong QR refused', d.locator('img.ap-qr').count() == 0)
        else:
            d.wait_for_selector('img.ap-qr')
            check('desktop: QR recipient shown', 'avara.test@examplebank' in d.inner_text('#content') and d.get_by_label('Name customers see').input_value() == 'AVARA Test')
            look(d, 'desktop settings')
    verify = passkey(d)
    set_up(d, d.get_by_role('button', name='Set up this device'))
    d.get_by_role('button', name='Remove access').wait_for()
    f = io.BytesIO()
    qrcode.make('upi://pay?pa=avara.test@examplebank&pn=AVARA%20Test', box_size=8).save(f, 'PNG')
    d.get_by_label('Choose the QR picture').set_input_files({'name': 'qr.png', 'mimeType': 'image/png', 'buffer': f.getvalue()})
    d.get_by_label('This is my UPI ID').check()
    d.get_by_role('button', name='Save QR').click()
    d.get_by_text('Saved').wait_for()
    check('desktop: QR saved with the passkey', 'avara.test@examplebank' in d.inner_text('#content'))
    d.locator('#logout').click()
    d.get_by_role('button', name=re.compile('^Sign in with (?!the key)')).wait_for()
    look(d, 'desktop sign-in') if d.locator('main:visible').count() else d.screenshot(path=str(out / 'shots' / 'desktop_sign-in.png'))
    d.get_by_role('button', name=re.compile('^Sign in with (?!the key)')).click()
    d.wait_for_selector('.ap-stats')
    check('desktop signs in without the key', d.is_visible('#app') and not d.is_visible('#login'))
    nav('Home').click()
    d.get_by_role('button', name='Record cash', exact=True).click()
    d.get_by_label('Select customer').fill('customer9@')
    d.get_by_role('button', name=re.compile('customer9@example.test')).click()
    d.locator('.ap-plan', has_text='₹150').click()
    d.get_by_label('I have received the cash').check()
    look(d, 'desktop cash')
    d.get_by_role('button', name=re.compile('^Confirm with')).click()
    d.get_by_role('heading', name='Cash payment recorded').wait_for()
    check('desktop: cash recorded', True)
    d.get_by_role('button', name='Done').click()
    d.set_viewport_size({'width': 820, 'height': 1000})
    d.wait_for_selector('.ap-stats')
    look(d, 'desktop narrow')

    # ---- an ended session leaves nothing on screen
    ctx.clear_cookies()
    tab(m, 'customers')
    m.wait_for_selector('#login:not([hidden])')
    check('ended session goes back to sign-in', m.locator('#view *').count() == 0 and not m.is_visible('#tabs'))
    check('no script errors', not errors, errors[:4])
    chrome.close()
print(len(bad), 'failures', bad)
