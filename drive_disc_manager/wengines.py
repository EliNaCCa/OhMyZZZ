"""Resolve selectable W-Engines from the game catalog and the account's records."""


def _text(value):
    if isinstance(value, dict):
        value = value.get('name')
    return value.strip() if isinstance(value, str) and value.strip() else ''


def _fold(value):
    return ''.join(char for char in value.casefold() if char.isalnum())


def _add_alias(aliases, alias, key):
    alias = _fold(alias)
    if not alias:
        return
    previous = aliases.get(alias)
    if previous is None and alias in aliases:
        return
    if previous is not None and previous != key:
        aliases[alias] = None
    else:
        aliases[alias] = key


def _catalog(wiki):
    """Return canonical keys, display names and unambiguous aliases."""
    names, aliases = {}, {}
    for uid, row in (wiki.get('weapon', {}) if isinstance(wiki, dict) else {}).items():
        if not isinstance(row, dict):
            continue
        english, chinese = _text(row.get('EN')), _text(row.get('CHS'))
        key = _text(row.get('code')) or english or str(uid)
        if not key:
            continue
        names.setdefault(key, chinese or english or key)
        for alias in (key, english, chinese, str(uid)):
            _add_alias(aliases, alias, key)
    return names, aliases


def _record_names(row, *, roster=False):
    """Possible type names/ids in one inventory or roster record.

    An inventory W-Engine's `id` identifies its physical copy, not its type, so
    it is deliberately not an alias for the game catalog's template id.
    """
    if not isinstance(row, dict):
        return ()
    if roster:
        row = row.get('weapon') if isinstance(row.get('weapon'), dict) else {}
    return tuple(value for value in (
        _text(row.get('key')), _text(row.get('name')), _text(row.get('EN')), _text(row.get('CHS')),
        str(row['weaponId']) if type(row.get('weaponId')) is int else '',
        str(row['id']) if roster and type(row.get('id')) is int else '',
    ) if value)


def _resolve(value, aliases):
    value = _text(value)
    if not value:
        return ''
    key = aliases.get(_fold(value))
    return key or value


def engine_choices(item, wiki=None, inventory=None, roster=()):
    """Return `(options, selected)` for one member's current native lineup.

    Every option has a stable `key`, a display `name`, and only positive
    `owned`/`equipped` evidence. An unmarked engine is not asserted to be
    unowned: inventory and roster imports can be incomplete.
    """
    from .roster import agent_id

    names, aliases = _catalog(wiki or {})
    request = item.get('request') or {}
    actors = {agent_id(value) for value in (request.get('characterName'), item.get('agentKey'))
              if isinstance(value, str) and value}
    owned, equipped = set(), set()

    def observe(row, *, roster_row=False):
        values = _record_names(row, roster=roster_row)
        if not values:
            return
        resolved = [_resolve(value, aliases) for value in values]
        resolved = [value for value in resolved if value]
        if not resolved:
            return
        # Prefer one catalog match. Otherwise an imported key/name remains a
        # usable catalog entry instead of disappearing on a fresh machine.
        key = next((aliases.get(_fold(value)) for value in values if aliases.get(_fold(value))), resolved[0])
        owned.add(key)
        owner = row.get('name') if roster_row else row.get('location')
        if isinstance(owner, str) and owner and agent_id(owner) in actors:
            equipped.add(key)
        if key not in names:
            display = _text(row.get('name'))
            if roster_row and isinstance(row.get('weapon'), dict):
                display = _text(row['weapon'].get('name')) or display
            names[key] = display or key
        for value in values:
            _add_alias(aliases, value, key)

    for row in (inventory or {}).get('wengines', ()):
        observe(row)
    for row in roster or ():
        observe(row, roster_row=True)

    saved = item.get('teamWEngines')
    selected = sorted(equipped) if saved is None else (saved if isinstance(saved, list) else [])
    selected = [_resolve(value, aliases) for value in selected]
    for value in selected:
        if value:
            names.setdefault(value, value)
    selected_set = {value for value in selected if value}
    options = [dict(key=key, name=names[key], owned=key in owned, equipped=key in equipped)
               for key in names]
    options.sort(key=lambda option: (option['key'] not in selected_set, not option['owned'],
                                     option['name'].casefold(), option['key'].casefold()))
    return options, selected_set
