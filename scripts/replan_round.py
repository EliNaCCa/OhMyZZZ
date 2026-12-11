"""Build an offline ranked-round replacement, or atomically activate an inspected bundle."""
import argparse
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare','activate','restore-parent'))
    parser.add_argument('account', type=Path)
    parser.add_argument('bundle', type=Path)
    args = parser.parse_args()
    root = args.account.resolve()
    home = root.parents[2]
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src')]
    from one_dragon.utils import os_utils
    from drive_disc_manager.round_revision import activate, prepare, restore_parent
    from drive_disc_manager.scanner_ocr.adapter import wiki_path
    os_utils.set_work_dir(str(home))
    if args.mode == 'prepare':
        result = prepare(root, wiki_path(), args.bundle.resolve())
        print(json.dumps(dict(revision=result['revision'], **result['counts']), ensure_ascii=False))
    else:
        select = activate if args.mode == 'activate' else restore_parent
        result = select(root, wiki_path(), args.bundle.resolve())
        print(json.dumps(dict(revision=result.get('revision'), startedNs=result['startedNs'])))


if __name__ == '__main__':
    main()
