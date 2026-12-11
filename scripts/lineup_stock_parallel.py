"""Bounded exact scenario workers for the read-only whole-inventory lineup report."""
import argparse
from copy import deepcopy
from json import dump, load
import multiprocessing as mp
from pathlib import Path
from shutil import rmtree
import sys
from tempfile import NamedTemporaryFile
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import game_data
from drive_disc_manager.lineup_cards import canonical, card_lineups, scenarios
from drive_disc_manager.lineup_goals import GOAL_REVISION
from drive_disc_manager.lineup_stock import simulate
from drive_disc_manager.lineup_trials import TRIAL_REVISION
from drive_disc_manager.mys_panel import official_target
from drive_disc_manager.store import config, digest, equipment_names, known_agents, read
from drive_disc_manager.suit_bonuses import SUIT_SCORE_REVISION
from scripts.lineup_stock import report


def load_inputs(root):
    root = Path(root)
    home = root.resolve().parents[2]
    sys.path.append(str(home/'src'))
    game_data.attach(root)
    wiki = read(home/'plugin_data/wiki_data/zzz_translation.json',{}) or read(home/'plugins/inventory_scan/assets/wiki_data/zzz_translation.json',{})
    cfg = config(root)
    names = equipment_names(wiki)
    names.update(cfg['aliases'])
    z = read(root/'cn-inventory.json')
    rules = read(root/'rules.json')
    roster = {canonical(a['name']):a for a in read(root/'mys-roster.json')}
    wanted = {canonical(name) for p in cfg['profiles'] for slot in p.get('nativeCandidates',[]) for name in slot}
    panels = {name:official_target(roster[name]) for name in sorted(wanted)}
    cards = card_lineups(cfg,z,rules,names,roster,wiki,known_agents(root))
    return dict(root=root,wiki=wiki,cfg=cfg,names=names,z=z,rules=rules,roster=roster,panels=panels,cards=cards)


def scenario_ids(total, start, count, index):
    # Contiguous blocks retain card-pair component/witness reuse; round-robin blocks balance workers.
    return [actual for position,actual in enumerate(range(start,total+1))
            if (position//32) % count == index]


def worker_key(data, total, start, count, index):
    training = {name:{k:v for k,v in row.items() if k not in ('discs','properties')}
                for name,row in data['roster'].items()}
    return digest([data['z'],data['cfg'],data['rules'],data['names'],training,data['panels'],data['wiki'],
                   sorted(known_agents(data['root'])),GOAL_REVISION,SUIT_SCORE_REVISION,TRIAL_REVISION,
                   total,start,count,index,'chunks-32'])


def atomic_write(path, value):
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


def remap(evidence, actual_ids):
    def actual(local):
        return actual_ids[local-1]
    for scene in evidence['scenarios']:
        scene['id'] = actual(scene['id'])
    for row in evidence['discs'].values():
        for selected in row.get('lineupSelected',[]):
            selected[0] = actual(selected[0])
        for selected in row.get('lineupWindowSelected',[]):
            selected['scenario'] = actual(selected['scenario'])
        trial = row.get('lineupTrial')
        if trial:
            trial['scenario'] = actual(trial['scenario'])
        for case in row.get('lineupTrialCases',[]):
            case['scenarios'] = [actual(i) for i in case['scenarios']]
    return evidence


def run_worker(task):
    root, output, total, start, count, index = task
    data = load_inputs(root)
    ids = scenario_ids(total,start,count,index)
    key = worker_key(data,total,start,count,index)
    shard = Path(output)/'shards'/f'worker-{index}'
    raw_path = shard/'evidence.json'
    checkpoint = shard/'checkpoint'
    if raw_path.exists():
        with raw_path.open(encoding='utf-8-sig') as stream:
            raw = load(stream)
        if raw.get('workerKey') == key and raw.get('actualIds') == ids:
            print(f'WORKER {index} 复用已完成 {len(ids)} 场',flush=True)
            return str(raw_path)
    if checkpoint.exists() and raw_path.exists():
        rmtree(checkpoint)
    wanted = set(ids)
    def selected(_cards):
        for actual_id, field in enumerate(scenarios(data['cards']),1):
            if actual_id in wanted:
                yield field
    def progress(done, local_total, windows):
        if done % 25 == 0 or done == local_total:
            print(f'WORKER {index} 本地 {done}/{local_total}，实际 {ids[done-1]}，窗口 {windows}',flush=True)
    with patch('drive_disc_manager.lineup_stock.card_lineups',return_value=data['cards']), \
         patch('drive_disc_manager.lineup_stock.scenarios',side_effect=selected):
        evidence = simulate(data['z'],data['cfg'],data['rules'],data['names'],data['roster'],data['panels'],
                            wiki=data['wiki'],known_owned=known_agents(data['root']),
                            checkpoint=checkpoint,progress=progress)
    evidence = remap(evidence,ids)
    evidence.update(workerKey=key,actualIds=ids,workerIndex=index,workerCount=count,startScenario=start)
    atomic_write(raw_path,evidence)
    if checkpoint.exists():
        rmtree(checkpoint)
    print(f'WORKER {index} 完成 {len(ids)} 场',flush=True)
    return str(raw_path)


def capture_base(data, checkpoint, completed):
    captured = {}
    real_trials = __import__('drive_disc_manager.lineup_stock',fromlist=['Trials']).Trials
    class Capture(real_trials):
        def __init__(self, pieces, roles, rows, **kwargs):
            captured['rows'] = rows
            super().__init__(pieces,roles,rows,**kwargs)
    class Stop(Exception):
        pass
    def stop(done,total,windows):
        raise Stop
    with patch('drive_disc_manager.lineup_stock.card_lineups',return_value=data['cards']), \
         patch('drive_disc_manager.lineup_stock.Trials',Capture):
        try:
            simulate(data['z'],data['cfg'],data['rules'],data['names'],data['roster'],data['panels'],
                     wiki=data['wiki'],known_owned=known_agents(data['root']),checkpoint=checkpoint,progress=stop)
        except Stop:
            pass
    scenes = []
    for scenario_id in range(1,completed+1):
        with (checkpoint/f'{scenario_id:06d}.json').open(encoding='utf-8-sig') as stream:
            record = load(stream)
        if record['scenario'] is not None:
            scenes.append(record['scenario'])
    return captured['rows'],scenes


def merge_rows(base, extra):
    for uid, row in extra.items():
        target = base[uid]
        for selected in row.get('lineupSelected',[]):
            if selected not in target['lineupSelected']:
                target['lineupSelected'].append(selected)
        target['lineupWindowSelected'].extend(row.get('lineupWindowSelected',[]))
        for agent, value in row.get('lineupCeilings',{}).items():
            target['lineupCeilings'][agent] = max(value,target['lineupCeilings'].get(agent,0))
        target['lineupAssessed'] = target['lineupAssessed'] or row['lineupAssessed']
        trial = row.get('lineupTrial')
        if trial and ('lineupTrial' not in target or trial['scenario'] < target['lineupTrial']['scenario']):
            target['lineupTrial'] = trial
        target.pop('lineupReviewOnly',None)


def merge(data, base_rows, base_scenes, raw_paths, total, start, count):
    rows = deepcopy(base_rows) if base_rows is not None else None
    result_scenes = list(base_scenes)
    for index, path in enumerate(sorted(raw_paths, key=lambda p:int(Path(p).parent.name.split('-')[-1]))):
        with Path(path).open(encoding='utf-8-sig') as stream:
            raw = load(stream)
        expected = scenario_ids(total,start,count,index)
        assert raw['actualIds'] == expected, f'worker {index} 场景号不符'
        assert raw['workerIndex'] == index and raw['workerCount'] == count and raw['startScenario'] == start
        assert raw['suitScoreRevision'] == SUIT_SCORE_REVISION and raw['trialRevision'] == TRIAL_REVISION
        if rows is None:
            rows = deepcopy(raw['discs'])
        else:
            merge_rows(rows,raw['discs'])
        result_scenes.extend(raw['scenarios'])
    result_scenes.sort(key=lambda s:s['id'])
    ids = [scene['id'] for scene in result_scenes]
    assert len(ids) == len(set(ids)), '合并场景号重复'
    assert ids == list(range(1,total+1)), f'合并场景缺漏：{len(ids)}/{total}'
    assert rows is not None and set(rows) == {d['id'] for d in data['z']['discs']}
    return dict(inventory=digest(data['z']),config=digest(data['cfg']['profiles']),rules=digest(data['rules']),
                suitScoreRevision=SUIT_SCORE_REVISION,trialRevision=TRIAL_REVISION,
                discs=rows,scenarios=result_scenes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account',type=Path)
    parser.add_argument('round_start',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args = parser.parse_args()
    assert 1 <= args.workers <= 4
    data = load_inputs(args.account)
    total = sum(1 for _ in scenarios(data['cards']))
    checkpoint = args.output/'逐盘与场景.checkpoint'
    metadata_path = checkpoint/'run.json'
    if metadata_path.exists():
        with metadata_path.open(encoding='utf-8-sig') as stream:
            metadata = load(stream)
        completed = metadata['completed']
        assert metadata['total'] == total
        base_rows,base_scenes = capture_base(data,checkpoint,completed)
    else:
        completed,base_rows,base_scenes = 0,None,[]
    start = completed+1
    count = min(args.workers,max(1,total-completed))
    tasks = [(str(args.account),str(args.output),total,start,count,index) for index in range(count)] if start <= total else []
    if tasks:
        context = mp.get_context('spawn')
        pool = context.Pool(count)
        try:
            raw_paths = pool.map(run_worker,tasks)
        except BaseException:
            pool.terminate()
            pool.join()
            raise
        else:
            pool.close()
            pool.join()
    else:
        raw_paths = []
    evidence = merge(data,base_rows,base_scenes,raw_paths,total,start,count)
    destination = report(args.account,args.round_start,args.output,evidence=evidence)
    shards = args.output/'shards'
    if shards.exists():
        rmtree(shards)
    print(f'PASS merged exact scenarios {len(evidence["scenarios"])}，windows '
          f'{sum(len(s["suitWindows"]) for s in evidence["scenarios"])}，workers {count}',flush=True)
    print(destination,flush=True)


if __name__ == '__main__':
    main()
