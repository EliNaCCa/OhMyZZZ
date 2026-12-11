"""Potential of one physical disc in a simultaneous assignment at a legal +15 outcome."""
from collections import ChainMap, defaultdict
from functools import lru_cache
from itertools import combinations, combinations_with_replacement
from math import fsum, inf

from .disc_scoring import ceiling, opening_evidence, score
from .lineup_solver import Allocator, FILL, build_value, gate_value, measures, quality, scene_value, team_benefits, total
from .optimizer import STATS
from .suit_bonuses import beneficiary_value

# Bump whenever a change can alter which discs earn a witness: checkpoints and cached previews key on it.
TRIAL_REVISION = 'joint-assignment-opening-weight-v3'


def _axes(plan):
    goals = [g for g in plan['goals'] if g.get('primary',True) and g.get('target') and g.get('base') is not None]
    return goals + list(plan.get('requirements', ()))


def roll_paths(piece, weights, goals):
    """Enumerate nondominated realizable outcomes. A three-line opening consumes one distinct reveal."""
    rolls = piece['rolls']
    remaining = 5 - piece['level']//3
    axes = [g['weights'] for g in goals if (g.get('primary',True) or g.get('kind')=='suit_window') and g['target'] is not None]
    def vector(stat):
        return (weights.get(stat,0), *(a.get(stat,0)*STATS[stat][1] for a in axes))
    def frontier(stats):
        unique = {vector(s):s for s in sorted(stats)}
        return [s for v,s in unique.items() if not any(v!=w and all(a<=b for a,b in zip(v,w)) for w in unique)]
    reveals = [None] if len(rolls)==4 else frontier(k for k,(_,step,_) in STATS.items()
                                                       if step and k!=piece['main'] and k not in rolls)
    for reveal in reveals:
        start = dict(rolls)
        if reveal:
            start[reveal]=1
        for upgrades in combinations_with_replacement(frontier(start),remaining-bool(reveal)):
            result = start.copy()
            for stat in upgrades:
                result[stat]+=1
            stats = {k:round(STATS[k][1]*v,6) for k,v in result.items()}
            stats[piece['main']] = STATS[piece['main']][2]
            yield dict(piece,level=15,rolls=result,stats=stats)


def _frontier(states):
    # Descending lexicographic order ensures a dominator precedes anything it dominates.
    kept = []
    for vector, ids in sorted(states, key=lambda s:s[0], reverse=True):
        if not any(all(a>=b for a,b in zip(v, vector)) for v,_ in kept):
            kept.append((vector, ids))
    return kept


def _supports(base, key, suit, slot, excluded=frozenset()):
    """Solo relaxation. Reuse the five other slots' Pareto front for every trial in this slot."""
    by_slot = defaultdict(list)
    # A wider pool keeps the discs a removed one used to dominate, so the optimum stays exact.
    for i,q in base.reduced(key,1+len(excluded)):
        p = base.pieces[i]
        if p['slot']!=slot and i not in excluded:
            by_slot[p['slot'],p['set']].append((i,q))
    others = [s for s in '123456' if s!=slot]
    result = []
    for (four,two),plan in base.roles[key]['pairs'].items():
        if not plan['reserve'] or suit not in (four,two):
            continue
        goals = _axes(plan)
        choices = {k:_frontier([((q,*(total(base.pieces[i]['stats'],g['weights']) for g in goals)),i)
                                 for i,q in group]) for k,group in by_slot.items() if k[1] in (four,two)}
        layouts = []
        for primary in combinations(others,4-int(four==suit)):
            pools = [choices.get((s,four if s in primary else two)) for s in others]
            if not all(pools):
                continue
            states = [((0,)*(1+len(goals)), ())]
            for pool in pools:
                states = _frontier([(tuple(a+b for a,b in zip(v,w)), ids+(i,))
                                    for v,ids in states for w,i in pool])
            layouts.extend(states)
        if layouts:
            result.append(((four,two),plan,goals,_frontier(layouts)))
    return result


class _Without(Allocator):
    """The base allocator's single-role optimum once some physical discs are spoken for."""
    def __init__(self, base, excluded):
        self.base, self.excluded, self.pieces, self.roles = base, frozenset(excluded), base.pieces, base.roles
        self.reduced = lru_cache(maxsize=None)(self._reduced)

    def _reduced(self, role_key, capacity):
        return [(i,q) for i,q in self.base.reduced(role_key,capacity+len(self.excluded)) if i not in self.excluded]


class _GrownDisc(Allocator):
    """Use the normal joint model, with the receiver's trial slot restricted to legal roll paths."""
    def __init__(self, base, key, uid, supports):
        self.base, self.key, self.uid = base, key, uid
        role, piece = base.roles[key], base.pieces[uid]
        self.slot = piece['slot']
        pairs = {pair:plan for pair,plan in role['pairs'].items() if plan['reserve'] and piece['set'] in pair}
        goals = [g for plan in pairs.values() for g in _axes(plan)]
        weights = role.get('utilityWeights', role['weights'])
        # Inventory IDs can themselves be integers. Tuple keys never collide with physical IDs.
        # Drop outcomes another outcome matches or beats on the score and on every panel axis.
        raw = list(roll_paths(piece, weights, goals))
        kept = {i for _,i in _frontier([((score(p['rolls'],weights), *(total(p['stats'],g['weights']) for g in goals)), i)
                                        for i,p in enumerate(raw)])}
        self.paths = {(uid,i):raw[i] for i in sorted(kept)}
        self.roles = ChainMap({key:dict(role,pairs=pairs)},base.roles)
        self.pieces = ChainMap(self.paths,base.pieces)
        rina = 20 if role['rina'] and self.slot=='5' and piece['main']=='pen_' else 0
        self.variants = [(v,quality(p,weights)+rina) for v,p in self.paths.items()]
        self.component = lru_cache(maxsize=256)(self._part)
        # A lone wearer's passive reaches only that wearer, whatever discs it wears: the solo
        # relaxation already holds it, and only teammates make the passive a joint problem.
        self.own = {id(plan): fsum(row['score'] for row in team_benefits(
            self.roles, {key: dict(four=pair[0], two=pair[1])})) for pair, plan in pairs.items()}
        self.solo, self.disc = self._best(supports)
        # If these physical copies outnumber their possible competing wearers, one
        # can replace the trial in any assignment, even after an exchange with teammates.
        axes = [dict(w) for w in {tuple(sorted(g['weights'].items())) for g in goals}]
        best_quality = max(q for _,q in self.variants)
        maxima = [max(total(p['stats'],axis) for p in self.paths.values()) for axis in axes]
        self.dominators = frozenset(i for i in role['eligible'] if i!=uid
                and (p:=base.pieces[i])['set']==piece['set'] and p['slot']==self.slot
                and quality(p,weights)+20*(role['rina'] and self.slot=='5' and p['main']=='pen_')>=best_quality
                and all(total(p['stats'],axis)>=v for axis,v in zip(axes,maxima)))

    def _best(self, supports):
        """(lone optimum, largest build value without passives) over the plans and legal grown outcomes."""
        best, winner, disc = 0, None, 0.0
        for pair,plan,goals,states in supports:
            requirements = plan.get('requirements', ())
            watched = len(goals)-len(requirements)
            own = self.own[id(plan)]
            bare = FILL-100*plan['priority']+plan.get('setScore',0)
            for variant,q in self.variants:
                p = self.paths[variant]
                contrib = [g['base']+total(p['stats'],g['weights']) for g in goals]
                for vector,ids in states:
                    # The gate only ever subtracts: skip what can beat neither record.
                    if bare+own+q+vector[0]<=best and bare+q+vector[0]<=disc:
                        continue
                    if any(round(contrib[i]+vector[i+1],6)+1e-6 < goals[i]['target']
                           for i in range(watched,len(goals))):
                        continue
                    value = bare+own+q+vector[0]+gate_value([
                        dict(g,value=round(a+b,6)) for g,a,b in zip(goals[:watched],contrib,vector[1:])])
                    disc = max(disc, value-own)
                    if value>best:
                        best, winner = value,(pair,plan,ids,p)
        if winner is None:
            return (0,{},frozenset(),None), disc
        pair,plan,ids,p = winner
        ids = list(ids)
        ids.insert(int(self.slot)-1,self.uid)
        picked = [p if i==self.uid else self.pieces[i] for i in ids]
        b = dict(four=pair[0],two=pair[1],ids=ids,setWindow=plan.get('setWindow'),
                 goals=measures([*plan['goals'], *plan.get('requirements', ())],picked))
        return (scene_value(self.roles,{self.key:b},ChainMap({self.uid:p},self.pieces)),
                {self.key:b},frozenset(ids),p), disc

    def reduced(self, key, capacity):
        if key == self.key:
            return [(i,q) for i,q in self.base.reduced(key,capacity) if self.pieces[i]['slot']!=self.slot] + self.variants
        # One extra superior physical copy might be the UID reserved for the receiver.
        return [(i,q) for i,q in self.base.reduced(key,capacity+1) if i!=self.uid]

    def _part(self, keys):
        builds = self._component(keys)
        value = scene_value(self.roles,builds,self.pieces)
        grown = None
        if self.key in builds:
            b = builds[self.key]
            ids = list(b['ids'])
            slot = int(self.slot)-1
            grown = self.paths[ids[slot]]
            ids[slot] = self.uid
            builds[self.key] = dict(b,ids=ids)
        occupied = frozenset(i for b in builds.values() for i in b['ids'])
        return value, builds, occupied, grown


class Trials:
    def __init__(self, pieces, roles, conclusions, *, allocator=None, only_uid=None, collect_all=True):
        self.pieces, self.roles, self.rows = pieces, roles, conclusions
        self.base = allocator if allocator is not None else Allocator(pieces,roles)
        self.options = defaultdict(list)
        # Bounded LRU: a whole-account run visits far more (role, disc) pairs than fit in memory,
        # and a miss only recomputes one solo relaxation in about a millisecond.
        self.supports = lru_cache(maxsize=4096)(lambda k,suit,slot,excluded=frozenset():
                                                _supports(self.base,k,suit,slot,excluded))
        self.grown = lru_cache(maxsize=4096)(lambda k,i: _GrownDisc(self.base,k,i,
                            self.supports(k,pieces[i]['set'],pieces[i]['slot'])))
        self.peers = lru_cache(maxsize=8192)(self._peers)
        self.single = lru_cache(maxsize=65536)(self._single)
        self.team_cap = lru_cache(maxsize=8192)(self._team_cap)
        self.signatures = defaultdict(dict)
        # A disc that already holds a witness need not be searched again by a later window or scene.
        self.satisfied = None if collect_all else {uid for uid,row in conclusions.items() if row.get('lineupTrial')}
        self.eligible = {k:frozenset(r['eligible']) for k,r in roles.items()}
        # Every solve uses this role's plans in exactly one numerical window.
        for key,role in roles.items():
            allowed = {s for pair,entry in role['pairs'].items() if entry['reserve'] for s in pair}
            for uid in role['eligible']:
                if only_uid is not None and uid != only_uid:
                    continue
                p = pieces[uid]
                if p['level']==15 or p['set'] not in allowed:
                    continue
                value = ceiling(p['level'],p['rolls'],p['main'],role['weights'])
                bounds = self.rows[uid]['lineupCeilings']
                bounds[role['name']] = max(value,bounds.get(role['name'],0))
                if p['level'] == 0:
                    evidence = opening_evidence(p['rolls'],p['main'],p['slot'],role['weights'],main_c=role['mainC'])
                    record = dict(label=role['name'], weightSource=role.get('weightSource') or '角色规则（未标注）',
                                  level=0, initialRolls=dict(p['rolls']), **evidence)
                    self.rows[uid].setdefault('lineupOpening', {})[role['name']] = record
                    if not evidence['passes']:
                        continue
                self.options[key].append(uid)

    def _single(self, key, excluded):
        """The role's best build value on its own, passives excluded and without the given discs; zero if unfilled."""
        allocator = _Without(self.base, excluded) if excluded else self.base
        build = allocator._single(key).get(key)
        return build_value(self.roles[key], build, self.pieces) if build else 0.0

    def _team_cap(self, group):
        """Every member gains from the strongest source of each passive anyone in the group can wear."""
        strongest = {}
        for k in group:
            for plan in self.roles[k]['pairs'].values():
                for effect in plan.get('teamEffects', ()):
                    if effect['value'] > strongest.get(effect['teamKey'], {}).get('value', -inf):
                        strongest[effect['teamKey']] = effect
        return fsum(beneficiary_value(effect, self.roles[k]['profile'],
                                      self.roles[k].get('utilityWeights', self.roles[k]['weights']),
                                      self.roles[k]['mains'])['score'] for effect in strongest.values() for k in group)

    def _peers(self, groups):
        # An optimum for each group is an upper bound until all its physical IDs are disjoint.
        groups = list(groups)
        while True:
            parts, used = {}, {}
            for group in groups:
                builds = self.base.component(group)
                ids = frozenset(i for b in builds.values() for i in b['ids'])
                conflicts = {used[i] for i in ids if i in used}
                if conflicts:
                    conflicts.add(group)
                    groups = [g for g in groups if g not in conflicts]
                    groups.append(tuple(sorted(k for g in conflicts for k in g)))
                    break
                used.update(dict.fromkeys(ids,group))
                value = scene_value(self.roles,builds,self.pieces)
                parts[group] = value, builds, ids
            else:
                return parts

    def _in_place(self, trial, key, scene, baseline):
        """Keep the whole scene and only grow this disc into its slot of the receiver's current build."""
        old, slot = scene.get(key), int(trial.slot)-1
        if old is None or self.pieces[old['ids'][slot]]['set'] != self.pieces[trial.uid]['set']:
            return None
        if any(trial.uid in b['ids'] for k,b in scene.items() if k != key):
            return None
        plan = self.roles[key]['pairs'][old['four'], old['two']]
        best, winner = None, None
        for variant in trial.paths:
            ids = list(old['ids'])
            ids[slot] = variant
            picked = [trial.pieces[i] for i in ids]
            if any(g['base'] + sum(total(p['stats'], g['weights']) for p in picked) < g['target'] - 1e-6
                   for g in plan.get('requirements', ())):
                continue
            build = dict(old, ids=ids, goals=measures([*plan['goals'], *plan.get('requirements', ())], picked))
            value = build_value(self.roles[key], build, trial.pieces)
            if best is None or value > best:
                best, winner = value, build
        if winner is None:
            return None
        grown = trial.paths[winner['ids'][slot]]
        ids = list(winner['ids'])
        ids[slot] = trial.uid
        after = dict(scene)
        after[key] = dict(winner, ids=ids)
        gain = scene_value(self.roles, after, ChainMap({trial.uid:grown}, self.pieces)) - baseline
        return (after, grown['rolls'], gain) if gain > 1e-7 else None

    def _solo_keep(self, trial, key, scene, baseline):
        """The receiver's whole build re-chosen while everyone else keeps the discs they hold now."""
        value, solo, ids, grown = trial.solo
        if any(i in ids for k,b in scene.items() if k != key for i in b['ids']):
            return None
        after = dict(scene)
        after[key] = solo[key]
        gain = scene_value(self.roles, after, ChainMap({trial.uid:grown}, self.pieces)) - baseline
        return (after, grown['rolls'], gain) if gain > 1e-7 else None

    def _headroom(self, trial, key, scene, rest, group, outside):
        """The most the whole scene can gain over its current value with this disc grown."""
        worth = lambda k: build_value(self.roles[k], scene[k], self.pieces)
        mates = {k: frozenset(scene[k]['ids']) for k in group if k!=key and k in scene}
        held = frozenset().union(*mates.values()) if mates else frozenset()
        piece = self.pieces[trial.uid]
        # The receiver either leaves every teammate's discs alone, or makes one teammate give up a
        # disc it could wear; a teammate that gives up more loses at least as much as for that one.
        alone = trial._best(self.supports(key, piece['set'], piece['slot'], held))[1]
        gives = [worth(o) - self.single(o, (x,)) for o,ids in mates.items() for x in ids
                 if x in self.eligible[key] and self.pieces[x]['slot']!=trial.slot]
        room = max(alone, trial.disc - min(gives, default=inf)) - (worth(key) if key in scene else 0.0)
        team = self.roles[key]['teamId']
        now = fsum(row['score'] for row in team_benefits(self.roles, scene) if row['teamId']==team)
        return fsum((room, self.team_cap(group)-now, outside-scene_value(self.roles,rest,self.pieces),
                     *(self.single(k, ())-(worth(k) if k in scene else 0.0) for k in group if k!=key)))

    def _witness(self, key, uid, peers, baseline, peer_keys, scene, rest, group):
        trial = self.grown(key,uid)
        if not trial.solo[1] or len(trial.dominators)>sum(not trial.dominators.isdisjoint(self.eligible[k]) for k in peer_keys):
            return None
        # Cheapest first: the current scene with only this disc grown in its own place.
        quick = self._in_place(trial, key, scene, baseline)
        if quick is not None:
            return quick
        if len(group) > 1:
            # Then the receiver's whole build re-chosen. A joint solve follows only when the members'
            # own best builds and the strongest passive still leave room for a strict win.
            quick = self._solo_keep(trial, key, scene, baseline)
            if quick is not None:
                return quick
            if self._headroom(trial, key, scene, rest, group, fsum(part[0] for part in peers.values())) <= 1e-7:
                return None
        # A lone receiver's best build already holds its own passive, so it needs no joint solve.
        if len(group)==1:
            value, solo, ids, grown = trial.solo
            gain = fsum((value,scene_value(self.roles,rest,self.pieces),-baseline))
            if gain>1e-7 and ids.isdisjoint(i for k,b in rest.items() for i in b['ids']):
                return dict(rest)|solo, grown['rolls'], gain
        other = peers
        while True:
            value, builds, occupied, grown = trial.solo if len(group)==1 else trial.component(group)
            # Relax physical exclusivity between independent groups. A strict win is impossible
            # even with hypothetical copies if these group optima cannot beat the current scene.
            relaxed = fsum([value, *(part[0] for part in other.values())])
            # Group totals can round differently. Exclude a marginal case only after
            # recomputing a feasible witness against the same per-agent baseline terms.
            if relaxed < baseline - 1e-7:
                return None
            conflicts = [g for g,part in other.items() if not occupied.isdisjoint(part[2])]
            if not conflicts:
                if grown is None:
                    return None
                assignment = dict(builds)
                for _,remaining,_ in other.values():
                    assignment.update(remaining)
                actual = ChainMap({uid:grown},self.pieces)
                # fsum of ~1e6-scale terms still carries float noise; a tie is not a strict win.
                gain = scene_value(self.roles,assignment,actual) - baseline
                return (assignment, grown['rolls'], gain) if gain > 1e-7 else None
            # Re-solve ONLY the conflicting groups jointly. All physical paths for this disc
            # share its slot, and teammates can now move to any of their own legal 4+2 plans.
            group = tuple(sorted((*group, *(k for g in conflicts for k in g))))
            other = {g:p for g,p in other.items() if g not in conflicts}

    def assess(self, scenario, builds, keys, *, groups=None, window=None):
        keys = tuple(sorted(keys))
        baseline = scene_value(self.roles,builds,self.pieces)
        if groups is None:
            teams = defaultdict(list)
            for k in keys:
                teams[self.roles[k].get('teamId',k)].append(k)
            groups = teams.values()
        components = []
        for team in groups:
            if any(p.get('teamEffects') for k in team for p in self.roles[k]['pairs'].values()):
                components.append(tuple(sorted(team)))
            else:
                components.extend((k,) for k in team)
        found = set() if self.satisfied is None else self.satisfied
        for key in keys:
            if not self.options[key]:
                continue
            peer_keys = tuple(k for k in keys if k!=key)
            group = next(g for g in components if key in g)
            peers = self.peers(tuple(sorted(g for g in components if g!=group)))
            rest = {k:b for k,b in builds.items() if k not in group}
            for uid in self.options[key]:
                if uid in found:
                    continue
                witness = self._witness(key,uid,peers,baseline,peer_keys,builds,rest,group)
                if witness is not None:
                    self._record(scenario,uid,key,builds,*witness,baseline,window)
                    found.add(uid)

    def _record(self, scenario, uid, key, before, after, rolls, gain, baseline, window):
        row, name = self.rows[uid], self.roles[key]['name']
        opening = self.rows[uid].get('lineupOpening', {}).get(name) if self.pieces[uid]['level'] == 0 else None
        b = after[key]
        if 'lineupTrial' not in row:
            old = before.get(key)
            row['lineupTrial'] = dict(b,scenario=scenario,agent=name,rolls=rolls,
                ceiling=row['lineupCeilings'][name],gain=gain,window=window,
                baselineValue=baseline,sceneValue=baseline+gain,
                teamBuffs=team_benefits(self.roles,after),
                replaces=old['ids'][int(self.pieces[uid]['slot'])-1] if old else None,
                assignment={self.roles[k]['name']:build for k,build in after.items()},
                **({'opening':opening} if opening is not None else {}))
        if self.satisfied is not None:
            return
        # Store a reusable delta against each scenario's published baseline. An omitted agent
        # keeps their original build; None removes an originally filled build.
        changes = {k:after.get(k) for k in before.keys()|after.keys() if before.get(k)!=after.get(k) or k==key}
        window_key = window['key'] if window is not None else None
        signature = (key,window_key,tuple(rolls.items()),baseline,gain,tuple(sorted(
            (k,(b['four'],b['two'],tuple(b['ids'])) if b else None) for k,b in changes.items())))
        cases = self.signatures[uid]
        if signature not in cases:
            case = dict(agent=name,window=window,rolls=rolls,gain=gain,scenarios=[],
                        baselineValue=baseline,sceneValue=baseline+gain,
                        teamBuffs=team_benefits(self.roles,after),
                        changes={self.roles[k]['name']:b for k,b in changes.items()},
                        **({'opening':opening} if opening is not None else {}))
            cases[signature] = case
            row.setdefault('lineupTrialCases',[]).append(case)
        cases[signature]['scenarios'].append(scenario)
