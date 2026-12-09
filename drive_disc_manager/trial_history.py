"""Keep each tier of a run when the recovery receipt advances to the next spend."""
from .store import fingerprint, read, save


RECEIPT = 'upgrade-result.json'


def summary(receipt, stamp):
    status = receipt['status']
    level = (receipt.get('after') or {}).get('level')
    if status == 'unchanged':
        level = receipt['before']['level']
    row = dict(submittedNs=receipt.get('submittedNs', stamp), disc=receipt['label'],
               before=receipt['before']['level'], target=receipt['target'], status=status, level=level,
               change=receipt.get('rollChange', ''), decision=receipt.get('decision', ''),
               note=receipt.get('note', ''), marked=bool(receipt.get('marked')))
    if status in ('verified', 'unchanged'):
        row['evidence'] = dict(uid=receipt.get('uid'), beforeFingerprint=fingerprint(receipt['before']),
                               after=receipt.get('after') or receipt['before'], marked=row['marked'])
    return row


def run_rows(root, receipt):
    stamp = receipt.get('submittedNs') or (root/RECEIPT).stat().st_mtime_ns
    run = receipt.get('runStartedNs') or stamp
    path = root/'upgrade-runs'/f'{run}.json'
    current = summary(receipt, stamp)
    rows = [row for row in read(path, []) if row['submittedNs'] != current['submittedNs']]
    return path, [*rows, current]


def latest_trials(root):
    receipt = read(root/RECEIPT, {})
    return run_rows(root, receipt)[1] if receipt else []


def verified_trials(root):
    """Return rebasing evidence, including the latest receipt; legacy summaries are skipped."""
    return [row['evidence'] for row in latest_trials(root) if 'evidence' in row]


def submit_trial(root, receipt):
    previous = read(root/RECEIPT, {})
    if previous:
        if previous['status'] == 'pending':
            raise ValueError('请先核对上一次强化结果')
        # Archive first. On interruption the old receipt still overlays its archived row.
        path, rows = run_rows(root, previous)
        save(path, rows)
    save(root/RECEIPT, receipt)
