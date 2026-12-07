from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import BinaryIO

ROOT = Path(__file__).resolve().parent
TAG_PATTERN = re.compile(
    r"cn-reader-v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
)
BINARY_MEMBERS = (
    "zzz-drive-exporter.exe",
    "LICENSE.txt",
    "THIRD_PARTY_NOTICES.md",
    "SOURCE.txt",
)
ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def release_version(tag: str) -> str:
    match = TAG_PATTERN.fullmatch(tag)
    if match is None:
        raise ValueError(
            f"invalid CN reader release tag {tag!r}; expected cn-reader-vX.Y.Z "
            "with non-negative integer components and no leading zeroes"
        )
    return ".".join(match.groups())


def load_lock(path: Path = ROOT / "lock.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _hash_stream(stream: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return _hash_stream(stream)


def _add_file(archive: zipfile.ZipFile, source: Path, name: str) -> None:
    info = zipfile.ZipInfo(name, ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    with source.open("rb") as input_stream, archive.open(info, "w") as output_stream:
        shutil.copyfileobj(input_stream, output_stream, 1024 * 1024)


def _source_notice(version: str, lock: dict) -> str:
    upstream = lock["upstream"]
    rust = lock["rust"]
    tag = f"cn-reader-v{version}"
    source_name = f"ohmyzzz-cn-reader-{version}-source.zip"
    return f"""OhMyZZZ CN reader {version}

This executable is unmodified {upstream['package_name']} {upstream['package_version']}.
Upstream project: {upstream['project']}
Upstream tag: {upstream['tag']}
Upstream source commit: {upstream['commit']}
Compiler: rustc {rust['version']} ({rust['target']})
Build: cargo build --release --locked --target {rust['target']}

Corresponding source: {source_name}
https://github.com/EliNaCCa/OhMyZZZ/releases/download/{tag}/{source_name}
The source ZIP is the complete Git archive of the upstream commit above and is
published in the same GitHub release as this binary ZIP. No upstream source file
was changed for this build. The packaging scripts and compiler lock are at:
https://github.com/EliNaCCa/OhMyZZZ/tree/{tag}/cn_reader

This program is licensed under the GNU Affero General Public License, version 3
only (AGPL-3.0-only). See LICENSE.txt and THIRD_PARTY_NOTICES.md.
"""


def _verify_binary_archive(path: Path, version: str, staged: Path) -> None:
    expected_names = {*BINARY_MEMBERS, "manifest.json"}
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(expected_names) or set(names) != expected_names:
            raise ValueError(f"unexpected binary ZIP entries: {names!r}")
        if any("/" in name or "\\" in name for name in names):
            raise ValueError("binary ZIP must be flat")
        manifest = json.loads(archive.read("manifest.json"))
        expected_manifest = {
            "version": version,
            "files": {name: file_sha256(staged / name) for name in sorted(BINARY_MEMBERS)},
        }
        if manifest != expected_manifest:
            raise ValueError("binary ZIP manifest does not match its packaged files")
        for name, expected_hash in manifest["files"].items():
            with archive.open(name) as stream:
                if _hash_stream(stream) != expected_hash:
                    raise ValueError(f"hash mismatch inside binary ZIP: {name}")


def package_release(
    tag: str,
    executable: Path,
    license_file: Path,
    notices_file: Path,
    source_archive: Path,
    output_dir: Path,
    lock: dict | None = None,
) -> tuple[Path, Path]:
    version = release_version(tag)
    lock = load_lock() if lock is None else lock
    for path in (executable, license_file, notices_file, source_archive):
        if not path.is_file():
            raise FileNotFoundError(path)
    with zipfile.ZipFile(source_archive) as archive:
        if archive.testzip() is not None:
            raise ValueError(f"damaged source ZIP: {source_archive}")

    output_dir.mkdir(parents=True, exist_ok=True)
    binary_path = output_dir / f"ohmyzzz-cn-reader-{version}-windows-x86_64.zip"
    source_path = output_dir / f"ohmyzzz-cn-reader-{version}-source.zip"
    with tempfile.TemporaryDirectory(prefix="ohmyzzz-cn-reader-package-") as temp:
        staged = Path(temp)
        shutil.copyfile(executable, staged / "zzz-drive-exporter.exe")
        shutil.copyfile(license_file, staged / "LICENSE.txt")
        shutil.copyfile(notices_file, staged / "THIRD_PARTY_NOTICES.md")
        (staged / "SOURCE.txt").write_text(
            _source_notice(version, lock), encoding="utf-8", newline="\n"
        )
        manifest = {
            "version": version,
            "files": {name: file_sha256(staged / name) for name in sorted(BINARY_MEMBERS)},
        }
        (staged / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        with zipfile.ZipFile(binary_path, "w") as archive:
            for name in (*sorted(BINARY_MEMBERS), "manifest.json"):
                _add_file(archive, staged / name, name)
        _verify_binary_archive(binary_path, version, staged)

    if source_archive.resolve() != source_path.resolve():
        shutil.copyfile(source_archive, source_path)
    return binary_path, source_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Package an independently versioned CN reader release")
    parser.add_argument("--tag", required=True, help="release tag, cn-reader-vX.Y.Z")
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--license", required=True, type=Path, dest="license_file")
    parser.add_argument("--notices", required=True, type=Path)
    parser.add_argument("--source-archive", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--lock", type=Path, default=ROOT / "lock.json")
    args = parser.parse_args()
    binary, source = package_release(
        args.tag,
        args.exe,
        args.license_file,
        args.notices,
        args.source_archive,
        args.output_dir,
        load_lock(args.lock),
    )
    print(binary)
    print(source)


if __name__ == "__main__":
    main()
