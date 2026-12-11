"""Read-only whole-account stock study over all legal one-, two- and three-card scenarios."""

from collections import defaultdict
from json import dump, load
from pathlib import Path
from tempfile import NamedTemporaryFile

from .lineup_cards import card_lineups, scenarios
from .lineup_solver import Allocator, measures, scene_value, team_benefits
from .lineup_trials import TRIAL_REVISION, Trials
from .optimizer import as_disc
from .suit_bonuses import (SUIT_SCORE_REVISION, materialize_window, pair_bonuses,
                           select_window)
from .store import digest, equipment_key, equipment_keys, roll_base


def pieces_for(z,names):
    reverse = equipment_keys(names)
    base = roll_base(z)
    pieces = {}
    for d in z['discs']:
        suit = equipment_key(d['setKey'],names,reverse)
        if d['rarity']!='S' or suit not in names:
            continue
        candidate = as_disc(dict(d,setKey=suit),names,base)
        if candidate is None:
            continue
        stats = {d['mainStatKey']:candidate['mainStat']['value']}
        stats.update((s['key'],v['value']) for s,v in zip(d['substats'],candidate['subStats'],strict=True))
        pieces[d['id']] = dict(id=d['id'],set=suit,slot=str(d['slotKey']),main=d['mainStatKey'],level=d['level'],
                              stats=stats,rolls={s['key']:1+s['upgrades']-base for s in d['substats']})
    return pieces


def resolve_shares(builds):
    """Fill conditional team buffs from their source's actual panel in this same field assignment."""
    penetration = {name:g['value'] for name,b in builds.items() for g in b['goals']
                   if g['kind']=='pen' and g.get('value') is not None}
    for build in builds.values():
        for g in build['goals']:
            if g['kind'] == 'potential':
                g['buffs'] = [dict(buff,value=min(penetration[buff['member']]*buff['perPoint'],buff['cap']))
                              if buff.get('inputStat')=='PEN_RATIO' and buff.get('member') in penetration else buff
                              for buff in g['buffs']]


def _legal_windows(option, profile, panels):
    """Atomic windows with a real trigger in this lineup; anything unproven stays a review note."""
    names = [profile['request']['characterName'], *[row['agent'] for row in profile.get('squad', [])]]
    elements = {panels[name].get('characterElement') for name in names if name in panels}
    if any(name not in panels or not panels[name].get('characterElement') for name in names):
        elements = set()
    elemental = {'freeze': 'ICE', 'burn': 'FIRE', 'corrosion': 'ETHER',
                 'shock': 'ELECTRIC', 'assault': 'PHYSICAL', 'wind': 'WIND'}
    legal, unknown = set(), []
    for window in option['suitBonuses']['setWindows']:
        if not window['atomic'] or window['key'] == 'OFF':
            continue
        reasons = list(window.get('unknownReasons', []))
        okay = bool(window['triggers']) and not window['unknown']
        if not window['triggers'] and not reasons:
            reasons.append('缺少真实触发事件')
        for trigger in window['triggers']:
            kind = trigger['kind']
            if kind in ('self', 'threshold'):
                continue
            if kind == 'quick_support':
                member = trigger.get('member')
                if member not in names or trigger.get('beneficiaries') != [member]:
                    okay = False
                    reasons.append('快速支援窗口必须绑定阵容内同一名实际入场/受益角色')
                continue
            if kind == 'self_freeze':
                wearer = trigger.get('wearer')
                if (panels.get(wearer) or {}).get('characterElement') != 'ICE':
                    okay = False
                    reasons.append('仅冰属性装备者具有自行施加冻结的元素条件')
                continue
            required = elemental.get(kind)
            if required is None:
                okay = False
                reasons.append(f'尚未核验触发类型 {kind}')
            elif not elements or required not in elements:
                okay = False
                reasons.append(f'阵容缺少可触发该窗口的 {required} 属性实物证据')
        if okay:
            legal.add(window['key'])
        else:
            unknown.append(dict(key=window['key'], name=window['name'], conditions=window['conditions'],
                                reason='；'.join(dict.fromkeys(reasons)) or '缺少真实触发条件的实物证据',
                                reviewOnly=True))
    return legal, unknown


UNKNOWN_VALUE_REASON = '不作负向弃置依据'


def add_review_only_evidence(rows, scenarios, *, pieces=None):
    """Attach unpriced four-piece uses to physical discs after the numerical solve.

    ``reviewOnly`` also describes a window whose trigger is impossible in one particular
    lineup.  Only the explicit missing-value-model note protects a disc: missing elemental
    evidence in that scene is not an account-wide reason to keep it.  Older v4 caches have
    no wearer metadata, so their scene roster is a conservative fallback; fresh results
    also carry the wearer's allowed main stats.
    """
    uses = {}
    for scene in scenarios:
        for window in scene.get('unknownWindows', []):
            reason = window.get('reason', '')
            if not window.get('reviewOnly') or UNKNOWN_VALUE_REASON not in reason:
                continue
            key = window.get('key', '')
            suit = window.get('suit') or key.split(':', 1)[0]
            if not suit:
                continue
            named = window.get('agent')
            agents = [(named, window.get('mains'))] if named else [
                (name, None) for team in scene.get('teams', []) for name in team]
            for agent, mains in agents:
                identity = (suit, agent, key)
                use = uses.get(identity)
                if use is None:
                    use = dict(suit=suit, agent=agent, key=key, name=window.get('name') or key,
                               reason=reason, scenarioSet=set())
                    if mains is not None:
                        use['mains'] = {slot:list(values) for slot,values in mains.items()}
                    uses[identity] = use
                elif mains is None:
                    use.pop('mains', None)
                elif 'mains' in use:
                    for slot, values in mains.items():
                        use['mains'][slot] = sorted(set(use['mains'].get(slot, ())) | set(values))
                use['scenarioSet'].add(scene['id'])
    by_suit = defaultdict(list)
    for use in uses.values():
        use['scenarios'] = sorted(use.pop('scenarioSet'))
        by_suit[use['suit']].append(use)
    items = rows.items() if isinstance(rows, dict) else ((row.get('exportUid', row.get('id')), row) for row in rows)
    for uid, row in items:
        piece = pieces.get(uid) if pieces is not None else row
        if piece is None:
            continue
        matched = []
        for use in by_suit.get(piece['set'], []):
            mains = use.get('mains')
            if piece['slot'] in '456' and mains is not None and piece['main'] not in mains.get(piece['slot'], []):
                continue
            matched.append({k:v for k,v in use.items() if k != 'mains'})
        if matched:
            row['lineupReviewOnly'] = matched
        else:
            row.pop('lineupReviewOnly', None)


def _materialized_roles(ordered, roles, panels, variant, legal):
    prepared, conditions, triggers = {}, [], []
    for instance in ordered:
        key = instance['key']
        role = roles[key]
        pairs = {}
        for pair, option in role['pairs'].items():
            allowed = legal[key, pair]
            window = select_window(option['suitBonuses'], variant, allowed)
            active = materialize_window(window, option['suitBonuses'], option['goals'], panels[role['name']])
            if active['unknown']:
                return None, [], [], active['unknown']
            pairs[pair] = dict(option, **active)
            if variant != 'OFF':
                conditions.extend(active['windowConditions'])
                triggers.extend(active['windowTriggers'])
        prepared[key] = dict(role, pairs=pairs)
    return prepared, list(dict.fromkeys(conditions)), triggers, []


def _window_role_key(key, role, variant, legal):
    """Numerical identity, including the exact team evidence and legal trigger choices."""
    options = [(pair, sorted(legal[key,pair]),
                {field:option[field] for field in
                 ('priority','reserve','goals','requirements','setScore','setWindow','teamEffects',
                  'windowConditions','windowTriggers','suitEffects')})
               for pair,option in sorted(role['pairs'].items())]
    # An unrelated trigger leaves this role numerically at OFF, so share its component and trial cache.
    effective = variant if any(option['setWindow']['key'] != 'OFF' for option in role['pairs'].values()) else 'OFF'
    return digest([effective,key,role['name'],role['teamId'],role['profile'],role['mains'],role['weights'],
                   role['mainC'],role['rina'],role['utilityWeights'],options])


def _checkpoint_write(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    with NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as stream:
        temporary = Path(stream.name)
        try:
            dump(value,stream,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        except BaseException:
            stream.close()
            temporary.unlink()
            raise
    temporary.replace(path)


def _checkpoint_read(path):
    with path.open(encoding='utf-8-sig') as stream:
        return load(stream)


def _checkpoint_resume(directory, key, total):
    metadata_path = directory/'run.json'
    if not metadata_path.exists():
        _checkpoint_write(metadata_path,dict(key=key,completed=0,total=total,windows=0))
        return 0,[],[],0
    metadata = _checkpoint_read(metadata_path)
    completed = metadata.get('completed')
    if (metadata.get('key') != key or metadata.get('total') != total
            or type(completed) is not int or not 0 <= completed <= total):
        raise ValueError('三队模拟检查点与当前完整输入不符，请使用新输出目录或移走旧检查点')
    results, trials, windows = [], [], 0
    for scenario_id in range(1,completed+1):
        record = _checkpoint_read(directory/f'{scenario_id:06d}.json')
        if record.get('key') != key or record.get('id') != scenario_id:
            raise ValueError(f'三队模拟检查点场景 {scenario_id} 损坏或输入不符')
        scenario = record.get('scenario')
        if scenario is not None:
            if scenario.get('id') != scenario_id:
                raise ValueError(f'三队模拟检查点场景 {scenario_id} 编号不符')
            results.append(scenario)
            windows += len(scenario.get('suitWindows',[]))
        trials.extend(record.get('trials',[]))
    return completed,results,trials,windows


def _replay_selections(rows, scenario):
    for window in scenario.get('suitWindows',[]):
        for agent, build in window.get('builds',{}).items():
            for uid in build.get('ids',[]):
                selected = [scenario['id'],agent]
                if selected not in rows[uid]['lineupSelected']:
                    rows[uid]['lineupSelected'].append(selected)
                if window['window']['key'] != 'OFF':
                    rows[uid]['lineupWindowSelected'].append(dict(
                        scenario=scenario['id'],agent=agent,four=build['four'],two=build['two'],
                        setWindow=build.get('setWindow'),windowConditions=build.get('windowConditions',[]),
                        windowTriggers=build.get('windowTriggers',[]),teamEffects=build.get('teamEffects',[]),
                        requirements=build.get('requirements',[])))


def _role_for(instance, card_id, roster, panels):
    """Resolve one actual lineup member's plans and official panel for both allocators."""
    from .lineup_goals import lineup_goals
    name, p = instance['name'], instance['profile']
    panel = panels[name]
    suit_profile = dict(p, request=dict(p.get('request') or {}, roleSystem=panel.get('roleSystem'),
                                       characterElement=panel.get('characterElement')))
    pairs = {pair:dict(priority=priority, reserve=reserve, goals=lineup_goals(p, roster, panels, *pair))
             for pair, (priority, reserve) in instance['pairs'].items()}
    utility = dict(instance['weights'])
    if pairs and all(any(g.get('kind') == 'crit' and g.get('primary', True) and g.get('cap')
                         for g in op['goals']) for op in pairs.values()):
        utility.pop('crit_', None)
    for (four, two), option in pairs.items():
        bonuses = pair_bonuses(four, two, suit_profile, utility, instance['mains'])
        off = materialize_window(select_window(bonuses, 'OFF'), bonuses, option['goals'], panel)
        option.update(off, suitBonuses=bonuses, suitEffects=bonuses['effects'])
    return dict(name=name, profile=suit_profile, mains=instance['mains'], teamId=card_id,
                weights=instance['weights'], weightSource=instance.get('weightSource'), pairs=pairs,
                mainC=instance['mainC'], rina=p.get('rinaPenPriority', False), utilityWeights=utility)


def simulate(z,cfg,rules,names,roster,panels,*,wiki,known_owned,only_uid=None,collect_all=False,
             checkpoint=None,progress=None,scenario_ids=None,window_keys=None):
    from .lineup_goals import GOAL_REVISION
    if checkpoint is not None and collect_all:
        raise ValueError('逐场景检查点仅支持正式的首个见证模式，不支持 collect_all')
    if checkpoint is not None and (scenario_ids is not None or window_keys is not None):
        raise ValueError('局部场景/窗口重评不使用全量断点')
    selected_scenarios = set(scenario_ids) if scenario_ids is not None else None
    selected_windows = set(window_keys) if window_keys is not None else None
    cards = card_lineups(cfg,z,rules,names,roster,wiki,known_owned)
    pieces = pieces_for(z,names)
    roles = {}
    for card_id, card in enumerate(cards):
        for team in card:
            for instance in team:
                name, p = instance['name'], instance['profile']
                role = _role_for(instance, card_id, roster, panels)
                pairs = role['pairs']
                # The complete profile distinguishes real teammates even when their headline targets coincide.
                key = digest([name,card_id,p,instance['weights'],instance['mains'],instance['mainC'],
                              p.get('rinaPenPriority',False),
                              [(pair,option['priority'],option['reserve'],option['setScore'],
                                [(g['base'],g['target'],g['weights'],g.get('cap'))
                                 for g in option['goals'] if g.get('primary',True) and g.get('target')
                                 and g.get('base') is not None]) for pair,option in sorted(pairs.items())]])
                instance.update(key=key,options=pairs)
                if key not in roles:
                    suits = {s for pair in pairs for s in pair}
                    eligible = [uid for uid,d in pieces.items() if d['set'] in suits and (d['slot'] in '123' or
                                d['main'] in instance['mains'][d['slot']])]
                    roles[key] = dict(role, eligible=eligible)
    rows = {d['id']:dict(lineupSelected=[],lineupWindowSelected=[],lineupCeilings={},
                         lineupAssessed=d['id'] in pieces) for d in z['discs']}
    for uid,piece in pieces.items():
        rows[uid]['lineupOrigin'] = dict(uid=uid,level=piece['level'],rolls=piece['rolls'])

    # Materialize first, then solve every scene against one shared allocator/trial cache. A derived
    # role key prevents an ON build or threshold from leaking into another team or legal-window set.
    numerical_roles = {}
    numerical_keys = {}
    prepared = []
    for index, field in enumerate(scenarios(cards),1):
        if selected_scenarios is not None and index not in selected_scenarios:
            continue
        ordered = [role for team in field for role in team]
        legal, unknown_windows, variants = {}, [], {'OFF'}
        for instance in ordered:
            for pair, option in instance['options'].items():
                allowed, missing = _legal_windows(option,instance['profile'],panels)
                for window in missing:
                    window.update(suit=pair[0], agent=instance['name'], mains=instance['mains'])
                legal[instance['key'],pair] = allowed
                variants.update(allowed)
                unknown_windows.extend(missing)
        if len(variants) > 1:
            variants.add('ALL')
        windows = []
        for variant in sorted(variants, key=lambda key:(key not in ('OFF','ALL'),key)):
            if selected_windows is not None and variant != 'OFF' and variant not in selected_windows:
                continue
            materialized,conditions,triggers,missing = _materialized_roles(ordered,roles,panels,variant,legal)
            if materialized is None:
                unknown_windows.append(dict(key=variant,reason='；'.join(missing)))
                continue
            key_map = {}
            for key, role in materialized.items():
                identity = (key,variant,tuple((pair,tuple(sorted(legal[key,pair])))
                                             for pair in sorted(role['pairs'])))
                numerical_key = numerical_keys.get(identity)
                if numerical_key is None:
                    numerical_key = _window_role_key(key,role,variant,legal)
                    numerical_keys[identity] = numerical_key
                numerical_roles.setdefault(numerical_key,role)
                key_map[key] = numerical_key
            keys = tuple(key_map[instance['key']] for instance in ordered)
            groups = [tuple(key_map[role['key']] for role in team) for team in field]
            if not any(option.get('teamEffects') for role in materialized.values()
                       for option in role['pairs'].values()):
                groups = None
            windows.append(dict(key=variant,keys=keys,groups=groups,conditions=conditions,triggers=triggers))
        prepared.append(dict(id=index,field=field,ordered=ordered,windows=windows,
                             unknownWindows=unknown_windows))

    results, restored_trials, completed, window_count = [], [], 0, 0
    if checkpoint is not None:
        from .owned_stock import STOCK_REVISION
        checkpoint = Path(checkpoint)
        training = {name:{k:v for k,v in row.items() if k not in ('discs','properties')}
                    for name,row in roster.items()}
        resume_key = digest([z,cfg,rules,names,training,panels,wiki,sorted(known_owned),
                             STOCK_REVISION,GOAL_REVISION,SUIT_SCORE_REVISION,TRIAL_REVISION,only_uid])
        completed,results,restored_trials,window_count = _checkpoint_resume(
            checkpoint,resume_key,len(prepared))

    allocator = Allocator(pieces,numerical_roles)
    for scenario in results:
        _replay_selections(rows,scenario)
    for uid,trial in restored_trials:
        if uid not in rows:
            raise ValueError(f'三队模拟检查点包含未知盘 {uid}')
        rows[uid]['lineupTrial'] = trial
    # Trials seeds its first-witness set from the restored lineupTrial rows.
    trials = Trials(pieces,numerical_roles,rows,allocator=allocator,
                    only_uid=only_uid,collect_all=collect_all)
    if progress is not None and completed:
        progress(completed,len(prepared),window_count)

    for scene in prepared:
        if scene['id'] <= completed:
            continue
        field, ordered = scene['field'], scene['ordered']
        window_rows = []
        for cached in scene['windows']:
            variant, keys = cached['key'], cached['keys']
            builds = allocator.allocate(keys,groups=cached['groups'])
            named = {}
            for instance,key in zip(ordered,keys,strict=True):
                if key not in builds:
                    continue
                b = builds[key]
                option = numerical_roles[key]['pairs'][b['four'],b['two']]
                measured = measures([*option['goals'],*option.get('requirements',[])],
                                    [pieces[i] for i in b['ids']])
                named[instance['name']] = dict(
                    b,goals=measured,setScore=option['setScore'],suitEffects=option['suitEffects'],
                    setWindow=option['setWindow'],windowConditions=option['windowConditions'],
                    windowTriggers=option['windowTriggers'],teamEffects=option.get('teamEffects',[]),
                    requirements=[g for g in measured if g.get('kind')=='suit_window'])
                for uid in b['ids']:
                    selected = [scene['id'],instance['name']]
                    if selected not in rows[uid]['lineupSelected']:
                        rows[uid]['lineupSelected'].append(selected)
                    if variant != 'OFF':
                        rows[uid]['lineupWindowSelected'].append(dict(
                            scenario=scene['id'],agent=instance['name'],four=b['four'],two=b['two'],
                            setWindow=option['setWindow'],windowConditions=option['windowConditions'],
                            windowTriggers=option['windowTriggers'],teamEffects=option.get('teamEffects',[]),
                            requirements=[g for g in measured if g.get('kind')=='suit_window']))
            resolve_shares(named)
            buffs = team_benefits(numerical_roles,builds)
            for role_name, build in named.items():
                build['teamBuffs'] = [row for row in buffs if role_name in row['members']]
            score = scene_value(numerical_roles,builds,pieces)
            window = dict(key=variant,name='未触发' if variant=='OFF' else
                          '全部合法同时触发' if variant=='ALL' else variant,
                          conditions=cached['conditions'],triggers=cached['triggers'])
            window_rows.append(dict(window=window,builds=named,teamBuffs=buffs,
                                    baselineValue=score,sceneValue=score))
            trials.assess(scene['id'],builds,keys,groups=cached['groups'],window=window)
        published = None
        if window_rows:
            off = next(row for row in window_rows if row['window']['key']=='OFF')
            published = dict(id=scene['id'],teams=[[v['name'] for v in team] for team in field],
                             builds=off['builds'],suitWindows=window_rows,unknownWindows=scene['unknownWindows'])
            results.append(published)
        completed = scene['id']
        window_count += len(window_rows)
        if checkpoint is not None:
            found = [[uid,row['lineupTrial']] for uid,row in rows.items()
                     if row.get('lineupTrial',{}).get('scenario') == scene['id']]
            _checkpoint_write(checkpoint/f'{scene["id"]:06d}.json',dict(
                key=resume_key,id=scene['id'],scenario=published,trials=found))
            _checkpoint_write(checkpoint/'run.json',dict(
                key=resume_key,completed=completed,total=len(prepared),windows=window_count))
        if progress is not None:
            progress(completed,len(prepared),window_count)
    add_review_only_evidence(rows, results, pieces=pieces)
    result = dict(inventory=digest(z),config=digest(cfg['profiles']),rules=digest(rules),
                  suitScoreRevision=SUIT_SCORE_REVISION,trialRevision=TRIAL_REVISION,
                  discs=rows,scenarios=results)
    if selected_scenarios is not None or selected_windows is not None:
        result.update(partial=True,scenarioIds=[scene['id'] for scene in prepared],
                      windowKeys=sorted({row['window']['key'] for scene in results
                                         for row in scene['suitWindows']}))
    return result
