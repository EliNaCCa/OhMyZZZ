"""Pure position bookkeeping for an acquisition-order warehouse pass. Nothing here touches the game."""
from collections import defaultdict

from .store import fingerprint
from .warehouse_seats import screen_start


class Positions:
    """One pass's readings and their inverse index. A reread replaces just one vote."""
    def __init__(self, seed):
        self.rows = dict(seed)
        self.where = defaultdict(set)
        for rank, disc in self.rows.items():
            self.where[fingerprint(disc)].add(rank)

    def put(self, rank, disc):
        if rank in self.rows:
            self.where[fingerprint(self.rows[rank])].remove(rank)
        self.rows[rank] = disc
        self.where[fingerprint(disc)].add(rank)

    def locate(self, seen):
        first = screen_start(((offset, fingerprint(d)) for offset, d in seen.items()), self.where)
        return None if first is None else first - 1


def locate(seen, known):
    """Where the screen starts, judged only by discs on it whose warehouse position is already known.

    seen:  {screen offset: disc reading} for the discs read on this screen, offset counted from 0.
    known: {position: disc reading} for every disc whose position is established, counted from 1 at the newest.
    The screen's first cell is position start + 1. A disc known at position q seen at offset o therefore
    votes for a start of q - o - 1. Returns the start, or None when nothing on screen is known yet or two
    starts are equally supported.
    """
    return Positions(known).locate(seen)


def wanted(start, offsets, holes, total):
    """Screen offsets, in the given order, whose disc is a hole still to read."""
    return [offset for offset in offsets if 1 <= start + offset + 1 <= total and start + offset + 1 in holes]
