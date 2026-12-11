"""Joint integer allocation of actual physical discs to complete six-slot builds."""
from collections import defaultdict
from functools import lru_cache
from math import fsum, inf
from itertools import combinations

from .disc_scoring import score
from .suit_bonuses import beneficiary_value


# One complete agent always outranks every secondary benefit across all nine agents.
FILL = 1000000
HIT = 3000
PROGRESS = 600


def total(stats, weights):
    return sum(stats.get(k, 0) * w for k, w in weights.items())


def quality(piece, weights):
    # Main-stat development contributes up to five top-weight rolls. This also values fixed mains.
    return score(piece['rolls'], weights) + piece['level'] * max(weights.values(), default=0) / 3


def measures(goals, pieces):
    return [dict(g, value=round(g['base'] + sum(total(p['stats'], g['weights']) for p in pieces), 6)
                 if g.get('base') is not None else None) for g in goals]


def gate_value(goals):
    watched = [g for g in goals if g.get('primary', True) and g.get('target') and g.get('value') is not None]
    return -sum(HIT * (g['value'] + 1e-6 < g['target']) + PROGRESS * max(0, 1 - g['value']/g['target'])
                for g in watched) / max(1, len(watched))

def build_value(role, build, pieces):
    pair = build['four'],build['two']
    picked = [pieces[i] for i in build['ids']]
    weights = role.get('utilityWeights', role['weights'])
    return (FILL - 100 * role['pairs'][pair]['priority'] + role['pairs'][pair].get('setScore',0)
            + gate_value(build['goals']) + sum(quality(p,weights) for p in picked)
            + 20 * (role['rina'] and any(p['slot']=='5' and p['main']=='pen_' for p in picked)))


def team_benefits(roles, builds):
    """Actual, deduplicated team passives and their value to each beneficiary."""
    sources = {}
    for key, build in builds.items():
        role = roles[key]
        plan = role['pairs'][build['four'], build['two']]
        for effect in plan.get('teamEffects', ()):
            identity = role.get('teamId'), effect['teamKey']
            row = sources.setdefault(identity, dict(effect, teamId=identity[0], members=[], suppressed=[],
                                                   beneficiaries=[], score=0))
            row['members'].append(role['name'])
            if effect['value'] > row.get('value', 0):
                row.update(effect)
            elif effect['value'] < row['value']:
                row['suppressed'].append(effect['source'])
    for row in sources.values():
        effect = dict(row)
        for key in builds:
            role = roles[key]
            if role.get('teamId') != row['teamId']:
                continue
            row['beneficiaries'].append(beneficiary_value(
                effect, role['profile'], role.get('utilityWeights', role['weights']), role['mains']))
        row['score'] = round(fsum(item['score'] for item in row['beneficiaries']), 6)
    return list(sources.values())


def scene_value(roles, builds, pieces):
    return fsum(build_value(roles[key], build, pieces) for key, build in builds.items()) + fsum(
        row['score'] for row in team_benefits(roles, builds))


class Model:
    def __init__(self):
        self.cost = []
        self.binary = []
        self.upper = []
        self.terms = []
        self.low = []
        self.high = []

    def var(self, benefit, binary=True):
        j = len(self.cost)
        self.cost.append(-benefit)
        self.binary.append(int(binary))
        self.upper.append(1.)
        return j

    def row(self, pairs, low, high):
        i = len(self.low)
        self.low.append(low)
        self.high.append(high)
        self.terms.extend((i,j,c) for j,c in pairs if c)

    def solve(self):
        from scipy.optimize import Bounds, LinearConstraint, milp
        from scipy.sparse import coo_matrix
        if not self.cost:
            return ()
        i,j,c = zip(*self.terms)
        matrix = coo_matrix((c,(i,j)), shape=(len(self.low), len(self.cost))).tocsc()
        solved = milp(self.cost, integrality=self.binary, bounds=Bounds(0, self.upper),
                      constraints=LinearConstraint(matrix, self.low, self.high), options={'mip_rel_gap':0})
        if not solved.success:
            raise ValueError('整套求解失败 · '+solved.message)
        return solved.x


class Allocator:
    def __init__(self, pieces, roles):
        for role in roles.values():
            for pair, plan in role['pairs'].items():
                for goal in [*plan['goals'], *plan.get('requirements', [])]:
                    if goal.get('target') is not None and goal['target'] < 0:
                        raise ValueError(f'{role["name"]} 的 {pair} 存在负数面板门槛：{goal.get("label", goal["target"])}')
        self.pieces = pieces
        self.roles = roles
        self.reduced = lru_cache(maxsize=None)(self._reduced)
        self.component = lru_cache(maxsize=None)(self._component)

    def _reduced(self, role_key, capacity):
        role = self.roles[role_key]
        options = []
        # Within a set/slot, at most capacity-1 peers can occupy better discs. Only prune actual dominance
        # on every modeled panel axis and the role's score. Equal physical copies remain separate options.
        axes = {tuple(sorted(g['weights'].items())) for pair in role['pairs'].values()
                for g in [*pair['goals'], *pair.get('requirements', [])]
                if g.get('primary', True) or g in pair.get('requirements', [])}
        axes = [dict(axis) for axis in axes]
        groups = defaultdict(list)
        for uid in role['eligible']:
            p = self.pieces[uid]
            q = quality(p, role.get('utilityWeights',role['weights'])) + (20 if role['rina'] and p['slot']=='5' and p['main']=='pen_' else 0)
            v = tuple(total(p['stats'], axis) for axis in axes)
            groups[p['set'],p['slot']].append((q,v,uid))
        for group in groups.values():
            group.sort(reverse=True)
            better = []
            for q,v,uid in group:
                if sum(all(l>=r for l,r in zip(other,v)) for other in better) < capacity:
                    options.append((uid,q))
                    better.append(v)
        return options
    def _single(self, key):
        """Each of the 15 positions of a two-piece set separates the six slots. Bound unvisited
        branches by the remaining slots' independent best quality and best value for every panel."""
        role = self.roles[key]
        groups = defaultdict(list)
        for uid,q in self.reduced(key,1):
            p = self.pieces[uid]
            groups[p['set'],p['slot']].append((uid,q,p['stats']))
        best, winner = -inf,None
        for (four,two),plan in role['pairs'].items():
            goals = [g for g in plan['goals'] if g.get('primary',True) and g.get('target') and g.get('base') is not None]
            requirements = plan.get('requirements', [])
            targets = [g['target'] for g in goals]
            def value(q,stats):
                return q - sum(HIT * (v + 1e-6 < t) + PROGRESS * max(0,1-v/t)
                               for v,t in zip(stats,targets)) / max(1,len(targets))
            axes = [g['weights'] for g in [*goals, *requirements]]
            options = {(suit,slot): [(uid,q,tuple(total(stats,a) for a in axes)) for uid,q,stats in group]
                       for (suit,slot),group in groups.items() if suit in (four,two)}
            for twos in combinations('123456',2):
                slots = [options.get((two if slot in twos else four,slot)) for slot in '123456']
                if not all(slots):
                    continue
                limits = [(0,(0,)*len(axes))]
                for slot in reversed(slots):
                    q,v = limits[-1]
                    limits.append((q+max(p[1] for p in slot),tuple(a+max(p[2][i] for p in slot) for i,a in enumerate(v))))
                def visit(ids,q,stats):
                    nonlocal best,winner
                    depth = len(ids)
                    bound,more = limits[6-depth]
                    if value(q+bound,tuple(a+b for a,b in zip(stats,more))) <= best+1e-8:
                        return
                    if depth==6:
                        if any(measured + 1e-6 < goal['target']
                               for measured, goal in zip(stats[len(goals):], requirements)):
                            return
                        best,winner = value(q,stats),(four,two,ids)
                        return
                    for uid,gain,add in slots[depth]:
                        visit((*ids,uid),q+gain,tuple(a+b for a,b in zip(stats,add)))
                visit((),plan.get('setScore',0)-100*plan['priority'],tuple(g['base'] for g in [*goals, *requirements]))
        if winner is None:
            return {}
        four,two,ids = winner
        plan = role['pairs'][four,two]
        goals = measures([*plan['goals'], *plan.get('requirements', [])],[self.pieces[i] for i in ids])
        return {key:dict(ids=list(ids),four=four,two=two,goals=goals,setWindow=plan.get('setWindow'))}


    def _component(self, keys):
        if len(keys)==1 and not any(plan.get('teamEffects') for plan in self.roles[keys[0]]['pairs'].values()):
            return self._single(keys[0])
        model = Model()
        unique = defaultdict(list)
        columns = {}
        pairs = {}
        team_sources = defaultdict(list)
        for key in keys:
            role = self.roles[key]
            by_slot, by_set = defaultdict(list), defaultdict(list)
            cols = columns[key] = {}
            for uid,q in self.reduced(key,len(keys)):
                p = self.pieces[uid]
                j = cols[uid] = model.var(q)
                unique[uid].append((j,1))
                by_slot[p['slot']].append((j,1))
                by_set[p['set']].append((j,1))
            pairs[key] = {}
            for (four,two), option in role['pairs'].items():
                if len(by_set[four]) < 4 or len(by_set[two]) < 2:
                    continue
                goals = [g for g in option['goals'] if g.get('primary', True) and g.get('target') and g.get('base') is not None]
                y = model.var(FILL - 100*option['priority'] + option.get('setScore',0)
                              - (HIT+PROGRESS if goals else 0))
                pairs[key][four,two] = y
                for effect in option.get('teamEffects', ()):
                    team_sources[role.get('teamId'), effect['teamKey']].append((y, effect, key))
                for g in option.get('requirements', ()):
                    coeff = [(j,total(self.pieces[uid]['stats'],g['weights'])) for uid,j in cols.items()]
                    model.row([*coeff,(y,g['base']-g['target'])],0,inf)
                for g in goals:
                    # When the plan is selected, cap progress at 100% and pay the discrete completion benefit.
                    # Each target concerns initial stats or one window. Sum only effects applicable to that window.
                    coeff = [(j,total(self.pieces[uid]['stats'],g['weights'])) for uid,j in cols.items()]
                    base = g['base']
                    for benefit,binary in [(HIT,True),(PROGRESS,False)]:
                        h = model.var(benefit/len(goals),binary)
                        model.row([(h,1),(y,-1)],-inf,0)
                        model.row([*coeff,(y,base),(h,-g['target'])],-1e-6 if binary else 0,inf)
            flags = [(j,-1) for j in pairs[key].values()]
            model.row(flags,-1,0)
            for slot in '123456':
                model.row([*by_slot[slot],*flags],0,0)
            for suit,terms in by_set.items():
                counts = [(y,-(4*(four==suit)+2*(two==suit))) for (four,two),y in pairs[key].items()]
                model.row([*terms,*counts],0,0)
        for (team_id, _), sources in team_sources.items():
            # Marginal tiers model max(active source value), never a sum and never an unselected higher tier.
            previous = 0
            for value in sorted({effect['value'] for _, effect, _ in sources}):
                tier = [(y,effect) for y,effect,_ in sources if effect['value'] >= value]
                effect = dict(tier[0][1], value=value-previous)
                for key in keys:
                    role = self.roles[key]
                    if role.get('teamId') != team_id:
                        continue
                    benefit = beneficiary_value(effect, role['profile'],
                                                role.get('utilityWeights', role['weights']), role['mains'])['score']
                    z = model.var(benefit)
                    complete = list(pairs[key].values())
                    model.row([(z,1), *((y,-1) for y,_ in tier)],-inf,0)
                    model.row([(z,1), *((y,-1) for y in complete)],-inf,0)
                    for y,_ in tier:
                        model.row([(z,1),(y,-1), *((j,-1) for j in complete)],-1,inf)
                previous = value
        for terms in unique.values():
            if len(terms)>1:
                model.row(terms,0,1)
        x = model.solve()
        builds = {}
        for key, cols in columns.items():
            option = next((pair for pair,j in pairs[key].items() if x[j]>.5), None)
            if option:
                ids = sorted((uid for uid,j in cols.items() if x[j]>.5), key=lambda uid:self.pieces[uid]['slot'])
                if len(ids)!=6:
                    raise ValueError('求解器返回不完整的配装')
                plan = self.roles[key]['pairs'][option]
                goals = [*plan['goals'], *plan.get('requirements', [])]
                builds[key] = dict(ids=ids,four=option[0],two=option[1],setWindow=plan.get('setWindow'),
                                   goals=measures(goals,[self.pieces[i] for i in ids]))
        return builds

    def allocate(self, keys, groups=None):
        # Team passives make a three-agent card one numerical component even when its discs do not clash.
        if groups is None:
            team = {key:self.roles[key].get('teamId') for key in keys}
            active = {team[key] for key in keys if any(plan.get('teamEffects') for plan in self.roles[key]['pairs'].values())}
            grouped = {team_id:tuple(key for key in keys if team[key] == team_id) for team_id in active}
            groups = [*grouped.values(), *[(key,) for key in keys if team[key] not in active]]
        else:
            groups = [tuple(group) for group in groups]
        self.groups = list(groups)
        while True:
            used, builds = {}, {}
            merged = False
            for index, group in enumerate(groups):
                part = self.component(group)
                ids = {uid for b in part.values() for uid in b['ids']}
                hits = {used[uid] for uid in ids if uid in used}
                if hits:
                    combined = tuple(sorted(key for n in hits|{index} for key in groups[n]))
                    groups = [g for n,g in enumerate(groups) if n not in hits and n!=index] + [combined]
                    merged = True
                    break
                used.update(dict.fromkeys(ids,index))
                builds.update(part)
            if not merged:
                return builds
