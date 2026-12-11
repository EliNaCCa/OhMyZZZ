"""Prepare post-salvage continuation of the original material-deferred UIDs. No game input.

The account directory must still contain the original export/checkpoint. Every dismantle receipt is
replayed through standalone_final_audit.advance_batch. --after-inventory/--warehouse-count are only
needed for a newer normal login export after the last receipt; that export may contain new drops.
--rank-state is the normal cn-disc-order.json binding for the selected post-batch export.
Material sufficiency remains with the normal selected-UID UpgradeUI preview immediately before spending.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.deferred_resume import prepare, write_bundle
from drive_disc_manager.store import read
from scripts.standalone_salvage import final_state, recover


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account_dir', type=Path)
    parser.add_argument('attempt_result', type=Path)
    parser.add_argument('started_ns', type=int)
    parser.add_argument('attempt_at', type=float)
    parser.add_argument('plan_digest')
    parser.add_argument('--dismantle-receipt', type=Path, action='append', default=[], required=True)
    parser.add_argument('--after-inventory', type=Path)
    parser.add_argument('--warehouse-count', type=Path)
    parser.add_argument('--rank-state', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    root = args.account_dir.resolve()
    sys.path.append(str(root.parents[2]/'src'))
    try:
        manifest = recover(root, args.attempt_result, args.started_ns, args.attempt_at, args.plan_digest)
        expected, _ = final_state(root, manifest)
        if bool(args.after_inventory) != bool(args.warehouse_count):
            raise ValueError('新导出和仓库数量回执必须同时提供')
        result = prepare(root, manifest, expected,
                         [read(path) for path in args.dismantle_receipt], read(args.rank_state),
                         read(args.after_inventory) if args.after_inventory else None,
                         read(args.warehouse_count) if args.warehouse_count else None)
        if args.output:
            write_bundle(result, args.output)
        report = dict(accepted=result['accepted'], status=result['status'], **result['summary'],
                      resume=result['planned']['deferredResume'])
        if args.output and result['accepted']:
            report['output'] = str(args.output.resolve())
        print(json.dumps(report, ensure_ascii=False))
        raise SystemExit(0 if result['accepted'] else 2)
    except (ValueError, OSError, KeyError) as exc:
        print(json.dumps(dict(accepted=False, status='blocked', error=str(exc)), ensure_ascii=False))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
