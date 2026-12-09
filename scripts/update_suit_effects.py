"""Refresh the shipped Chinese two- and four-piece drive-disc effect catalog.

Run with OneDragon's own Python from the repository root:
    python scripts/update_suit_effects.py

Effects and native set icons come from the official HoYoWiki zh-cn drive-disc
pages, through the same endpoints as update_agent_traits.py. Stable suit keys
and official names come from the Enka store already used by game_data.py. The
command refuses to write a partial or ambiguous catalog. Icons are converted
to compact PNG files with Pillow.
"""
from concurrent.futures import ThreadPoolExecutor
import datetime
import html
import io
import json
from pathlib import Path
import re
import sys
import urllib.request

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from drive_disc_manager import game_data  # noqa: E402
from drive_disc_manager import maintenance  # noqa: E402

OUT = ROOT/'drive_disc_manager'/'assets'/'suit_effects.json'
ICON_DIR = OUT.parent/'suit_icons'
ICON_SIZE = 96
HOYOWIKI_LIST = 'https://sg-wiki-api.hoyolab.com/hoyowiki/zzz/wapi/get_entry_page_list'
HOYOWIKI_PAGE = 'https://sg-wiki-api-static.hoyolab.com/hoyowiki/zzz/wapi/entry_page?entry_page_id='
HOYOWIKI_CATALOG = 'https://wiki.hoyolab.com/pc/zzz/aggregate/12?lang=zh-cn'
MENU_ID = '12'
PAGE_SIZE = 30


def fetch(url, *, body=None):
    headers = {'User-Agent': 'Mozilla/5.0', 'x-rpc-language': 'zh-cn', 'x-rpc-wiki_app': 'zzz',
               'Referer': 'https://wiki.hoyolab.com/', 'Content-Type': 'application/json'}
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=30) as response:
        document = json.loads(response.read())
    if document.get('retcode') != 0:
        raise RuntimeError(f'{url}: {document.get("message")}')
    return document['data']


def entries():
    result, page = [], 1
    while True:
        batch = fetch(HOYOWIKI_LIST, body={'filters': [], 'menu_id': MENU_ID, 'page_num': page,
                                           'page_size': PAGE_SIZE, 'use_es': True})['list']
        result += batch
        if len(batch) < PAGE_SIZE:
            return result
        page += 1


def plain(fragment):
    """Effect text without the wiki's formatting tags, retaining intentional line breaks."""
    fragment = re.sub(r'<(?:br|/p|/li)\b[^>]*>', '\n', fragment or '', flags=re.I)
    fragment = html.unescape(re.sub(r'<[^>]+>', '', fragment)).replace('\\n', '\n')
    return '\n'.join(' '.join(line.split()) for line in fragment.splitlines() if line.strip())


def effect_page(entry):
    page = fetch(HOYOWIKI_PAGE + entry['entry_page_id'])['page']
    basic = {}
    for module in page['modules']:
        for component in module['components']:
            component_id, raw = component['component_id'], component['data']
            if not raw:
                continue
            data = json.loads(raw)
            if component_id == 'reliquary_set_effect':
                two, four = plain(data.get('two_set_effect')), plain(data.get('four_set_effect'))
                if not two or not four:
                    raise ValueError(f'{page["name"]} 的两件套或四件套效果为空')
                return page['name'].strip(), two, four, page['icon_url']
            if component_id == 'baseInfo':
                # New pages put the same official text in baseInfo and leave the older effect component empty.
                for row in data.get('list', ()):
                    key = row.get('key', '').replace('：', '').strip()
                    if key in ('2件套', '4件套') and row.get('value'):
                        basic[key] = plain(row['value'][0])
    if all(basic.get(key) for key in ('2件套', '4件套')):
        return page['name'].strip(), basic['2件套'], basic['4件套'], page['icon_url']
    raise ValueError(f'{page["name"]} 没有完整的两件套和四件套效果')


def build():
    documents = {name: json.loads(maintenance.fetch(game_data.STORE + name, game_data.LIMIT).decode('utf-8-sig'))
                 for name in game_data.FILES}
    names = game_data.build(documents['equipments.json'], documents['property.json'],
                            documents['avatars.json'], documents['locs.json'])
    by_name = {}
    for sid, name in names['suits'].items():
        folded = ''.join(name.split())
        if folded in by_name:
            raise ValueError(f'游戏数据的套装中文名重复：{name}')
        by_name[folded] = names['suits_en'][sid], name

    with ThreadPoolExecutor(8) as pool:
        pages = list(pool.map(effect_page, entries()))
    suits, used = {}, set()
    for name, two, four, icon_url in pages:
        match = by_name.get(''.join(name.split()))
        if match is None:
            raise ValueError(f'HoYoWiki 的 {name} 在游戏数据里找不到')
        key, official_name = match
        if key in used:
            raise ValueError(f'HoYoWiki 的套装重复：{name}')
        used.add(key)
        suits[key] = dict(name=official_name, two=two, four=four, icon_url=icon_url)
    expected = {key for sid, key in names['suits_en'].items() if sid in names['suits']}
    if used != expected:
        raise ValueError('套装目录不完整：缺 ' + '、'.join(sorted(expected - used))
                         + '；多 ' + '、'.join(sorted(used - expected)))
    order = {key: int(sid) for sid, key in names['suits_en'].items()}
    return dict(updated=datetime.date.today().isoformat(),
                source='HoYoWiki zh-cn 官方驱动盘图鉴',
                source_url=HOYOWIKI_CATALOG,
                key_source=game_data.STORE,
                suits={key: suits[key] for key in sorted(suits, key=order.__getitem__)})


def icon_png(item):
    key, url = item
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0',
                                                   'Referer': 'https://wiki.hoyolab.com/'})
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read()
    with Image.open(io.BytesIO(raw)) as source:
        source.seek(0)  # HoYoWiki serves some native set icons as short animated GIFs.
        image = source.convert('RGBA')
    if not image.getbbox():
        raise ValueError(f'{key} 的套装图标为空')
    image.thumbnail((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
    image = image.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
    output = io.BytesIO()
    image.save(output, format='PNG', optimize=True)
    return key, output.getvalue()


def main():
    data = build()
    with ThreadPoolExecutor(8) as pool:
        icons = dict(pool.map(icon_png, ((key, entry['icon_url']) for key, entry in data['suits'].items())))
    ICON_DIR.mkdir(exist_ok=True)
    for path in ICON_DIR.glob('*.png'):
        if path.stem not in icons:
            path.unlink()
    for key, png in icons.items():
        (ICON_DIR/f'{key}.png').write_bytes(png)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(f'{OUT.relative_to(ROOT)}: {len(data["suits"])} 套，均含官方中文两件套和四件套效果')
    print(f'{ICON_DIR.relative_to(ROOT)}: {len(icons)} 个原生套装图标，最大 {ICON_SIZE}px')


if __name__ == '__main__':
    main()
