"""The plugin builds the inventory from what the CN exporter decoded, when the exporter's own export stops.

Needs neither OneDragon nor the exporter, so it runs in CI. That has to hold for what it borrows too, not only
for what it imports: OneDragon brings psutil and the exporter's installer, and this machine may have both when CI
has neither. So here:
  it never looks for the exporter: looking is what downloads it. The replay is a stand-in that checks it was
  handed the installer's own path, and looking on a path that needs none fails at once;
  whether the exporter's process is still there is said by each step, not read with psutil (that is
  scripts/cn_reader_smoke.py's subject, which needs OneDragon and does not run in CI).
  a small fixture in the exporter's equip.json shape. Six discs of a real CN account by set, slot, level,
  lock and stats; their uids are made up and no stat value is kept. The exporter's own set table is
  deliberately not used anywhere: its gaps are the failure this covers.
  the recovery paths: a decoded capture, an undecoded one, a half-written decode, a decode that does not add
  up, nothing usable; and on which of them the exporter is run, looked for, or neither.
On the player's machine, with OneDragon and a real capture:
  scripts/cn_equip_smoke.py <OneDragon folder> --capture <a COPY of a capture folder>
  the real exporter replays the capture and the tally it prints for itself judges the conversion.
"""
import argparse
import collections
import copy
import json
import re
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# the plugin (the repository root), and the smokes' own shared helpers (this folder): the latter is not on the
# path when a step is run with runpy, as scripts/ci_step.py does
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import game_data_fixture


def disc(uid, template, level, lock, main, subs):
    """One record as the exporter writes it. ids, level, lock and stats are real; the numbers are not kept."""
    return dict(uid=uid, id=template, suit_id=template//100*100, rarity=4, slot=template % 10, level=level,
                star=level//3, lock=lock, marked=False, unresolved_scalar_field=10, unresolved_scalar_raw=None,
                unresolved_bool_fields={},
                main_property=dict(key=main, base_value=750, count=1, total_value=750, unknown_fields=[]),
                sub_properties=[dict(key=k, base_value=300, count=n, total_value=300*n, unknown_fields=[])
                                for k, n in subs],
                unknown_fields=[])


# Six discs of a real CN account (2026-11-30), by what they show. uids are made up; set, slot, level,
# lock, main stat, sub-stats and roll counts are the discs' own. One disc per point the test makes.
#   uid  template  level  lock  main  [(sub-stat, rolls)...]
ROWS = [(101, 31841, 0, True, 11103, [(20103, 1), (13103, 1), (12102, 1)]),      # set the exporter table lacks
        (102, 33741, 15, False, 11103, [(23203, 2), (13102, 2), (12103, 2), (11102, 3)]),  # set it lacks
        (103, 33845, 15, True, 12102, [(13103, 1), (12103, 2), (21103, 2), (31203, 3)]),  # set it mislabels
        (104, 33841, 3, True, 11103, [(12102, 1), (23203, 1), (13102, 1), (31203, 1)]),  # mid-way upgrade
        (105, 31041, 15, True, 11103, [(31203, 2), (20103, 1), (21103, 5), (12102, 1)]),  # a sub-stat with 5 rolls
        (106, 33343, 0, False, 13103, [(20103, 1), (12103, 1), (23203, 1)])]              # three sub-stats


def fixture():
    rows = [disc(*row) for row in ROWS]
    return dict(source='fixture', schema='CNPRODWin3.3.0', command_id_hex='0x06D0', message_index=1,
                direction='20501-51186', body_len=83178, xorpad=None,
                suit_ids=sorted({r['suit_id'] for r in rows}), equip_count=len(rows), equip_list=rows)
def write_capture(root, name, data=None, *, complete=True, decoded=False, equip=None):
    """A capture folder laid out as the exporter lays one out. `equip` overrides the decoded file's bytes."""
    run = root/'cn-captures'/name
    (run/'extracted'/'commands').mkdir(parents=True, exist_ok=True)
    # The summary exactly as the exporter writes it (it prints Rust's `true` / `false`, in lower case).
    (run/'extracted'/'summary.txt').write_text(
        'Direct live KCP reassembly\nCaptured packets: 8633\nKept ZZZ UDP packets: 1059\nKept ZZZ UDP bytes: 807127\n'
        'Reassembled messages: 137\nTarget command: 0x06D0\n'
        f'Target complete: {"true" if complete else "false"}\n', encoding='ascii')
    (run/'extracted'/'messages.jsonl').write_text('{}\n', encoding='ascii')
    if decoded:
        (run/'extracted'/'commands'/'equip.json').write_text(equip if equip is not None else json.dumps(data),
                                                             encoding='utf-8')
    return run


def refused(action, words):
    try:
        action()
    except ValueError as exc:
        assert words in str(exc), (words, str(exc))
    else:
        raise AssertionError('accepted: '+words)


# What outcome() says when the exporter's process is gone and it exported nothing. Any words would do: close()
# must pass them on as they are. (How outcome() reads a process is scripts/cn_reader_smoke.py's subject.)
EXITED = '读取器已退出，但没有导出库存。'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('home', nargs='?', type=Path, help='OneDragon install folder (only --capture needs it)')
    parser.add_argument('--capture', type=Path, help='a COPY of a real capture folder: the real exporter judges')
    args = parser.parse_args()
    if args.capture and not args.home:
        parser.error('--capture needs the OneDragon folder, where the exporter is installed')
    from drive_disc_manager import cn_equip, cn_reader, game_data
    from drive_disc_manager.cn_export import compare, normalize, refresh
    from drive_disc_manager.store import read, save

    # A first install has no downloaded game data. Suits whose stable key is built in still keep their identity,
    # and every numeric suit id is retained whether the suit is known or not.
    game_data._folder, game_data._data = None, None
    offline = fixture()
    offline['equip_list'][0]['suit_id'] = 39900
    offline_rows = normalize(cn_equip.to_zood(offline))['discs']
    offline_known = next(d for d in offline_rows if d['id'] == '106')
    offline_unknown = next(d for d in offline_rows if d['id'] == '101')
    assert (offline_known['setKey'], offline_known['suitId']) == ("Dawn'sBloom", '33300')
    assert (offline_unknown['setKey'], offline_unknown['suitId']) == ('Unknown', '39900')
    print('PASS first offline: supported suit identity and numeric suit ids survive without downloaded data')

    # The game's data has to be there before the other discs are keyed: a small copy for the fixture's suits.
    with TemporaryDirectory() as own:
        game_data_fixture.install(Path(own)/'plugin_data'/'drive_disc_manager'/'1')

    data = fixture()
    # Every real disc followed these; the fixture keeps to them.
    for r in data['equip_list']:
        assert r['slot'] == r['id'] % 10 and r['suit_id'] == r['id']//100*100, r['uid']
        keys = [s['key'] for s in r['sub_properties']]
        assert r['main_property']['key'] not in keys and len(set(keys)) == len(keys), r['uid']
        assert all(1 <= s['count'] <= 6 for s in r['sub_properties']), r['uid']
    discs = {d['id']: d for d in normalize(cn_equip.to_zood(data))['discs']}
    assert len(discs) == len(ROWS) == 6, (len(discs), len(ROWS))
    assert discs['101']['setKey'] == 'ChaosJazz', 'set 31800, missing from the exporter table'
    assert discs['102']['setKey'] == 'BunnyinWonderland', 'set 33700, missing from the exporter table'
    assert discs['103']['setKey'] == discs['104']['setKey'] == 'NotesFromtheChained', 'set 33800, mislabelled'
    assert (discs['101']['slotKey'], discs['101']['mainStatKey'], discs['101']['lock']) == ('1', 'hp', True)
    assert (discs['103']['slotKey'], discs['103']['mainStatKey'], discs['103']['level']) == ('5', 'atk_', 15)
    assert (discs['102']['lock'], discs['106']['lock']) == (False, False)
    export = cn_equip.to_zood(data)
    assert normalize(export)['characters'] == normalize(export)['wengines'] == []
    characters = [dict(key='Anton', level=60, mindscape=4)]
    wengines = [dict(id='engine-1', key='DrillRigRedAxis', level=60, modification=3, location='Anton')]
    with_training = normalize(dict(export, characters=characters, wengines=wengines))
    assert with_training['characters'] == characters and with_training['wengines'] == wengines
    refused(lambda: normalize(dict(export, characters=[{'key': ''}])), '角色清单无效')
    refused(lambda: normalize(dict(export, wengines=['engine-1'])), '音擎清单无效')
    assert discs['105']['substats'] == [dict(key='anomProf', upgrades=2), dict(key='atk_', upgrades=1),
                                        dict(key='crit_', upgrades=1), dict(key='crit_dmg_', upgrades=5)]
    assert discs['106']['substats'] == [dict(key='atk', upgrades=1), dict(key='crit_', upgrades=1),
                                        dict(key='pen', upgrades=1)]
    # Roll counts add up as the game counts them: a +15 disc has had five upgrades.
    assert sum(s['upgrades'] for s in discs['102']['substats']) == 9 and discs['102']['level'] == 15
    # A-rank rule from the exporter's source (3 -> A, level cap 12). This account holds no A-rank disc, so this
    # one is written to the game's rules (slot 2 always carries flat ATK) and is not a real disc.
    a_rank = disc(107, 31142, 12, False, 12103, [(20103, 3), (21103, 1), (13103, 1), (11103, 1)])
    a_rank['rarity'] = 3
    assert normalize(cn_equip.to_zood(dict(data, equip_list=[a_rank], equip_count=1)))['discs'][0]['rarity'] == 'A'
    # The exporter's rules this port keeps: a repeated uid, an impossible roll count.
    broken = copy.deepcopy(data)
    broken['equip_list'][1]['uid'] = 101
    refused(lambda: normalize(cn_equip.to_zood(broken)), '编号无效或重复')
    broken = copy.deepcopy(data)
    broken['equip_list'][5]['sub_properties'][0]['count'] = 7
    refused(lambda: normalize(cn_equip.to_zood(broken)), '强化档数有误')
    broken = copy.deepcopy(data)
    del broken['equip_list'][0]['main_property']['key']
    refused(lambda: normalize(cn_equip.to_zood(broken)), '缺少属性')
    broken = copy.deepcopy(data)
    broken['equip_list'][0]['main_property']['key'] = '39901'
    refused(lambda: normalize(cn_equip.to_zood(broken)), '缺少属性')

    # Unknown numeric properties are aliases, not malformed known data. Their rolls and all known neighbors stay
    # intact; only values that require knowing the property are left unobserved.
    unfamiliar = copy.deepcopy(data)
    unfamiliar['equip_list'][0]['main_property']['key'] = 39901
    unfamiliar['equip_list'][1]['sub_properties'][0]['key'] = 39902
    unfamiliar_snapshot = normalize(cn_equip.to_zood(unfamiliar))
    unfamiliar_discs = {d['id']: d for d in unfamiliar_snapshot['discs']}
    unknown_main = unfamiliar_discs['101']
    unknown_sub = unfamiliar_discs['102']
    assert unknown_main['mainStatKey'] == 'prop39901' and unknown_main['observedValues']['main'] == {}
    assert unknown_main['substats'] == discs['101']['substats']
    assert unknown_sub['substats'][0] == dict(key='atk', upgrades=2)  # sorted known neighbor
    assert next(s for s in unknown_sub['substats'] if s['key'] == 'prop39902')['upgrades'] == 2
    assert 'prop39902' not in unknown_sub['observedValues']['subs']
    assert unknown_sub['observedValues']['main'] == discs['102']['observedValues']['main']
    for uid in ('103', '104', '105', '106'):
        assert unfamiliar_discs[uid] == discs[uid], f'known neighbor {uid} changed'
    bad_slot = cn_equip.to_zood(unfamiliar)
    bad_slot['discs'][0]['slotKey'] = '9'
    refused(lambda: normalize(bad_slot), '号位和主属性不匹配')
    # A suit this plugin does not know yet is NOT refused any more: one new suit in a game version must not put
    # the whole account beyond reach. The disc is kept as Unknown with its suit id, and nothing else changes.
    broken = copy.deepcopy(data)
    broken['equip_list'][0]['suit_id'] = 39900
    kept = normalize(cn_equip.to_zood(broken))['discs']
    assert len(kept) == len(ROWS), ('a disc was dropped over an unknown suit', len(kept))
    odd = next(d for d in kept if d['id'] == '101')
    assert (odd['setKey'], odd['suitId']) == ('Unknown', '39900'), odd
    assert (odd['slotKey'], odd['level'], odd['mainStatKey'], odd['lock']) == ('1', 0, 'hp', True), 'the rest of the disc is intact'
    assert kept[1]['suitId'] == '33700', 'a known suit keeps its numeric identity too'
    assert {d['setKey'] for d in kept if d['id'] != '101'} == {d['setKey'] for d in discs.values() if d['id'] != '101'}
    # and the planner leaves such a disc alone: it is never a discard candidate. Row 102 is unlocked, so without
    # this it would go through the keep-or-discard rules.
    from drive_disc_manager.planner import plan
    from drive_disc_manager.store import defaults, equipment_names
    stranger = copy.deepcopy(data)
    stranger['equip_list'][1]['suit_id'] = 39900
    snapshot = normalize(cn_equip.to_zood(stranger))
    cfg = dict(defaults(), auto_sync=False)
    report = plan(snapshot, cfg, dict(fields={}, version='test'), equipment_names({}))
    rows = {r['id']: r for r in report['discs']}
    odd = rows['102']
    assert odd['decision'] != '弃置候选' and any('39900' in item for item in odd['review']), (odd['decision'], odd['review'])
    assert odd['decision'] == '待复核' and not odd['reasons'], (odd['decision'], odd['reasons'])
    assert odd['upgrade'] is None if 'upgrade' in odd else True, 'a disc of an unknown suit is not proposed for an upgrade'
    # A locked disc of an unknown suit is kept because it is locked, as every locked disc is.
    locked = rows['101']
    assert locked['decision'] == '保留' and locked['reasons'] == ['游戏内已锁定'], (locked['decision'], locked['reasons'])
    # The other discs are decided exactly as they are when every suit is known.
    known = plan(normalize(cn_equip.to_zood(data)), cfg, dict(fields={}, version='test'), equipment_names({}))
    assert {k: v['decision'] for k, v in rows.items() if k != '102'} == {r['id']: r['decision'] for r in known['discs'] if r['id'] != '102'}
    property_rows = {r['id']: r for r in plan(unfamiliar_snapshot, cfg, dict(fields={}, version='test'),
                                               equipment_names({}))['discs']}
    reviewed = property_rows['102']
    assert reviewed['decision'] == '待复核' and any('prop39902' in item for item in reviewed['review'])
    assert reviewed.get('upgrade') is None
    locked_unknown = property_rows['101']
    assert locked_unknown['decision'] == '保留' and locked_unknown['reasons'] == ['游戏内已锁定']
    assert any('prop39901' in item for item in locked_unknown['review'])
    print(f'PASS conversion: {len(ROWS)} real disc shapes incl. 3 sets the exporter table lacks or mislabels; '
          'strict malformed properties; unknown numeric main/sub properties retained and reviewed; A-rank rule')

    with TemporaryDirectory() as metadata:
        account = Path(metadata)/'plugin_data'/'drive_disc_manager'/'1'
        game_data_fixture.install(account)
        output = account/'exports'/'zzz-drives-zood-v1.json'
        save(output, cn_equip.to_zood(data))
        known_spellings = game_data.spellings()
        # The first read predates suit 33300 in the local game data. The second reads the same file after that data
        # arrives: no export rewrite, no relogin, and no new export timestamp.
        with patch.object(game_data, 'spellings', return_value={k: v for k, v in known_spellings.items() if k != 33300}):
            assert refresh(account, lambda: None) == f'已导入 {len(ROWS)} 张'
        before = read(account/'cn-inventory.json')
        was_unknown = next(d for d in before['discs'] if d['id'] == '106')
        assert (was_unknown['setKey'], was_unknown['suitId']) == ('Unknown', '33300')
        export_bytes = output.read_bytes()
        export_stamp = before['exportStamp']
        saved_bytes = (account/'cn-inventory.json').read_bytes()
        assert refresh(account, lambda: None) == '套装识别 1 张'
        recognized = read(account/'cn-inventory.json')
        now_known = next(d for d in recognized['discs'] if d['id'] == '106')
        assert (now_known['id'], now_known['setKey'], now_known['suitId']) == ('106', "Dawn'sBloom", '33300')
        assert output.read_bytes() == export_bytes and recognized['exportStamp'] == export_stamp
        assert refresh(account, lambda: None) == '驱动盘没有变化'
        assert output.read_bytes() == export_bytes
        # A registry timestamp is metadata too: persist it without making the export look freshly written.
        with patch.object(game_data, 'updated', return_value=recognized['gameDataUpdated'] + 1):
            assert refresh(account, lambda: None) == '驱动盘没有变化'
        metadata_refreshed = read(account/'cn-inventory.json')
        assert metadata_refreshed['gameDataUpdated'] == recognized['gameDataUpdated'] + 1
        assert metadata_refreshed['exportStamp'] == export_stamp and output.read_bytes() == export_bytes
        recognized_bytes = (account/'cn-inventory.json').read_bytes()

        upgraded = copy.deepcopy(now_known)
        upgraded['level'] = 3
        upgraded['substats'].append(dict(key='hp_', upgrades=1))
        assert compare([was_unknown], [upgraded]) == '套装识别 1 张，属性变化 1 张'

        # A malformed known property does not replace the last good inventory, even with valid neighboring discs.
        invalid = cn_equip.to_zood(data)
        invalid['discs'][0]['mainStatKey'] = 'not-a-property'
        save(output, invalid)
        refused(lambda: refresh(account, lambda: None), '号位和主属性不匹配')
        assert (account/'cn-inventory.json').read_bytes() == recognized_bytes != saved_bytes
        print('PASS same-file metadata refresh: Unknown recognized with stable UID/suitId/export stamp; '
              'simultaneous upgrade separate; invalid input leaves inventory unchanged')

    with TemporaryDirectory() as tmp:
        account = Path(tmp)/'plugin_data'/'drive_disc_manager'/'1'
        game_data_fixture.install(account)          # the same data for the account the recovery paths use
        state = account.parent/'_reader'/cn_reader.STATE
        output = account/'exports'/'zzz-drives-zood-v1.json'
        output.parent.mkdir(parents=True)
        # The run began an hour ago, in the past, in the real present. A capture belongs to a run by the time the
        # exporter puts in its folder name; an export file belongs to it by when the file was written. The capture
        # folders below are named for a made-up day far ahead, so that time test always passes for them.
        started = time.time()-3600
        # The exporter's offline replay, as a stand-in: records the call, then decodes that capture.
        calls = []

        def exporter(exe, capture):
            calls.append(capture.name)
            assert exe == placeholder, 'the replay must be given the exporter the installer hands out'
            write_capture(account, capture.name, data, complete=True, decoded=True)
            return capture/'extracted'/'commands'/'equip.json'

        # Nothing here may look for the exporter: CI has none, and looking is what downloads it.
        # (scripts/reader_download_smoke.py covers that download.) The replay stand-in above only checks that it
        # was handed what the installer would have handed out.
        placeholder = account.parent/'_reader'/cn_reader.VERSION/'zzz-drive-exporter.exe'
        installed = lambda root: placeholder  # noqa: E731
        looking = lambda why: AssertionError('the exporter was looked for: '+why)  # noqa: E731
        never = lambda why: (patch.object(cn_equip, 'replay', side_effect=AssertionError('exporter must not run: '+why)),
                             patch.object(cn_reader, 'executable', side_effect=looking(why)))  # noqa: E731
        written = lambda: len(normalize(json.loads(output.read_text('utf-8')))['discs'])  # noqa: E731
        replays = lambda: (patch.object(cn_equip, 'replay', exporter), patch.object(cn_reader, 'executable', installed))  # noqa: E731

        # Whether the exporter's process is still there is the host's business (psutil comes with OneDragon; CI has
        # none). scripts/cn_reader_smoke.py covers how outcome() reads a process. Here each step says what happened.
        exported = lambda: patch.object(cn_reader, 'outcome', lambda root, pid, out: '已导出库存')  # noqa: E731
        exited = lambda: patch.object(cn_reader, 'outcome', lambda root, pid, out: EXITED)  # noqa: E731

        # 0. A decode whose disc list does not add up to its own count is not a decode.
        mismatch = write_capture(account, 'zzz-exporter-capture-20301130-140000-000', data, decoded=True,
                                 equip=json.dumps(dict(data, equip_count=5)))
        refused(lambda: cn_equip.read_equip(mismatch/'extracted'/'commands'/'equip.json'), '不完整')
        assert cn_equip.latest(account, started) == ('replay', mismatch), cn_equip.latest(account, started)
        print('PASS a decode that does not add up is not taken as one')

        # 1. Decoded by the exporter, whose export then failed: used as it is.
        shutil.rmtree(account/'cn-captures')
        write_capture(account, 'zzz-exporter-capture-20301130-141601-772', data, decoded=True)
        with ExitStack() as stack:
            for patching in never('the capture is already decoded'):
                stack.enter_context(patching)
            assert cn_reader.recover(account, started)
        assert written() == len(ROWS) == 6 and calls == []
        print(f'PASS decoded capture: {len(ROWS)} discs written without running or looking for the exporter')

        # 2. A later capture of the same run is complete but was never decoded (the exporter ended first):
        #    the newest capture decides, and the exporter's replay decodes that one.
        output.unlink()
        later = write_capture(account, 'zzz-exporter-capture-20301130-150000-000', complete=True)
        with ExitStack() as stack:
            for patching in replays():
                stack.enter_context(patching)
            assert cn_reader.recover(account, started)
        assert calls == [later.name] and written() == len(ROWS), calls
        print('PASS undecoded newer capture: replayed with the installed exporter; the older decode is not passed off as the new one')

        # 3. The newest capture's equip.json was half written when the exporter ended: replayed again.
        output.unlink()
        newest = write_capture(account, 'zzz-exporter-capture-20301130-160000-000', complete=True, decoded=True,
                               equip='{"equip_count": 6, "equip_list": [')
        with ExitStack() as stack:
            for patching in replays():
                stack.enter_context(patching)
            assert cn_reader.recover(account, started)
        assert calls == [later.name, newest.name] and written() == len(ROWS), calls
        print('PASS half-written equip.json: that capture is replayed, not an older one')

        # 3b. So is a decode whose list does not add up to its own count: that capture is replayed, not the one before.
        mismatch = write_capture(account, 'zzz-exporter-capture-20301130-161000-000', data, decoded=True,
                                 equip=json.dumps(dict(data, equip_count=5)))
        with ExitStack() as stack:
            for patching in replays():
                stack.enter_context(patching)
            assert cn_reader.recover(account, started)
        assert calls == [later.name, newest.name, mismatch.name], calls
        print('PASS a decode that does not add up: that capture is replayed too')

        # 4. A capture newer than the complete one holds nothing (the game was not logged in for it).
        #    The complete capture before it still belongs to this run and is used.
        output.unlink()
        write_capture(account, 'zzz-exporter-capture-20301130-170000-000', complete=False)
        with ExitStack() as stack:
            for patching in never('an incomplete capture needs no replay'):
                stack.enter_context(patching)
            assert cn_reader.recover(account, started)
        assert written() == len(ROWS)
        print('PASS a newer capture without the response is skipped; the complete one of this run is used')

        # 5. Nothing of this run: no inventory, and the exporter is never run.
        cases = [('no capture', None),
                 ('a capture older than this run', ('zzz-exporter-capture-20260101-000000-000', dict(complete=True, decoded=True))),
                 ('a capture without the response', ('zzz-exporter-capture-20301130-190000-000', dict(complete=False)))]
        for name, made in cases:
            output.unlink(missing_ok=True)
            shutil.rmtree(account/'cn-captures', ignore_errors=True)
            if made:
                write_capture(account, made[0], data, **made[1])
            with ExitStack() as stack:
                for patching in never(name):
                    stack.enter_context(patching)
                assert not cn_reader.recover(account, started), name
            assert not output.exists(), name
        print(f'PASS {len(cases)} refusals: no capture / older than this run / response not captured')

        # 6. close(): the page's one call when the exporter stops. The exporter ended without exporting; the outcome
        #    is recorded truthfully, and what it decoded still becomes the inventory.
        shutil.rmtree(account/'cn-captures', ignore_errors=True)
        write_capture(account, 'zzz-exporter-capture-20301130-180000-000', data, complete=True, decoded=True)
        save(state, dict(account='1', pid=999999, started=started, status='waiting'))
        with ExitStack() as stack:
            for patching in (*never('close() finds a decoded capture'), exited()):
                stack.enter_context(patching)
            result = cn_reader.close(account, 999999)
        assert result == cn_reader.RECOVERED, result
        record = json.loads(state.read_text('utf-8'))
        assert record['status'] == 'done' and record['reason'] == cn_reader.RECOVERED, record
        assert written() == len(ROWS)
        print(f'PASS close(): "{result}"')

        # 7. Nothing to recover from: close() keeps the exporter's own failure and records it as failed.
        output.unlink()
        shutil.rmtree(account/'cn-captures', ignore_errors=True)
        save(state, dict(account='1', pid=999999, started=started, status='waiting'))
        with ExitStack() as stack:
            for patching in (*never('close() finds nothing to recover'), exited()):
                stack.enter_context(patching)
            result = cn_reader.close(account, 999999)
        assert result == '读取器已退出，但没有导出库存。', result
        record = json.loads(state.read_text('utf-8'))
        assert record['status'] == 'failed' and record['reason'] == result, record
        print('PASS close(): a failure stays a failure')

        # 8. An exporter that exported by itself is still reported as its own export.
        output.write_text('{"format":"ZOOD"}', encoding='utf-8')
        save(state, dict(account='1', pid=999999, started=started, status='waiting'))
        with ExitStack() as stack:
            for patching in (*never('the exporter exported by itself'), exported()):
                stack.enter_context(patching)
            result = cn_reader.close(account, 999999)
        assert result == '已导出库存', result
        assert json.loads(state.read_text('utf-8'))['reason'] == '已导出库存'
        print('PASS close(): the exporter\'s own export is reported as such')

    if args.capture:
        real_exporter_judges(args, cn_equip, cn_reader, normalize)
    print('PASS CN inventory from the exporter\'s decoded data')


def real_exporter_judges(args, cn_equip, cn_reader, normalize):
    """The real exporter replays the real capture; the tally it prints for itself is the yardstick.

    It carries no expected numbers of its own. Run it on a copy of the capture: a replay rewrites equip.json.
    """
    exe = args.home/'plugin_data'/'drive_disc_manager'/'_reader'/cn_reader.VERSION/'zzz-drive-exporter.exe'
    done = subprocess.run([str(exe), '--from-capture', str(args.capture), '--capture-root', str(args.capture.parent)],
                          input=b'', capture_output=True, timeout=180)
    text = done.stdout.decode('utf-8', 'replace')
    count = re.search(r'decoded (\d+) drive discs', text)
    assert count, text[-800:]
    per_slot = dict(re.findall(r'(\d): (\d+)', re.search(r'per slot: \{([^}]*)\}', text)[1]))
    per_level = dict(re.findall(r'(\d+): (\d+)', re.search(r'per level: \{([^}]*)\}', text)[1]))
    discs = normalize(cn_equip.to_zood(cn_equip.read_equip(args.capture/'extracted'/'commands'/'equip.json')))['discs']
    assert sum(map(int, per_slot.values())) == sum(map(int, per_level.values())) == int(count[1]), (
        count[1], per_slot, per_level)
    mine = (len(discs), {str(k): str(v) for k, v in sorted(collections.Counter(int(d['slotKey']) for d in discs).items())},
            {str(k): str(v) for k, v in sorted(collections.Counter(d['level'] for d in discs).items())})
    theirs = (int(count[1]), per_slot, per_level)
    assert mine == theirs, ('\nplugin   : '+repr(mine), '\nexporter : '+repr(theirs))
    print(f'PASS real exporter judged: {len(discs)} discs; per-slot and per-level counts equal its own')


if __name__ == '__main__':
    main()

