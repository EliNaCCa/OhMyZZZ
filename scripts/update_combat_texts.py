"""Refresh drive_disc_manager/assets/combat_texts.json: the official text lineup_goals reads its panel thresholds from.

Run from the repository root:
    python scripts/update_combat_texts.py

Source, official: HoYoWiki (wiki.hoyolab.com), through the same endpoints as update_agent_traits.py.
  * every agent page: the core skill (核心被动 and 额外能力) text in zh-cn, the core skill's level table in zh-cn and
    in en-us (the zh-cn table of some agents lacks a row the en-us one has, e.g. 耀嘉音's attack ratio), and the six
    mindscape (意象影画) texts;
  * every W-Engine page: its effect text with the five refinement values, and the specialty it works for.
Agents are keyed as agent_traits.json keys them (team_core.canonical_agent), W-Engines by their zh-cn name with the
en-us name beside it. The file is written only when every agent page is joined to a key.
"""
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'scripts'))
from drive_disc_manager.team_core import canonical_agent  # noqa: E402
from update_agent_traits import HOYOWIKI_LIST, HOYOWIKI_PAGE, _plain  # noqa: E402
import update_agent_traits  # noqa: E402

OUT = ROOT/'drive_disc_manager'/'assets'/'combat_texts.json'
AGENT_MENU, WEAPON_MENU = '8', '11'
LANGUAGES = ('zh-cn', 'en-us')


def fetch(url, *, language='zh-cn', body=None):
    """The wiki's answer; a page the wiki times out on is asked again, at most three times in all."""
    for attempt in range(3):
        try:
            return update_agent_traits.fetch(url, language=language, body=body)
        except OSError:
            if attempt == 2:
                raise


def entries(menu, language):
    found, page = [], 1
    while True:
        batch = fetch(HOYOWIKI_LIST, language=language,
                      body={'filters': [], 'menu_id': menu, 'page_num': page, 'page_size': 30, 'use_es': True})['list']
        found += batch
        if len(batch) < 30:
            return found
        page += 1


def text(fragment):
    """Plain text of a wiki fragment: one line per paragraph or written line break."""
    fragment = re.sub(r'</p>\s*<p[^>]*>', '\n', fragment.replace('\\n', '\n'))
    return '\n'.join(line.strip() for line in _plain(fragment).split('\n') if line.strip())


def components(entry_id, language, wanted):
    page = fetch(HOYOWIKI_PAGE + entry_id, language=language)['page']
    return {component['component_id']: json.loads(component['data'])
            for module in page['modules'] for component in module['components']
            if component['component_id'] in wanted and component['data']}


def table(attributes):
    """{row name: [value per level]} of a wiki level table; the header row (the level names) is kept as ''."""
    return {_plain(row.get('key') or ''): [_plain(value) for value in row['values']] for row in attributes}


def agent_page(entry_id):
    pages = {language: components(entry_id, language, ('agent_talent', 'summaryList')) for language in LANGUAGES}
    found = {}
    for language, page in pages.items():
        for skill in (page.get('agent_talent') or {}).get('list', []):
            branches = skill.get('children') or []
            if not any(_plain(b['title']).startswith(('核心被动', 'Core Passive')) for b in branches):
                continue
            found['levels' if language == 'zh-cn' else 'levels_en'] = table(skill.get('attributes') or [])
            if language != 'zh-cn':
                continue
            for branch in branches:
                title = _plain(branch['title'])
                kind = 'core' if title.startswith('核心被动') else 'ability' if title.startswith('额外能力') else None
                if kind:
                    found[kind] = dict(title=title, text=text(branch['desc']))
    found['mindscapes'] = [dict(title=_plain(item.get('name', '')), text=text(item.get('desc', '')))
                           for item in (pages['zh-cn'].get('summaryList') or {}).get('list', [])]
    return found


def weapon_page(entry_id):
    page = components(entry_id, 'zh-cn', ('baseInfo', 'equipment_skill'))
    info = {row['key']: text(''.join(row.get('value') or [])) for row in (page.get('baseInfo') or {}).get('list', [])}
    skill = page.get('equipment_skill') or {}
    restriction = re.search(r'\[([^\]]+)\]', info.get('音擎效果', ''))
    return dict(title=_plain(skill.get('skill_name', '')), text=text(skill.get('skill_desc', '')),
                profession=restriction[1] if restriction else None)


def build():
    problems, notes = [], []
    zh = entries(AGENT_MENU, 'zh-cn')
    with ThreadPoolExecutor(4) as pool:
        pages = dict(zip([e['entry_page_id'] for e in zh], pool.map(agent_page, [e['entry_page_id'] for e in zh])))
    agents = {}
    for entry in zh:
        name = ' '.join(entry['name'].split())
        key = canonical_agent(name)
        if not key:
            problems.append(f'HoYoWiki {name} 在 agent_traits.json 里找不到')
            continue
        page = pages[entry['entry_page_id']]
        if 'core' not in page:
            notes.append(f'{name} 的页面还没有核心技文字，lineup_goals 会把它的门槛报为缺资料')
        agents[key] = dict(wiki=name, **page)
    weapons_zh = entries(WEAPON_MENU, 'zh-cn')
    english = {e['entry_page_id']: ' '.join(e['name'].split()) for e in entries(WEAPON_MENU, 'en-us')}
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(weapon_page, [e['entry_page_id'] for e in weapons_zh]))
    weapons = {}
    for entry, page in zip(weapons_zh, found):
        name = ' '.join(entry['name'].split())
        if not page['text']:
            notes.append(f'音擎 {name} 的页面还没有效果文字，未收录；lineup_goals 会把它报为缺资料')
            continue
        weapons[name] = dict(en=english.get(entry['entry_page_id'], ''), **page)
    return dict(updated=datetime.date.today().isoformat(), source='HoYoWiki zh-cn / en-us (wiki.hoyolab.com)',
                agents=dict(sorted(agents.items())), weapons=dict(sorted(weapons.items()))), problems, notes


def main():
    data, problems, notes = build()
    for note in notes:
        print('·', note)
    for problem in problems:
        print('!', problem)
    if problems:
        raise SystemExit('有出入未核对，没有写入')
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(f'{OUT.relative_to(ROOT)}: {len(data["agents"])} 位代理人，{len(data["weapons"])} 把音擎')


if __name__ == '__main__':
    main()
