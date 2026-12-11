"""只读核对账号快照，生成可按 UID 和同场阵容回查的三队整套报告。"""
import argparse
from pathlib import Path
from shutil import rmtree
import sys
from tempfile import NamedTemporaryFile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import game_data
from drive_disc_manager.lineup_cards import canonical
from drive_disc_manager.lineup_goals import GOAL_REVISION
from drive_disc_manager.lineup_stock import simulate
from drive_disc_manager.mys_roster import mindscape, potential
from drive_disc_manager.mys_panel import official_target
from drive_disc_manager.planner import plan
from drive_disc_manager.store import config, digest, equipment_names, known_agents, read


def report(root, start, out, evidence=None, mode=None):
    out = Path(out)
    out.mkdir(parents=True,exist_ok=True)
    home = root.resolve().parents[2]
    sys.path.append(str(home/'src'))
    game_data.attach(root)
    wiki = read(home/'plugin_data/wiki_data/zzz_translation.json',{}) or read(home/'plugins/inventory_scan/assets/wiki_data/zzz_translation.json',{})
    names = equipment_names(wiki)
    cfg = config(root)
    names.update(cfg['aliases'])
    if evidence is not None:
        evidence_mode = evidence.get('mode', 'exhaustive')
        if mode is not None and mode != evidence_mode:
            raise ValueError(f'注入证据是 {evidence_mode} 模式，不能写成 {mode} 报告')
        mode = evidence_mode
    else:
        mode = mode or cfg.get('lineupSimulationMode', 'daily')
    if mode not in ('daily', 'exhaustive'):
        raise ValueError(f'未知的留盘模拟模式 {mode}')
    checkpoint = out/'逐盘与场景.checkpoint' if mode == 'exhaustive' else None
    rules = read(root/'rules.json')
    z = read(root/'cn-inventory.json')
    frozen = {d['id'] for d in read(start)['discs'] if d['level']==15}
    roster = {canonical(a['name']):a for a in read(root/'mys-roster.json')}
    wanted = {canonical(name) for p in cfg['profiles'] for slot in p.get('nativeCandidates',[]) for name in slot}
    panels = {name:official_target(roster[name]) for name in sorted(wanted)}
    training = {}
    for name in sorted(wanted):
        agent = roster[name]
        weapon = agent.get('weapon') or {}
        training[name] = dict(level=agent['level'],mindscape=mindscape(agent),potential=potential(agent),
                              weapon={k:weapon[k] for k in ('id','name','level','star') if k in weapon})
    known = known_agents(root)
    def progress(done, total, windows):
        if done % 50 == 0 or done == total:
            print(f'PROGRESS 场景 {done}/{total}，窗口 {windows}',flush=True)
    if evidence is None:
        if mode == 'daily':
            from drive_disc_manager.lineup_daily import simulate_daily
            evidence = simulate_daily(z,cfg,rules,names,roster,panels,wiki=wiki,known_owned=known)
        else:
            evidence = simulate(z,cfg,rules,names,roster,panels,wiki=wiki,known_owned=known,
                                checkpoint=checkpoint,progress=progress)
    from drive_disc_manager.service import lineup_algorithm_revision
    evidence.update(mode=mode,cacheAlgorithm=lineup_algorithm_revision(mode))
    planned = plan(z,dict(cfg,profiles=[],lineupSimulationMode=mode),rules,names,wiki=wiki,known_owned=known,
                   history=read(root/'markers.json',{}),reserve_profiles=cfg['profiles'],fifteen_at_start=frozen,
                   lineup_stock=evidence)
    if planned['issues']:
        raise ValueError('、'.join(planned['issues']))
    from scripts.lineup_stock_report import render_report
    from json import dump
    report_panels = panels
    if mode == 'daily':
        used = {name for scene in evidence['scenarios'] for team in scene['teams'] for name in team}
        report_panels = {name:panels[name] for name in sorted(used)}
    data = dict(mode=mode,reviewOnly=mode=='daily',lineupSimulationMode=mode,
                lineupAlgorithm=evidence['cacheAlgorithm'],lineupPriorityAgents=list(cfg.get('lineupPriorityAgents',[])),
                scenarios=evidence['scenarios'],discs=planned['discs'],names=names,panels=report_panels,training=training,
                inventory=evidence['inventory'],config=evidence['config'],rules=evidence['rules'],
                roster=digest(roster),roundStart=digest(sorted(frozen)),goalRevision=GOAL_REVISION,
                suitScoreRevision=evidence['suitScoreRevision'],trialRevision=evidence['trialRevision'])
    if mode == 'daily':
        data.update(scenarioRevision=evidence['scenarioRevision'],dailyRevision=evidence['dailyRevision'])
    destination = render_report(data,out)
    with NamedTemporaryFile('w', encoding='utf-8', dir=out, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            dump(data,stream,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        except BaseException:
            stream.close()
            temporary.unlink()
            raise
    temporary.replace(out/'逐盘与场景.json')
    if checkpoint is not None and checkpoint.exists():
        rmtree(checkpoint)
    return destination


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('account',type=Path)
    parser.add_argument('round_start',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--mode',choices=('daily','exhaustive'),help='默认使用账号设置；仅显式 exhaustive 或 parallel 注入证据时全量计算')
    args=parser.parse_args()
    print(report(args.account,args.round_start,args.output,mode=args.mode))
