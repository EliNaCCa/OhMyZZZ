"""Arming the CN reader before OneDragon logs in: one reader per login, none left from an earlier login.

No game, pktmon or exporter: the reader's start, liveness and stop are stood in for.
"""
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

host = Path(sys.argv[1])
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(host/'src')]
from one_dragon.base.operation.application.application_const import DEFAULT_GROUP_ID
from drive_disc_manager import cn_live, cn_reader, frequency, reader_region, store
from drive_disc_manager.drive_disc_manager_const import APP_ID
from drive_disc_manager.prelogin import arm
from drive_disc_manager.store import save

alive = set()          # pids of the stand-in readers still running
started = []           # accounts a reader was started for, in order
stopped = []           # pids stopped through the automatic reader's own stop
next_pid = iter(range(70001, 70100))


def fake_start(root, is_cn, *, output_path=None):
    pid = next(next_pid)
    begun = time.time()
    now = datetime.fromtimestamp(begun + .01)
    (root/'cn-captures'/f'zzz-exporter-capture-{now:%Y%m%d-%H%M%S}-{now.microsecond//1000:03d}').mkdir(parents=True)
    save(root.parent/'_reader'/cn_reader.STATE, dict(account=root.name, pid=pid, started=begun, status='waiting',
                                                       currentFile=str(output_path.with_name('inventory.json'))))
    alive.add(pid)
    started.append(root.name)
    return pid


def fake_stop(record):
    stopped.append(record['pid'])
    alive.discard(record['pid'])


def fake_follow(root, stop, **_):
    while not stop():
        time.sleep(.02)


def ctx_for(account):
    run = SimpleNamespace(current_group_id=DEFAULT_GROUP_ID, current_app_id=APP_ID, is_context_running=True)
    return SimpleNamespace(current_instance_idx=account, run_context=run,
                           game_account_config=SimpleNamespace(game_refresh_hour_offset=4))


def settle(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, 'a listener did not stop'
        time.sleep(.02)


with TemporaryDirectory() as tmp, \
        patch.object(store, 'account_folder', lambda ctx, account: Path(tmp)/str(account)), \
        patch.object(store, 'config', lambda root: dict(inventorySource='cn_export', run_scanner=True,
                                                         networkWeeklyLimit=1)), \
        patch.object(reader_region, 'align_source', lambda ctx, root: True), \
        patch.object(frequency, 'calibrated_logins', lambda root, week: []), \
        patch.object(cn_reader, 'elevated', lambda: True), \
        patch.object(cn_reader, 'start', fake_start), \
        patch.object(cn_reader, 'waiting', lambda root, pid: pid in alive), \
        patch.object(cn_reader, '_stop_automatic_reader', fake_stop), \
        patch.object(cn_live, 'follow', fake_follow):
    one, two = Path(tmp)/'1', Path(tmp)/'2'
    state = Path(tmp)/'_reader'/cn_reader.STATE

    # An earlier OneDragon left its automatic reader for account 1 running; nothing here follows it.
    save(state, dict(account='1', pid=70000, started=time.time(), status='waiting', automatic=True))
    alive.add(70000)
    arm(ctx_for(1))
    assert stopped == [70000] and started == ['1'], (stopped, started)
    first = cn_reader.saved(one)
    assert first['automatic'] and cn_reader.following(one)

    # The game reopened mid-run for the same account: the reader already listening is kept, no second one.
    arm(ctx_for(1))
    assert started == ['1'] and stopped == [70000] and cn_reader.saved(one) == first, (started, stopped)

    # Switching to account 2: account 1's login is over, its reader stops before account 2's starts.
    arm(ctx_for(2))
    assert started == ['1', '2'] and stopped[:2] == [70000, first['pid']], (started, stopped)
    settle(lambda: first['pid'] not in cn_reader._followed)
    assert cn_reader.following(two) and not cn_reader.following(one)
    second = cn_reader.saved(two)

    # A reader the player started is not ours to stop.
    save(state, dict(account='2', pid=70099, started=time.time(), status='waiting'))
    alive.add(70099)
    count = len(stopped)
    cn_reader.retire(two)
    assert len(stopped) == count and 70099 in alive
    settle(lambda: second['pid'] not in cn_reader._followed)

    # A confirmed inventory conflict requests a fresh login even after this week's quota is filled.
    from drive_disc_manager.frequency import calibration_request, record_calibration, request_calibration
    with patch.object(frequency, 'calibrated_logins', return_value=['weekly']):
        arm(ctx_for(1))
        assert started == ['1','2']
        request_calibration(one)
        requested = calibration_request(one)
        assert requested and calibration_request(two) == 0
        record_calibration(one, dict(login='old', started=requested-5), 4)
        assert calibration_request(one) == requested
        arm(ctx_for(1))
        assert started == ['1','2','1']
        third = cn_reader.saved(one)
        record_calibration(one, dict(login='fresh', started=third['started']), 4)
        assert calibration_request(one) == 0
        arm(ctx_for(1))
        assert started == ['1','2','1']
        save(state, {})
        settle(lambda: third['pid'] not in cn_reader._followed)
print('PASS prelogin arms one reader per login, keeps it on a repeated call, retires the one of an earlier login')
