"""No installer leaves the server unless the owner signed exactly that file (Dot, 27 December 2026). Throwaway key, made-up files, no internet."""
import base64
import copy
import io
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from storefront import server

KEY, STRANGER = (Ed25519PrivateKey.from_private_bytes(bytes([n]) * 32) for n in (1, 2))
BROWSER = {'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Firefox/140.0'}
PLATFORMS = {'windows': 'windows', 'mac': 'mac-arm64'}


def text(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def public(key):
    return text(key.public_key().public_bytes_raw())


def sign(entry, platform, key=KEY):
    fields = {name: entry[name] for name in ('edition', 'version', 'filename', 'size', 'sha256')}
    body = json.dumps({**fields, 'platform': platform, 'avara_release': 1}, sort_keys=True, separators=(',', ':')).encode()
    return {**entry, 'signature': text(key.sign(body))}


def entry(platform, version='1.3.6', edition='customer'):
    name = f"AVARA-{version}-{platform}.{'exe' if platform == 'windows' else 'dmg'}"
    return sign({'enabled': True, 'version': version, 'edition': edition, 'filename': name, 'size': 100, 'sha256': 'a' * 64,
                 'parts': [{'name': name + '.part01', 'size': 100, 'sha256': 'a' * 64}], 'github': {'tag': 'v' + version, 'asset': name}}, platform)


@pytest.fixture
def web(monkeypatch, tmp_path):
    release = {'version': '1.3.6', 'enabled': True, 'platforms': {key: entry(key) for key in PLATFORMS.values()},
               'test': {'enabled': True, 'platforms': {'windows': entry('windows', edition='test')}}}
    stored = {e['filename']: {'id': 7, 'name': e['filename'], 'size': e['size'], 'digest': 'sha256:' + e['sha256']} for e in release['platforms'].values()}
    monkeypatch.setattr(server, 'RELEASE_KEYS', (public(KEY),))
    monkeypatch.setattr(server, 'UNIVERSAL_RELEASE', release)
    monkeypatch.setattr(server, 'DATABASE_URL', '')
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'store.sqlite'))
    monkeypatch.setattr(server, 'session', lambda _request: (1, 'Made up', 'made-up@example.test'))
    monkeypatch.setattr(server, '_update_account', lambda *_: 1)
    monkeypatch.setattr(server, 'email_unconfirmed', lambda *_: False)
    monkeypatch.setattr(server, 'rate_limit', lambda *_: None)
    monkeypatch.setattr(server, 'send_setup_guide', lambda *_: None)
    monkeypatch.setattr(server, '_asset_cache', {})
    monkeypatch.setattr(server, '_parts_ready_cache', {})
    monkeypatch.setattr(server, 'github_download_link', lambda _id: ('redirect', 'https://files.example.test/installer'))
    for name, value in (('AVARA_PUBLIC_DOWNLOADS', 'true'), ('AVARA_DOWNLOAD_SOURCE', 'github'), ('AVARA_RELEASES_REPO', 'made/up'), ('AVARA_RELEASES_TOKEN', 'made-up')):
        monkeypatch.setenv(name, value)

    class GitHub:
        def open(self, _request, timeout=0):
            return io.BytesIO(json.dumps({'assets': list(stored.values())}).encode())
    monkeypatch.setattr(server, '_github_opener', GitHub())
    client = TestClient(server.app, base_url='https://testserver')
    client.release, client.stored = release, stored
    return client


def offered(web, name='windows'):
    """Every way to an installer: direct link, download list, home page card, app update and its link."""
    key, asked = PLATFORMS[name], {'token': 'a' * 64, 'edition': 'customer', 'platform': PLATFORMS[name], 'app_version': '1.3.5'}
    return {'direct': web.get(f'/download/{name}', headers=BROWSER, follow_redirects=False).status_code == 302,
            'list': web.get('/api/downloads').json()['platforms'][name]['available'],
            'card': (web.release['platforms'][key].get('sha256') or 'missing') in server._installer_cards().split('</article>')[list(PLATFORMS).index(name)],
            'update': web.post('/api/v2/update/check', json=asked).json()['status'] == 'ok',
            'link': web.post('/api/v2/update/link', json={**asked, 'version': '1.3.6'}).status_code == 200}


@pytest.mark.parametrize('name', PLATFORMS)
def test_a_signed_release_is_offered_everywhere(web, name):
    assert all(offered(web, name).values()), offered(web, name)


def forged(**changes):
    return lambda good: {**good, **changes}


BAD = {
    'no signature': lambda good: {k: v for k, v in good.items() if k != 'signature'},
    'empty signature': forged(signature=''), 'null signature': forged(signature=None), 'not base64': forged(signature='!!!'),
    'a list as signature': forged(signature=['x']), 'short signature': forged(signature='AAAA'), 'zeros': forged(signature=text(bytes(64))),
    'signed by a stranger': lambda good: sign(good, 'windows', STRANGER),
    'signature of the Mac file': lambda good: {**good, 'signature': entry('mac-arm64')['signature']},
    'the whole Mac entry': lambda _good: entry('mac-arm64'),
    'the test edition': lambda _good: entry('windows', edition='test'),
    'other version': forged(version='1.3.7'), 'other size': forged(size=101), 'size as text': forged(size='100'), 'size as fraction': forged(size=100.0),
    'other checksum': forged(sha256='b' * 64), 'other file name': forged(filename='other.exe', github={'tag': 'v1.3.6', 'asset': 'other.exe'}),
    'other edition name': forged(edition='owner'), 'no edition': lambda good: {k: v for k, v in good.items() if k != 'edition'},
    'other platform name': forged(platform='mac-arm64'), 'leads to another file': forged(github={'tag': 'v1.3.6', 'asset': 'other.exe'}),
    'no checksum': lambda good: {k: v for k, v in good.items() if k != 'sha256'},
}


@pytest.mark.parametrize('source', ['github', 'supabase'])
@pytest.mark.parametrize('case', BAD)
def test_a_forged_release_is_offered_nowhere(web, monkeypatch, case, source):
    monkeypatch.setenv('AVARA_DOWNLOAD_SOURCE', source)
    monkeypatch.setattr(server, 'storage_parts_ready', lambda _release: True)  # the files are there; only the entry is wrong
    web.stored['other.exe'] = {'id': 8, 'name': 'other.exe', 'size': 100, 'digest': 'sha256:' + 'a' * 64}
    web.release['platforms']['windows'] = BAD[case](copy.deepcopy(web.release['platforms']['windows']))
    assert not any(offered(web).values()), offered(web)
    if source == 'github':
        assert all(offered(web, 'mac').values())  # one bad entry does not take the other computer's download away


@pytest.mark.parametrize('digest', [None, '', 'sha256:' + 'b' * 64, 'md5:' + 'a' * 64])
def test_another_file_of_the_same_name_and_size_is_not_handed_out(web, digest):
    web.stored['AVARA-1.3.6-windows.exe']['digest'] = digest
    found = offered(web)
    assert not found['direct'] and not found['list'] and not found['link']


def test_nobody_gets_an_installer_when_there_is_no_key(web, monkeypatch):
    monkeypatch.setattr(server, 'RELEASE_KEYS', ())
    assert not any(offered(web).values()) and not any(offered(web, 'mac').values())


@pytest.mark.parametrize('name', PLATFORMS)
def test_an_older_order_leads_only_to_the_signed_download(web, name):
    with server.db() as con:
        for user in (1, 2):
            con.execute("INSERT INTO users(id,name,email,salt,password) VALUES (?,'Made up',?,x'00',x'00')", (user, f'made-up-{user}@example.test'))
        mine, pending, other = (con.execute("INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform) VALUES (?,'Pro','','1',1,?,?) RETURNING id",
                                            (user, status, name)).fetchone()[0] for user, status in ((1, 'approved'), (1, 'pending'), (2, 'approved')))

    def ask(order, **query):
        return web.get(f'/api/order/{order}/download', params=query, headers=BROWSER, follow_redirects=False)
    answer = ask(mine)
    assert (answer.status_code, answer.headers['location'], answer.headers['cache-control']) == (303, f'/download/{name}', 'no-store')
    assert ask(mine, platform=name).status_code == 303
    assert (ask(pending).status_code, ask(other).status_code, ask(999).status_code) == (403, 404, 404)
    assert ask(mine, platform='mac' if name == 'windows' else 'windows').status_code == 403
    if name == 'mac':
        assert ask(mine, architecture='x86_64').status_code == 400 and ask(mine, architecture='arm64').status_code == 303
    web.release['platforms'][PLATFORMS[name]]['signature'] = ''
    assert web.get(answer.headers['location'], headers=BROWSER, follow_redirects=False).status_code == 503


@pytest.mark.parametrize('source', ['github', 'supabase'])
def test_a_paused_mac_gets_nothing_on_any_way_even_with_a_good_signature(web, monkeypatch, source):
    monkeypatch.setenv('AVARA_DOWNLOAD_SOURCE', source)
    monkeypatch.setattr(server, 'storage_parts_ready', lambda _release: True)
    web.release['platforms']['mac-arm64'].update(enabled=False, message='The Mac is paused.')
    web.release['test']['platforms']['mac-arm64'] = {**entry('mac-arm64', edition='test'), 'enabled': False}
    assert not any(offered(web, 'mac').values()), offered(web, 'mac')
    assert web.get('/api/downloads').json()['platforms']['mac']['message'] == 'The Mac is paused.'
    if source == 'github':
        assert all(offered(web).values())  # Windows is not affected
    with server.db() as con:
        con.execute("INSERT INTO users(id,name,email,salt,password) VALUES (1,'Made up','made-up@example.test',x'00',x'00')")
        order = con.execute("INSERT INTO orders(user_id,plan,addon,terms_version,created,status,platform) VALUES (1,'Pro','','1',1,'approved','mac') RETURNING id").fetchone()[0]
    assert web.get(f'/api/order/{order}/download', headers=BROWSER).status_code == 503  # follows the order's link to its end
    asked = {'token': 'a' * 64, 'edition': 'test', 'platform': 'mac-arm64', 'app_version': '1.3.5'}
    assert web.post('/api/v2/update/check', json=asked).json()['status'] == 'none'
    assert web.post('/api/v2/update/link', json={**asked, 'version': '1.3.6'}).status_code == 404


@pytest.mark.parametrize('key', [KEY, STRANGER])
def test_the_test_channel_needs_a_safe_signature_too(web, key):
    web.release['test']['platforms']['windows'] = sign(entry('windows', edition='test'), 'windows', key)
    asked = {'token': 'a' * 64, 'edition': 'test', 'platform': 'windows', 'app_version': '1.3.5'}
    assert web.post('/api/v2/update/check', json=asked).json()['status'] == ('ok' if key is KEY else 'none')
    assert web.post('/api/v2/update/link', json={**asked, 'version': '1.3.6'}).status_code == (200 if key is KEY else 404)


# Real signatures of the first key, made before it was exposed. They are still valid for that key.
EXPOSED_KEY = 'c0teBj-kJVB3Dwgo6iXyDT9uZCPA6Tzow0nXMYZB_0g'
SIGNED_WITH_IT = {
    'windows': {'edition': 'customer', 'version': '1.3.4', 'filename': 'AVARA-1.3.4-windows-setup.exe', 'size': 163041454,
                'sha256': '962ca8db06a15d90afbf338be686f7fd9ff425da02d881945d1afc6af4c1e5d5',
                'signature': '3aoofnoyNsrvo7DO5_xvufNQTzzdV-sTZ10SF2llr8Sff7k5h5mCLHMYeVk5fvzJsEtQ6pGaAmBl_8en1hQsAQ'},
    'mac-arm64': {'edition': 'customer', 'version': '1.3.3', 'filename': 'AVARA-1.3.3-mac-arm64.dmg', 'size': 237765400,
                  'sha256': '6992bbb5d27c720516597f7a9ac751b545088c34366a4f8959501de16c2e6a3c',
                  'signature': 'IEIBObmAfJV0IvBJOU5Wf5PlECNOzqJ1flU4OoOGLzIL3IlJwuFBQu3bd0xI9itRjKf_i_sEpwtdZ2PgEKdJBw'},
}


@pytest.mark.parametrize('platform', SIGNED_WITH_IT)
def test_the_exposed_key_opens_nothing(platform, monkeypatch):
    assert EXPOSED_KEY not in server.RELEASE_KEYS
    assert not server.release_signed(SIGNED_WITH_IT[platform], platform)
    monkeypatch.setattr(server, 'RELEASE_KEYS', (EXPOSED_KEY,))
    assert server.release_signed(SIGNED_WITH_IT[platform], platform)  # only the key is the reason


def test_every_real_entry_is_signed_with_the_main_key_or_paused_with_a_message(web, monkeypatch):
    release = json.loads(server.UNIVERSAL_MANIFEST_PATH.read_text(encoding='utf-8'))
    monkeypatch.setattr(server, 'RELEASE_KEYS', ('J5oo_Ac3MeQIKExI4Xz61cs8aLJN9IRVIAeMN7bBPiM',))
    monkeypatch.setattr(server, 'UNIVERSAL_RELEASE', release)
    assert set(release['platforms']) == {'windows', 'mac-arm64'}
    for name, key in PLATFORMS.items():
        if not server.release_signed(release['platforms'][key], key):
            status = web.get('/api/downloads').json()['platforms'][name]
            assert not status['available'] and 'paused for a security check' in status['message']
            assert web.get(f'/download/{name}', headers=BROWSER, follow_redirects=False).status_code == 503
            for version in ('1.3.2', '1.3.3', '1.3.4'):
                asked = {'token': 'a' * 64, 'edition': 'customer', 'platform': key, 'app_version': version}
                assert web.post('/api/v2/update/check', json=asked).json() == {'status': 'none'}
                assert web.post('/api/v2/update/link', json={**asked, 'version': release['platforms'][key]['version']}).status_code == 404
