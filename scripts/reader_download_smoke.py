"""The reader downloads, with the network replaced: download, hash check, extraction and install run for real.

The smokes that drive the settings page replace the whole install step, so the download itself was never run
by a test. On OneDragon's embedded Python a plain urlopen fails the TLS certificate check against GitHub,
which is how both reader downloads were first written. No network and no game window are used.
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
from drive_disc_manager import cn_reader, maintenance, reader_install


def package(prefix, files):
    """A release archive: the files under `prefix/`, or at the top level when there is no prefix."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(prefix + '/' + name if prefix else name, data)
    return buffer.getvalue()


def fake_network(responses):
    """Serve fixed bodies per URL, and record what asked for them."""
    calls = []

    def fetch(url, maximum):
        calls.append(url)
        if url not in responses:
            raise AssertionError('unexpected request: ' + url)
        body = responses[url]
        assert len(body) <= maximum, 'the download is larger than the caller allows'
        return body
    return calls, fetch


# 1) The CN reader: a good release archive installs, and every file is verified against its published hash.
cn_files = {name: ('cn-' + name).encode() for name in cn_reader.FILES}
cn_files['zzz-drive-exporter.exe'] = b'MZ' + bytes(range(256)) * 64
cn_archive = package('zzz-drive-exporter-v%s-windows-x86_64' % cn_reader.VERSION, cn_files)
good = dict(cn_reader.FILES)
cn_reader.FILES = {name: hashlib.sha256(data).hexdigest() for name, data in cn_files.items()}
cn_reader.SHA256 = hashlib.sha256(cn_archive).hexdigest()
try:
    with TemporaryDirectory() as tmp:
        calls, fetch = fake_network({cn_reader.URL: cn_archive})
        with patch.object(maintenance, 'fetch', fetch), patch.object(cn_reader, 'fetch', fetch):
            exe = cn_reader.executable(Path(tmp))
        assert exe == Path(tmp) / cn_reader.VERSION / 'zzz-drive-exporter.exe' and exe.is_file(), exe
        assert calls == [cn_reader.URL], calls
        for name, data in cn_files.items():
            assert (exe.parent / name).read_bytes() == data, name
        cn_reader.verify(exe.parent)
        # Installed once, it is verified from disk and never downloaded again.
        with patch.object(cn_reader, 'fetch', side_effect=AssertionError('downloaded a second time')):
            assert cn_reader.executable(Path(tmp)) == exe
        # A changed file is refused.
        (exe.parent / 'README.md').write_bytes(b'changed')
        try:
            cn_reader.executable(Path(tmp))
        except ValueError as exc:
            assert 'README.md' in str(exc), exc
        else:
            raise AssertionError('a changed reader file was accepted')
finally:
    cn_reader.FILES, cn_reader.SHA256 = good, 'c2520492e35ecebfc37ba35358d2b160bfa7af776ca499de5fcb537b5a99d7e8'
print('PASS  CN reader: download, hash check, extraction and install; verified from disk afterwards')

# 2) A corrupted download is refused by its hash and nothing is installed.
cn_reader.SHA256 = '0' * 64
try:
    with TemporaryDirectory() as tmp:
        calls, fetch = fake_network({cn_reader.URL: cn_archive})
        with patch.object(cn_reader, 'fetch', fetch):
            try:
                cn_reader.executable(Path(tmp))
            except ValueError as exc:
                assert '下载不完整' in str(exc), exc
            else:
                raise AssertionError('a corrupted download was installed')
        assert not (Path(tmp) / cn_reader.VERSION).exists(), 'something was left behind'
finally:
    cn_reader.SHA256 = 'c2520492e35ecebfc37ba35358d2b160bfa7af776ca499de5fcb537b5a99d7e8'
print('PASS  CN reader: a corrupted download is refused and nothing is installed')

# 3) Both readers download through the project's own fetch, which loads a complete root store. A plain
#    urlopen is what failed the certificate check on the embedded Python. Look at what the code calls,
#    not at its text: the comments here and in the modules are allowed to name the thing they replaced.
import ast
import inspect
def calls_urlopen(module):
    tree = ast.parse(Path(module.__file__).read_text('utf-8'))
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'urlopen'
               for node in ast.walk(tree))
for module in (cn_reader, reader_install):
    assert not calls_urlopen(module), module.__name__ + ' still downloads with a plain urlopen'
    assert module.fetch is maintenance.fetch, module.__name__ + ' does not use the shared fetch'
assert calls_urlopen(maintenance), 'the smoke no longer recognises a plain urlopen call'
context = inspect.getsource(maintenance.fetch)
assert 'certifi' in context and 'load_verify_locations' in context, 'the shared fetch no longer loads a complete root store'
print('PASS  both readers download through the shared fetch that loads a complete root store')

# 4) The overseas reader, same path. Its archive unpacks straight into the install folder, with no top folder.
os_files = {name: ('os-' + name).encode() for name in reader_install.BINARIES}
os_archive = package('', os_files)
good_binaries, good_sha = dict(reader_install.BINARIES), reader_install.SHA256
reader_install.BINARIES = {name: hashlib.sha256(data).hexdigest() for name, data in os_files.items()}
reader_install.SHA256 = hashlib.sha256(os_archive).hexdigest()
try:
    with TemporaryDirectory() as tmp:
        calls, fetch = fake_network({reader_install.URL: os_archive})
        with patch.object(reader_install, 'fetch', fetch):
            exe = reader_install.install(Path(tmp))
        assert exe == Path(tmp) / reader_install.VERSION / 'zzzgui.exe' and exe.is_file(), exe
        assert calls == [reader_install.URL], calls
        with patch.object(reader_install, 'fetch', side_effect=AssertionError('downloaded a second time')):
            assert reader_install.install(Path(tmp)) == exe
finally:
    reader_install.BINARIES, reader_install.SHA256 = good_binaries, good_sha
print('PASS  overseas reader: download, hash check and install through the same fetch')
