"""Keep drive_disc_manager/scanner_ocr a byte-for-byte copy of the OCR component of OhMyZZZ-Scanner.

The component (ocr/ohmyzzz_ocr in Scanner) is maintained there; the plugin ships a copy so it installs on its own.
drive_disc_manager/scanner_ocr.lock.json pins the copy: the Scanner commit it came from and the SHA-256 of every
file (line endings folded to LF, as Git stores them).

    python scripts/sync_scanner_ocr.py --scanner <Scanner clone> [--ref <commit>]   copy the component at that commit
    python scripts/sync_scanner_ocr.py --scanner <Scanner clone> --worktree         copy uncommitted work (not pinned)
    python scripts/sync_scanner_ocr.py --check [--scanner <Scanner clone>]          verify the copy against the lock,
                                                and with a clone, the lock against Scanner at its commit; offline

--check fails for a copy taken with --worktree unless --allow-worktree is given: a release ships a pinned commit.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TARGET = REPO/'drive_disc_manager'/'scanner_ocr'
LOCK = REPO/'drive_disc_manager'/'scanner_ocr.lock.json'
REPOSITORY = 'https://github.com/EliNaCCa/OhMyZZZ-Scanner'
SOURCE = 'ocr/ohmyzzz_ocr'


def digest(data):
    return hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest()


def git(clone, *args):
    return subprocess.run(['git', '-C', str(clone), *args], check=True, capture_output=True).stdout


def kept(name):
    return '__pycache__' not in name.split('/') and not name.endswith('.pyc')


def at_commit(clone, commit):
    """{relative name: bytes} of the component at commit."""
    names = git(clone, 'ls-tree', '-r', '-z', '--name-only', commit, '--', SOURCE).decode('utf-8').split('\0')
    return {name[len(SOURCE)+1:]: git(clone, 'show', f'{commit}:{name}') for name in names if name and kept(name)}


def in_folder(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob('*'))
            if path.is_file() and kept(path.relative_to(folder).as_posix())}


def source(clone, ref, worktree):
    commit = git(clone, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()
    files = in_folder(Path(clone)/SOURCE) if worktree else at_commit(clone, commit)
    if not files:
        raise ValueError(f'{SOURCE} is empty at {commit}')
    return commit, files


def sync(clone, ref, worktree):
    commit, files = source(clone, ref, worktree)
    previous = json.loads(LOCK.read_text(encoding='utf-8'))['files'] if LOCK.is_file() else {}
    copied = in_folder(TARGET)
    for name, data in copied.items():
        if digest(data) not in (previous.get(name), digest(files[name]) if name in files else None):
            raise ValueError(f'Locally modified OCR file: {name}')
    for name, data in files.items():
        path = TARGET/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.replace(b'\r\n', b'\n'))
    for name in copied.keys() - files.keys():
        (TARGET/name).unlink()
    lock = dict(repository=REPOSITORY, path=SOURCE, commit=commit, worktree=worktree,
                files={name: digest(data) for name, data in sorted(files.items())})
    LOCK.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + '\n', encoding='utf-8', newline='\n')
    print(f"PASS scanner_ocr synced {commit[:12]}{' + worktree' if worktree else ''}, {len(files)} files")


def check(clone, allow_worktree):
    lock = json.loads(LOCK.read_text(encoding='utf-8'))
    failures = []
    copied = in_folder(TARGET) if TARGET.is_dir() else {}
    for name in sorted(set(lock['files']) | set(copied)):
        if name not in copied:
            failures.append(f'MISSING {name}')
        elif name not in lock['files']:
            failures.append(f'UNPINNED {name}')
        elif digest(copied[name]) != lock['files'][name]:
            failures.append(f'CHANGED {name}')
    if lock['worktree'] and not allow_worktree:
        failures.append(f"WORKTREE copied from uncommitted work on {lock['commit'][:12]}; sync from a Scanner commit")
    if clone is not None:
        _, files = source(clone, lock['commit'], lock['worktree'])
        if {name: digest(data) for name, data in files.items()} != lock['files']:
            failures.append(f"SOURCE Scanner {SOURCE} at {lock['commit'][:12]} differs from the lock")
    for failure in failures:
        print('FAIL', failure)
    if not failures:
        print(f"PASS scanner_ocr matches Scanner {lock['commit'][:12]}{' + worktree' if lock['worktree'] else ''}, "
              f"{len(lock['files'])} files")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--scanner', type=Path, help='a clone of OhMyZZZ-Scanner')
    parser.add_argument('--ref', default='HEAD', help='the Scanner commit to copy (default HEAD)')
    parser.add_argument('--worktree', action='store_true', help='copy the clone\'s uncommitted files')
    parser.add_argument('--check', action='store_true', help='verify only')
    parser.add_argument('--allow-worktree', action='store_true', help='let --check pass a copy of uncommitted work')
    args = parser.parse_args()
    if args.check:
        return check(args.scanner, args.allow_worktree)
    if args.scanner is None:
        parser.error('--scanner is required to sync')
    sync(args.scanner, args.ref, args.worktree)
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
