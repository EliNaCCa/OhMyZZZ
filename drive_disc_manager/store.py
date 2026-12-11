"""Atomic per-account files. A ZOD export id is only meaningful in its own snapshot."""
import hashlib
import json
import os
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep

from .drive_disc_manager_const import APP_ID


class InventoryUnavailable(ValueError):
    """No current reader export is available for this run."""


def account_folder(ctx, index):
    """The folder of one account under this plugin's data folder.

    This is the one place that works it out, and it tells the game's names (game_data) where the player's files
    are: the game data lives in the folder shared by the accounts, so every caller that learns an account folder
    here has the names, whichever way it came in (the settings page, a run, the run record).
    """
    from . import game_data
    root = ctx.get_plugin_data_dir(APP_ID)/str(index)
    game_data.attach(root)
    return root


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        if default is None:
            raise
        return default


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        # Windows readers can briefly deny replacement. Keep the previous complete receipt visible.
        for delay in (0.025, 0.05, 0.1, 0.2, 0):
            try:
                os.replace(temp, path)
                break
            except PermissionError as exc:
                if not delay or getattr(exc, 'winerror', None) not in (5, 32, 33):
                    raise
                sleep(delay)
    finally:
        temp.unlink(missing_ok=True)


def fingerprint(d):
    # Include roll counts and any supplied numeric values. lock/location can change.
    return digest([d['setKey'], str(d['slotKey']), d['mainStatKey'], d['level'], d['rarity'],
                   d.get('mainStatValue'), sorted((s['key'], s['upgrades'], s.get('value')) for s in d['substats'])])


def roll_base(z):
    # inventory_scan v1.4.7 writes the initial roll as 1. Keep raw fields
    # intact so upgrading this calculation preserves pins and marker history.
    return 1 if z.get('source') in ('Zenless Optimizer', 'OhMyZZZ CN') or z.get('networkPreview') is True else 0


def equipment_names(wiki):
    """Map a suit's key to its Chinese name: the game's own names (game_data) over the scanner dictionary's.

    The dictionary is what the scanner reads the warehouse with; the game's names come first wherever both
    have the suit, and name the suits the dictionary does not know yet.
    """
    from . import game_data
    names = {}
    suit_keys = game_data.spellings()
    for suit_id, entry in wiki.get('equipment', {}).items():
        if not isinstance(entry, dict):
            continue
        en, zh = entry.get('EN'), entry.get('CHS')
        if isinstance(en, dict):
            en = en.get('name')
        if isinstance(zh, dict):
            zh = zh.get('name')
        if isinstance(en, str) and en.strip() and isinstance(zh, str) and zh.strip():
            key = suit_keys.get(int(suit_id)) if str(suit_id).isascii() and str(suit_id).isdecimal() else None
            names[key or game_data.suit_key(en)] = zh.strip()
    names.update(game_data.set_names())
    return names


def equipment_keys(names):
    """Resolve a displayed name only when it identifies exactly one subscription key."""
    reverse = {}
    for key, label in names.items():
        if isinstance(label, str) and label.strip():
            label = label.strip()
            reverse[label] = key if label not in reverse else None
    return {label:key for label, key in reverse.items() if key}


def equipment_key(raw, names, reverse):
    from .game_data import suit_key
    key = suit_key(raw)
    return key if key != raw or key in names else reverse.get(raw.strip(), raw)


def pin_keys(disc, names, reverse, fp, *, unique):
    """The keys a disc's pins and marker history are filed under: the canonical suit spelling first (where a new
    pin goes), then the spellings older readers wrote (the raw one, the name without punctuation, the Chinese
    title). Another spelling identifies the disc only when no other disc of the inventory shares its canonical
    identity (`unique`); otherwise only the disc's own fingerprint does."""
    if not unique:
        return [fp]
    raw = disc['setKey']
    key = equipment_key(raw, names, reverse)
    label = names.get(key)
    spellings = [key, raw, ''.join(c for c in key if c.isalnum())]
    if isinstance(label, str):
        label = label.strip()
        if label not in names and reverse.get(label) == key:
            spellings.append(label)
    return [fp if name == raw else fingerprint(dict(disc, setKey=name)) for name in dict.fromkeys(spellings) if name]


def saved_keys(row):
    """The keys a planned row's pins and marker history are filed under."""
    return row.get('pinKeys') or [row['fp']]


def is_pinned(row, pins):
    return any(key in pins for key in saved_keys(row))


def toggle_pin(row, pins):
    keys = saved_keys(row)
    saved = set(pins)
    return sorted(saved.difference(keys) if is_pinned(row, saved) else saved | {keys[0]})


def inventory(z, *, preview_only=False):
    if not isinstance(z, dict) or (z.get('format'), z.get('dbVersion'), z.get('version')) != ('ZOD', 2, 1):
        raise ValueError('需要 ZOD v1 / dbVersion 2 完整导出')
    if not all(isinstance(z.get(k), list) for k in ('discs', 'characters', 'wengines')):
        raise ValueError('缺少盘、角色或音擎清单')
    ds = z['discs']
    base = roll_base(z)
    audit = z.get('audit') or {}
    if z.get('networkPreview') and not preview_only:
        raise ValueError('请先在游戏中核对库存')
    if not (preview_only and z.get('networkPreview') is True) and (audit.get('partial') or any(type(audit.get(k)) is not int or audit[k] != v
                                   for k, v in [('game_total',len(ds)),('exported',len(ds)),('delta',0)])):
        total = audit.get('game_total')
        detail = f'（游戏内 {total}，导出 {len(ds)}）' if type(total) is int else ''
        raise ValueError('库存不完整或缺少游戏内数量核对'+detail+'，请重新扫描')
    ids = set()
    for d in ds:
        if not isinstance(d,dict) or not all(isinstance(d.get(k),str) and d[k] for k in ('id','setKey','mainStatKey','rarity')):
            raise ValueError('缺少盘身份字段')
        if d['id'] in ids or str(d.get('slotKey')) not in list('123456') or type(d.get('level')) is not int or not 0 <= d['level'] <= 15:
            raise ValueError('重复导出编号或号位、等级异常')
        if not isinstance(d.get('substats'),list) or len(d['substats']) > 4:
            raise ValueError('副词条格式异常')
        keys = set()
        for s in d['substats']:
            if not isinstance(s,dict) or not isinstance(s.get('key'),str) or not s['key'] or s['key'] in keys or type(s.get('upgrades')) is not int or not base <= s['upgrades'] <= base+5:
                raise ValueError('副词条重复或缺失强化档数')
            keys.add(s['key'])
        ids.add(d['id'])
    return ds, Counter(fingerprint(d) for d in ds)


def defaults():
    return dict(reserve=2, reserve_rules=[], trimRecommended=False, pins=[], protect15=True, protectNaturalCrit=True, profiles=[], overrides={},
                auto_sync=True, run_scanner=True, applyMarkers=False, autoUpgrade=False, upgradeStepLimit=0, rotateSpareLocks=False, fieldProfile='',
                optimizer_url='', roster=[], aliases={}, includeOwned=True, futureAgents=[], excludedAgents=[],
                lineupPriorityAgents=[], lineupSimulationMode='daily',
                inventorySource='ocr', dailyLimit=1, weeklyLimit=7, networkWeeklyLimit=1, autoFullReview=False,
                rinaPenPriority=False)


def snapshot_path(root, cfg):
    if cfg.get('inventorySource') == 'cn_export':
        return root / 'cn-inventory.json'
    return root / ('network-inventory.json' if cfg.get('inventorySource') == 'network' else 'inventory.json')


def preview_path(root, cfg):
    if cfg.get('inventorySource') == 'cn_export':
        return root / 'cn-preview.json'
    return root / ('network-preview.json' if cfg.get('inventorySource') == 'network' else 'preview.json')


def config(root):
    saved = read(root / 'config.json', {})
    saved.pop('afterEarly', None)  # Retired scheduler integration.
    legacy_limit = saved.pop('upgradeSteps', 1)
    if type(legacy_limit) is int and 2 <= legacy_limit <= 99:
        saved.setdefault('upgradeStepLimit', legacy_limit)
    return {**defaults(), **saved}


def observed_agents(snapshot):
    keys = [c.get('key') for c in snapshot.get('characters', ()) if isinstance(c, dict)]
    keys.extend(d.get('location') for d in snapshot.get('discs', ())
                if isinstance(d, dict) and d.get('ownerState') == 'worn')
    return {key.strip() for key in keys if isinstance(key, str) and key.strip()}


def remember_agents(root, keys):
    path = root / 'owned-agents.json'
    previous = set(read(path, []))
    if keys - previous:
        save(path, sorted(previous | keys))


def network_agents(root):
    path = root/'network-owned-agents.json'
    if path.is_file():
        return set(read(path))
    # Earlier releases saved the account's network inventory without a roster index.
    return observed_agents(read(root/'network-inventory.json', {}))


def roster_showcase(root, cfg, cn=None):
    uid = cfg.get('showcaseUid')
    if not uid:
        return {}
    if cn is None:
        cn = read(root/'cn-inventory.json', {})
    records = [read(root/'showcase-agents.json', {}), cn.get('showcase') or {}]
    return max((item for item in records if item.get('uid') == uid and 'training' in item and not item.get('note')),
               key=lambda item: item.get('at', 0), default={})


def known_agents(root, *, showcase=None):
    from .mys_roster import cached_roster
    declared = read(root/'challenge-preferences.json', {}).get('agents', {})
    cn = read(root/'cn-inventory.json', {})
    cfg = config(root)
    if showcase is None:
        showcase = roster_showcase(root, cfg, cn)
    disc_record = cn.get('showcase') or {}
    shown = disc_record.get('owners', {}).values() if cfg.get('showcaseUid') and disc_record.get('uid') == cfg['showcaseUid'] else ()
    return (set(read(root/'owned-agents.json', [])) | network_agents(root) | set(declared) |
            observed_agents(cn) | set(shown) | set(showcase.get('training', {})) |
            {row['name'] for row in cached_roster(root)})


def import_inventory(root, path, *, readings=None, cn_export=None, names=None):
    path = Path(path)
    if 'partial' in path.name.lower():
        raise ValueError('部分扫描文件')
    original = z = read(path)
    try:
        if cn_export is not None:
            from .inventory_comparison import verify_cn_inventory
            z = verify_cn_inventory(cn_export, z, readings, names or {})
        elif readings is not None:
            from .scan_copies import with_copies
            z = with_copies(z, readings)
        inventory(z)
    except ValueError:
        if readings is not None and isinstance(z, dict):
            from .scan_observations import save_observations
            recount = None
            if cn_export is None and any(row.get('scanCell') for row in readings):
                # Only this account's own just-finished scan may supply the observations.
                recount = dict(export=original, readings=readings)
            save_observations(root, z, path.stat().st_mtime, recount=recount)
        raise
    # An account keeps unlocked agents. A later disc-only export has an empty
    # characters array and should not retire agents seen in earlier full scans.
    previous = read(root/'inventory.json', {})
    remember_agents(root, observed_agents(previous) | observed_agents(z))
    save(root / 'inventory.json', z)
    return len(z['discs'])


def recount_inventory(root):
    """Rebuild a missing OCR inventory from the last finished traversal, without game input."""
    from .scan_copies import with_copies
    if (root/'inventory.json').exists():
        return
    record = read(root/'scan-observations.json', {})
    evidence = record.get('recount')
    if not evidence:
        raise ValueError('请先扫描仓库')
    export = evidence['export']
    if export.get('source') != 'Zenless Optimizer' or record['total'] != export['audit'].get('game_total'):
        raise ValueError('扫描记录缺少仓库总数，请重新扫描')
    repaired = with_copies(export, evidence['readings'])
    inventory(repaired)
    repaired['observedAt'] = record['at']
    remember_agents(root, observed_agents(repaired))
    save(root/'inventory.json', repaired)
