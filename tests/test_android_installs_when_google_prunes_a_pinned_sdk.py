# SPDX-License-Identifier: AGPL-3.0-or-later
"""Google prunes old emulator and platform-tools revisions from its catalogue.

The owner, 2026-12-04, after accepting the SDK licence on Cybertooth: every
phone choice answered 503 because *"Google's catalogue does not offer emulator
37.2.13 for linux-x64 (it offers 37.3.10, 37.4.2)"*, and the service retried
the same pin every five minutes forever. The pin stays the preferred revision;
when Google no longer offers it, the newest **stable** revision in the same
major line is installed instead, checked against the size and SHA-1 in Google's
own catalogue, said in the log, recorded on the host, and kept until a new pin.
"""
import hashlib
import json

import pytest
from test_android_host_bootstrap import Repo, emulator_zip, tools_zip  # noqa: E402

from workstation.native_android import bootstrap as B

PIN = B.load_pins()['emulator']['revision']
MAJOR = PIN.split('.')[0]
GONE = f'{MAJOR}.1.0'  # stands for a pin Google pruned
STABLE, CANARY, NEXT_MAJOR = f'{MAJOR}.3.10', f'{MAJOR}.4.2', f'{int(MAJOR) + 1}.0.1'


def pruned(*, stable=True, platform_tools=None, licences=None):
    """The catalogue as Google served it on 2026-12-04: the pin gone, a stable
    and a canary revision of the same major, and a newer major."""
    archives = {('emulator', CANARY): {('linux', 'x64'): emulator_zip(marker=b'canary')},
                ('emulator', NEXT_MAJOR): {('linux', 'x64'): emulator_zip(marker=b'next')},
                ('platform-tools', platform_tools or '37.0.1'): {('linux', None): tools_zip()}}
    if stable:
        archives[('emulator', STABLE)] = {('linux', 'x64'): emulator_zip(marker=b'stable'),
                                          ('macosx', 'aarch64'): emulator_zip(marker=b'stable')}
    return Repo(archives=archives, channels={('emulator', CANARY): 'channel-3',
                                             ('emulator', STABLE): 'channel-0',
                                             ('emulator', NEXT_MAJOR): 'channel-0'},
                licences=licences)


@pytest.fixture
def said(monkeypatch):
    lines = []
    monkeypatch.setattr(B, 'say', lines.append)
    return lines


def pin(monkeypatch, **revisions):
    pins = json.loads(B.PINS.read_text())
    for name, revision in revisions.items():
        pins[name.replace('_', '-')]['revision'] = revision
    monkeypatch.setattr(B, 'load_pins', lambda: pins)
    return pins


@pytest.fixture
def layout(tmp_path):
    return B.Layout(tmp_path / 'state', tmp_path / 'sdk')


def test_a_pruned_pin_installs_the_newest_stable_revision_of_its_major(monkeypatch, layout, said):
    repo = pruned()
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, emulator=GONE)
    assert B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    url = B.REPOSITORY + f'emulator-linux-x64-{STABLE}.zip'
    assert repo.downloads() == [url]  # not the canary, not the next major
    assert (layout.sdk / 'emulator' / 'emulator').read_bytes().endswith(b'stable')
    assert any(f'no longer offers emulator {GONE}' in line and STABLE in line for line in said)
    recorded = json.loads(layout.pins.read_text())['emulator']['linux-x64']
    assert recorded['revision'] == STABLE and recorded['pinned'] == GONE
    assert recorded['sha1'] == hashlib.sha1(repo.files[url]).hexdigest()
    assert B.installed_revision(layout.sdk, 'emulator') == (STABLE, True)


def test_the_successor_stays_installed_until_the_pin_moves(monkeypatch, layout, said):
    repo = pruned()
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pins = pin(monkeypatch, emulator=GONE)
    B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    repo.calls.clear()
    assert B.target_revision(layout, 'emulator', ('linux', 'x64')) == STABLE
    assert not B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert repo.calls == []  # no catalogue fetch, no download, on every later start
    pins['emulator']['revision'] = CANARY  # a maintainer pins a newer one on purpose
    assert B.target_revision(layout, 'emulator', ('linux', 'x64')) == CANARY
    assert B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert B.installed_revision(layout.sdk, 'emulator') == (CANARY, True)


def test_with_no_stable_successor_it_still_stops_and_says_what_google_offers(monkeypatch, layout, said):
    monkeypatch.setattr(B.urllib.request, 'urlopen', pruned(stable=False).urlopen)
    pin(monkeypatch, emulator=GONE)
    with pytest.raises(B.BootstrapError, match=rf'does not offer emulator {GONE} .*{CANARY}.*no stable {MAJOR}\.x'):
        B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert not (layout.sdk / 'emulator').exists()


def test_a_successor_is_still_checked_against_googles_catalogue(monkeypatch, layout, said):
    repo = pruned()
    url = B.REPOSITORY + f'emulator-linux-x64-{STABLE}.zip'
    repo.files[url] = emulator_zip(marker=b'tampered')
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, emulator=GONE)
    with pytest.raises(B.BootstrapError, match="Google's catalogue says|SHA-1"):
        B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert not (layout.sdk / 'emulator').exists()


def test_platform_tools_get_the_same_fallback(monkeypatch, layout, said):
    repo = pruned(platform_tools='37.1.5')
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, platform_tools='37.0.1')
    assert B.ensure_package(layout, 'platform-tools', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert B.installed_revision(layout.sdk, 'platform-tools') == ('37.1.5', True)


def test_a_mac_fetches_netsimd_from_the_same_release_as_its_emulator(monkeypatch, layout, said):
    repo = pruned()
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, emulator=GONE)
    host = ('macosx', 'aarch64')
    B.ensure_package(layout, 'emulator', host, B.Catalogue('arm64-v8a'))
    assert B.ensure_netsimd(layout, host, B.Catalogue('arm64-v8a'))
    assert repo.downloads()[-1] == B.REPOSITORY + f'emulator-linux-x64-{STABLE}.zip'
    assert layout.netsimd.read_bytes() == b'NETSIMstable'


def test_the_android_vm_service_needs_nothing_once_the_successor_is_in(monkeypatch, layout, said):
    """`service.install` decides what to download the way `ensure_package` does,
    so a host on the successor is not told it is missing Android every start."""
    from workstation.native_android import service
    repo = pruned()
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, emulator=GONE)
    B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    source = service.install.__code__.co_names
    assert 'target_revision' in source and 'load_pins' not in source


def test_a_successor_under_other_terms_is_never_installed(monkeypatch, layout, said):
    """The operator accepted the pin's licence at a terminal; a fallback that
    Google ships under other terms must not accept those for them, silently."""
    repo = pruned(licences={('emulator', STABLE): 'android-sdk-preview-license'})
    monkeypatch.setattr(B.urllib.request, 'urlopen', repo.urlopen)
    pin(monkeypatch, emulator=GONE)
    with pytest.raises(B.BootstrapError, match=f'no stable {MAJOR}.x after it'):
        B.ensure_package(layout, 'emulator', ('linux', 'x64'), B.Catalogue('x86_64'))
    assert repo.downloads() == []
    assert not (layout.sdk / 'emulator').exists()
