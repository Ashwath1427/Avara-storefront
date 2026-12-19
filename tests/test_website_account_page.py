"""Signed-in Account page: a normal checkbox beside its words, and a Sign out that really ends the session."""
import json
import time
import urllib.error
import urllib.request

import pytest
from test_website_scroll_regression import _browser, site  # noqa: F401  (site is a fixture)

PASSWORD = 'test-password-123'
JOIN = """(async()=>{const h={'Content-Type':'application/json'};
for(const who of ['first','second']){const b={name:who+' person with a fairly long name',email:who+'@example.test',password:'%s'};
 await fetch('/api/account',{method:'POST',headers:h,body:JSON.stringify(b)});}
return (await fetch('/api/login',{method:'POST',headers:h,body:JSON.stringify({email:'first@example.test',password:'%s'})})).status})()""" % (PASSWORD, PASSWORD)
LAYOUT = """JSON.stringify((()=>{const l=document.getElementById('marketing-pref');l.hidden=false;
const r=e=>e.getBoundingClientRect(),b=r(l.querySelector('input')),t=r(l.querySelector('span')),n=r(document.getElementById('signed-in')),o=r(document.getElementById('sign-out'));
return {w:b.width,h:b.height,gap:t.left-b.right,top:Math.abs(t.top-b.top),button:o.width>0&&o.height>=40,
 beside:o.left>=n.right-1||Math.abs(o.top-n.bottom)<40,wide:document.documentElement.scrollWidth}})())"""


def _me(url, cookie):
    try:
        urllib.request.urlopen(urllib.request.Request(url + '/api/session', headers={'Cookie': cookie}), timeout=20)
        return 200
    except urllib.error.HTTPError as error:
        return error.code


@pytest.mark.parametrize('width', [1280, 375])
def test_checkbox_layout_and_sign_out_then_another_account(site, width):
    def run(call, ev):
        def promise(js):
            return call('Runtime.evaluate', expression=js, awaitPromise=True, returnByValue=True)['result'].get('value')

        def wait(js):
            for _ in range(60):
                if ev(js):
                    return True
                time.sleep(.25)
            return False

        assert promise(JOIN) == 200
        call('Page.navigate', url=site + '/account.html')
        assert wait("!document.getElementById('signed-in-row')?.hidden && document.getElementById('signed-in').textContent.includes('first')")
        time.sleep(1.5)
        seen = json.loads(ev(LAYOUT))
        assert 16 <= seen['w'] <= 20 and 16 <= seen['h'] <= 20, seen
        assert 4 <= seen['gap'] <= 20 and seen['top'] <= 6, 'the words must start beside the box'
        assert seen['button'] and seen['beside'] and seen['wide'] <= width, seen
        # ticking and unticking
        assert ev("const c=document.getElementById('marketing-toggle');c.onchange=null;const a=c.checked;c.click();const x=c.checked;c.click();!a&&x&&!c.checked")

        old = '; '.join(f"{c['name']}={c['value']}" for c in call('Network.getCookies', urls=[site])['cookies'])
        assert _me(site, old) == 200
        ev("document.getElementById('sign-out').click()")
        assert wait("document.getElementById('account-panel')?.hidden===false && document.getElementById('signed-in-row').hidden")
        assert _me(site, old) == 401, 'the old session must stop working on the server'
        assert ev("!document.body.innerText.includes('first person')")

        ev("document.getElementById('email').value='second@example.test';document.getElementById('password').value='%s';"
           "document.getElementById('auth-submit').click()" % PASSWORD)
        assert wait("document.getElementById('signed-in').textContent.includes('second')")

    _browser(site + '/account.html', width, 800, run)
