"""Which installed AVARA is offered which in-app update. The release list here is made up, except in the last test."""
import copy
import re

import pytest
from fastapi.testclient import TestClient
from storefront import server
from storefront.security_tests.test_release_signature import KEY, public, sign

# None of these may be offered 1.3.5: the old ones do not know the key it is signed with, the others are not older.
OTHERS = ['1.3.4', '1.3.3', '1.3.2', '1.3.0', '1.2.9', '1.2.8', '1.3.5', '1.3.6', '1.3.4.1', '1.3.4-rc2', '1.3.40', '01.3.4', '1.3', '0.9.9', '']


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


@pytest.mark.parametrize('newer', ['1.3.6', '1.4.0', '1.3.10', '2.0.0'])
def test_from_135_on_every_newer_version_is_offered_and_older_apps_get_nothing(ask, hotfix, newer):
    server.UNIVERSAL_RELEASE['platforms']['windows'], server.UNIVERSAL_RELEASE['test']['platforms']['windows'] = entry(newer), entry(newer, 'test')
    assert ask('1.3.5') == newer and ask('1.3.5', link=newer) == 200 and ask('1.3.5', edition='test') == newer
    for version in ('1.3.4', '1.3.3', '1.2.9', newer, '1.3.5-rc2', '1.3.5.1', '01.3.5', ''):
        assert ask(version) == ask(version, edition='test') == 'none' and ask(version, link=newer) == 404


@pytest.mark.parametrize('version', OTHERS)
def test_no_windows_version_is_offered_135_in_the_app(ask, hotfix, version):
    assert ask(version) == 'none' and ask(version, link='1.3.5') == 404


@pytest.mark.parametrize('version', OTHERS)
def test_the_mac_and_the_private_test_channel_stay_as_they_are(ask, hotfix, version):
    assert ask(version, platform='mac-arm64') == '1.3.3' and ask(version, platform='mac-arm64', link='1.3.5') == 404
    assert ask(version, edition='test') == 'none' and ask(version, edition='test', link='1.3.5') == 404  # AVARA Test follows the same rule


def test_a_hotfix_without_a_signature_or_switched_off_is_not_offered(ask, hotfix, monkeypatch):
    for change in ({'signature': ''}, {'enabled': False}):
        release = copy.deepcopy(server.UNIVERSAL_RELEASE)
        release['platforms']['windows'] = {**entry('1.3.6'), **change}
        with monkeypatch.context() as m:
            m.setattr(server, 'UNIVERSAL_RELEASE', release)
            assert ask('1.3.5') == 'none' and ask('1.3.5', link='1.3.6') == 404


def test_the_real_release_list_offers_135_on_the_website_only_and_only_when_signed(ask):
    """The release list of this commit. The owner adds the signature last; without it the app offers nothing."""
    windows, mac = (server.UNIVERSAL_RELEASE['platforms'][key] for key in ('windows', 'mac-arm64'))
    assert (windows['version'], mac['version']) == ('1.3.5', '1.3.3')
    assert sum(part['size'] for part in windows['parts']) == windows['size'] == 164432094
    assert windows['sha256'] == '88ecf87ed75a3bf4476f708832fd1dbf9a05a7aae6713f0e06d258faca4f93a6'
    assert ask('1.3.4') == ask('1.3.3') == ask('1.2.9') == ask('1.3.5') == 'none'
    offer = TestClient(server.app).get('/api/downloads').json()['platforms']['windows']
    assert offer['available'] is bool(windows['signature']) and (offer.get('version') == '1.3.5') is bool(windows['signature'])
    assert mac['enabled'] is False and 'paused' in mac['message']  # its app still trusts the exposed key: off until a corrected Mac build
    assert ask('1.3.2', platform='mac-arm64') == 'none' and ask('1.3.2', platform='mac-arm64', link='1.3.3') == 404


# Approved by the owner on 27 December 2026, wording by Dot. Every word counts.
DOWNGRADE = ('Important: signing out and downgrading. '
             'We recommend staying on AVARA 1.3.5. '
             'Do not install an older version while sign-out is incomplete. '
             'If sign-out is interrupted or your computer is offline, keep 1.3.5 installed, reconnect to the internet, close any programs holding AVARA files, and restart AVARA to finish signing out. '
             'Confirm that your name and email are no longer displayed. '
             'An older version may temporarily display cached account details if installed before cleanup finishes, and may reintroduce previous privacy limitations. '
             'If the sign-out does not complete, contact avara.customersupport@gmail.com before downgrading. '
             'Your data and subscription are not deleted by signing out.')


def test_the_approved_downgrade_warning_is_shown_word_for_word():
    web = TestClient(server.app)
    pages = {path: web.get(path).text for path in ('/', '/setup.html', '/changelog.html', '/AVARA_SETUP_GUIDE.md')}
    pages['download page, signed in'] = server._public_storefront_page('download-page')
    seen = {path: ' '.join(re.sub(r'<[^>]+>|\*\*', '', text).split()) for path, text in pages.items()}
    notes = server.UNIVERSAL_RELEASE['platforms']['windows']['notes']
    seen['update notes in the app'] = ' '.join(notes)
    seen['update email'] = ' '.join(item for section in server.UNIVERSAL_RELEASE['email']['sections'] for item in section['items'])
    assert [place for place, text in seen.items() if text.count(DOWNGRADE) != 1] == []
    assert len(notes) <= 12 and max(map(len, notes)) <= 300  # AVARA shows no more


# 28 December 2026, asked for by the owner and Dot: 1.3.5 has no box for the email code, and its plan cards still list paused features.
FOR_NOW = ('Made your account inside AVARA for Windows? Confirm your email on the website. '
           'We email you a 6-digit code, but the app does not show a box for it yet. '
           'Open Account on the AVARA website, sign in with the same email and password, enter the code and choose Confirm email. '
           'The code works for 15 minutes; after that, choose Send a new code. Then return to AVARA and choose your plan again.',
           'Phone calls and Phone Remote are paused for now. '
           'The plan cards in AVARA still list phone calls and remote minutes, but you cannot use them at the moment.')
BEFORE_YOU_START = ('Before you start: if you create your account inside AVARA for Windows, confirm your email on the website under Account. '
                    'Phone calls and Phone Remote are paused for now. Read the setup guide.')


def test_the_guides_explain_the_missing_code_box_and_the_paused_phone_features():
    web = TestClient(server.app)
    plain = lambda text: ' '.join(re.sub(r'<[^>]+>|\*\*', '', text).split())  # noqa: E731
    for path in ('/setup.html', '/changelog.html', '/AVARA_SETUP_GUIDE.md'):
        assert [plain(web.get(path).text).count(text) for text in FOR_NOW] == [1, 1], path
    assert plain(server._public_storefront_page('download-page')).count(BEFORE_YOU_START) == 1
    assert int(server.new_confirm_code.__code__.co_consts.count(900)) == 1  # the 15 minutes in the text


@pytest.mark.parametrize('page', ['changelog.html', 'home.html', 'index.html', 'setup.html', 'AVARA_SETUP_GUIDE.md'])
def test_every_page_says_that_134_needs_one_install_by_hand(page):
    text = ' '.join((server.UNIVERSAL_MANIFEST_PATH.parent / page).read_text(encoding='utf-8').split()).replace('’', "'")
    assert 'security update' in text and 'one manual update' in text and '1.3.4 or earlier' in text and "may say “You're up to date”" in text
    assert 'Do not uninstall the old version first' in text and 'your account, plan and data stay' in text
    assert '#update' in text if page in ('home.html', 'index.html') else '“Windows protected your PC”' in text and 'not a Microsoft publisher signature' in text and 'Never turn off Windows security' in text and 'retired update key' in text
    assert 'offers this update inside the app' not in text and 'offers 1.3.5 inside the app' not in text and 'in-app update notice' not in text
