"""Offline receipt-report samples: plans are not actions, UID deltas are not attribution."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager.cn_export import file_stamp
from drive_disc_manager.store import digest, save
from scripts.round_receipt_report import main, render_round_report


def disc(uid, level=0, *, marked=False, locked=False, four=False, crit=1):
    stats = [('crit_', crit), ('hp', 1), ('def_', 1)]
    if four or level:
        stats.append(('pen', 1))
    return dict(id=str(uid), exportUid=str(uid), setKey='SoulRock', slotKey='4', mainStatKey='atk_', rarity='S',
                level=level, substats=[dict(key=key, upgrades=count) for key, count in stats],
                lock=locked, lockState='locked' if locked else 'unlocked',
                trash=marked, markState='marked' if marked else 'unmarked', location='')


def row(uid, level=0, **extra):
    value = dict(id=str(uid), exportUid=str(uid), set='SoulRock', slot='4', main='atk_', level=level,
                 rolls={item['key']: item['upgrades'] for item in disc(uid, level).get('substats', [])},
                 decision='保留', qualityDecision='试强化', reasons=['试强化'], explanation=[], review=[], ambiguous=False,
                 marked=False, scannedLock='unlocked')
    value.update(extra)
    return value


def tier(uid, before, after, stamp, change, decision='继续'):
    return dict(uid=str(uid), submittedNs=stamp, disc=' synthetic', before=before, target=after, level=after,
                status='verified', change=change, decision=decision, note='', marked=False,
                evidence=dict(uid=str(uid), beforeFingerprint=f'before-{uid}-{before}', after=disc(uid, after, four=True)))


with TemporaryDirectory() as tmp:
    account = Path(tmp)/'account'
    round_dir = account/'mark-actions'/'100'
    save(round_dir/'plan.json', {})
    before_discs = [disc(uid, marked=uid in (4, 7), four=uid in (3, 4)) for uid in range(1, 8)]
    before_discs[5] = disc(6, 15, four=True)
    before = dict(source='fixture', discs=before_discs)
    plan_rows = [
        row(1, upgradeFloor=[dict(label='代理人甲', stats=['crit_'], weights={'crit_': 10}, minimum=20,
                                      perfect=60, full=True, weightSource='测试订阅')],
            upgrade=dict(target=3, score=10, ceiling=60)),
        row(2, decision='弃置候选', qualityDecision='弃置', reasons=[], checkForDiscard=True),
        row(3, qualityDecision='备用 · 未强化胚子', reasons=['四词条双暴胚子'], ownedUses={},
            development=dict(initial=4), rolls={'crit_': 1, 'crit_dmg_': 1, 'hp': 1, 'def_': 1}),
        row(4, decision='已弃置', qualityDecision='弃置', reasons=[], marked=True,
            ruleUses=[['matrix/SoulRock/4', '', '主属性不符'], ['build/Agent/slot4', '代理人乙', '主属性不符']]),
        row(5, upgrade=dict(target=3)),
        row(6, 15, qualityDecision='成品', reasons=['轮初 +15'], frozenFifteen=True),
        row(7, decision='已弃置', qualityDecision='弃置', reasons=[], marked=True),
    ]
    plan = dict(inventory=digest(before), discs=plan_rows,
                reserveCoverage=[dict(set='SoulRock', slot='4', main='atk_', agents=['代理人甲'],
                                      purposes=[dict(purpose='通用', count=2, covered=1)])])
    save(round_dir/'plan.json', plan)

    after_discs = [disc(1, 6, four=True, crit=2), disc(2, marked=True), disc(3, four=True, locked=True),
                   disc(4, four=True, marked=True), disc(5), disc(6, 15, four=True), disc(9)]
    after_discs[1]['substats'][0]['key'] = 'crit_dmg_'
    after_discs[2]['substats'][0]['key'] = 'crit_'
    after_discs[2]['substats'][1]['key'] = 'crit_dmg_'
    after = dict(source='fixture-after', discs=after_discs)
    save(account/'before.json', before)
    save(account/'after.json', after)
    save(account/'cn-inventory.json', after)

    final1 = disc(1, 6, four=True, crit=2)
    final2 = disc(2, marked=True)
    final3 = disc(3, four=True, locked=True)
    final3['substats'][1]['key'] = 'crit_dmg_'
    receipts = {
        '1': dict(uid='1', rank=1, stage='done', updatedNs=160, disc=final1,
                  row=row(1, 6, qualityDecision='成品', reasons=['备用 · 通用'], upgrade=None,
                          upgradeFloor=plan_rows[0]['upgradeFloor'], rolls={'crit_': 2, 'hp': 1, 'def_': 1, 'pen': 1}),
                  timing=dict(total=12.3, tiers=[dict(target=3, total=4.2), dict(target=6, total=5.1)])),
        '2': dict(uid='2', rank=2, stage='done', updatedNs=161, disc=final2,
                  row=row(2, decision='已弃置', qualityDecision='弃置', reasons=[], marked=True),
                  timing=dict(total=2.5)),
        '3': dict(uid='3', rank=3, stage='done', updatedNs=162, disc=final3,
                  row=row(3, qualityDecision='备用 · 未强化胚子', reasons=['四词条双暴胚子'], ownedUses={},
                          development=dict(initial=4), rolls={'crit_': 1, 'crit_dmg_': 1, 'hp': 1, 'def_': 1},
                          scannedLock='locked')),
        '5': dict(uid='5', rank=5, stage='deferred', updatedNs=163, reason='镀剂不足，本档未扣料'),
    }
    for uid, receipt in receipts.items():
        save(round_dir/f'uid-{uid}.json', receipt)
    save(account/'upgrade-runs'/'100.json', [
        tier(1, 0, 3, 110, '新增暴击率 2.4%'),
        dict(tier(1, 3, 6, 120, '暴击率 2.4% → 4.8%', '留作备用'), note='实得 2.0 分，达到理论极限'),
        dict(tier(2, 0, 3, 140, '缺少实物，不能计档'), evidence={}),
        dict(tier(5, 0, 0, 130, ''), status='unchanged', level=0, target=0,
             evidence=dict(uid='5', beforeFingerprint='same', after=disc(5))),
        tier(2, 0, 3, 999, '轮外不得出现'),
    ])
    save(account/'upgrade-result.json', dict(status='pending', uid='5', submittedNs=150, target=3,
                                             before=disc(5), label='synthetic'))
    audit = dict(accepted=True, status='passed', conclusion='全仓验收通过', stage='reconciled', startedNs=100,
                 finishedNs=200, planDigest=digest(plan), evidence=dict(afterInventoryDigest=digest(after)),
                 categories=dict(qualified15=dict(label='合格+15', count=2)), blockingIssues=[])
    save(account/'audit.json', audit)
    simulation = dict(inventory=digest(before), names={'SoulRock': '测试套装'}, scenarios=[])
    save(account/'simulation.json', simulation)

    text = render_round_report(round_dir, before_inventory=account/'before.json', after_inventory=account/'after.json',
                               final_audit=account/'audit.json', simulation_report=account/'simulation.json')
    assert 'UID绑定且字段完整：实得 2 档；提交后无变化 1 次' in text
    assert '新增暴击率 2.4%' in text and '暴击率 2.4% → 4.8%' in text
    assert '实得 2.0 分，达到理论极限' in text
    assert '轮外不得出现' not in text
    assert '缺少实物，不能计档' in text and '资料不全/冲突，未计实得' in text
    assert 'UID 5 有未对账强化，未记为实得档位' in text
    assert '组内席位：通用 1/2' in text and '席位已满，末位 2.0' in text
    assert '当前实得 2.0 / +15上界 5.0' in text and '权重来源 测试订阅' in text
    assert '独立四词条双暴保护已生效' in text and '不占普通未来胚子名额' in text
    assert '主词条不符分组' in text and '代理人乙' in text
    assert '耗时（仅回执记录）：总耗时 12.3 秒' in text and '第1档目标 +3，总耗时 4.2 秒' in text
    assert '当前已标弃置，状态为候拆，不写成已拆解' in text
    assert '离库原因未证明，不记为插件或玩家拆解' in text
    assert '玩家手动拆解' not in text and '插件拆解完成' not in text
    assert '新库存新增 UID；不记为插件获得、强化或标记' in text
    assert '镀剂不足，本档未扣料' in text and '不以计划盘冒充实读盘' in text
    assert '绑定本轮，可用于其验收范围' in text
    assert 'final audit 通过，逐 UID 的操作表述仍只来自对应实物回执' in text
    uid4_section = text.split('| 4 | 测试套装', 1)[1].split('\n', 1)[0]
    assert '无本 UID 逐UID实机回执' in uid4_section and '回执实得变化' not in uid4_section

    # A differently digested "before" file is rejected, while the immutable plan still renders.
    rebound = render_round_report(round_dir, account_dir=account, before_inventory=account/'after.json')
    assert '所给轮初库存摘要与 plan.inventory 不同，且未通过启动 checkpoint 文件戳绑定，未采用' in rebound
    assert '不可变逐UID计划仍可用于规则说明' in rebound
    assert '未提供完成后新库存' in rebound
    assert '新库存未见到此 UID' not in rebound

    held = dict(startedNs=100, inventory=digest(before), review=['3'])
    held_text = render_round_report(round_dir, before_inventory=account/'before.json', startup_checkpoint=held)
    assert '本轮待复核清单保留此 UID' in held_text
    untouched_dir = account/'mark-actions'/'200'
    save(untouched_dir/'plan.json', plan)
    untouched = render_round_report(untouched_dir, before_inventory=account/'before.json')
    assert '| 保留当前档/待续强化 | 2 | 1、5 |' in untouched
    assert '| 保留 +0 | 1 | 3 |' in untouched
    assert '| 弃置建议（标记待核） | 1 | 2 |' in untouched

    # A raw export need not have the normalized snapshot's digest; the startup checkpoint binds its path and file stamp.
    raw_path = account/'raw-export.json'
    save(raw_path, dict(before, format='ZOOD'))
    stat = raw_path.stat()
    checkpoint_path = account/'startup.json'
    save(checkpoint_path, dict(startedNs=100, inventory=digest(before), file=str(raw_path),
                               stamp=stat.st_mtime_ns, exportStamp=file_stamp(stat)))
    raw_bound = render_round_report(round_dir, before_inventory=raw_path, after_inventory=account/'after.json',
                                    startup_checkpoint=checkpoint_path)
    assert '启动 export 文件戳已绑定' in raw_bound
    assert '且未通过启动 checkpoint 文件戳绑定，未采用' not in raw_bound

    output = account/'report.md'
    assert main([str(round_dir), '--before-inventory', str(account/'before.json'), '--after-inventory',
                 str(account/'after.json'), '--final-audit', str(account/'audit.json'), '-o', str(output)]) == 0
    assert output.is_file() and output.read_text(encoding='utf-8').startswith('# 全仓整理 · 逐UID实机回执')

print('PASS receipt report: real tier changes, timings, rules/seats/weights, candidate-salvage wording and non-attribution')
