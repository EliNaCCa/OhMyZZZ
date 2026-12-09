"""Refresh drive_disc_manager/assets/agent_traits.json: each agent's attribute, specialty, faction and the trigger of
its additional ability (额外能力), which team_core checks against a lineup.

Run with OneDragon's own Python from the repository root:
    python scripts/update_agent_traits.py --home <一条龙安装目录>

Sources, all official:
  * HoYoWiki (wiki.hoyolab.com), zh-cn and en-us: the additional ability's title and its trigger sentence, whether
    the agent's assist skills include 招架支援, and the English name.
  * 米游社绳网情报站 (baike.mihoyo.com/zzz/wiki) agent list: 属性/特性/阵营 in one consistent naming, so two agents
    of one faction carry the same words.
  * OneDragon's AgentEnum: the name the host and the player's saved teams use for an agent, and the attribute an
    attribute variant counts as (雅 is ICE, her wiki attribute is 烈霜).
An agent neither wiki describes gets no entry; team_core reports what it cannot check as unknown.
Prints every disagreement between the sources; the table is written only when none is left unexplained.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import html
import json
from pathlib import Path
import re
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from drive_disc_manager.roster import identifier  # noqa: E402
from drive_disc_manager.team_core import parse_condition  # noqa: E402

OUT = ROOT/'drive_disc_manager'/'assets'/'agent_traits.json'
HOYOWIKI_LIST = 'https://sg-wiki-api.hoyolab.com/hoyowiki/zzz/wapi/get_entry_page_list'
HOYOWIKI_PAGE = 'https://sg-wiki-api-static.hoyolab.com/hoyowiki/zzz/wapi/entry_page?entry_page_id='
MYS_LIST = ('https://api-takumi-static.mihoyo.com/common/blackboard/zzz_wiki/v1/home/content/list'
            '?app_sn=zzz_wiki&channel_id=43')
TRIGGER = '时触发'
# Host names whose wiki spelling no name rule joins: host name -> the 米游社 wiki's title.
HOST_WIKI = {'星辉比利': '星徽·比利·奇德', '奥菲丝': '奥菲丝·马格努森&「鬼火」'}


def fetch(url, *, language='zh-cn', body=None):
    headers = {'User-Agent': 'Mozilla/5.0', 'x-rpc-language': language, 'x-rpc-wiki_app': 'zzz',
               'Referer': 'https://wiki.hoyolab.com/', 'Content-Type': 'application/json'}
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as response:
        document = json.loads(response.read())
    if document.get('retcode') != 0:
        raise RuntimeError(f'{url}: {document.get("message")}')
    return document['data']


def hoyowiki_list(language):
    entries, page = [], 1
    while True:
        batch = fetch(HOYOWIKI_LIST, language=language,
                      body={'filters': [], 'menu_id': '8', 'page_num': page, 'page_size': 30, 'use_es': True})['list']
        entries += batch
        if len(batch) < 30:
            return entries
        page += 1


def _plain(text):
    return html.unescape(re.sub(r'<[^>]+>', '', text))


def hoyowiki_agent(entry_id):
    """(name, attribute, additional ability title, its trigger sentence or '', can parry-assist) of one HoYoWiki
    agent page."""
    page = fetch(HOYOWIKI_PAGE + entry_id)['page']
    title, trigger, parry = '', '', False
    for module in page['modules']:
        for component in module['components']:
            if component['component_id'] != 'agent_talent' or not component['data']:
                continue
            for skill in json.loads(component['data'])['list']:
                for branch in skill.get('children') or []:
                    head = _plain(branch['title']).split('：')[0]
                    parry |= head == '招架支援'
                    if head == '额外能力':
                        title = _plain(branch['title'])
                        first = _plain(branch['desc'].replace('\\n', '\n')).strip().split('\n')[0]
                        trigger = first[:first.index(TRIGGER) + len(TRIGGER)] if TRIGGER in first else ''
    stats = (page.get('filter_values') or {}).get('agent_stats', {}).get('values') or ['']
    return ' '.join(page['name'].split()), stats[0].removesuffix('属性'), title, trigger, parry


def mys_list():
    rows = {}
    for item in fetch(MYS_LIST)['list'][0]['list']:
        tags = json.loads(json.loads(item['ext'])['c_43']['filter']['text'])
        fields = dict(tag.split('/', 1) for tag in tags)
        rows[item['title']] = dict(alias=item.get('alias_name') or '', element=fields.get('属性'),
                                   profession=fields.get('特性'), faction=fields.get('阵营'),
                                   preview=item.get('corner_mark') == 'Pre')
    return rows


def host_agents(home):
    sys.path.insert(0, str(home/'src'))
    from zzz_od.game_data.agent import AgentEnum
    return {agent.value.agent_name: dict(id=agent.value.agent_id, type=agent.value.agent_type.value,
                                         element=agent.value.dmg_type.value.removesuffix('属性'))
            for agent in AgentEnum if agent.value.agent_name}


def build(home):
    problems, notes = [], []
    mys = mys_list()
    zh = hoyowiki_list('zh-cn')
    english = {entry['entry_page_id']: entry['name'] for entry in hoyowiki_list('en-us')}
    with ThreadPoolExecutor(8) as pool:
        ids = [entry['entry_page_id'] for entry in zh]
        pages = dict(zip(ids, pool.map(hoyowiki_agent, ids)))
    hosts = host_agents(home)

    def mys_title(*names):
        keys = {identifier(name) for name in names if name}
        found = [title for title, row in mys.items() if keys & {identifier(title), identifier(row['alias'])}]
        return found[0] if len(found) == 1 else None

    agents = {}
    joined = set()
    for entry_id, (name, element, ability, trigger, parry) in pages.items():
        title = mys_title(name) or next((t for t, row in mys.items() if row['alias'] and name.endswith(row['alias'])
                                         or name.endswith(t)), None)
        if not title:
            problems.append(f'HoYoWiki {name} 在米游社图鉴里找不到')
            continue
        joined.add(title)
        if element != mys[title]['element']:
            problems.append(f'{title} 的属性：HoYoWiki {element}，米游社 {mys[title]["element"]}')
        agents[title] = dict(wiki=[name, english.get(entry_id, '')], ability=ability, condition=trigger, parry=parry)
        if not trigger:
            problems.append(f'{name} 的额外能力没有「{TRIGGER}」句：{ability or "没有额外能力"}')
    for title in mys.keys() - joined:
        agents[title] = dict(wiki=[], ability='', condition='', parry=None)
    table = {}
    by_title = {}
    for host, facts in hosts.items():
        title = HOST_WIKI.get(host) or mys_title(host)
        if not title:
            problems.append(f'一条龙的 {host} 在米游社图鉴里找不到')
            continue
        by_title[title] = (host, facts)
    # The attribute an attribute variant counts as, by OneDragon's AgentEnum (雅: wiki 烈霜, host ICE). Where the
    # host differs from a plain attribute both wikis give, the wikis are kept.
    variants = {}
    plain = {facts['element'] for facts in hosts.values()}
    for title, row in mys.items():
        host, facts = by_title.get(title, (None, None))
        if not facts or facts['element'] == row['element']:
            continue
        if row['element'] in plain:
            notes.append(f'{title} 的属性：一条龙 {facts["element"]}，米游社 {row["element"]}（按米游社）')
        elif variants.get(row['element'], facts['element']) != facts['element']:
            problems.append(f'{row["element"]} 在一条龙里算 {variants[row["element"]]} 也算 {facts["element"]}')
        else:
            variants[row['element']] = facts['element']
    for title, row in mys.items():
        host, facts = by_title.get(title, (None, None))
        info = agents[title]
        element = variants.get(row['element'], row['element'])
        if facts and facts['type'] != row['profession']:
            notes.append(f'{title} 的特性：一条龙 {facts["type"]}，米游社 {row["profession"]}（按米游社）')
        key = host or row['alias'] or title
        names = [key, title, row['alias'], *info['wiki'], *([facts['id']] if facts else [])]
        entry = dict(names=list(dict.fromkeys(name for name in names if name)), element=element,
                     profession=row['profession'], faction=row['faction'])
        if element != row['element']:
            entry['variant'] = row['element']
        if info['parry'] is not None:
            entry['parry'] = info['parry']
        if info['ability']:
            entry['ability'] = info['ability']
        if info['condition']:
            entry['condition'] = info['condition']
        if row['preview']:
            entry['preview'] = True
        if not all((element, row['profession'], row['faction'])):
            problems.append(f'{title} 的米游社图鉴缺属性、特性或阵营')
        table[key] = entry
    for host in hosts.keys() - {host for host, _ in by_title.values()}:
        problems.append(f'一条龙的 {host} 没有图鉴资料')
    return dict(updated=datetime.date.today().isoformat(),
                sources=dict(abilities='HoYoWiki zh-cn (wiki.hoyolab.com)', traits='米游社绳网情报站 (baike.mihoyo.com/zzz/wiki)',
                             names='OneDragon AgentEnum'),
                variants=dict(sorted(variants.items())), agents=dict(sorted(table.items()))), problems, notes


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--home', required=True, type=Path, help='一条龙安装目录')
    args = parser.parse_args()
    data, problems, notes = build(args.home.resolve())
    notes += [f'{key} 的触发条件读不懂，配队里会显示无法判断：{agent["condition"]}'
              for key, agent in data['agents'].items() if agent.get('condition') and parse_condition(agent['condition']) is None]
    for line in notes:
        print('·', line)
    for problem in problems:
        print('!', problem)
    if problems:
        raise SystemExit('有出入未核对，没有写入')
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(f'{OUT.relative_to(ROOT)}: {len(data["agents"])} 位代理人，'
          f'{sum("condition" in agent for agent in data["agents"].values())} 位有额外能力条件')


if __name__ == '__main__':
    main()
