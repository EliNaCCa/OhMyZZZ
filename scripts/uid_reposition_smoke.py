"""Single-UID ranked repositioning, recovery and conflict classification. No game input."""
from contextlib import contextmanager
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import InventoryConflict, normalize_disc
from drive_disc_manager.uid_reposition import (UidAttributeConflict, UidControlChanged, UidRepositionFailed,
                                               uid_reader)

NAMES = {'MoonlightLullaby': '月光骑士颂'}
RAW = dict(id='1001', setKey='MoonlightLullaby', slotKey='1', rarity='S', level=0, mainStatKey='hp',
           substats=[dict(key='crit_', upgrades=1), dict(key='def', upgrades=1), dict(key='hp_', upgrades=1)],
           lock=False, trash=False, markKnown=True, location='')
EXPECTED = normalize_disc(RAW)


def live(disc=EXPECTED, **changes):
    result = dict(disc, ownerState='bag', location='', observedGrade=disc['rarity'], markState='unmarked',
                  lockState='locked' if disc.get('lock') else 'unlocked', trash=False)
    result.update(changes)
    result['lock'] = result['lockState'] == 'locked'
    result['trash'] = result['markState'] == 'marked'
    return result


def exercise(samples, action, *, repeats=None, returned=None):
    positioned, repeated = iter(samples), iter(repeats or ())
    current, sessions, exits, positions = [], [], [], []

    @contextmanager
    def ranked(scanner, total, guard):
        sessions.append(1)
        def at(rank):
            positions.append(rank)
            sample = next(positioned)
            current[:] = [sample]
            return sample
        at.returned_panel = lambda rank: returned
        try:
            yield at
        finally:
            exits.append(1)

    def repeat(*args, **kwargs):
        # The second reading is one frame of the already settled selection, still compared in full by the caller.
        assert kwargs == dict(confirm=False), kwargs
        return next(repeated) if repeats is not None else current[0]

    with (patch('drive_disc_manager.incremental_marks.ranked_readings', ranked),
          patch('drive_disc_manager.disc_probe.read_selected', side_effect=repeat) as reread):
        with uid_reader(object(), 20, lambda:None, NAMES) as locate:
            result = action(locate)
    assert len(sessions) == len(exits)
    return result, len(sessions), positions, reread.call_count


def one(samples, expected=EXPECTED, _repeats=None, **options):
    return exercise(samples, lambda locate:locate('1001', 3, expected, **options), repeats=_repeats)


def raises(kind, samples, expected=EXPECTED, _repeats=None, **options):
    try:
        one(samples, expected, _repeats, **options)
    except kind as exc:
        return exc
    raise AssertionError(f'{kind.__name__} was not raised')


# A clear first reading uses one shared ranked visit and one independent identity/control reread.
good = live()
(row, sample), sessions, positions, rereads = one([good])
assert row['exportUid'] == '1001' and sample is good
assert (sessions, positions, rereads) == (1, [3], 1)

# Ordered targets share a visit. A backwards rank and an explicit action reset each re-anchor the sort.
def shared(locate):
    locate('1001', 1, EXPECTED)
    locate('1002', 2, dict(EXPECTED, id='1002'))
    locate('1001', 1, EXPECTED)
    locate.reset()
    locate('1001', 1, EXPECTED)
_, sessions, positions, _ = exercise([good, good, good, good], shared)
assert (sessions, positions) == (3, [1, 2, 1, 1]), (sessions, positions)

# The first wrong panel is not a conflict: a fresh visit can bind the expected UID normally.
wrong = live(level=1)
(row, _), sessions, positions, _ = one([wrong, good])
assert row['level'] == 0 and (sessions, positions) == (2, [3, 3])
conflict = raises(UidAttributeConflict, [wrong, wrong])
assert isinstance(conflict, InventoryConflict)

# Unreadable, unstable, or differently wrong second readings never become a confirmed panel conflict.
for samples in ([None, wrong], [wrong, None], [wrong, live(level=2)]):
    failure = raises(UidRepositionFailed, samples)
    assert not isinstance(failure, InventoryConflict)
unstable_repeat = dict(wrong, level=2)
failure = raises(UidRepositionFailed, [wrong, wrong], _repeats=[unstable_repeat, wrong])
assert not isinstance(failure, InventoryConflict)

# Stable control changes are reread at the same UID and reported separately from panel conflicts.
locked = live(lockState='locked')
control = raises(UidControlChanged, [locked, locked])
assert not isinstance(control, InventoryConflict)
(row, _), sessions, _, _ = one([locked, good])
assert row['lockState'] == 'unlocked' and sessions == 2
(row, _), sessions, _, _ = one([locked], allow_control_change=True)
assert row['lockState'] == 'locked' and sessions == 1
bag_expected = dict(EXPECTED, ownerState='bag')
worn = live(ownerState='worn', location='Alpha')
raises(UidControlChanged, [worn, worn], bag_expected, allow_control_change=True)

# A recovered pending trial can be unchanged, or exactly the one submitted legal tier above before.
before = live()
before.pop('id', None)
pending = dict(before=before, target=3)
(row, _), _, _, _ = one([good], pending_trial=pending)
assert row['level'] == 0
after_raw = dict(RAW, level=3, substats=[*RAW['substats'], dict(key='atk', upgrades=1)])
after = live(normalize_disc(after_raw))
(row, _), sessions, _, _ = one([after], pending_trial=pending)
assert row['level'] == 3 and row['observedValues'] == after['observedValues'] and sessions == 1
raises(UidAttributeConflict, [after, after], pending_trial=dict(pending, target=6))
# Marker recovery relaxation never permits a trial's required lock state to drift.
raises(UidControlChanged, [locked, locked], pending_trial=pending, allow_control_change=True)

# Replay two ordered targets across an upgrade. Count warehouse entries/sorts under the old reset and the
# qualified same-viewport route. Even if the return witness looked right, a reordered next seat gets a full retry.
next_disc = live(normalize_disc(dict(RAW, id='1002', slotKey='2', mainStatKey='atk')))
def pair(*, reset=False, extra=None, next_rank=3):
    def visit(locate):
        locate('1001', 2, EXPECTED)
        stock = {'1001':after, '1002':next_disc}
        if extra is not None:
            stock['1003'] = dict(extra, id='1003')
        if reset:
            locate.reset()
        else:
            locate.after_upgrade(after, stock)
        row, _ = locate('1002', next_rank, next_disc)
        assert row['id'] == '1002' and row['slotKey'] == '2'
        return locate.timing.get('returnReused', False)
    return visit

old = exercise([good, next_disc], pair(reset=True), returned=after)
new = exercise([good, next_disc], pair(), returned=after)
assert old[:3] == (False, 2, [2, 3]) and new[:3] == (True, 1, [2, 3])
for witness, extra in ((None, None), (good, None), (after, after), (after, next_disc)):
    assert exercise([good, next_disc], pair(extra=extra), returned=witness)[:3] == (False, 2, [2, 3])
assert exercise([good, wrong, next_disc], pair(), returned=after)[:3] == (False, 2, [2, 3, 3])
assert exercise([good, next_disc], pair(next_rank=1), returned=after)[:3] == (False, 2, [2, 1])
print('PASS two-target return replay: full warehouse entries/sorts 2 -> 1; changed order, rollback, duplicates and backwards rank use fresh visits')

print('PASS UID shared positioning, one real reposition, stable conflict classification and pending recovery')
