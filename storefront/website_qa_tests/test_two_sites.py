"""The Microsoft Store switch and the two official addresses."""
import re
from pathlib import Path

import pytest
from storefront import server

STORE = Path(server.__file__).resolve().parent


@pytest.mark.parametrize('value', ['', 'on', 'https://example.com/detail/9ABCDEFGHIJK', 'http://apps.microsoft.com/detail/9ABCDEFGHIJK',
                                   'https://apps.microsoft.com/detail/', 'https://apps.microsoft.com/detail/9ABCDEFGHIJK"><script>',
                                   'https://apps.microsoft.com.evil.example/detail/9ABCDEFGHIJK'])
def test_store_button_is_off_without_a_real_listing(monkeypatch, value):
    monkeypatch.setenv('AVARA_MS_STORE_URL', value)
    assert server.store_listing() == ''


def test_store_link_is_only_for_windows(monkeypatch):
    from starlette.responses import Response
    monkeypatch.delenv('AVARA_MS_STORE_URL', raising=False)
    before = server.public_download_status(Response())
    monkeypatch.setenv('AVARA_MS_STORE_URL', 'https://apps.microsoft.com/detail/000MADEUP000')
    after = server.public_download_status(Response())
    assert after['platforms']['windows'].pop('store') == 'https://apps.microsoft.com/detail/000MADEUP000'
    assert after == before  # Mac and the EXE stay exactly as they are


WINDOWS, MAC = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140', 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605'
LISTING = 'https://apps.microsoft.com/detail/000MADEUP000'


@pytest.fixture
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(server, 'DATABASE_URL', '')
    monkeypatch.setattr(server, 'DB_PATH', str(tmp_path / 'x.sqlite'))
    monkeypatch.delenv('AVARA_MS_STORE_URL', raising=False)
    return TestClient(server.app, follow_redirects=False)


def where(client, path, agent):
    return client.get(path, headers={'User-Agent': agent}).headers['location']


def test_store_first_for_windows_without_sign_in(client, monkeypatch):
    signin = '/account.html?next=download-page'
    paths = ('/download', '/download?platform=windows', '/download?platform=mac', '/download-page.html', '/download/windows')
    off = {(p, a): where(client, p, a) for p in paths for a in (WINDOWS, MAC)}
    assert all(target.startswith(signin) for target in off.values())
    assert 'data-windows-store' not in client.get('/classic').text.split('<main')[0]
    monkeypatch.setenv('AVARA_MS_STORE_URL', LISTING)
    on = {key: where(client, *key) for key in off}
    changed = {key for key in on if on[key] != off[key]}
    assert changed == {('/download', WINDOWS), ('/download?platform=windows', WINDOWS), ('/download?platform=windows', MAC)}
    assert {on[key] for key in changed} == {LISTING}
    assert 'data-windows-store' in client.get('/classic').text


def test_every_page_has_one_headline(client):
    for path in ('/', '/classic', '/about', '/account.html', '/early-access.html', '/download-page.html', '/setup.html', '/changelog.html', '/reviews.html'):
        page = client.get(path).text if path != '/download-page.html' else server._public_storefront_page('download-page')
        assert page.count('<h1') == 1, path


def test_every_download_button_uses_the_one_address_the_store_switch_controls():
    allowed = {'/download', '/download?platform=windows', '/download?platform=mac', '/download/windows', '/download/mac', '/download-page.html'}
    for page in STORE.glob('*.html'):
        if page.name in ('owner.html', 'asp.html', 'phone.html', 'drive-picker.html'):
            continue
        links = set(re.findall(r'href="(/?#?download[^"]*|/#download[^"]*)"', page.read_text(encoding='utf-8')))
        assert links <= allowed, (page.name, links - allowed)


def test_both_official_addresses_are_named():
    for name in ('about.html', 'home.html'):
        page = (STORE / name).read_text(encoding='utf-8')
        assert '"sameAs"' in page and 'https://avara-ai.pages.dev/' in page
