"""Focused Telegram receipt formatting, evidence selection, chunking and retry-dedup smoke."""
from pathlib import Path
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.store import digest, fingerprint, read, save
from drive_disc_manager.telegram_receipt import (TELEGRAM_MESSAGE_LIMIT, _chunks, _state_path, _units,
                                                 build_round_receipt, send_production_receipt)


START = 1_700_000_000_000_000_000
INVOKED = START + 100_000
END = INVOKED + 100_000
INVENTORY = digest({'fixture': 'ranked-inventory'})


def disc(uid, level=0, *, crit=1, marked=False):
    stats = [('crit_', crit), ('hp', 1), ('def_', 1)]
    if level:
        stats.append(('pen', 1))
    values = {'crit_': 2.4 * crit, 'hp': 112.0, 'def_': 4.6, 'pen': 9.0}
    return dict(id=str(uid), exportUid=str(uid), setKey='SoulRock', exportSet='SoulRock', slotKey='4',
                mainStatKey='atk_', mainStatValue=46.0, rarity='S', level=level,
                substats=[dict(key=key, upgrades=count, value=values[key]) for key, count in stats],
                observedValues=dict(main={'atk_': 46.0}, subs={key: values[key] for key, _ in stats}),
                lock=not marked, lockState='unlocked' if marked else 'locked',
                trash=marked, markState='marked' if marked else 'unmarked', ownerState='bag', location='')


def row(uid, level=0, *, crit=1, decision='保留', reasons=None, marked=False, floor=False):
    value = dict(id=str(uid), exportUid=str(uid), set='SoulRock', slot='4', main='atk_', level=level,
                 rolls={key: count for key, count in [('crit_', crit), ('hp', 1), ('def_', 1)] + ([('pen', 1)] if level else [])},
                 decision=decision, qualityDecision='弃置' if marked else '成品', reasons=list(reasons or []),
                 explanation=[], review=[], ambiguous=False, marked=marked,
                 scannedLock='unlocked' if marked else 'locked', upgrade=None)
    if floor:
        value['upgradeFloor'] = [dict(label='代理人甲', stats=['crit_'], weights={'crit_': 10}, minimum=20,
                                      perfect=60, full=True, weightSource='测试订阅')]
    return value


def tier(uid, before, after, stamp, change, decision, *, crit, before_fp=None):
    after_disc = disc(uid, after, crit=crit)
    return dict(uid=str(uid), submittedNs=stamp, disc='synthetic', before=before, target=after, level=after,
                status='verified', change=change, decision=decision, note='', marked=False,
                evidence=dict(uid=str(uid), beforeFingerprint=before_fp or f'before-{uid}-{before}', after=after_disc))


class FakePush:
    def __init__(self, fail_call=None):
        self.fail_call = fail_call
        self.calls = []
        self.delivered = []

    def push(self, *, title, content, image=None, channel_id=None):
        call = len(self.calls) + 1
        self.calls.append(dict(title=title, content=content, image=image, channel_id=channel_id))
        if call == self.fail_call:
            return False, 'requests failed at botSECRET/sendMessage'
        self.delivered.append(self.calls[-1])
        return True, '推送成功'


with TemporaryDirectory() as tmp:
    root = Path(tmp)/'1'
    round_dir = root/'mark-actions'/str(START)
    save(round_dir/'plan.json', {})

    first = tier(101, 0, 3, INVOKED + 1_000, '新增暴击率 2.4%', '建议再试到 +6', crit=2)
    second = tier(101, 3, 6, INVOKED + 2_000, '暴击率 2.4% → 4.8%', '留作备用', crit=3,
                  before_fp=fingerprint(first['evidence']['after']))
    old = tier(106, 0, 3, INVOKED - 1_000, '旧档不得出现', '留作备用', crit=2)
    save(root/'upgrade-runs'/'old-and-current.json', [old, first, second])

    latest_before, latest_after = disc(103), disc(103, 3, crit=2)
    save(root/'upgrade-result.json', dict(status='verified', uid='103', submittedNs=INVOKED + 3_000,
                                          target=3, before=latest_before, after=latest_after, label='synthetic',
                                          rollChange='暴击率 2.4% → 4.8%', decision='建议弃置，升满上界不足',
                                          note='实得升档', marked=True))

    rows = {
        '101': row(101, floor=True),
        '102': row(102, decision='弃置候选', reasons=['升满上界低于同类末位']),
        '103': row(103, floor=True),
        '104': row(104, 6, reasons=['仍需续升']),
        '105': row(105, reasons=['计划但未执行']),
        '106': row(106, reasons=['上次调用已处理']),
    }
    plan = dict(inventory=INVENTORY, discs=list(rows.values()))
    save(round_dir/'plan.json', plan)
    save(root/'mark-checkpoint.json', dict(version=2, account='1', startedNs=START, inventory=INVENTORY))

    final101 = disc(101, 6, crit=3)
    final102 = disc(102, marked=True)
    final103 = disc(103, 3, crit=2, marked=True)
    uid_receipts = {
        '101': dict(uid='101', rank=1, stage='done', updatedNs=INVOKED + 4_000, disc=final101,
                    row=row(101, 6, crit=3, reasons=['备用 · 通用'], floor=True)),
        '102': dict(uid='102', rank=2, stage='done', updatedNs=INVOKED + 5_000, disc=final102,
                    row=row(102, decision='已弃置', reasons=['升满上界低于同类末位'], marked=True)),
        '103': dict(uid='103', rank=3, stage='done', updatedNs=INVOKED + 6_000, disc=final103,
                    row=row(103, 3, crit=2, decision='已弃置', reasons=[], marked=True, floor=True)),
        '104': dict(uid='104', rank=4, stage='deferred', updatedNs=INVOKED - 50_000, disc=disc(104, 6),
                    row=dict(rows['104'], upgrade=dict(target=9)), reason='镀剂不足，本档未扣料'),
    }
    for uid, receipt in uid_receipts.items():
        save(round_dir/f'uid-{uid}.json', receipt)

    markers = {
        'old': dict(uid='106', state='marked', action='mark', result=dict(mark='marked'), inventory=INVENTORY,
                    time=(INVOKED - 2_000)/1e9),
        'keep': dict(uid='105', state='pending', action='mark', result=dict(mark='marked'), inventory=INVENTORY,
                     time=(INVOKED + 7_000)/1e9),
        '102': dict(uid='102', state='marked', action='mark', result=dict(mark='marked'), inventory=INVENTORY,
                    time=(INVOKED + 4_500)/1e9, decision='弃置候选', reasons=['升满上界低于同类末位']),
        '103': dict(uid='103', state='marked', action='mark', result=dict(mark='marked'), inventory=INVENTORY,
                    time=(INVOKED + 5_500)/1e9, decision='弃置候选', reasons=[]),
    }
    for number in range(100):
        uid = str(200 + number)
        if number == 1:
            uid = 'ocr-proven-generation-17'
        marked_disc = dict(disc(uid, marked=True), rarity='A' if number == 0 else 'S')
        local = number == 1
        marked_row = dict(row(uid, decision='已弃置', marked=True), ocrLocal=local)
        rows[uid] = marked_row
        plan['discs'].append(dict(row(uid, decision='弃置候选'), ocrLocal=local))
        save(round_dir/f'uid-{uid}.json', dict(uid=uid, rank=10 + number, stage='done',
                                               updatedNs=INVOKED + 10_000 + number, disc=marked_disc, row=marked_row))
        markers[uid] = dict(uid=uid, state='marked', action='mark', result=dict(mark='marked'), inventory=INVENTORY,
                            time=(INVOKED + 9_000 + number)/1e9)
    # Re-save after adding the unbounded marked set; checkpoint.inventory remains the original inventory digest.
    save(round_dir/'plan.json', plan)
    save(root/'markers.json', markers)
    save(root/'mark-inspect-progress.json', dict(stage='materials-deferred', startedNs=START, updatedNs=END,
                                                 deferredUids=[dict(uid='104', rank=4, level=6, target=9)],
                                                 native='skipped', nativeReason='本轮有一张需复核的已标弃置盘',
                                                 error='镀剂不足，本档未扣料：本轮其余动作已完成'))

    receipt = build_round_receipt(root, INVOKED)
    assert receipt is not None
    text = receipt.body
    assert (receipt.upgraded_discs, receipt.upgraded_tiers, receipt.newly_marked, receipt.deferred) == (2, 3, 101, 1)
    assert '实际强化 2 张 · 新标弃置 101 张' in text
    assert '逐档' not in text and '备盘' not in text and '升满上界' not in text
    assert all(f'UID {number} ·' in text for number in range(202, 300))
    assert '本周增量盘 17 ·' in text and 'ocr-proven-generation-17' not in text
    assert all(f'UID {uid} ·' not in text for uid in (104, 105, 106, 200))
    first_line = next(line for line in text.splitlines() if line.startswith('UID 101 ·'))
    assert '4号位 +6' in first_line and 'atk_ 46%' in first_line and 'crit_ 7.2%' in first_line
    assert first_line.endswith('未标弃置 · 已锁')
    assert next(line for line in text.splitlines() if line.startswith('UID 103 ·')).endswith('已标弃置 · 未锁')
    assert '待升 1 张 · 镀剂不足，本档未扣料' in text
    assert '本轮跳过，后续日常照常' in text

    service = FakePush(fail_call=2)
    app = NS(root=root, account=1, group='one_dragon', ctx=NS(push_service=service))
    first_result = send_production_receipt(app, INVOKED)
    assert not first_result.ok and first_result.chunks_sent == 1 and first_result.chunks_total >= 3, first_result
    assert 'botSECRET' not in first_result.message
    assert len(service.calls) == 2 and len(service.delivered) == 1

    second_result = send_production_receipt(app, INVOKED)
    assert second_result.ok and second_result.chunks_sent == second_result.chunks_total
    assert len(service.delivered) == second_result.chunks_total
    assert len({call['title'] for call in service.delivered}) == second_result.chunks_total
    assert service.calls[1]['content'] == service.calls[2]['content'], 'failed chunk must be retried verbatim'
    for call in service.calls:
        assert call['channel_id'] == 'TG' and call['image'] is None
        assert _units(call['title'] + '\n' + call['content']) <= TELEGRAM_MESSAGE_LIMIT
    state = read(_state_path(round_dir, INVOKED))
    assert all(message['sent'] for message in state['messages'])

    call_count = len(service.calls)
    third_result = send_production_receipt(app, INVOKED)
    assert third_result.ok and len(service.calls) == call_count, 'completed retry must not resend any chunk'
    manual = send_production_receipt(NS(root=root, account=1, group='ohmyzzz_manual_scan',
                                        ctx=NS(push_service=service)), INVOKED)
    assert manual.skipped and len(service.calls) == call_count
    stale = send_production_receipt(app, END + 1)
    assert stale.skipped and len(service.calls) == call_count

    # A new invocation with no new actions still reports the current shortage; config/network failure
    # is explicit, contains no transport credential text, and leaves every chunk unsent for retry.
    later = END + 100_000
    save(root/'mark-inspect-progress.json', dict(stage='materials-deferred', startedNs=START, updatedNs=later,
                                                 deferredUids=[dict(uid='104', rank=4, level=6, target=9)],
                                                 error='镀剂不足，本档未扣料：本轮其余动作已完成'))
    unavailable = FakePush(fail_call=1)
    failed = send_production_receipt(NS(root=root, account=1, group='one_dragon',
                                        ctx=NS(push_service=unavailable)), later)
    assert not failed.ok and failed.chunks_sent == 0 and failed.upgraded_tiers == 0 and failed.deferred == 1
    assert 'botSECRET' not in failed.message

    # Even an arbitrarily long single line is preserved exactly under the conservative UTF-16 limit.
    sample = '甲🙂' * 10_000
    pieces = _chunks(sample, 137)
    assert ''.join(pieces) == sample and all(_units(piece) <= 137 for piece in pieces)

print('PASS Telegram receipt: one final-state line per processed disc, shortages, TG-only bounded delivery and retry dedupe')
