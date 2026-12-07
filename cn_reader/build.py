from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

from package import load_lock, package_release, release_version

ROOT = Path(__file__).resolve().parent


def _run(command: list[str], **kwargs) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, check=True, **kwargs)


def _output(command: list[str], **kwargs) -> str:
    return subprocess.check_output(command, text=True, **kwargs).strip()


def _check_toolchain(rust: dict) -> str:
    if shutil.which("rustup") is None:
        raise RuntimeError(
            "rustup is required; install it or provide an isolated RUSTUP_HOME/CARGO_HOME on PATH"
        )
    toolchain = f"{rust['version']}-{rust['target']}"
    _run(
        [
            "rustup",
            "toolchain",
            "install",
            toolchain,
            "--profile",
            "minimal",
            "--no-self-update",
        ]
    )
    rustc_info = _output(["rustup", "run", toolchain, "rustc", "-vV"])
    fields = {
        line.split(":", 1)[0]: line.split(":", 1)[1].strip()
        for line in rustc_info.splitlines()
        if ":" in line
    }
    expected_fields = {
        "release": rust["version"],
        "commit-hash": rust["rustc_commit"],
        "host": rust["target"],
    }
    if any(fields.get(key) != value for key, value in expected_fields.items()):
        raise RuntimeError(f"wrong pinned Rust compiler:\n{rustc_info}")
    cargo_version = _output(["rustup", "run", toolchain, "cargo", "--version"])
    if cargo_version.split()[:2] != ["cargo", rust["version"]]:
        raise RuntimeError(f"wrong pinned Cargo version: {cargo_version}")
    print(rustc_info)
    print(cargo_version)
    return toolchain


def _checkout_upstream(upstream: dict, source: Path) -> None:
    if shutil.which("git") is None:
        raise RuntimeError("git is required to fetch the pinned upstream source")
    source.mkdir(parents=True)
    _run(["git", "-C", str(source), "init", "--quiet"])
    _run(["git", "-C", str(source), "remote", "add", "upstream", upstream["repository"]])
    _run(
        [
            "git",
            "-C",
            str(source),
            "fetch",
            "--depth=1",
            "upstream",
            upstream["commit"],
        ]
    )
    _run(["git", "-C", str(source), "checkout", "--quiet", "--detach", upstream["commit"]])
    actual = _output(["git", "-C", str(source), "rev-parse", "HEAD"])
    if actual != upstream["commit"]:
        raise RuntimeError(f"checked out {actual}, expected {upstream['commit']}")
    if _output(["git", "-C", str(source), "status", "--porcelain"]):
        raise RuntimeError("upstream checkout is not pristine")


def _check_manifest(upstream: dict, source: Path) -> None:
    with (source / "Cargo.toml").open("rb") as stream:
        manifest = tomllib.load(stream)
    package = manifest.get("package", {})
    expected = {
        "name": upstream["package_name"],
        "version": upstream["package_version"],
        "license": upstream["license"],
    }
    actual = {key: package.get(key) for key in expected}
    if actual != expected:
        raise RuntimeError(f"unexpected upstream Cargo package: {actual!r}, expected {expected!r}")
    if not (source / "Cargo.lock").is_file():
        raise RuntimeError("pinned upstream source has no Cargo.lock")


def build_release(tag: str, work_dir: Path, output_dir: Path, lock: dict) -> tuple[Path, Path]:
    version = release_version(tag)
    if os.name != "nt":
        raise RuntimeError("the pinned CN reader target requires a Windows/MSVC build host")
    if work_dir.exists():
        raise FileExistsError(f"work directory already exists: {work_dir}")
    work_dir.mkdir(parents=True)
    upstream = lock["upstream"]
    rust = lock["rust"]
    toolchain = _check_toolchain(rust)

    source = work_dir / "upstream"
    _checkout_upstream(upstream, source)
    _check_manifest(upstream, source)
    source_archive = work_dir / f"ohmyzzz-cn-reader-{version}-source.zip"
    _run(
        [
            "git",
            "-C",
            str(source),
            "archive",
            "--format=zip",
            f"--prefix=zzz-drive-exporter-{upstream['package_version']}/",
            f"--output={source_archive}",
            upstream["commit"],
        ]
    )
    with zipfile.ZipFile(source_archive) as archive:
        prefix = f"zzz-drive-exporter-{upstream['package_version']}/"
        required = {prefix + name for name in ("Cargo.toml", "Cargo.lock", "LICENSE", "src/main.rs")}
        if not required.issubset(archive.namelist()) or archive.testzip() is not None:
            raise RuntimeError("upstream source archive is incomplete or damaged")

    target_dir = work_dir / "target"
    environment = os.environ.copy()
    environment["CARGO_TARGET_DIR"] = str(target_dir)
    environment["CARGO_TERM_COLOR"] = "never"
    _run(
        [
            "rustup",
            "run",
            toolchain,
            "cargo",
            "build",
            "--release",
            "--locked",
            "--target",
            rust["target"],
        ],
        cwd=source,
        env=environment,
    )
    if _output(["git", "-C", str(source), "status", "--porcelain"]):
        raise RuntimeError("Cargo changed the pinned upstream checkout")
    executable = target_dir / rust["target"] / "release" / "zzz-drive-exporter.exe"
    return package_release(
        tag,
        executable,
        source / "LICENSE",
        source / "THIRD_PARTY_NOTICES.md",
        source_archive,
        output_dir,
        lock,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the pinned upstream CN reader for Windows/MSVC")
    parser.add_argument("--tag", required=True, help="release tag, cn-reader-vX.Y.Z")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--lock", type=Path, default=ROOT / "lock.json")
    args = parser.parse_args()
    binary, source = build_release(
        args.tag, args.work_dir.resolve(), args.output_dir.resolve(), load_lock(args.lock)
    )
    print(binary)
    print(source)


if __name__ == "__main__":
    main()
