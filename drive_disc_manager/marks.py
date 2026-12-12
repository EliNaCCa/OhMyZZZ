"""Current game marks win over both batch history and automatic keep suggestions.

markers.json files each disc's marker under the disc's fingerprint. An older reader spelled the suit another way
(the Chinese title, the English name without punctuation), so a disc's marker can sit under any of its keys
(store.pin_keys), and a marker that names the disc's export UID is that disc's under any key.

Two physical discs can share a panel. When the fingerprint already holds another export UID's marker (a lookalike
still in the warehouse, or one that has left it), the disc's own marker goes under `<fingerprint>@<its UID>`
(twin_key), so neither receipt overwrites the other.
"""

# States that keep a disc or hold a game operation for reconciliation; a disagreement never drops them.
PROTECTIONS = ('manual-keep', 'manual-unlock', 'pending', 'released')


def twin_key(fp, uid):
    """The key of export UID `uid`'s marker while another UID's marker holds the fingerprint `fp`."""
    return f'{fp}@{uid}'


def marker_fp(key):
    """The fingerprint a markers.json key files its marker under."""
    return key.partition('@')[0]


def filed_key(history, fp, uid):
    """The key export UID `uid`'s marker at fingerprint `fp` is filed under, or goes under when written."""
    if uid and (twin_key(fp, uid) in history or history.get(fp, {}).get('uid') not in (None, uid)):
        return twin_key(fp, uid)
    return fp


def remap_uids(history, mapping):
    """Rename local export UIDs to the game's own, keeping each twin key named after its marker's UID."""
    renamed = {}
    for key, entry in history.items():
        if entry.get('uid') in mapping:
            if key != marker_fp(key):
                key = twin_key(marker_fp(key), mapping[entry['uid']])
            entry = dict(entry, uid=mapping[entry['uid']], ocrOrigin=entry['uid'])
        if key in renamed:
            raise ValueError('本地编号换成实物编号后，同盘面标记回执重名，请复核')
        renamed[key] = entry
    return renamed


def uid_index(history):
    """{export UID: the keys of the markers that name it}."""
    index = {}
    for key, entry in history.items():
        if entry.get('uid'):
            index.setdefault(entry['uid'], []).append(key)
    return index


def marker_record(history, keys, uid, index=None):
    """(the keys one disc's marker is filed under, the marker).

    `keys` are the disc's own (its fingerprint, then the spellings an older reader filed it under when no other
    disc shares its identity). A marker naming another export UID is another disc's. One record, or records that
    agree on state and UID, is the marker (the newest; a spare lock only from a single record). Records that
    disagree keep every protection they hold, authorize nothing automatic and list their states in `conflict`.
    """
    if uid:
        keys = (*keys, *(uid_index(history) if index is None else index).get(uid, ()))
    held = [key for key in dict.fromkeys(keys) if key in history
            and not (uid and history[key].get('uid') and history[key]['uid'] != uid)]
    if len(held) <= 1:
        return held, history[held[0]] if held else {}
    entries = [history[key] for key in held]
    states = {entry.get('state') for entry in entries}
    if len(states) == 1 and len({entry['uid'] for entry in entries if entry.get('uid')}) <= 1:
        newest = max(entries, key=lambda entry: entry.get('time', 0))
        return held, {k: v for k, v in newest.items() if k != 'spareLock'}
    conflict = sorted(states, key=str)
    return held, dict(state=next((s for s in PROTECTIONS if s in states), 'conflict'), conflict=conflict)


def marker_for(history, keys, uid, index=None):
    return marker_record(history, keys, uid, index)[1]


def refile(history, held, fp, entry):
    """Write one disc's marker under its fingerprint, retiring the records it replaces.

    Another export UID's marker under the fingerprint stays; this one then goes under its twin key. Returns the key.
    """
    for key in held:
        history.pop(key, None)
    key = filed_key(history, fp, entry.get('uid'))
    history[key] = entry
    return key


def owns_spare(entry, values, *, uid=None):
    receipt = entry.get('spareLock') if isinstance(entry, dict) else None
    return bool(values and isinstance(receipt, dict) and entry.get('state') == 'locked' and
                (uid is None or entry.get('uid') == uid) and
                receipt.get('values') == values and receipt.get('origin') == 'verified-spare-lock-v1')


def scanned_identities(discs, names):
    from collections import Counter
    from .store import equipment_key, equipment_keys, fingerprint
    reverse = equipment_keys(names)
    keys = {raw:equipment_key(raw, names, reverse) for raw in {d['setKey'] for d in discs}}
    identities = Counter(fingerprint(dict(d, setKey=keys[d['setKey']])) for d in discs)
    counts = {fingerprint(d):identities[fingerprint(dict(d, setKey=keys[d['setKey']]))] for d in discs}
    return keys, counts


def identity_keys(discs, names):
    """({fingerprint: the keys its pins and marker may be filed under}, {fingerprint: discs sharing its identity})."""
    from .store import equipment_keys, fingerprint, pin_keys
    reverse = equipment_keys(names)
    _, counts = scanned_identities(discs, names)
    keyed = {}
    for disc in discs:
        fp = fingerprint(disc)
        keyed[fp] = pin_keys(disc, names, reverse, fp, unique=counts[fp] == 1)
    return keyed, counts


def mark_action(live_state, previous, wants_trash):
    if live_state == 'marked':
        return 'already-discarded'
    if live_state != 'unmarked':
        return 'unknown'
    if previous in ('marked','already-discarded','manual-keep'):
        return 'manual-keep'
    return 'mark' if wants_trash else 'keep'


def reconcile_scan(root, inventory, names=None, *, verified_uids=None):
    from .store import digest, fingerprint, inventory as validate_inventory, read, save, roll_base
    from .stat_reading import checked_values
    import time
    history = read(root/'markers.json', {})
    keyed, counts = identity_keys(inventory['discs'], names or {})
    index = uid_index(history)
    present = {key for keys in keyed.values() for key in keys}
    owned = {key for fp, keys in keyed.items() if counts[fp] == 1 for key in keys}
    # A twin key names its disc's export UID: it is present with that UID and owned where that disc is unique.
    for disc in inventory['discs']:
        uid = disc.get('exportUid')
        if uid:
            fp = fingerprint(disc)
            present.add(twin_key(fp, uid))
            if counts[fp] == 1:
                owned.add(twin_key(fp, uid))
    base = roll_base(inventory)
    now = time.time()
    # A later lookalike cannot inherit an absent or ambiguous disc's automatic lock.
    absent = []
    for key, entry in history.items():
        if 'spareLock' in entry and key not in owned:
            entry.pop('spareLock')
        if key not in present and entry.get('state') in ('pending', 'released') and entry.get('values'):
            absent.append(entry)
    if absent:
        # A set name no reader spelling resolves can still change the fingerprint. Even a
        # different set with the same numeric stats is enough to defer this absence inference.
        discs, _ = validate_inventory(inventory)
        measured = [checked_values(d, base) for d in discs]
        if all(measured):
            signatures = {digest(values) for values in measured}
            for entry in absent:
                if digest(entry['values']) not in signatures:
                    entry.update(previousState=entry['state'], state='absent-after-rescan', observedAt=now)
    for disc in inventory['discs']:
        if verified_uids is not None and disc.get('exportUid') not in verified_uids:
            continue
        fp = fingerprint(disc)
        live = disc.get('markState', 'unknown')
        uid = disc.get('exportUid')
        held, entry = marker_record(history, keyed[fp], uid, index)
        if 'conflict' in entry:
            continue  # Spellings disagree: each record keeps its protection until the player reviews the disc.
        identity = {'uid':uid} if uid else {}
        lock = disc.get('lockState')
        clear_controls = (lock in ('locked','unlocked') and disc.get('lock') is (lock == 'locked')
                          and live in ('marked','unmarked') and disc.get('trash') is (live == 'marked'))
        if 'spareLock' in entry:
            same = owns_spare(entry, checked_values(disc, base))
            if not (same and clear_controls and lock == 'locked' and live == 'unmarked'):
                entry.pop('spareLock')
                if same and clear_controls and live == 'unmarked' and lock == 'unlocked':
                    entry.update(state='manual-unlock', time=now, values=checked_values(disc, base))
        if counts[fp] != 1 or live == 'unknown':
            continue
        previous = entry.get('state')
        if previous in ('pending', 'released'):
            values = checked_values(disc, base)
            if not (values and clear_controls):
                continue
            if entry.get('values') != values:
                # Old pending records lack numeric evidence. Retire to protection only.
                if 'values' in entry or previous == 'released':
                    continue
                recovered = 'manual-unlock'
            elif previous == 'released' or entry.get('intended') in ('release', 'lock'):
                recovered = 'manual-unlock'
            elif entry.get('intended') == 'mark':
                recovered = 'manual-keep'
            elif entry.get('intended') == 'unmark':
                # This is our reversible restore, not a player's standing undo-discard exception.
                recovered = 'restored'
            else:
                continue
            state = 'already-discarded' if live == 'marked' else recovered
            refile(history, held, fp, dict(state=state, time=now, values=values, **identity))
            continue
        action = mark_action(live, previous, False)
        if action in ('already-discarded','manual-keep') and action != previous:
            entry = dict(state=action, time=now, **identity)
            held = [refile(history, held, fp, entry)]
        if action == 'manual-keep' and clear_controls and not entry.get('values'):
            values = checked_values(disc, base)
            if values:
                refile(history, held, fp, dict(entry, values=values))
    save(root/'markers.json', history)
    return {marker_fp(key) for key, entry in history.items() if entry['state']=='manual-keep'}


def clear_manual_exception(root, row, inventory_digest, names):
    from .maintenance import exclusive
    from .stat_reading import checked_values
    from .store import digest, fingerprint, read, roll_base, save
    with exclusive(root.parent/'_maintenance'):
        snapshot = read(root/'inventory.json')
        history = read(root/'markers.json', {})
        fp = row['fp']
        keyed, counts = identity_keys(snapshot['discs'], names)
        if digest(snapshot) != inventory_digest or counts.get(fp) != 1:
            raise ValueError('库存已变化或有重复盘，请重新计算')
        disc = next(d for d in snapshot['discs'] if fingerprint(d) == fp)
        values = checked_values(disc, roll_base(snapshot))
        expected = 'manual-unlock' if row.get('manualUnlock') else 'manual-keep' if row.get('manualKeep') else None
        held, _ = marker_record(history, keyed[fp], row.get('exportUid'))
        # Clear the protection the player chose, with the plain records beside it. Another
        # protection filed under another spelling stays until it is cleared in turn.
        cleared = [key for key in held if history[key].get('state') == expected or history[key].get('state') not in PROTECTIONS]
        if (not expected or not values or values != row.get('observedValues')
                or disc.get('markState') != 'unmarked' or disc.get('trash') is not False
                or not any(history[key].get('state') == expected for key in cleared)
                or any(history[key].get('values') != values for key in cleared if history[key].get('state') == expected)):
            raise ValueError('当前盘与手动保护记录不一致，请重新扫描')
        for key in cleared:
            del history[key]
        save(root/'markers.json', history)
