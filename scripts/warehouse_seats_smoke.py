"""Where a disc sits in the acquisition-order warehouse, and how the list is told where it is. No game needed.

The numbers are measured on a live CN client (whole-warehouse passes of 2026-11-28): a scroll step moves the list
27 discs, a screen shows 4 rows x 9 columns, and at the end of the list the last step moves only as far as the
list goes. The fixture here is built to those measurements with made-up discs, and shaped like the real pass:

  screens 0..47 begin at places 1, 28, 55, ... (27 apart)   screens 48 and 49 both begin at 1288 (the end)

The tests are about the rules, not about the account: a seat is where to look, and where the list really is
comes from the discs read on it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from drive_disc_manager import warehouse_seats as seats
from drive_disc_manager.inventory_comparison import attribute_key
from drive_disc_manager.store import equipment_keys

NAMES = {}
TOTAL = 1318
# The discs are made up, and every one of them reads apart from every other, so that a reading names exactly
# one place anywhere in the warehouse. That takes three things to vary: the set (26 real ones), the slot (1..6)
# and the level (0..14) make 26 x 6 x 15 = 2340 readings, more than the 1318 discs. The real warehouse is not
# like this (85 of its 1342 discs read like another disc): part 4 covers readings that are shared.
SETS = ['WoodpeckerElectro', 'PufferElectro', 'ShockstarDisco', 'FreedomBlues', 'HormonePunk', 'SoulRock', 'SwingJazz',
        'ChaosJazz', 'ProtoPunk', 'InfernoMetal', 'ChaoticMetal', 'ThunderMetal', 'PolarMetal', 'FangedMetal',
        'BranchBladeSong', 'AstralVoice', 'ShadowHarmony', "Phaethon'sMelody", 'YunkuiTales', 'KingoftheSummit',
        "Dawn'sBloom", 'MoonlightLullaby', 'BunnyinWonderland', 'NotesFromtheChained', 'WutheringSalon', 'TheSkyAblaze']
# A disc's place is by game UID, newest (largest UID) first, as in the game: the disc at place p gets the UID
# that puts it there.
def _disc(place):
    n = place - 1
    return dict(id=str(1000 + TOTAL + 1 - place), setKey=SETS[n % 26], slotKey=str(n // 26 % 6 + 1), rarity='S',
                level=n // (26 * 6) % 15, mainStatKey='hp', substats=[dict(key='atk_', upgrades=1), dict(key='def_', upgrades=1)])
DISCS = [_disc(place) for place in range(1, TOTAL + 1)]
PLACE = seats.place_of(DISCS)
LINES = seats.lines_of(DISCS, NAMES, equipment_keys(NAMES))
LINE = {place: attribute_key(d, 1, NAMES, equipment_keys(NAMES)) for place, d in enumerate(DISCS, 1)}
assert len(set(LINES)) == TOTAL, 'every disc of the fixture must read apart from every other'
assert PLACE == {d['id']: place for place, d in enumerate(DISCS, 1)}, 'the fixture must put each disc where it says'
# The list as the real pass showed it: the place shown in the top-left seat of each screen.
BEGIN = [(screen, min(1 + seats.STEP * screen, 1 + seats.STEP * (len(range(0, TOTAL, seats.STEP)) - 2))) for screen in range(50)]
BEGIN[48] = (48, 1288)
BEGIN[49] = (49, 1288)


def read_first_row(screen):
    """What reading the top row of a screen yields: (cell, what was read) for the discs shown there."""
    first = dict(BEGIN)[screen]
    return [(cell, LINE[first + cell]) for cell in range(seats.COLUMNS) if first + cell <= TOTAL]


# 1. The arithmetic.
assert [seats.first_of(s) for s in (0, 1, 8, 47)] == [1, 28, 217, 1270]
assert seats.last_screen(36) == 1 and seats.last_screen(37) == 1 and seats.last_screen(TOTAL) == 48
assert seats.seat(237, 8) == 20 and seats.seat(237, 9) is None
assert seats.seat(28, 0) == 27 and seats.seat(28, 1) == 0            # the overlapping row is on two screens
assert seats.seat(1, 0) == 0
# The arithmetic assumes every step moves a full 27. Near the end of the list it does not hold: it puts place
# 1318 in cell 21 of screen 48 and off screen 49, where the pass showed it in cell 30 of both. That is why a
# seat is where to look, and the list is told where it is by the discs read on it (part 3).
assert seats.seat(1318, 48) == 21 and seats.seat(1318, 49) is None
assert dict(BEGIN)[48] + 30 == 1318 and dict(BEGIN)[49] + 30 == 1318
print('PASS the arithmetic: a step is 27, a screen 36 with one row shared; place 237 is screen 8 cell 20; '
      'the end of the list is where it stops holding')

# 2. Which screens to visit for a set of targets, far end first.
assert seats.screens([237], TOTAL) == [8]
assert seats.screens([3, 2176], 3000) == [80, 0] or seats.screens([3, 2176], 3000) == [81, 80, 0]
plan = seats.screens([237, 238], TOTAL)
assert plan == [8] and seats.shown(8, [237, 238], TOTAL) == [(237, 20), (238, 21)]
assert seats.screens([28], TOTAL) == [1, 0]                          # on both: the last row of 0, the first of 1
assert seats.screens([], TOTAL) == [] and seats.screens([5000], TOTAL) == []
# The last disc is on screen 48, the end of the list. The pass recorded a "screen 49" too: one more scroll that
# did not move the list. It shows what 48 shows, so it is not a place to go.
assert seats.screens([1318], TOTAL) == [48]
print('PASS which screens to visit: targets grouped far end first, a disc in the shared row on both screens')

# 3. Where the list really is, judged by what was read: every screen of the pass, top row only.
for screen, first in BEGIN:
    got = seats.screen_start(read_first_row(screen), LINES)
    assert got == first, (screen, got, first)
print(f'PASS reading the top row names every one of the {len(BEGIN)} screens the pass recorded, the two at the end included')

# 4. One disc read is enough when its reading is unique; a disc whose reading is shared leaves the screen unnamed
#    rather than named wrongly, and a second reading settles it.
assert seats.screen_start([(0, LINE[217])], {}) is None                       # nothing known: nothing named
assert seats.screen_start([(0, LINE[217])], LINES) == 217                     # unique: named
twin = [dict(d) for d in DISCS[:40]]
for d in twin[5:]:
    d['substats'] = [dict(s) for s in twin[0]['substats']]
    d['level'], d['slotKey'], d['mainStatKey'] = twin[0]['level'], twin[0]['slotKey'], twin[0]['mainStatKey']
twins = seats.lines_of(twin, NAMES, equipment_keys(NAMES))
shared = attribute_key(twin[5], 1, NAMES, equipment_keys(NAMES))
assert seats.screen_start([(0, shared)], twins) is None                      # 35 discs read alike: not settled
where = dict(LINES)
where[shared] = [5, 20]
assert seats.screen_start([(2, shared)], where) is None                      # two candidates: open
# The disc next to it (cell 3) reads apart and is at place 21: that puts the screen's first place at 21 - 3 = 18,
# which is one of the two the shared reading allowed. Two votes to one: 18.
assert seats.screen_start([(2, shared), (3, LINE[21])], where) == 18
# A neighbour that agrees with neither candidate leaves three candidates tied, and the screen stays unnamed.
assert seats.screen_start([(2, shared), (3, LINE[22])], where) is None
assert seats.screen_start([(2, LINE[7])], where) == 5
print('PASS a shared reading leaves the screen open, never guessed; one more disc read settles it')

# 5. Places come from game UIDs, newest first, whatever order the inventory is in.
shuffled = list(reversed(DISCS))
assert seats.place_of(shuffled) == PLACE
newest, oldest = DISCS[0]['id'], DISCS[-1]['id']            # the fixture built place 1 first
assert seats.uid_at(1, shuffled) == newest and seats.uid_at(TOTAL, shuffled) == oldest and int(newest) > int(oldest)
print('PASS places are by game UID, newest first, whatever order the inventory is in')

print('PASS warehouse seats: arithmetic, screens to visit, where the list really is')
