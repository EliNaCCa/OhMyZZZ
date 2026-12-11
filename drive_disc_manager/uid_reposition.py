"""Re-anchor one trusted UID rank once before calling it an inventory conflict."""
from contextlib import ExitStack, contextmanager
from time import perf_counter

from .cn_export import InventoryConflict
from .equip_targets import reading_identity
from .inventory_comparison import attribute_key, bind_observations
from .store import equipment_keys, fingerprint


class UidRepositionError(ValueError):
    """Base class for a single UID that could not be bound at its trusted rank."""


class UidRepositionFailed(UidRepositionError):
    """The item was unreadable or the two positioned readings did not agree."""


class UidControlChanged(UidRepositionError):
    """A stable control or wearer change, not a whole-inventory panel conflict."""


class UidAttributeConflict(InventoryConflict, UidRepositionError):
    """Two clear, separately positioned readings showed the same wrong panel."""


def _clear_reading(disc):
    if not disc or not disc.get('observedValues') or disc.get('observedGrade') != disc.get('rarity'):
        return False
    lock, mark, owner = disc.get('lockState'), disc.get('markState'), disc.get('ownerState')
    if lock not in ('locked', 'unlocked') or mark not in ('marked', 'unmarked'):
        return False
    if not ((owner == 'bag' and not disc.get('location')) or (owner == 'worn' and disc.get('location'))):
        return False
    if 'lock' in disc and disc['lock'] is not (lock == 'locked'):
        return False
    if 'trash' in disc and disc['trash'] is not (mark == 'marked'):
        return False
    try:
        reading_identity(disc)
    except (KeyError, TypeError):
        return False
    return True


def _expected_lock(expected):
    state = expected.get('lockState')
    if state in ('locked', 'unlocked'):
        return state
    if type(expected.get('lock')) is bool:
        return 'locked' if expected['lock'] else 'unlocked'
    return None


def _expected_mark(expected):
    state = expected.get('markState')
    if state in ('marked', 'unmarked'):
        return state
    if 'markState' not in expected and type(expected.get('trash')) is bool:
        return 'marked' if expected['trash'] else 'unmarked'
    return None


def _control_difference(expected, sample, *, allow_control_change=False):
    if not allow_control_change:
        lock, mark = _expected_lock(expected), _expected_mark(expected)
        if lock is not None and sample['lockState'] != lock:
            return True
        if mark is not None and sample['markState'] != mark:
            return True
    owner = expected.get('ownerState')
    if owner in ('bag', 'worn'):
        return (sample['ownerState'], sample.get('location', '')) != (owner, expected.get('location', ''))
    return False


def _attempt(uid, rank, expected, names, reverse, position, repeat, pending_trial, allow_control_change):
    from .upgrade import advanced, bag_disc

    sample = position(rank)
    if sample is None:
        return None, None
    repeated = repeat()
    if (not _clear_reading(sample) or not _clear_reading(repeated)
            or reading_identity(sample) != reading_identity(repeated)):
        return None, None
    signature = reading_identity(sample)

    if pending_trial is not None:
        before = pending_trial['before']
        unchanged = fingerprint(sample) == fingerprint(before) and sample['observedValues'] == before['observedValues']
        upgraded = sample['level'] == pending_trial['target'] and advanced(before, sample)
        if not unchanged and not upgraded:
            return None, ('attribute', signature)
        if not bag_disc(sample) or sample['lockState'] != before['lockState']:
            return None, ('control', signature)
        if unchanged:
            basis = before if before.get('id') == uid else dict(before, id=uid)
        else:
            basis = dict(sample, id=uid)
    else:
        basis = expected if expected.get('id') == uid else dict(expected, id=uid)
        same_attributes = attribute_key(sample, 1, names, reverse) == attribute_key(basis, 1, names, reverse)
        if not same_attributes:
            return None, ('attribute', signature)
        if _control_difference(basis, sample, allow_control_change=allow_control_change):
            return None, ('control', signature)

    row = bind_observations(basis, [sample], 1, 1)
    if row['markState'] == 'unknown' or row['observedValues'] is None or row['observedGrade'] != sample['rarity']:
        return None, ('attribute', signature)
    return (row, sample), None


class _UidReader:
    def __init__(self, scanner, total, guard, names):
        self.scanner, self.total, self.guard = scanner, total, guard
        self.names, self.reverse = names, equipment_keys(names)
        self.session = None
        self.read_position = None
        self.last_rank = None
        self.timing = {}
        self.returned = None
        self.reused = False

    def reset(self):
        """Close the current positioned visit; the next target re-enters and re-sorts."""
        if self.session is not None:
            self.session.close()
        self.session = self.read_position = self.last_rank = None
        self.returned = None
        self.reused = False

    def after_upgrade(self, disc, inventory):
        # Only the next forward target can use the previous viewport, after checking its new selection.
        self.returned = disc, inventory

    def _can_return(self, uid, rank, expected):
        previous, inventory = self.returned
        if rank <= self.last_rank or inventory.get(uid) is not expected:
            return False
        sample = self.read_position.returned_panel(rank)
        if not _clear_reading(sample) or reading_identity(previous) != reading_identity(sample):
            return False
        # A lookalike can occupy the same seat in a different sort. Require a unique physical match for BOTH
        # the returned disc and the next target in the updated working inventory before borrowing this viewport.
        keys = {attribute_key(d, 1, self.names, self.reverse) for d in (previous, expected)}
        if len(keys) != 2:
            return False
        for peer in inventory.values():
            if peer['id'] not in (uid, previous['id']) and attribute_key(peer, 1, self.names, self.reverse) in keys:
                return False
        return True

    def _spend(self, key, start):
        self.timing[key] = round(self.timing.get(key, 0) + perf_counter() - start, 3)

    def repeat(self):
        """The independent identity/control reread: one more frame of the same, already settled selection."""
        from .disc_probe import read_selected
        start = perf_counter()
        try:
            return read_selected(self.scanner, self.total, self.guard, confirm=False)
        except ValueError:
            # A real session/export guard still stops immediately; an OCR failure only spends this attempt.
            self.guard()
            return None
        finally:
            self._spend('reread', start)

    def position(self, rank):
        from .incremental_marks import ranked_readings

        if self.read_position is not None and self.last_rank is not None and rank < self.last_rank:
            self.reset()
        if self.read_position is None:
            start = perf_counter()
            self.session = ExitStack()
            try:
                self.read_position = self.session.enter_context(ranked_readings(self.scanner, self.total, self.guard))
            except Exception:
                self.reset()
                raise
            finally:
                self._spend('enter', start)
        start = perf_counter()
        try:
            sample = self.read_position(rank)
        finally:
            self._spend('position', start)
        self.last_rank = rank
        return sample

    def __call__(self, uid, rank, expected, *, pending_trial=None, allow_control_change=False):
        """Read one UID, with at most one fresh warehouse/sort/selection navigation.

        ``expected`` may be the exported disc or a recovered receipt's expected panel. A pending
        trial accepts only its unchanged ``before`` disc or its one legal, already submitted tier.
        ``allow_control_change`` is for interrupted marker recovery: it can accept stable lock/mark
        results, never a different wearer. No unreadable or first mismatch is an inventory conflict.
        """
        if type(rank) is not int or not 1 <= rank <= self.total:
            raise ValueError(f'编号 {uid} 缺少可信顺序号，未进行单盘重新定位')
        start = perf_counter()
        self.timing = dict(attempts=0)
        failures = []
        try:
            if self.returned is not None and pending_trial is None and not allow_control_change:
                start_return = perf_counter()
                try:
                    anchored = self._can_return(uid, rank, expected)
                except ValueError:
                    self.guard()
                    anchored = False
                self._spend('returnCheck', start_return)
                result = None
                if anchored:
                    self.timing['attempts'] += 1
                    result, _ = _attempt(uid, rank, expected, self.names, self.reverse, self.position, self.repeat,
                                         None, False)
                self.timing['returnReused'] = result is not None
                if result is not None:
                    self.returned, self.reused = None, True
                    return result
            if self.returned is not None or self.reused:
                self.reset()
            for _ in range(2):
                self.timing['attempts'] += 1
                result, failure = _attempt(uid, rank, expected, self.names, self.reverse, self.position, self.repeat,
                                           pending_trial, allow_control_change)
                if result is not None:
                    return result
                failures.append(failure)
                self.reset()
        finally:
            self._spend('locate', start)
        first, second = failures
        if first is not None and first == second:
            kind = first[0]
            if kind == 'attribute':
                raise UidAttributeConflict(f'编号 {uid} 重新定位后两次清晰读到同一盘面差异，确认库存盘面冲突')
            if kind == 'control':
                raise UidControlChanged(f'编号 {uid} 重新定位后控制或穿戴状态稳定变化，请重新计算，未作为全仓盘面冲突')
        raise UidRepositionFailed(f'编号 {uid} 首次定位或复读未通过，实际重新定位一次后仍无法清晰核实，未进行全仓顺扫')


@contextmanager
def uid_reader(scanner, total, guard, names):
    """Share one ranked visit across ordered targets; a retry always gets a fresh visit."""
    reader = _UidReader(scanner, total, guard, names)
    try:
        yield reader
    finally:
        reader.reset()


def read_uid_at_rank(uid, rank, expected, names, scanner, total, guard, *, pending_trial=None,
                     allow_control_change=False):
    """Standalone form of :func:`uid_reader` for one recovered or inspected disc."""
    with uid_reader(scanner, total, guard, names) as locate:
        return locate(uid, rank, expected, pending_trial=pending_trial, allow_control_change=allow_control_change)
