"""Read the finished ZOOD file exported by zzz-drive-exporter for CN Windows."""
import json
import os
import re
import time
from pathlib import Path

from . import game_data
from .optimizer import STATS, exported_s_main
from .store import InventoryUnavailable, fingerprint, inventory, read, save
from .subscriptions import SLOT_MAIN


SOURCE = 'zzz-drive-exporter'
FILE = 'cn-inventory.json'
EXPORT_NAME = 'zzz-drives-zood-v1.json'
FOLDER_FILE = 'cn-export-folder.json'
LEVEL_CAP = {'S': 15, 'A': 12, 'B': 9}
STAT_KEYS = {'impact_': 'impact', 'enerRegen_': 'energyRegen_'}
UNKNOWN_PROPERTY = re.compile(r'prop[1-9][0-9]*')


def unknown_property(key):
    return UNKNOWN_PROPERTY.fullmatch(key) is not None


def normalize_disc(raw, *, suits=None, suit_key=game_data.suit_key):
    if not isinstance(raw, dict):
        raise ValueError('盘的数据格式有误')
    uid = raw.get('id')
    if not isinstance(uid, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', uid) or int(uid) >= 2**64:
        raise ValueError('缺少有效的驱动盘编号')
    slot, rank, level = raw.get('slotKey'), raw.get('rarity'), raw.get('level')
    if not isinstance(rank, str) or rank not in LEVEL_CAP or type(level) is not int or not 0 <= level <= LEVEL_CAP[rank]:
        raise ValueError('驱动盘品级或等级有误')
    raw_main, name = raw.get('mainStatKey'), raw.get('setKey')
    if not isinstance(name, str) or not name.strip() or not isinstance(raw_main, str):
        raise ValueError('缺少套装或主属性')
    main = STAT_KEYS.get(raw_main, raw_main)
    if (not isinstance(slot, str) or slot not in SLOT_MAIN
            or (main not in SLOT_MAIN[slot] and not unknown_property(main))):
        raise ValueError('号位和主属性不匹配')
    substats = raw.get('substats')
    if not isinstance(substats, list) or len(substats) > 4:
        raise ValueError('副词条格式有误')
    rolls = {}
    for sub in substats:
        key = sub.get('key') if isinstance(sub, dict) else None
        if (not isinstance(key, str) or key == main or key in rolls
                or not (STATS.get(key, (None, None))[1] or unknown_property(key))):
            raise ValueError('副词条重复或无法识别')
        count = sub.get('upgrades')
        if type(count) is not int or not 1 <= count <= 6:
            raise ValueError('副词条强化档数有误')
        rolls[key] = count
    owner = raw.get('location', '')
    # The exporter writes a blank wearer and no discard mark. markKnown says this file read the game's own
    # discard mark (the live inventory does); then trash is that mark, in both directions.
    known = raw.get('markKnown')
    if (not isinstance(owner, str) or len(owner) > 80 or (owner and (not owner.isprintable() or not owner.strip()))
            or type(raw.get('lock')) is not bool or known not in (None, True)
            or type(raw.get('trash')) is not bool or (known is not True and raw['trash'] is not False)):
        raise ValueError('该导出版本的穿戴或标记格式有变化')
    owner = owner.strip()
    suit_id = raw.get('suitId')
    valid_suit_id = isinstance(suit_id, str) and re.fullmatch(r'[1-9][0-9]{0,9}', suit_id) is not None
    if valid_suit_id:
        name = (game_data.spellings() if suits is None else suits).get(int(suit_id), 'Unknown')
    else:
        name = suit_key(name)
    # v0.2.1 writes a blank for every disc. Only a named wearer is evidence.
    disc = dict(id=uid, setKey=name, slotKey=slot, rarity=rank, level=level,
                mainStatKey=main, substats=[dict(key=k, upgrades=rolls[k]) for k in sorted(rolls)],
                location=owner, ownerState='worn' if owner else 'unknown', lock=raw['lock'],
                lockState='locked' if raw['lock'] else 'unknown',
                markState=('marked' if raw['trash'] else 'unmarked') if known is True else 'unknown')
    disc['trash'] = disc['markState'] == 'marked'
    # The numeric identity survives both an unknown suit and its later recognition.
    if valid_suit_id:
        disc['suitId'] = suit_id
    if rank == 'S':
        from .reserve_policy import development
        if development(level, rolls) is None:
            raise ValueError('强化等级和副词条档数不符')
        disc['observedValues'] = dict(
            main={} if unknown_property(main) else {main: exported_s_main(main, level)},
            subs={k: round(STATS[k][1] * v, 4) for k, v in rolls.items() if not unknown_property(k)})
    return disc


def normalize(data):
    if (not isinstance(data, dict) or data.get('format') != 'ZOOD' or type(data.get('version')) is not int
            or data['version'] != 1 or data.get('source') != SOURCE or not isinstance(data.get('discs'), list)):
        raise ValueError('请选择国服读取器导出的 ZOOD 文件')
    from functools import cache
    suits = game_data.spellings()
    suit_key = cache(game_data.suit_key)
    discs = sorted((normalize_disc(row, suits=suits, suit_key=suit_key) for row in data['discs']), key=lambda d: int(d['id']))
    if not discs:
        raise ValueError('导出文件里没有驱动盘，请检查读取器')
    owners = [(d['location'].casefold(), d['slotKey']) for d in discs if d['location']]
    if len(set(owners)) != len(owners):
        raise ValueError('导出文件里同一代理人的一个号位有两张盘')
    characters, wengines = data.get('characters', []), data.get('wengines', [])
    if not isinstance(characters, list) or any(not isinstance(row, dict) or
            not isinstance(row.get('key'), str) or not row['key'].strip() for row in characters):
        raise ValueError('国服导出的角色清单无效')
    if not isinstance(wengines, list) or any(not isinstance(row, dict) for row in wengines):
        raise ValueError('国服导出的音擎清单无效')
    snapshot = dict(format='ZOD', version=1, dbVersion=2, networkPreview=True, source=SOURCE,
                    discs=discs, characters=characters, wengines=wengines)
    inventory(snapshot, preview_only=True)
    return snapshot


def compare(previous, current):
    before = {d['id']: d for d in previous}
    after = {d['id']: d for d in current}
    common = before.keys() & after.keys()
    if not common:
        return f'已导入 {len(after)} 张'
    recognized = {k for k in common
                  if before[k].get('setKey') == 'Unknown' and after[k].get('setKey') != 'Unknown'}

    def physically_changed(key):
        old = before[key]
        if key in recognized:
            old = dict(old, setKey=after[key]['setKey'])
        return fingerprint(old) != fingerprint(after[key])

    changed = []
    for name, count in [('新增', len(after.keys() - before.keys())), ('减少', len(before.keys() - after.keys())),
                        ('套装识别', len(recognized)),
                        ('属性变化', sum(physically_changed(k) for k in common)),
                        ('锁定变化', sum(before[k]['lock'] != after[k]['lock'] for k in common)),
                        ('换装', sum(bool(before[k].get('location') and after[k].get('location')) and
                                    before[k]['location'] != after[k]['location'] for k in common)),
                        ('穿戴记录更新', sum(bool(before[k].get('location')) != bool(after[k].get('location')) for k in common))]:
        if count:
            changed.append(f'{name} {count} 张')
    return '，'.join(changed) or '驱动盘没有变化'


def source_path(root, previous):
    last = previous.get('exportFile', '')
    folder = read(root / FOLDER_FILE, {})
    # A successful file import supersedes an older folder selection in the same commit as the snapshot.
    if folder and folder['previousFile'] == last:
        return Path(folder['file'])
    return Path(last) if last else root / 'exports' / EXPORT_NAME


def check_source_owner(root, path):
    for other in root.parent.iterdir():
        if not other.name.isdecimal() or other == root:
            continue
        snap = read(other / FILE, {})
        claimed = [source_path(other, snap)]
        if snap.get('exportFile'):
            claimed.append(Path(snap['exportFile']))
        for existing in claimed:
            if existing.resolve() == path or (existing.is_file() and path.is_file() and existing.samefile(path)):
                raise ValueError('这个导出文件已用于另一个一条龙账号')


def select_folder(root, directory, check_account):
    """Choose the reader folder, or its exports subfolder, even before the first export."""
    folder = Path(directory).resolve()
    if not folder.is_dir():
        raise ValueError('请选择读取器所在的文件夹或它的 exports 文件夹')
    if folder.name.casefold() != 'exports':
        folder = folder / 'exports'
    path = (folder / EXPORT_NAME).resolve()
    check_source_owner(root, path)
    previous = read(root / FILE, {})
    check_account()
    save(root / FOLDER_FILE, dict(file=str(path), previousFile=previous.get('exportFile', '')))
    return path


def file_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def same_export(path, stat, previous):
    stamp = previous.get('exportStamp')
    return (str(path) == previous.get('exportFile') and stat.st_mtime_ns == previous.get('exportWrittenNs')
            and (stamp is None or tuple(stamp) == file_stamp(stat)))


class InventoryConflict(InventoryUnavailable):
    """A valid login inventory disagreed with the current warehouse."""


def refresh(root, check_account, path=None, *, showcase_uid='', wiki=None, game_count=None, verify_new=None):
    """Under the maintenance lock, refresh only the file selected for this account."""
    previous = read(root / FILE, {})
    started = time.time()
    bound = previous.get('exportFile', '')
    manual = path is not None
    path = (Path(path) if manual else source_path(root, previous)).resolve()
    if not path.exists():
        raise InventoryUnavailable(f'尚未收到国服仓库文件。等待读取器导出到 {path}')
    if path.suffix.lower() != '.json':
        raise ValueError('请选择 ZOOD 的 JSON 文件')
    if manual or not bound or path != Path(bound):
        check_source_owner(root, path)
    with path.open('rb') as stream:
        original = os.fstat(stream.fileno())
        written_ns = original.st_mtime_ns
        payload = stream.read(16_000_001)
        if file_stamp(os.fstat(stream.fileno())) != file_stamp(original):
            raise ValueError('读取器正在写入库存，请稍后刷新')
    if len(payload) > 16_000_000:
        raise ValueError('导出文件过大，请选择 ZOOD 仓库文件')
    revision = game_data.updated()
    data = json.loads(payload.decode('utf-8-sig'))
    snapshot = normalize(data)
    if 'loginInventory' in data:
        login = data['loginInventory']
        if not isinstance(login, dict) or login.get('account') != root.name:
            raise InventoryUnavailable('登录库存不属于当前一条龙账号')
        if game_count is None:
            if not same_export(path, original, previous) or previous.get('verifiedLogin') != login:
                raise InventoryUnavailable('请从仓库页核对本轮库存')
        else:
            from .cn_reader import saved
            run = saved(root)
            if (run.get('account') != root.name or run.get('currentFile') != str(path)
                    or type(login.get('started')) not in (int, float)
                    or not run.get('started', float('inf')) <= login['started'] <= time.time()):
                raise InventoryUnavailable('尚未收到本轮完整登录库存')
            count = len(snapshot['discs'])
            if count != game_count:
                raise InventoryConflict(f'本轮读取 {count} 张，游戏仓库 {game_count} 张')
        snapshot['verifiedLogin'] = login
    elif game_count is not None:
        raise InventoryUnavailable('尚未收到本轮完整登录库存')
    snapshot['gameDataUpdated'] = revision
    before, after = previous.get('discs', []), snapshot['discs']
    if before and (not manual or game_count is not None) and {d['id'] for d in before}.isdisjoint(d['id'] for d in after):
        raise ValueError('这份文件与上次没有同一张盘，请在仓库重新选择本账号的导出文件')
    same_source = same_export(path, original, previous)
    if same_source and 'ocrNewUids' in previous:
        snapshot['ocrNewUids'] = previous['ocrNewUids']
    elif verify_new is not None:
        verified = verify_new(before, after)
        if verified is not None:
            snapshot['ocrNewUids'] = verified
    if showcase_uid:
        from .showcase import read_showcase
        snapshot['showcase'] = read_showcase(showcase_uid, after, wiki or {}, previous.get('showcase', {}))
    check_account()
    if file_stamp(path.stat()) != file_stamp(original):
        raise ValueError('读取器正在更新库存，请稍后刷新')
    if (before == after and same_source
            and previous.get('showcase') == snapshot.get('showcase')
            and previous.get('verifiedLogin') == snapshot.get('verifiedLogin')
            and previous.get('ocrNewUids') == snapshot.get('ocrNewUids')
            and previous.get('gameDataUpdated') == snapshot.get('gameDataUpdated')):
        from .disc_order import bind_scan, snapshot_ranks, sync
        from .store import config, equipment_names
        order = sync(root, previous)
        if game_count is None:
            if snapshot_ranks(order, previous) is None:
                bind_scan(root, previous, equipment_names(wiki or {}) | config(root).get('aliases', {}))
            (root / FOLDER_FILE).unlink(missing_ok=True)
            audit_export(root, previous, started)
        return '驱动盘没有变化'
    message = compare(before, after)
    old_show, new_show = previous.get('showcase') or {}, snapshot.get('showcase') or {}
    if old_show.get('uid') and old_show.get('uid') == new_show.get('uid'):
        old_owners, new_owners = old_show['owners'], new_show['owners']
        moved = sum(old_owners[key] != new_owners[key] for key in old_owners.keys() & new_owners.keys())
        if moved:
            change = f'展柜换装 {moved} 张'
            message = change if message == '驱动盘没有变化' else message + '，' + change
    snapshot.update(exportFile=str(path), exportWrittenNs=written_ns, exportStamp=file_stamp(original), lastChange=message)
    save(root / FILE, snapshot)
    from .disc_order import bind_scan, sync
    from .store import config, equipment_names
    sync(root, snapshot)
    if game_count is None:
        bind_scan(root, snapshot, equipment_names(wiki or {}) | config(root).get('aliases', {}))
        (root / FOLDER_FILE).unlink(missing_ok=True)
        audit_export(root, snapshot, started)
    return message


def audit_export(root, snapshot, started):
    from .salvage_audit import native_run, needs_review, observe_native, reconcile
    previous = read(root/'dismantle-result.json', {})
    pending = previous if needs_review(previous) else read(root/'dismantle-preview.json', {})
    if (not pending.get('beforeUids') or pending.get('afterInventory') or not root.name.isdecimal()
            or pending.get('account') != int(root.name) or not pending.get('exportFile')
            or Path(pending['exportFile']) != Path(snapshot['exportFile'])):
        return
    if not needs_review(previous):
        from one_dragon.utils import os_utils
        account = int(root.name)
        observe_native(root, account, native_run(Path(os_utils.get_work_dir()), account), started)
    reconcile(root, snapshot)
