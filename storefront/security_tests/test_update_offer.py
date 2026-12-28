"""Which installed AVARA is offered which in-app update. The release list here is made up, except in the last test."""
import copy

import pytest
from fastapi.testclient import TestClient
from storefront import server
from storefront.security_tests.test_release_signature import KEY, public, sign

OTHERS = ['1.3.3', '1.3.2', '1.3.0', '1.2.9', '1.2.8', '1.3.5', '1.3.6', '1.3.4.1', '1.3.4-rc2', '1.3.40', '01.3.4', '']


def entry(version, edition='customer', platform='windows'):
    return sign({'enabled': True, 'version': version, 'edition': edition, 'filename': f'AVARA-{version}-{platform}', 'size': 1, 'sha256': 'a' * 64,
                 'github': {'tag': f'v{version}', 'asset': f'AVARA-{version}-{platform}'}}, 'mac-arm64' if platform == 'mac' else platform)


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setattr(server, '_update_account', lambda *_: 1)  # signed in; sign-in itself is tested elsewhere
    monkeypatch.setattr(server, 'public_downloads_enabled', lambda: True)
    monkeypatch.setattr(server, 'RELEASE_KEYS', (*server.RELEASE_KEYS, public(KEY)))
    monkeypatch.setattr(server, 'rate_limit', lambda *_: None)
    monkeypatch.setattr(server, 'download_source', lambda: 'github')
    monkeypatch.setattr(server, 'github_asset_id', lambda release: release['github']['asset'])
    monkeypatch.setattr(server, 'github_download_link', lambda asset: ('redirect', 'https://example.test/' + asset))
    web = TestClient(server.app)

    def send(app_version, platform='windows', edition='customer', link=None):
        body = {'token': 'a' * 64, 'edition': edition, 'platform': platform, 'app_version': app_version}
        if link:
            return web.post('/api/v2/update/link', json={**body, 'version': link}).status_code
        answer = web.post('/api/v2/update/check', json=body).json()
        return answer.get('version') or answer['status']
    return send


@pytest.fixture
def hotfix(monkeypatch):
    """The release list as it will be: Windows 1.3.5, the Mac still 1.3.3."""
    monkeypatch.setattr(server, 'UNIVERSAL_RELEASE', {
        'version': '1.3.5', 'enabled': True, 'platforms': {'windows': entry('1.3.5'), 'mac-arm64': entry('1.3.3', platform='mac')},
        'test': {'enabled': True, 'platforms': {'windows': entry('1.3.5', 'test')}}})


def test_windows_134_is_offered_the_hotfix_and_can_fetch_it(ask, hotfix):
    assert ask('1.3.4') == '1.3.5' and ask('1.3.4', link='1.3.5') == 200


@pytest.mark.parametrize('version', OTHERS)
def test_no_other_windows_version_is_offered_the_hotfix(ask, hotfix, version):
    assert ask(version) == 'none' and ask(version, link='1.3.5') == 404


@pytest.mark.parametrize('version', ['1.3.4', *OTHERS])
def test_the_mac_and_the_private_test_channel_stay_as_they_are(ask, hotfix, version):
    assert ask(version, platform='mac-arm64') == '1.3.3' and ask(version, platform='mac-arm64', link='1.3.5') == 404
    assert ask(version, edition='test') == '1.3.5'  # AVARA Test never had a "from" rule


def test_a_hotfix_without_a_signature_or_switched_off_is_not_offered(ask, hotfix, monkeypatch):
    for change in ({'signature': ''}, {'enabled': False}):
        release = copy.deepcopy(server.UNIVERSAL_RELEASE)
        release['platforms']['windows'].update(change)
        with monkeypatch.context() as m:
            m.setattr(server, 'UNIVERSAL_RELEASE', release)
            assert ask('1.3.4') == 'none' and ask('1.3.4', link='1.3.5') == 404


def test_nothing_changes_while_the_hotfix_is_not_released(ask):
    """The real release list of this commit: both entries carry the exposed key's signature, so nothing is offered, and no 1.3.5 anywhere."""
    assert {ask(v) for v in ('1.2.9', '1.3.3', '1.3.4')} == {'none'} and ask('1.3.3', link='1.3.4') == 404 and ask('1.3.4', link='1.3.5') == 404
    assert ask('1.3.2', platform='mac-arm64') == 'none'
    assert '1.3.5' not in server.UNIVERSAL_MANIFEST_PATH.read_text(encoding='utf-8')
