"""The game's own data for the installed warehouse scanner (inventory_scan): its suit dictionary and its portraits.

The scanner reads a disc with two tables of its own: a suit dictionary (Chinese name -> English name, from a data
site it updates weekly, when it can) and round portraits of the agents (IconRoleCircle<n>.webp, no longer updated
upstream). Both fall behind the game. This module fills them from the one source of names in this plugin,
game_data (the Enka store), for the scanner OhMyZZZ drives, without writing anything of the scanner's:

  * the dictionary: prepare() gives the scanner's TranslationService an extended copy. A suit the dictionary lacks
    is added under the key game_data files it under; a suit whose Chinese name the store spells otherwise gets the
    store's name and keeps its English name (so its key does not change). Everything else stays as installed;
    without game data nothing changes.
  * the portraits: the scanner's own matcher (AgentIconMatcher.match_agent_icon) takes the best score with no
    threshold, so nothing is added to it. owner_templates(matcher) is what disc_owner.read_owner, which keeps its
    thresholds, compares a wearer badge with: the installed portraits, then a store portrait for each agent the
    installed set has none of. A store portrait is used only once it is verified: the store's copies of the first
    REFERENCES installed portraits must agree with the installed ones (so the store still serves the same art,
    crop and scale), and it must not be close to any other portrait. An agent without one stays unknown.

The interface:
    prepare(scanner)        the native InventoryScanApp once its screen areas are ensured; idempotent and cheap,
                            no network on the caller's thread (missing portraits are downloaded in the background
                            by game_data and taken up by a later call)
    translations(table)     the scanner dictionary `table` extended with the store's suits (the same object when
                            there is nothing to add)
    owner_templates(m)      the portraits read_owner compares with, for the scanner's matcher `m`
"""
import re
import weakref

from . import game_data

REFERENCES = 2       # installed portraits whose store copies show the store still serves the same pictures
AGREE = .95          # ...each store copy's colour likeness to the installed one at least (measured 2026-12-07: 47
AGREE_EDGES = .75    # of 49 at .997 / .96 or more; two whose art the game changed since at .86 / .59 and .95 / .80)
DISTINCT = .90       # a store portrait at least this like another portrait is not used (other agents: .75 at most)
INSTALLED = re.compile(r'IconRoleCircle([0-9]+)[.]webp', re.I)

_translations = weakref.WeakKeyDictionary()   # TranslationService -> (game data stamp, installed table, extended)
_owners = weakref.WeakKeyDictionary()         # AgentIconMatcher -> (token, Templates)


class Templates:
    """Round portraits to tell a wearer by: (the key the scanner files the agent under, or None; RGB image).
    One object per set, so a reader can cache what it computes from it by identity."""
    __slots__ = ('items', '__weakref__')

    def __init__(self, items):
        self.items = tuple(items)


def prepare(scanner):
    parser = scanner.drive_disk_scanner.parser
    _extend_dictionary(parser.translation_service)
    _extend_portraits(parser.icon_matcher)


def translations(table):
    equipment = table.get('equipment') if isinstance(table, dict) else None
    equipment = equipment if isinstance(equipment, dict) else {}
    added = {}
    for sid, key in game_data.spellings().items():
        name = game_data.set_name(sid)
        if not name:
            continue
        entry = equipment.get(str(sid))
        chinese = entry.get('CHS') if isinstance(entry, dict) else None
        if (chinese.get('name') if isinstance(chinese, dict) else chinese) == name:
            continue
        if isinstance(entry, dict):
            added[str(sid)] = dict(entry, CHS=dict(chinese, name=name) if isinstance(chinese, dict) else {'name': name})
        else:
            # The scanner turns the English name into a key by dropping spaces; the key has none.
            added[str(sid)] = {'EN': {'name': key}, 'CHS': {'name': name}}
    if not added:
        return table
    return dict(table if isinstance(table, dict) else {}, equipment=dict(equipment, **added))


def _extend_dictionary(service):
    stamp = game_data.updated()
    current = service.translation_dict
    seen = _translations.get(service)
    installed = seen[1] if seen and seen[2] is current else current
    if seen and seen[2] is current and seen[0] == stamp:
        return
    service.translation_dict = translations(installed)
    _translations[service] = (stamp, installed, service.translation_dict)


def _installed(matcher):
    """(circle, key, image) of every usable portrait the scanner ships, by its own icon -> agent table."""
    result = []
    for filename, image in matcher.icon_cache.items():
        match = INSTALLED.fullmatch(filename)
        if match and image is not None and image.ndim == 3 and image.shape[2] == 3:
            result.append(('IconRoleCircle' + match[1], matcher._find_agent_key_by_icon('IconRole' + match[1]), image))
    return result


def owner_templates(matcher):
    entry = _owners.get(matcher)
    if entry is None:
        entry = _owners[matcher] = (None, Templates((key, image) for _, key, image in _installed(matcher)))
    return entry[1]


def _number(circle):
    return int(circle[len('IconRoleCircle'):])


def _extend_portraits(matcher):
    store = game_data.avatars()
    if not store:
        owner_templates(matcher)
        return
    installed = _installed(matcher)
    circles = {circle for circle, _, _ in installed}
    keys = {key for _, key, _ in installed if key}
    references = sorted((a['circle'] for a in store.values() if a['circle'] in circles), key=_number)[:REFERENCES]
    characters = (matcher.translation_dict or {}).get('character') or {}
    wanted = {}
    for aid, agent in sorted(store.items(), key=lambda item: int(item[0])):
        known = characters.get(aid)
        key = known.get('code') if isinstance(known, dict) and known.get('code') else agent['en']
        if agent['circle'] not in circles and key not in keys:
            wanted.setdefault(agent['circle'], key)
    asked = references + list(wanted)
    if any(game_data.portrait(circle) is None for circle in asked):
        game_data.fetch_portraits_later(asked)
    token = (game_data.updated(), tuple((circle, path.stat().st_mtime_ns, path.stat().st_size)
                                        for circle in asked if (path := game_data.portrait(circle))))
    entry = _owners.get(matcher)
    if entry is not None and entry[0] == token:
        return
    extras = verified(installed, references, wanted)
    _owners[matcher] = (token, Templates([(key, image) for _, key, image in installed] + extras))


def _load(circle):
    import cv2
    import numpy as np
    path = game_data.portrait(circle)
    if path is None:
        return None
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)   # as the scanner reads its webp files
    if image is None or image.shape[0] != image.shape[1] or image.shape[0] < 64:
        return None
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def verified(installed, references, wanted):
    """[(key, RGB image)] of the downloaded portraits `wanted` ({circle: key}) that read_owner may use. None at all
    unless every reference circle is downloaded and agrees with the installed portrait of that circle."""
    from .disc_owner import descriptor
    shipped = {circle: image for circle, _, image in installed}
    if not references:
        return []
    for circle in references:
        image = _load(circle)
        if image is None:
            return []
        (colour, edges), (colour_shipped, edges_shipped) = descriptor(image), descriptor(shipped[circle])
        if float(colour @ colour_shipped) < AGREE or float(edges @ edges_shipped) < AGREE_EDGES:
            return []
    candidates = [(key, image) for circle, key in wanted.items() if (image := _load(circle)) is not None]
    colours = [descriptor(image)[0] for image in shipped.values()] + [descriptor(image)[0] for _, image in candidates]
    result = []
    for index, (key, image) in enumerate(candidates):
        mine = colours[len(shipped) + index]
        if all(float(mine @ other) < DISTINCT for position, other in enumerate(colours) if position != len(shipped) + index):
            result.append((key, image))
    return result
