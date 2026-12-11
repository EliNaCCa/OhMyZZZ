"""Replay enhancement pages with observed OCR boxes and no game input."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import upgrade_ui as panel
from drive_disc_manager.optimizer import exported_s_main
from drive_disc_manager.store import fingerprint


def piece(level, hits):
    from drive_disc_manager.optimizer import STATS
    return dict(id='sample', setKey='测试', slotKey='4', level=level, rarity='S', mainStatKey='atk_',
                lockState='locked', markState='unmarked', ownerState='bag', location='', trash=False, lock=True,
                substats=[dict(key=k, upgrades=n) for k, n in hits.items()],
                observedValues=dict(main={'atk_':exported_s_main('atk_', level)},
                                    subs={k:round(n*STATS[k][1], 4) for k, n in hits.items()}))


def words(level, detail, selected=0):
    if detail:
        return [('测试[4]', 180, 142), ('等级%02d' % level, 1260, 224), ('15', 1353, 224),
                ('主属性', 1191, 279), ('副属性', 1191, 373), ('套装效果', 1199, 522)]
    return [('测试[4]', 330, 223), ('主属性', 905, 300), ('副属性', 906, 390),
            (str(level), 998, 560), ('0/480', 1283, 560), (str(level), 1566, 560),
            ('0/100', 1161, 743), ('0/200', 1283, 743), (f'{selected}/300', 1404, 743),
            ('阶段添加', 1289, 866), ('升级', 1532, 866)]


def smoke():
    hits = dict(hp=1, def_=1, pen=1)
    start = piece(0, hits)
    fourth = dict(hits, crit_=1)
    four, five = piece(4, fourth), piece(5, fourth)
    six = piece(6, dict(fourth, pen=2))
    twelve = piece(12, dict(fourth, crit_=4))
    fifteen = piece(15, dict(fourth, crit_=4, hp=2))
    refund = [('材料返还', 960, 420), ('确认', 960, 730)]
    scanner = NS(ctx=NS(ocr=None, controller=Mock()), drive_disk_scanner=NS(parser=None))
    for old, new, detail in ((start, four, False), (start, five, True), (four, six, False), (twelve, fifteen, True)):
        ui = panel.UpgradeUI(scanner, lambda:None, 1, {}, chain=True)
        ui.title, ui.before, ui.goal = '测试[4]', old, new['level']
        ui.prepare_source = 'warehouse' if old['level'] == 0 else 'detail'
        ui.frame = Mock(return_value=object())
        ui.click = Mock()
        settled = words(new['level'], detail)
        with patch.object(panel, 'warehouse_header', return_value=('', None)), patch.object(panel, 'sleep'), \
             patch.object(panel, 'tokens', side_effect=[refund, refund, settled]), \
             patch.object(panel, 'picker_values', return_value=new['observedValues']):
            disc = ui.read_after()
        assert disc['level'] == new['level'] and fingerprint(disc) == fingerprint(new)
        assert disc['controlsSource'] == 'inherited' and disc['observedValues'] == new['observedValues']
        assert disc['readbackSource'] == ('detail' if detail else 'material-picker')
        ui.click.assert_called_once_with((960, 730))
        if new['level'] == 15:
            continue
        ui.click.reset_mock()
        with patch.object(panel, 'tokens', side_effect=[settled, words(new['level'], False)]) as ocr, \
             patch.object(ui, '_open_picker') as reopen:
            ui.prepare(disc, 3*(new['level']//3+1))
        assert reopen.call_count == int(detail) and ui.prepare_source == disc['readbackSource']
        # An open picker's own frame already shows the empty stage: no second capture before the click.
        assert ocr.call_count == 1 + int(detail), ocr.call_count
        ui.click.assert_called_once_with((1289, 866))
    print('PASS refund once, new fourth line at +4/+5, existing hit, final +15 and direct continuation')

    # The rolled stat, the level and all the other values must agree independently.
    valid = six['observedValues']
    for value in (dict(valid, main={'atk_':99}), dict(valid, subs=dict(valid['subs'], hp=224)),
                  dict(valid, subs=dict(valid['subs'], pen=27)), dict(valid, subs={'pen':18})):
        assert panel._advanced_reading(four, 6, value) is None
    assert panel._advanced_reading(four, 8, valid) is None
    assert panel._current_level(words(4, False, selected=1), False) is None
    assert panel._current_level([('15',1353,224)], True) is None
    # Detail crops have a narrower two-column grid. The numeric bonus must agree with a visible badge.
    cells = [('攻击力', 35, 28), ('16.5%', 283, 28), ('生命值', 36, 122), ('112', 284, 122),
             ('防御力', 365, 122), ('4.8%', 605, 122), ('穿透值+1', 39, 176), ('18', 284, 176),
             ('暴击率', 365, 176), ('2.4%', 605, 176)]
    labels = ({'攻击力':'atk_'}, {'生命值':'hp', '防御力':'def', '穿透值':'pen', '暴击率':'crit_'})
    assert panel._picker_values(cells, *labels, detail=True) == valid
    cells[7] = ('9', 284, 176)
    assert panel._picker_values(cells, *labels, detail=True) is None
    print('PASS stale preview, cap alone, wrong main and inconsistent substat deltas rejected')

    ui = panel.UpgradeUI(scanner, lambda:None, 1, {}, chain=True)
    ui.title, ui.before, ui.goal, ui.prepare_source = '测试[4]', start, 4, 'warehouse'
    ui.frame, ui.click = Mock(return_value=object()), Mock()
    # Incomplete numeric read twice; back up once from recognized detail then read the real warehouse panel.
    with ExitStack() as stack:
        stack.enter_context(patch.object(panel, 'tokens', return_value=words(4, True)))
        stack.enter_context(patch.object(panel, 'picker_values', return_value=None))
        stack.enter_context(patch.object(panel, 'sleep'))
        stack.enter_context(patch.object(panel, 'warehouse_header', side_effect=[('',None), ('',None), ('驱动仓库',1)]))
        stack.enter_context(patch('drive_disc_manager.scanner_ocr.adapter.grid'))
        read = stack.enter_context(patch.object(panel, 'read_selected', return_value=dict(four)))
        after = ui.read_after()
        assert after['readbackSource'] == 'warehouse-recovery' and after['observedValues'] == four['observedValues']
        assert ui.finish()['controlsSource'] == 'warehouse'
        read.assert_called_once()
    ui.click.assert_called_once_with((112, 50))
    ui.click.reset_mock()
    with patch.object(panel, 'warehouse_header', return_value=('',None)), \
         patch.object(panel, 'tokens', return_value=[('确认',960,730)]), \
         patch.object(panel, 'monotonic', side_effect=[0,1,15]), patch.object(panel, 'sleep'):
        try:
            ui.read_after()
        except ValueError:
            pass
        else:
            raise AssertionError('unrecognized dialog accepted')
    ui.click.assert_not_called()
    print('PASS one warehouse recovery observation and unknown dialog left untouched')

    ui = panel.UpgradeUI(scanner, lambda: None, 1, {}, chain=True)
    ui.before, ui.target = four, 6
    ui.shortage_seen = None
    ui.frame, ui.click = Mock(return_value=object()), Mock()
    buttons = [(1289, 866), (1532, 866)]
    bad = panel.PickerIdentityError('强化窗口的主副属性与选中盘未对上')
    ui.check_piece = Mock(side_effect=[bad, None, bad, None])
    before_click = Mock()
    with patch.object(panel, 'stage_reading', return_value=((4, 6), buttons)), patch.object(panel, 'sleep'):
        assert ui.preview() == (4, 6)
        ui.click.assert_not_called()
        ui.confirm(4, 6, before_click)
        before_click.assert_called_once_with()
        ui.click.assert_called_once_with(buttons[1])

        ui.click.reset_mock()
        before_click.reset_mock()
        ui.check_piece.side_effect = [bad, bad]
        try:
            ui.confirm(4, 6, before_click)
        except panel.PickerIdentityError:
            pass
        else:
            raise AssertionError('persistent wrong panel authorized a spend')
        before_click.assert_not_called()
        ui.click.assert_not_called()
    print('PASS fresh preview and confirm rereads accept transient OCR only after identity matches')


if __name__ == '__main__':
    smoke()
