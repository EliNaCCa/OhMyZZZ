"""Opening-weight evidence on warehouse details and a freshly read disc; no game access."""
import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import game_data_fixture


def piece(uid, level, stats):
    from drive_disc_manager.cn_export import normalize_disc
    raw = dict(id=uid, rarity='S', level=level, setKey='TestSet', slotKey='4', mainStatKey='atk_',
               substats=[dict(key=key, upgrades=count) for key, count in stats.items()],
               lock=False, location='', trash=False)
    return dict(normalize_disc(raw), ownerState='bag', lockState='unlocked', markState='unmarked',
                trash=False, observedGrade='S')


def smoke(home):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src'), str(home/'plugins')]
    from PySide6.QtWidgets import QApplication
    from drive_disc_manager.disc_detail_page import DiscDetails
    from drive_disc_manager.disc_trace import probe_trace
    from drive_disc_manager.planner import plan
    from drive_disc_manager.recent_discs import describe
    from drive_disc_manager.store import config, fingerprint, save

    app = QApplication([])
    with TemporaryDirectory() as temp:
        root = Path(temp)/'1'
        game_data_fixture.install(root)
        cfg = dict(config(root), autoUpgrade=True, includeOwned=True, reserve=2)
        fields = {'matrix/TestSet/4':['atk_']}
        for agent in ('Alpha', 'Bravo'):
            fields.update({f'build/{agent}/sets4':['TestSet'], f'build/{agent}/slot4':['ATK%'],
                           f'build/{agent}/subs':['CR, CD']})
        rules = dict(version='opening-detail', fields=fields)
        save(root/'config.json', cfg)
        save(root/'rules.json', rules)
        save(root/'owned-agents.json', ['Alpha', 'Bravo'])
        fresh = piece('1', 0, dict(crit_=1, crit_dmg_=1, hp=1))
        developed = piece('2', 3, dict(crit_=1, crit_dmg_=1, hp=1, def_=1))
        owned = ['Alpha', 'Bravo']

        observation = dict(status='verified', disc=dict(fresh, fingerprint=fingerprint(fresh)))
        probe, _ = probe_trace(observation, cfg, rules, {}, owned)
        assert [use['label'] for use in probe['openingUses']] == owned
        notes = [note for note in probe['explanation'] if note.startswith('起手权重 · ')]
        assert len(notes) == 2
        for note, use in zip(notes, probe['openingUses'], strict=True):
            assert use['label'] in note and '权重来源 角色' in note
            assert f"总分 {use['score']/10:.1f} / 门槛 {use['requiredScore']/10:.1f} 分" in note
            assert f"有效 {use['hits']} / {use['requiredHits']} 条" in note
            assert '首要命中 暴击率、暴击伤害' in note and '尚需与同类成品比较' in note
        from drive_disc_manager.game_data import stat_label
        for item in probe['openingUses'][0]['statScores']:
            expected = (f"{stat_label(item['stat'])} {item['score']/10:.1f} 分"
                        f"（{item['rolls']} 档 × {item['weight']/10:.1f}）")
            assert expected in notes[0]

        record = dict(account='1', started=1, finished=2, status='verified',
                      discs=[dict(fresh, fingerprint=fingerprint(fresh))])
        recent = describe(root, record, {})[0]
        assert '起手权重 · Alpha' in recent['advice'] and '起手权重 · Bravo' in recent['advice']
        assert '尚需与同类成品比较' in recent['advice']

        snapshot = dict(format='ZOD', source='Zenless Optimizer', dbVersion=2, version=1,
                        characters=[], wengines=[], discs=[fresh, developed],
                        audit=dict(exported=2, game_total=2, delta=0))
        report = plan(snapshot, cfg, rules, {}, known_owned=owned)
        warehouse, grown = report['discs']
        details = DiscDetails()
        details.present(warehouse, report, set_name='TestSet', coverage=None, rule_keys=(), team_names=())
        text = details.summary.toPlainText()
        assert '起手权重 · Alpha' in text and '起手权重 · Bravo' in text and '权重来源 角色' in text
        assert '尚需与同类成品比较' not in text

        details.present(grown, report, set_name='TestSet', coverage=None, rule_keys=(), team_names=())
        assert '缺少可追溯 +0 盘面，当前 +3 分数不作为起手分' in details.summary.toPlainText()
        assert '起手权重 · Alpha｜' not in details.summary.toPlainText()
        grown_probe, _ = probe_trace(dict(status='verified', disc=dict(developed, fingerprint=fingerprint(developed))),
                                     cfg, rules, {}, owned)
        assert not grown_probe.get('openingUses')
        assert '缺少可追溯 +0 盘面' in grown_probe['explanation'][-1]

        future_fields = dict(fields, **{'build/Future/sets4':['TestSet'], 'build/Future/slot4':['ATK%'],
                                       'build/Future/subs':['CR, CD']})
        future, _ = probe_trace(observation, dict(cfg, futureAgents=['Future']),
                                dict(rules, fields=future_fields), {}, ())
        assert future['futureOpeningUses'][0]['label'] == 'Future'
        assert any(note.startswith('起手权重 · 未来用途 · Future') and '权重来源 角色' in note
                   for note in future['explanation'])
        assert not future.get('trialUse'), 'future-only protection must not create spending advice'

        # A verified receipt carries the original +0 evidence forward; the detail formats that evidence.
        details.present(dict(grown, openingUses=warehouse['openingUses']), report,
                        set_name='TestSet', coverage=None, rule_keys=(), team_names=())
        text = details.summary.toPlainText()
        assert '起手权重 · Alpha｜' in text and '缺少可追溯 +0 盘面' not in text
        details.close()
    app.quit()
    print('PASS warehouse/new-disc opening scores, per-stat evidence, provenance and comparison wording')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--home', type=Path, required=True)
    smoke(parser.parse_args().home.resolve())
