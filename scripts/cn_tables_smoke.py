"""The tables of the game's wire format: three places, which one wins, and the download from the plugin's repository.

No network and no account: the plugin's fetch is replaced by one that answers from a string. What must hold:

  1. shipped, then downloaded, then the player's own file: each replaces the versions it names, the last wins
  2. a download never touches the player's own file, and never adds a version the repository does not hold
  3. a table that arrives (downloaded or put by hand) is read at once, without anything being restarted
  4. a download that is not a schema file, or has a broken table, is refused whole: the tables on disk stay as they
     were and the file on disk is not replaced
  5. with nothing downloaded and nothing put by hand, the shipped tables are read exactly as before

    python scripts/cn_tables_smoke.py <repo>
"""
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
repo = Path(sys.argv[1])
sys.path.insert(0, str(repo))
from drive_disc_manager import cn_live, cn_wire, subscriptions

shipped = json.loads(cn_wire.SHIPPED.read_text('utf-8'))
KNOWN = sorted(shipped['schemas'])
assert KNOWN == ['3.3', '3.4'], KNOWN


def document(schemas):
    return json.dumps(dict(shipped, schemas=schemas), ensure_ascii=False, indent=2)


def check(name, condition, detail=''):
    if not condition:
        raise AssertionError(f'{name} {detail}')
    print(f'PASS {name}')


with tempfile.TemporaryDirectory() as tmp:
    account = Path(tmp)/'plugin_data'/'drive_disc_manager'/'1'
    account.mkdir(parents=True)
    reader = account.parent/'_reader'
    cn_wire.SHIPPED = Path(tmp)/'shipped.json'
    cn_wire.SHIPPED.write_text(document({'3.3': shipped['schemas']['3.3']}), encoding='utf-8')   # released before 3.4

    # 5. nothing downloaded, nothing put by hand: the shipped tables, exactly as the file holds them
    cn_live._loaded.clear()
    loaded = cn_wire.load_schemas()
    check('5 only the shipped tables are read', cn_live.load_tables(account) == ['3.3'])
    check('5 read exactly as the file holds them', loaded['3.3'] == cn_wire.SCHEMAS['3.3'])
    check('5 a version that was not shipped is unknown', '3.4' not in cn_wire.SCHEMAS)

    # 1. a download brings the version the plugin was released without
    answers = []


    def fake_fetch(url):
        answers.append(url)
        return document(shipped['schemas'])


    real_fetch = subscriptions.fetch
    subscriptions.fetch = fake_fetch
    try:
        held = cn_live.sync_tables(account)
    finally:
        subscriptions.fetch = real_fetch
    check('1 the download reads the plugin\'s own repository file', answers == [cn_wire.SCHEMA_URL])
    check('1 it reports the versions it holds', held == KNOWN, held)
    check('1 it lands in its own file beside the player\'s', (reader/cn_wire.DOWNLOADED).is_file() and not (reader/cn_wire.SCHEMA_FILE).exists())
    # 3. read at once
    check('3 the downloaded table is read without restarting anything', cn_live.load_tables(account) == KNOWN)
    want = json.loads(document(shipped['schemas']))['schemas']['3.4']
    got = cn_wire.SCHEMAS['3.4']
    # the file writes the command as "0x0538" and the loader turns it into the number
    check('3 read exactly as downloaded', got['x'] == want['x'] and got['f'] == want['f'] and got['cmd']['inventory'] == 0x0538,
          f'got {got} want {want}')

    # 2. the player's own file wins over the download, and is never touched by one
    edited = json.loads(json.dumps(shipped['schemas']))
    edited['3.4']['x']['uid'] = 4242                              # a correction of the player's own
    edited['9.9'] = dict(edited['3.4'], name='CNPRODWin9.9.0')    # a version the repository does not hold
    (reader/cn_wire.SCHEMA_FILE).write_text(document(edited), encoding='utf-8')
    check('3 a table put by hand is read at once', cn_live.load_tables(account) == ['3.3', '3.4', '9.9'])
    check('1 the player\'s file wins over the download for a version both name', cn_wire.SCHEMAS['3.4']['x']['uid'] == 4242)
    subscriptions.fetch = fake_fetch
    try:
        cn_live.sync_tables(account)
    finally:
        subscriptions.fetch = real_fetch
    check('2 a download leaves the player\'s own file as it was', json.loads((reader/cn_wire.SCHEMA_FILE).read_text('utf-8'))['schemas'] == edited)
    check('2 the player\'s correction still wins after a download', cn_live.load_tables(account) and cn_wire.SCHEMAS['3.4']['x']['uid'] == 4242)
    check('2 a download does not drop a version only the player has', '9.9' in cn_wire.SCHEMAS)
    (reader/cn_wire.SCHEMA_FILE).unlink()
    check('3 removing the player\'s file is seen at once too', cn_live.load_tables(account) == KNOWN and cn_wire.SCHEMAS['3.4']['x']['uid'] == shipped['schemas']['3.4']['x']['uid'])

    # 4. a bad download is refused whole
    good = (reader/cn_wire.DOWNLOADED).read_text('utf-8')
    for label, text in (('not a schema file', '{"format": "something else"}'),
                        ('not JSON at all', '<html>503</html>'),
                        ('a table with an entry missing', document({'3.3': shipped['schemas']['3.3'], '3.5': dict(shipped['schemas']['3.4'], x={'uid': 1})}))):
        subscriptions.fetch = lambda url, text=text: text
        try:
            cn_live.sync_tables(account)
            raised = ''
        except ValueError as exc:
            raised = str(exc)
        finally:
            subscriptions.fetch = real_fetch
        check(f'4 refused: {label}', bool(raised) and cn_wire.DOWNLOADED in raised, raised)
        check(f'4 the tables on disk stay as they were: {label}', (reader/cn_wire.DOWNLOADED).read_text('utf-8') == good and not list(reader.glob('*.part')))
    check('4 the tables still read after refused downloads', cn_live.load_tables(account) == KNOWN)

print('PASS tables')
