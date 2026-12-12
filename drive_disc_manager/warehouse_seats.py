"""Where a disc sits in the acquisition-order warehouse, and how to get to it without walking the whole list.
Pure bookkeeping: nothing here touches the game.

Measured on a live CN client (2026-11-28, a whole-warehouse pass of 1318 discs): one scroll step moves the list
27 discs (three rows of nine), 47 steps in a row without one exception; a screen shows 4 rows x 9 columns = 36
seats, so consecutive screens overlap by one row of 9. Screen s (counted from 0 at the top of the list) shows
positions 1 + 27*s .. 36 + 27*s.

That stops at the end of the list: the last step before the end moves only as far as the list goes (18 discs for
1318), and after it the list does not move at all. So a scroll COUNT is never proof of where the list is. The
arithmetic says where to look; where the list really is comes from discs read on the screen and matched against
the inventory (screen_start), before anything is clicked for real.
"""
STEP = 27
COLUMNS = 9
ROWS = 4
SCREEN = COLUMNS * ROWS               # 36 seats on a screen
OVERLAP = SCREEN - STEP               # 9: the last row of a screen is the first row of the next


def first_of(screen):
    """Position (1 = newest) of the top-left seat of `screen`, as if every step moved a full 27."""
    return 1 + STEP * screen


def last_screen(total):
    """The last screen that can be scrolled to for a warehouse of `total` discs."""
    return max((total - 1) // STEP, 0)


def seat(position, screen):
    """The cell (row * 9 + column) of the disc at `position` on `screen`, or None when that screen does not
    show it. Near the end of the list this is where to look, not a promise: see the module docstring."""
    cell = position - first_of(screen)
    return cell if 0 <= cell < SCREEN else None


def screens(positions, total):
    """The screens that can show any disc at one of `positions` (1 = newest), far end first.

    Far end first: marking does not move discs, but if the plan leads to dismantling, seats behind a dismantled
    disc move up. Working back towards the top keeps every seat not yet visited where it was.
    """
    wanted = set()
    for p in positions:
        if not 1 <= p <= total:
            continue
        for screen in ((p - 1) // STEP, (p - 1 - OVERLAP) // STEP):
            if 0 <= screen <= last_screen(total):
                wanted.add(screen)
    return sorted(wanted, reverse=True)


def shown(screen, positions, total):
    """Which of `positions` `screen` shows, as [(position, cell)], top-left first."""
    return [(p, seat(p, screen)) for p in sorted(positions) if 1 <= p <= total and seat(p, screen) is not None]


def place_of(discs):
    """{game UID: place}: 1 is the newest disc of a network inventory, by game UID."""
    return {disc['id']: place for place, disc in enumerate(sorted(discs, key=lambda d: int(d['id']), reverse=True), 1)}


def lines_of(discs, names, reverse):
    """{stat line: [place, ...]} for the same inventory. A disc read on a screen is looked up by what was read."""
    from collections import defaultdict
    from .inventory_comparison import attribute_key
    where = defaultdict(list)
    for place, disc in enumerate(sorted(discs, key=lambda d: int(d['id']), reverse=True), 1):
        where[attribute_key(disc, 1, names, reverse)].append(place)
    return where


def screen_start(readings, where):
    """The first position shown by a screen, judged only by discs read on it. None when they do not settle it.

    readings: [(cell, stat line)] for discs read on the screen, cell = row * 9 + column.
    where:    lines_of(discs) for the inventory the warehouse holds.
    A disc at place p seen at cell c puts the screen's first position at p - c. Discs sharing a stat line vote
    once each; two different starts with equal support leave the screen unnamed rather than guessed.
    """
    from collections import Counter
    votes = Counter()
    for cell, line in readings:
        for place in where.get(line, ()):
            if place - cell >= 1:
                votes[place - cell] += 1
    if not votes:
        return None
    best = votes.most_common(2)
    return best[0][0] if len(best) == 1 or best[0][1] > best[1][1] else None


def uid_at(place, discs):
    """The game UID of the disc at `place` (1 = newest) in a network inventory."""
    return sorted(discs, key=lambda d: int(d['id']), reverse=True)[place - 1]['id']
