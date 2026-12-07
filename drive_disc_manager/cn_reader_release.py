"""Choose, verify and keep CN reader releases published by OhMyZZZ-Scanner (cn-reader-vX.Y.Z).

Only an explicit refresh asks GitHub; a login runs whatever was installed and verified before. A release is
installed only when the archive matches the SHA-256 GitHub publishes for it, holds exactly the expected files,
and every file matches the archive's own manifest. A newer installed release is never replaced by an older one.
"""
import hashlib
import io
import json
import re
import shutil
import time
from contextlib import ExitStack, contextmanager
from logging import getLogger
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from .maintenance import VERSION, Deferred, exclusive, fetch, validate_version, write


REPO = 'EliNaCCa/OhMyZZZ-Scanner'
TAG = 'cn-reader-v'
RELEASES = 'https://api.github.com/repos/{}/releases?per_page=100'.format(REPO)
ASSET = 'ohmyzzz-cn-reader-{}-windows-x86_64.zip'
DOWNLOAD = 'https://github.com/{}/releases/download/{}{{0}}/{}'.format(REPO, TAG, ASSET.format('{0}'))
EXE = 'zzz-drive-exporter.exe'
MANIFEST = 'manifest.json'
# The archive is flat and holds exactly these entries.
ENTRIES = (EXE, 'LICENSE.txt', 'THIRD_PARTY_NOTICES.md', 'SOURCE.txt', MANIFEST)
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_ENTRY = 32 * 1024 * 1024
MAX_UNPACKED = 48 * 1024 * 1024
MAX_METADATA = 4_000_000
# Releases stay under this folder, one folder per version, apart from the pinned upstream one.
MANAGED = 'managed'
RECORD = 'cn-reader-release.json'
# How long a refresh waits for a login that is arming the reader before giving up.
LOCK_WAIT = 10
HEX = re.compile('[0-9a-f]{64}')


def _record(root):
    """The saved selection. An unreadable or malformed record counts as none: the pinned reader still works."""
    path = Path(root)/RECORD
    try:
        record = json.loads(path.read_text('utf-8-sig'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        getLogger(__name__).warning('国服读取器版本记录无法读取 · %s', exc)
        return {}
    try:
        installed = record.get('installed', {})
        for version, files in installed.items():
            validate_version(version)
            if set(files) != set(ENTRIES) or not all(isinstance(h, str) and HEX.fullmatch(h) for h in files.values()):
                raise ValueError(version)
        if record.get('selected') is not None and record['selected'] not in installed:
            raise ValueError(record['selected'])
    except (AttributeError, TypeError, ValueError) as exc:
        getLogger(__name__).warning('国服读取器版本记录损坏 · %s', exc)
        return {}
    return record


def _intact(directory, files):
    if not directory.is_dir() or directory.is_symlink() or {path.name for path in directory.iterdir()} != set(files):
        return False
    for name, checksum in files.items():
        path = directory/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ENTRY or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            return False
    return True


def installed(root):
    """The verified exporter of the selected release, else of the newest earlier one kept. None when there is none."""
    root = Path(root)
    record = _record(root)
    selected = record.get('selected')
    if selected is None:
        return None
    ceiling = validate_version(selected)
    kept = sorted((v for v in record['installed'] if validate_version(v) <= ceiling), key=validate_version, reverse=True)
    for version in kept:
        if _intact(root/MANAGED/version, record['installed'][version]):
            return root/MANAGED/version/EXE
        getLogger(__name__).warning('国服读取器 %s 的文件已变化，改用更早的版本', version)
    return None


def status(root):
    """What the next login runs, with no network: dict(version, source, checked, error)."""
    from .cn_reader import VERSION as UPSTREAM
    record = _record(root)
    exe = installed(root)
    return dict(version=exe.parent.name if exe else UPSTREAM, source='managed' if exe else 'upstream',
                checked=record.get('checked'), error=record.get('error', ''))


def latest(releases):
    """The newest published cn-reader release, as (version, release), or None."""
    if not isinstance(releases, list):
        raise ValueError('GitHub 返回的发布列表格式不对')
    candidates = []
    for release in releases:
        if not isinstance(release, dict):
            raise ValueError('GitHub 返回的发布列表格式不对')
        match = re.fullmatch(re.escape(TAG)+'('+VERSION+')', str(release.get('tag_name', '')))
        if match and release.get('draft') is False and release.get('prerelease') is False:
            candidates.append((validate_version(match[1]), match[1], release))
    if not candidates:
        return None
    _, version, release = max(candidates, key=lambda entry: entry[0])
    return version, release


def download(version, release):
    """The release archive, checked against the SHA-256 GitHub publishes for it."""
    name = ASSET.format(version)
    url = DOWNLOAD.format(version)
    assets = [a for a in release.get('assets') or [] if isinstance(a, dict) and a.get('name') == name]
    if len(assets) != 1 or assets[0].get('browser_download_url') != url:
        raise ValueError('该国服读取器发布缺少正式安装包 · '+version)
    digest = str(assets[0].get('digest', ''))
    if not digest.startswith('sha256:') or not HEX.fullmatch(digest[7:]):
        raise ValueError('该国服读取器发布没有公布 SHA-256 · '+version)
    payload = fetch(url, MAX_ARCHIVE)
    if hashlib.sha256(payload).hexdigest() != digest[7:]:
        raise ValueError('国服读取器下载不完整或已被改动，请重试')
    return payload


def unpack(version, payload):
    """Every entry by name, once the layout, sizes and the manifest's hashes all check out."""
    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            infos = archive.infolist()
            if sorted(i.filename for i in infos) != sorted(ENTRIES):
                raise ValueError('国服读取器安装包的文件不符')
            if (any(i.flag_bits & 1 or i.file_size > MAX_ENTRY for i in infos)
                    or sum(i.file_size for i in infos) > MAX_UNPACKED):
                raise ValueError('国服读取器安装包大小异常')
            files = {}
            for info in infos:
                with archive.open(info) as entry:
                    data = entry.read(MAX_ENTRY+1)
                if len(data) != info.file_size:
                    raise ValueError('国服读取器安装包大小异常')
                files[info.filename] = data
    except BadZipFile as exc:
        raise ValueError('国服读取器安装包已损坏') from exc
    try:
        manifest = json.loads(files[MANIFEST])
        listed = manifest['files']
        valid = (set(manifest) == {'version', 'files'} and manifest['version'] == version
                 and set(listed) == set(ENTRIES) - {MANIFEST})
    except (ValueError, TypeError, KeyError):
        valid = False
    if not valid or any(hashlib.sha256(files[n]).hexdigest() != listed[n] for n in listed):
        raise ValueError('国服读取器安装包与其清单不符')
    return files


@contextmanager
def _locked(root, wait):
    """The lock a login holds while it arms the reader, waited for at most `wait` seconds."""
    deadline = time.monotonic() + wait
    while True:
        stack = ExitStack()
        try:
            stack.enter_context(exclusive(Path(root).parent/'_maintenance'))
            break
        except Deferred:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)
    with stack:
        yield


def _place(root, version, files):
    """Move the verified files into the versioned folder in one rename; an intact copy already there is kept."""
    dest = root/MANAGED/version
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    if _intact(dest, hashes):
        return hashes
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        staging = Path(tmp)/'new'
        staging.mkdir()
        for name, data in files.items():
            (staging/name).write_bytes(data)
        if not _intact(staging, hashes):
            raise ValueError('国服读取器写入后校验失败')
        old = Path(tmp)/'old'
        if dest.exists():
            dest.rename(old)
        try:
            staging.rename(dest)
        except OSError:
            if old.exists():
                old.rename(dest)
            raise
    return hashes


def refresh(root, *, wait=LOCK_WAIT):
    """Install the newest cn-reader release when it is newer than the installed one. Returns what happened.

    Blocks on the network: call it from a background thread, and only when the player asks for updates.
    A failure leaves the installed selection as it was.
    """
    from .cn_reader import VERSION as UPSTREAM
    root = Path(root)
    try:
        found = latest(json.loads(fetch(RELEASES, MAX_METADATA)))
        current = _record(root).get('selected')
        if found is None or (current is not None and validate_version(found[0]) < validate_version(current)):
            target = None
        else:
            version, release = found
            existing = _record(root).get('installed', {}).get(version)
            target = None if version == current and existing and _intact(root/MANAGED/version, existing) else version
            files = unpack(version, download(version, release)) if target else None
        with _locked(root, wait):
            from .cn_reader import running
            record = _record(root)
            selected = record.get('selected')
            if target and selected is not None and validate_version(target) < validate_version(selected):
                target = None  # Another refresh installed a newer one meanwhile.
            if target:
                if running():
                    raise Deferred('国服读取器正在运行，请等它结束后再更新')
                hashes = _place(root, target, files)
                # The new release and the newest earlier one kept stay; older ones are removed.
                earlier = [v for v in record.get('installed', {}) if validate_version(v) < validate_version(target)]
                kept = {v: record['installed'][v] for v in sorted(earlier, key=validate_version)[-1:]}
                kept[target] = hashes
                write(root/RECORD, dict(selected=target, installed=kept, checked=time.time(), error=''))
                for version in record.get('installed', {}).keys() - kept.keys():
                    folder = root/MANAGED/version
                    if _intact(folder, record['installed'][version]):
                        shutil.rmtree(folder, ignore_errors=True)
                if target == selected:
                    return '国服读取器已重新安装 · '+target
                return '国服读取器已更新 · {} → {}'.format(selected or UPSTREAM, target)
            write(root/RECORD, dict(record, checked=time.time(), error=''))
    except (ValueError, OSError) as exc:
        # Shown by status(); skipped when a login holds the lock, the failure itself is still raised.
        try:
            with _locked(root, wait):
                write(root/RECORD, dict(_record(root), checked=time.time(), error=str(exc) or type(exc).__name__))
        except Deferred:
            pass
        raise
    if found is None:
        return '仓库还没有发布独立的国服读取器，继续使用 '+UPSTREAM
    return '国服读取器已是最新 · '+status(root)['version']
