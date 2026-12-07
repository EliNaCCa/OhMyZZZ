"""This repository's own CN reader releases, with GitHub replaced: choose, verify, cache and fall back.

No network, no game and no exporter is started. Run: python scripts/cn_reader_release_smoke.py
"""
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import cn_reader, cn_reader_release as rel
from drive_disc_manager.maintenance import Deferred, exclusive


def contents(version, exe=None):
    files = {rel.EXE: exe or b'MZ' + version.encode() * 100, 'LICENSE.txt': b'AGPL-3.0-only',
             'THIRD_PARTY_NOTICES.md': b'notices', 'SOURCE.txt': b'b5da8ffa51e02b5c71ee97fd282ecf7ebe4c4de6'}
    files[rel.MANIFEST] = json.dumps(dict(version=version, files={n: hashlib.sha256(d).hexdigest() for n, d in files.items()})).encode()
    return files


def package(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class GitHub:
    """Serves a release list and its archives; records every URL asked for."""

    def __init__(self):
        self.releases, self.bodies, self.calls = [], {}, []

    def publish(self, version, payload, *, digest=None, url=None, **flags):
        asset_url = url or rel.DOWNLOAD.format(version)
        self.bodies[asset_url] = payload
        asset = dict(name=rel.ASSET.format(version), browser_download_url=asset_url,
                     digest=digest if digest is not None else 'sha256:' + hashlib.sha256(payload).hexdigest())
        self.releases.append(dict(dict(draft=False, prerelease=False), tag_name=rel.TAG + version, assets=[asset], **flags))

    def fetch(self, url, maximum):
        self.calls.append(url)
        body = json.dumps(self.releases).encode() if url == rel.RELEASES else self.bodies[url]
        assert len(body) <= maximum, url
        return body


def refresh(root, hub, *, running=(), wait=rel.LOCK_WAIT):
    hub.calls.clear()
    with patch.object(rel, 'fetch', hub.fetch), patch.object(cn_reader, 'running', lambda: list(running)):
        return rel.refresh(root, wait=wait)


def refused(root, hub, words, **kw):
    try:
        refresh(root, hub, **kw)
    except (ValueError, Deferred) as exc:
        assert words in str(exc), exc
        return exc
    raise AssertionError('accepted: ' + words)


no_download = patch.object(cn_reader, 'fetch', side_effect=AssertionError('the pinned upstream was downloaded'))

with TemporaryDirectory() as tmp:
    root = Path(tmp)/'plugin_data'/'drive_disc_manager'/'_reader'
    hub = GitHub()
    assert rel.RELEASES == 'https://api.github.com/repos/EliNaCCa/OhMyZZZ-Scanner/releases?per_page=100'

    # Nothing published yet: the pinned upstream stays, and nothing is downloaded.
    hub.publish('9.9.9', package(contents('9.9.9')), draft=True)
    hub.publish('9.9.8', package(contents('9.9.8')), prerelease=True)
    hub.releases.append(dict(tag_name='manager-v5.0.0', draft=False, prerelease=False, assets=[]))
    assert '还没有发布' in refresh(root, hub), 'drafts, prereleases or manager releases were taken'
    assert hub.calls == [rel.RELEASES], hub.calls
    assert rel.installed(root) is None and rel.status(root)['source'] == 'upstream'
    assert rel.status(root)['version'] == cn_reader.VERSION and rel.status(root)['checked']
    print('PASS  no cn-reader release: the pinned upstream stays; drafts, prereleases and manager releases ignored')

    # Each tampered or malformed release is refused before anything is installed.
    bad = {}
    bad['1.0.0'] = (package(contents('1.0.0')), dict(digest='sha256:' + '0'*64), '下载不完整')
    bad['1.0.1'] = (package(contents('1.0.1')), dict(digest=''), '没有公布 SHA-256')
    old_url = 'https://github.com/EliNaCCa/OhMyZZZ/releases/download/cn-reader-v1.0.2/' + rel.ASSET.format('1.0.2')
    bad['1.0.2'] = (package(contents('1.0.2')), dict(url=old_url), '缺少正式安装包')
    bad['1.0.3'] = (package(dict(contents('1.0.3'), extra=b'x')), {}, '文件不符')
    bad['1.0.4'] = (package({k: v for k, v in contents('1.0.4').items() if k != 'SOURCE.txt'}), {}, '文件不符')
    bad['1.0.5'] = (package({'top/' + k: v for k, v in contents('1.0.5').items()}), {}, '文件不符')
    bad['1.0.6'] = (package(dict(contents('1.0.6'), **{rel.EXE: b'MZ swapped'})), {}, '与其清单不符')
    bad['1.0.7'] = (package(dict(contents('1.0.7'), **{rel.MANIFEST: contents('1.0.6')[rel.MANIFEST]})), {}, '与其清单不符')
    bad['1.0.8'] = (b'not a zip', {}, '已损坏')
    for version, (payload, options, words) in bad.items():
        hub = GitHub()
        hub.publish(version, payload, **options)
        refused(root, hub, words)
        assert not (root/rel.MANAGED/version).exists() and rel.installed(root) is None, version
    assert rel.status(root)['error'] == '国服读取器安装包已损坏', rel.status(root)
    with patch.object(rel, 'MAX_ENTRY', 50):
        hub = GitHub()
        hub.publish('1.0.9', package(contents('1.0.9')))
        refused(root, hub, '大小异常')
    print('PASS  wrong digest, missing digest, foreign URL, extra/missing/nested entries, manifest mismatch, corrupt and oversized archives refused')

    # A good release installs into its own folder; the next login runs it with no network at all.
    hub = GitHub()
    hub.publish('1.0.0', package(contents('1.0.0')))
    assert refresh(root, hub) == '国服读取器已更新 · {} → 1.0.0'.format(cn_reader.VERSION)
    assert hub.calls == [rel.RELEASES, rel.DOWNLOAD.format('1.0.0')], hub.calls
    exe = root/rel.MANAGED/'1.0.0'/rel.EXE
    with no_download, patch.object(rel, 'fetch', side_effect=AssertionError('a login asked GitHub')):
        assert cn_reader.executable(root) == exe and exe.read_bytes() == contents('1.0.0')[rel.EXE]
    assert sorted(p.name for p in exe.parent.iterdir()) == sorted(rel.ENTRIES)
    assert rel.status(root) == dict(version='1.0.0', source='managed', checked=rel.status(root)['checked'], error='')
    unexpected = exe.parent/'unexpected.dll'
    unexpected.write_bytes(b'extra file')
    assert rel.installed(root) is None
    unexpected.unlink()
    assert '已是最新 · 1.0.0' in refresh(root, hub) and hub.calls == [rel.RELEASES], hub.calls
    print('PASS  a verified release installs into its versioned folder; logins use it without asking GitHub')

    # The arguments and the start contract are unchanged by where the exporter lives.
    account = root.parent/'1'
    _, args = cn_reader.arguments(account, exe)
    assert args[0] == str(exe) and args[1:3] == [cn_reader.CAPTURE_ROOT, str(account/'cn-captures')], args
    assert args[-1] == '--force' and cn_reader.CALCULATOR_OUTPUT in args and '--output' in args, args
    try:
        with no_download, patch.object(cn_reader, 'running', list):
            cn_reader.start(account, lambda: False)
    except ValueError as exc:
        assert 'v1.0.0' in str(exc) and cn_reader.CLIENT_BUILD in str(exc), exc
    else:
        raise AssertionError('a non-CN client was accepted')
    print('PASS  the exporter arguments and the CN client check are kept for a managed release')

    # A newer one is installed while an exporter runs: refused, nothing changes.
    hub.publish('1.1.0', package(contents('1.1.0')))
    refused(root, hub, '正在运行', running=[(4242, '1')])
    assert rel.status(root)['version'] == '1.0.0' and not (root/rel.MANAGED/'1.1.0').exists()
    # A login arming the reader holds the lock: the refresh waits a bounded time, then gives up.
    with exclusive(root.parent/'_maintenance'):
        refused(root, hub, '正在运行', wait=0.6)
    assert rel.status(root)['version'] == '1.0.0'
    assert '1.0.0 → 1.1.0' in refresh(root, hub)
    assert rel.installed(root) == root/rel.MANAGED/'1.1.0'/rel.EXE
    print('PASS  no install while an exporter runs or a login holds the lock; then 1.0.0 → 1.1.0')

    # GitHub now lists only an older release (the newer one withdrawn or rolled back): no downgrade.
    hub = GitHub()
    hub.publish('1.0.0', package(contents('1.0.0')))
    assert '已是最新 · 1.1.0' in refresh(root, hub) and hub.calls == [rel.RELEASES], hub.calls
    print('PASS  an older published release never replaces a newer installed one')

    # A changed file of the selected release: the login falls back to the earlier kept release, then upstream.
    newest = root/rel.MANAGED/'1.1.0'/rel.EXE
    newest.write_bytes(b'MZ changed')
    assert rel.installed(root) == root/rel.MANAGED/'1.0.0'/rel.EXE and rel.status(root)['version'] == '1.0.0'
    (root/rel.MANAGED/'1.0.0'/'LICENSE.txt').write_bytes(b'changed')
    assert rel.installed(root) is None and rel.status(root)['source'] == 'upstream'
    # A record edited to point at a version never installed counts as none.
    record = json.loads((root/rel.RECORD).read_text('utf-8'))
    (root/rel.RECORD).write_text(json.dumps(dict(record, selected='2.0.0')), 'utf-8')
    assert rel.installed(root) is None
    (root/rel.RECORD).write_text(json.dumps(record), 'utf-8')
    # The next refresh repairs the damaged selected release from GitHub.
    hub = GitHub()
    hub.publish('1.1.0', package(contents('1.1.0')))
    assert refresh(root, hub) == '国服读取器已重新安装 · 1.1.0'
    assert rel.installed(root) == newest and newest.read_bytes() == contents('1.1.0')[rel.EXE]
    print('PASS  a changed release falls back to the earlier kept one, then to upstream; a refresh repairs it')

    # Only the newest release and the one before it are kept.
    hub.publish('1.2.0', package(contents('1.2.0')))
    assert '1.1.0 → 1.2.0' in refresh(root, hub)
    assert (root/rel.MANAGED/'1.0.0').exists(), 'a locally changed old directory must be preserved'
    assert sorted(json.loads((root/rel.RECORD).read_text('utf-8'))['installed']) == ['1.1.0', '1.2.0']
    print('PASS  the newest release and the previous one are selected, and a changed old directory is preserved')

    # A network failure keeps the selection and is reported.
    def offline(url, maximum):
        raise OSError('offline')
    with patch.object(rel, 'fetch', offline):
        try:
            rel.refresh(root)
        except OSError:
            pass
        else:
            raise AssertionError('a network failure passed silently')
    assert rel.status(root) == dict(version='1.2.0', source='managed', checked=rel.status(root)['checked'], error='offline')
    print('PASS  a network failure keeps the installed release and is shown in the status')
