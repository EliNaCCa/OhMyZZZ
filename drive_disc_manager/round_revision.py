"""Replan a ranked round from its original export and verified physical observations."""
from hashlib import sha256
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from time import time_ns

from .disc_order import trusted_ranks
from .incremental_marks import FILE, check_file
from .single_pass import _carry_review, _pending_marks, _review, _same_export
from .store import config, digest, equipment_names, fingerprint, inventory, read, save
from .trial_history import RECEIPT, summary
from .upgrade import advanced, same_family


MODEL_FILES = ('config.json', 'rules.json', 'mys-roster.json', 'owned-agents.json', 'network-owned-agents.json',
               'network-inventory.json', 'challenge-preferences.json', 'showcase-agents.json', 'inventory.json',
               'scan-observations.json')
ARTIFACTS = ('plan.json', 'working-inventory.json', 'lineup-stock.json', 'parent-checkpoint.json',
             'parent-evidence.json', 'queue.json')


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def model_inputs(root, wiki):
    return {**{name: file_hash(root/name) for name in MODEL_FILES}, 'wiki': file_hash(wiki),
            'gameData': file_hash(root.parent/'_reader'/'game-data.json')}


def source_inputs(root, base, wiki):
    directory = root/'mark-actions'/str(base['startedNs'])
    inputs = [root/name for name in (FILE, 'markers.json', RECEIPT, 'cn-inventory.json', 'cn-disc-order.json',
                                     'dismantle-result.json')]
    inputs.extend((directory/'plan.json', *directory.glob('uid-*.json'), *(root/'upgrade-runs').glob('*.json')))
    return {**model_inputs(root, wiki), **{p.relative_to(root).as_posix():file_hash(p) for p in inputs}}


def receipts(root, start, *, recovering=False):
    latest = read(root/RECEIPT, {})
    if latest.get('status') == 'pending' and not recovering:
        raise ValueError(f"UID {latest.get('uid')} 已提交至 +{latest.get('target')}，须按实物核实该档后换版")
    rows = {}
    def add(row):
        stamp = row['submittedNs']
        if stamp >= start:
            if stamp in rows and rows[stamp] != row:
                raise ValueError('同一次消费存在不同回执')
            rows[stamp] = row
    for path in (root/'upgrade-runs').glob('*.json'):
        for row in read(path):
            add(row)
    if latest and latest.get('status') != 'pending':
        add(summary(latest, latest['submittedNs']))
    return sorted(rows.items())


def physical_view(exported, ranks, base, selected, spends, history):
    """Replay spend chains before joining final readings. An interrupted receipt can lag a verified spend."""
    physical = {d['id']:d for d in exported['discs']}
    pending = _pending_marks(history, {uid:{'fp':fingerprint(d)} for uid,d in physical.items()})
    if pending:
        raise ValueError(f'标记待实物核实 UID {", ".join(sorted(pending))}')
    rank_receipts = {}
    known = {}
    for r in selected:
        uid = r['uid']
        if uid in rank_receipts or uid not in physical or r['rank'] != ranks[uid] or r['stage'] not in ('selected','tier','done','interrupted','deferred'):
            raise ValueError('UID 回执与当前账号获得顺序或处理阶段不符')
        rank_receipts[uid] = r
        d = physical[uid]
        known[uid] = {fingerprint(d):d['observedValues']}
    for _, row in spends:
        e = row.get('evidence') or {}; uid = e.get('uid')
        if uid not in rank_receipts or row.get('status') not in ('verified','unchanged') or uid in base['protected']:
            raise ValueError(f'未找到同轮 UID 消费实物证据 {uid}')
        before, after = physical[uid], e['after']
        if (uid != after.get('id') or uid != after.get('exportUid') or fingerprint(before) != e['beforeFingerprint']
                or before['level'] != row['before'] or after['level'] != row['level']):
            raise ValueError(f'UID {uid} 消费链与轮初或已核实等级不一致')
        if row['status'] == 'verified':
            if row['level'] != row['target'] or not advanced(before, after):
                raise ValueError(f'UID {uid} 强化回执中的新增词条无法核实')
        elif fingerprint(before) != fingerprint(after) or before['observedValues'] != after['observedValues']:
            raise ValueError(f'UID {uid} 未扣料回执与实物冲突')
        physical[uid] = dict(before, **after)
        known[uid][fingerprint(after)] = after['observedValues']
    done = set()
    for uid, r in rank_receipts.items():
        d = r.get('disc')
        if not d:
            if r['stage'] == 'done':
                raise ValueError(f'UID {uid} 完成回执缺实物')
            continue
        if (d.get('id') != uid or d.get('exportUid') != uid or not same_family(physical[uid], d)
                or known[uid].get(fingerprint(d)) != d['observedValues']):
            raise ValueError(f'UID {uid} 断点盘面与完整消费链不符')
        if d['level'] == physical[uid]['level']:
            physical[uid] = dict(physical[uid], **d)
            if r['stage'] == 'done':
                done.add(uid)
    for key, entry in history.items():
        if entry.get('time', 0)*1e9 < base['startedNs'] or not entry.get('action'):
            continue
        uid, result = entry.get('uid'), entry.get('result') or {}
        if (uid not in rank_receipts or uid in base['protected'] or result.get('lock') not in ('locked','unlocked')
                or result.get('mark') not in ('marked','unmarked')):
            raise ValueError(f'标记缺少同轮 UID 实物回执 {uid}')
        r = rank_receipts[uid]
        if uid in done and r['updatedNs'] >= entry['time']*1e9:
            if physical[uid]['lockState'] != result['lock'] or physical[uid]['markState'] != result['mark']:
                raise ValueError(f'UID {uid} 最终标记与后续仓库实物不符')
            continue
        if key not in known[uid]:
            raise ValueError(f'UID {uid} 标记不属于已核实的盘面')
        physical[uid] = dict(physical[uid], lockState=result['lock'], markState=result['mark'],
                             lock=result['lock']=='locked', trash=result['mark']=='marked')
        done.discard(uid)
    return dict(exported, discs=list(physical.values())), done

def pending_recovery_context(root, exported, ranks, base, receipt, after=None):
    """Rebuild a revised round for one pending spend, without authorizing another click."""
    from .scanner_ocr.adapter import wiki_path
    from .service import lineup_algorithm_revision
    from .upgrade import has_lineup_evidence, lineup_context, lineup_origin_matches

    uid = receipt.get('uid')
    if (receipt.get('status') != 'pending' or not uid or base.get('account') != root.name
            or base.get('stage') != 'active' or not base.get('revision')):
        raise ValueError('未决强化与当前账号换版轮次不符')
    directory = root/'mark-actions'/str(base['startedNs'])
    manifest = load_manifest(directory)
    cfg, rules = config(root), read(root/'rules.json')
    if (manifest['account'] != root.name or manifest['revision'] != base['revision']
            or manifest['parent'] != base.get('parentStartedNs') or not _same_export(base, exported)
            or manifest['rawInventory'] != digest(exported) or manifest['inventory'] != base.get('inventory')
            or manifest['configuration'] != digest(cfg) or manifest['rulesDigest'] != digest(rules)
            or manifest['protected'] != base.get('protected') or not set(manifest['review']) <= set(base.get('review', ()))
            or manifest['lineupAlgorithm'] != lineup_algorithm_revision(cfg.get('lineupSimulationMode', 'daily'))
            or manifest['inputDigests']['cn-disc-order.json'] != file_hash(root/'cn-disc-order.json')
            or any(manifest['inputDigests'][key] != value for key, value in model_inputs(root, wiki_path()).items())):
        raise ValueError('未决强化缺少当前换版轮次的库存、设置或配队绑定')
    physical = read(directory/'working-inventory.json')
    planned = read(directory/'plan.json')
    ids = {d['id'] for d in physical['discs']}
    if (digest(physical) != manifest['inventory'] or planned.get('issues')
            or planned.get('inventory') != manifest['inventory'] or planned.get('configuration') != digest(cfg)
            or planned.get('rules') != rules.get('version') or ids != set(ranks)
            or ids != {row['exportUid'] for row in planned['discs']}):
        raise ValueError('未决强化与本轮工作库存或可信 UID 顺序不符')
    if (receipt.get('exportFile') != base.get('file') or receipt.get('exportWrittenNs') != base.get('stamp')
            or not base['startedNs'] <= receipt.get('runStartedNs', 0) <= receipt.get('submittedNs', 0)):
        raise ValueError('未决强化消费不属于当前轮次导出')
    row, before = receipt['row'], receipt['before']
    if (row.get('exportUid', row.get('id')) != uid or before.get('id') != uid or before.get('exportUid') != uid
            or row.get('level') != before.get('level') or row.get('fp') != fingerprint(before)
            or row.get('observedValues') != before.get('observedValues') or not lineup_origin_matches(row)
            or (row.get('lineupOrigin') or {}).get('uid') not in (None, uid)):
        raise ValueError(f'UID {uid} 未决强化行与消费前实物不符')
    if has_lineup_evidence(row) and receipt.get('lineupInventory') != manifest['inventory']:
        raise ValueError(f'UID {uid} 未决强化缺少本轮三队库存绑定')

    discs = [dict(d, exportUid=d['id'], exportSet=d['setKey']) for d in physical['discs']]
    indices = {d['id']: i for i, d in enumerate(discs)}
    restored = {}
    for entry in sorted((read(p) for p in directory.glob('uid-*.json')), key=lambda r: r['updatedNs']):
        restored_uid = entry.get('uid')
        if (restored_uid not in indices or entry.get('rank') != ranks[restored_uid]
                or entry.get('revision') != manifest['revision']):
            raise ValueError('断点中的盘号、顺序或换版轮次不符')
        restored[restored_uid] = entry
        disc, restored_row = entry.get('disc'), entry.get('row')
        if disc is None:
            continue
        if (disc.get('id') != restored_uid or disc.get('exportUid') != restored_uid
                or restored_row.get('exportUid', restored_row.get('id')) != restored_uid
                or restored_row.get('fp') != fingerprint(disc)
                or restored_row.get('observedValues') != disc.get('observedValues')):
            raise ValueError(f'UID {restored_uid} 断点盘面与已核实行不符')
        discs[indices[restored_uid]] = dict(disc)
    located = restored.get(uid)
    if (located is None or located.get('stage') not in ('selected', 'tier', 'interrupted')
            or located.get('disc') is None or fingerprint(located['disc']) != fingerprint(before)
            or located['disc'].get('observedValues') != before.get('observedValues')
            or located['disc'].get('lockState') != before.get('lockState')
            or fingerprint(discs[indices[uid]]) != fingerprint(before)
            or discs[indices[uid]].get('observedValues') != before.get('observedValues')):
        raise ValueError(f'UID {uid} 未决消费缺少同轮定位回执，或消费前盘面已变化')
    if after is not None:
        if after.get('id') != uid or after.get('exportUid') != uid:
            raise ValueError(f'UID {uid} 强化后实物绑定不符')
        discs[indices[uid]] = dict(after)
    names = receipt.get('names')
    expected_names = equipment_names(read(wiki_path(), {})) | cfg.get('aliases', {})
    if names != expected_names:
        raise ValueError('未决强化的套装名称与本轮字典不符')
    view = dict(format='ZOD', version=1, dbVersion=2, source='OhMyZZZ CN', discs=discs,
                exportFile=exported['exportFile'], exportWrittenNs=exported['exportWrittenNs'],
                characters=exported['characters'], wengines=exported['wengines'], exportInventory=manifest['inventory'],
                audit=dict(game_total=len(discs), exported=len(discs), delta=0, incremental=True,
                           verifiedUids=[uid] if after is not None else []))
    lineup = (lineup_context(root, cfg, names, manifest['inventory'], cache_path=directory/'lineup-stock.json')
              if has_lineup_evidence(row) else None)
    if has_lineup_evidence(row) and (lineup is None or lineup.get('error')):
        raise ValueError((lineup or {}).get('error') or '三队留盘复算缺少当前配队上下文')
    return lineup, view


def reconcile_before_revision(root, scanner, exported, ranks, base, wiki, guard):
    """Observe a submitted action at its original rank, without authorizing its intended next click."""
    from .uid_reposition import uid_reader
    from .upgrade import finalize, pending_trial
    from .marks import filed_key
    trial = pending_trial(root)
    history = read(root/'markers.json', {})
    parent = root/'mark-actions'/str(base['startedNs'])
    marks = _pending_marks(history, {r['exportUid']:r for r in read(parent/'plan.json')['discs']})
    if not (marks or trial):
        return
    if (not _same_export(base, exported) or base['inventory'] != digest(exported) or
            trial and (trial.get('uid') in base['protected'] or trial.get('submittedNs', 0) < base['startedNs']
                       or trial.get('exportFile') != base['file'] or trial.get('exportWrittenNs') != base['stamp'])):
        raise ValueError('未决操作与当前账号轮次或导出不符')
    physical, _ = physical_view(exported, ranks, base, [read(p) for p in parent.glob('uid-*.json')],
                                receipts(root, base['startedNs'], recovering=True),
                                {k:v for k,v in history.items() if v.get('state') not in ('pending','released')})
    discs = {d['id']:d for d in physical['discs']}
    names = equipment_names(read(wiki)) | config(root).get('aliases', {})
    with uid_reader(scanner, len(discs), guard, names) as locate:
        if trial:
            uid = trial['uid']; before = trial['before']
            if (uid not in ranks or fingerprint(before) != fingerprint(discs[uid]) or
                    before['observedValues'] != discs[uid]['observedValues'] or not (parent/f'uid-{uid}.json').is_file()):
                raise ValueError('上次强化前的实物与消费链不符')
            after, _ = locate(uid, ranks[uid], before, pending_trial=trial)
            guard()
            if read(root/RECEIPT) != trial:
                raise ValueError('上次强化回执已变化')
            if fingerprint(before) == fingerprint(after) and before['observedValues'] == after['observedValues']:
                save(root/RECEIPT, dict(trial, status='unchanged', note='换版前按获得顺序复读，仍为原等级'))
            elif advanced(before, after) and after['level'] == trial['target']:
                finalize(root, trial, after, copy_verified=True)
            else:
                raise ValueError('未核实上次强化后的实物')
            discs[uid] = after
            history = read(root/'markers.json', {})
        for uid, marker in marks.items():
            if uid not in ranks or not (parent/f'uid-{uid}.json').is_file():
                raise ValueError('上次标记缺少同轮已定位的 UID 回执')
            disc, _ = locate(uid, ranks[uid], discs[uid], allow_control_change=True)
            key = filed_key(history, fingerprint(disc), uid)
            if (history.get(key) != marker or marker.get('uid') != uid or marker.get('values') != disc['observedValues']
                    or read(root/'markers.json', {}) != history):
                raise ValueError(f'UID {uid} 现场标记与上次回执无法唯一对账')
            guard()
            base['review'] = sorted(set(base['review']) | {uid})
            save(root/FILE, base)
            history[key] = dict(state='already-discarded' if disc['trash'] else 'manual-keep', uid=uid,
                                action='observed', time=time_ns()/1e9, result=dict(lock=disc['lockState'], mark=disc['markState']),
                                values=disc['observedValues'], previous=marker)
            save(root/'markers.json',history)


def prepare(root, wiki, out):
    from . import game_data
    from .current_actions import work_needed
    from .service import preview, round_fifteen
    from .salvage_audit import needs_review
    base = read(root/FILE)
    if (base.get('account') != root.name or base.get('version') != 2 or base.get('stage') != 'active'
            or base.get('revision') or base.get('field') is not None):
        raise ValueError('换版入口需要尚在处理的原轮次全仓整理断点')
    exported = read(root/'cn-inventory.json'); check_file(exported)
    if (not _same_export(base, exported) or base['inventory'] != digest(exported) or
            exported.get('verifiedLogin', {}).get('account') != root.name or exported.get('source') != 'zzz-drive-exporter'):
        raise ValueError('轮初导出与当前账号网络原档不符')
    ranks = trusted_ranks(root, exported)
    if not ranks or needs_review(read(root/'dismantle-result.json', {})):
        raise ValueError('缺少可信获得顺序或上次拆解仍待核实')
    source = source_inputs(root, base, wiki)
    parent = root/'mark-actions'/str(base['startedNs']); old = read(parent/'plan.json'); frozen = set(base['protected'])
    if (old.get('issues') or not old.get('triageOnly') or old['inventory'] != digest(exported) or
            frozen != round_fifteen(old) or {r['exportUid'] for r in old['discs']} != ranks.keys()):
        raise ValueError('原轮次计划、UID 或轮初满级保护不符')
    selected = [read(p) for p in parent.glob('uid-*.json')]
    spends = receipts(root, base['startedNs'])
    markers = read(root/'markers.json', {})
    physical, done = physical_view(exported, ranks, base, selected, spends, markers)
    inventory(physical, preview_only=True)
    cfg, rules = config(root), read(root/'rules.json')
    game_data.attach(root)
    with TemporaryDirectory() as tmp:
        work = Path(tmp)/root.name; work.mkdir()
        for name in (*MODEL_FILES, 'markers.json'):
            if (root/name).is_file():
                copy2(root/name, work/name)
        copy2(parent/'plan.json', work/'cn-preview.json')
        save(work/'cn-inventory.json', physical)
        plan = preview(work, wiki, snapshot=(cfg,rules,[]), triage_only=True, fifteen_at_start=frozen)
        if (plan['issues'] or round_fifteen(plan) != frozen or not plan.get('lineupAlgorithm')
                or plan['inventory'] != digest(physical) or source != source_inputs(root, base, wiki)):
            raise ValueError('配装待复核或换版期间输入有变化 · '+' / '.join(plan['issues']))
        rows = {r['exportUid']:r for r in plan['discs']}
        review = _carry_review(root, base) | {uid for uid,r in rows.items() if _review(r)}
        excluded = frozen | review
        queue = sorted((uid for uid,r in rows.items() if uid not in excluded and work_needed(r,cfg)), key=ranks.__getitem__)
        carry = sorted(done - set(queue) - frozen - review, key=ranks.__getitem__)
        discarded_review = sum(d.get('trash') is True and d['id'] in base['review'] for d in exported['discs'])
        counts = dict(oldQuality=old['qualityCounts'], quality=plan['qualityCounts'], verifiedSpends=sum(r['status']=='verified' for _,r in spends),
                      observedDone=len(done), carriedDone=len(carry), unfinishedReceipts=len(selected)-len(done), queue=len(queue),
                      protected=len(frozen), oldMarkedReview=discarded_review,
                      earnedFifteen=sum(d['level']==15 and old_disc['level']<15
                                       for d,old_disc in zip(physical['discs'],exported['discs'])))
        if out.exists():
            raise ValueError('输出目录已存在，请直接使用已有计划或选择新目录')
        out.mkdir(parents=True)
        save(out/'queue.json', dict(work=queue, carriedDone=carry)); save(out/'parent-checkpoint.json', base)
        save(out/'parent-evidence.json', dict(spends=spends, markers=markers))
        copy2(work/'cn-preview.json', out/'plan.json'); copy2(work/'cn-inventory.json', out/'working-inventory.json')
        copy2(work/'lineup-stock.json', out/'lineup-stock.json')
    manifest = dict(account=root.name, parent=base['startedNs'], inputDigests=source, rawInventory=digest(exported),
                    inventory=plan['inventory'], configuration=plan['configuration'], rulesDigest=digest(rules),
                    lineupAlgorithm=plan['lineupAlgorithm'], protected=sorted(frozen), review=sorted(review), counts=counts,
                    artifacts={name:file_hash(out/name) for name in ARTIFACTS})
    manifest['revision'] = digest(manifest)
    save(out/'revision.json',manifest)
    return manifest


def load_manifest(directory):
    manifest = read(directory/'revision.json')
    expected = dict(manifest); key = expected.pop('revision')
    if (digest(expected) != key or manifest['artifacts'] != {name:file_hash(directory/name) for name in ARTIFACTS}):
        raise ValueError('换版计划文件摘要不符')
    return manifest


def activate(root, wiki, bundle):
    from .maintenance import exclusive
    from .service import lineup_algorithm_revision
    with exclusive(root.parent/'_maintenance'):
        manifest = load_manifest(bundle); base = read(root/FILE)
        if base.get('revision') == manifest['revision']:
            current = load_manifest(root/'mark-actions'/str(base['startedNs']))
            if current != manifest or current['account'] != root.name:
                raise ValueError('已启用换版计划与输入不符')
            return base
        if base != read(bundle/'parent-checkpoint.json') or manifest['account'] != root.name:
            raise ValueError('账号或父轮次已改变，请重新生成换版计划')
        actual = source_inputs(root, base, wiki)
        changed = sorted(k for k in actual.keys() | manifest['inputDigests'].keys()
                         if actual.get(k) != manifest['inputDigests'].get(k))
        if changed:
            raise ValueError('换版后输入或回执已变化 · '+', '.join(changed))
        if manifest['lineupAlgorithm'] != lineup_algorithm_revision(config(root).get('lineupSimulationMode', 'daily')):
            raise ValueError('配装算法已改变，请重新生成换版计划')
        check_file(read(root/'cn-inventory.json'))
        new = dict(base, **{k:manifest[k] for k in ('revision','inventory','configuration','rulesDigest','lineupAlgorithm','protected','review')},
                   startedNs=time_ns(), parentStartedNs=base['startedNs'])
        directory = root/'mark-actions'/str(new['startedNs']); directory.mkdir()
        for name in (*ARTIFACTS, 'revision.json'):
            copy2(bundle/name, directory/name)
        load_manifest(directory)
        save(root/FILE,new)
        return new


def restore_parent(root, wiki, bundle):
    """Undo activation before the first new action. Once a receipt exists, resume the revision instead."""
    from .maintenance import exclusive
    with exclusive(root.parent/'_maintenance'):
        record = read(root/FILE)
        manifest = load_manifest(bundle)
        parent = read(bundle/'parent-checkpoint.json')
        directory = root/'mark-actions'/str(record['startedNs'])
        if (record.get('stage') != 'active' or record.get('revision') != manifest['revision'] or
                parent.get('account') != root.name or record['parentStartedNs'] != parent['startedNs'] or
                load_manifest(directory) != manifest or any(directory.glob('uid-*.json'))):
            raise ValueError('只有尚无新操作的同一换版轮次可以恢复父断点')
        inputs = source_inputs(root, parent, wiki)
        inputs[FILE] = manifest['inputDigests'][FILE]
        if inputs != manifest['inputDigests']:
            raise ValueError('换版后输入或现场回执已变化，请按当前断点恢复')
        save(root/FILE,parent)
        return parent
