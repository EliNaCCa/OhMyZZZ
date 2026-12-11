"""Offline replay of a replacement for a real interrupted round. Only the temporary account is writable."""
import sys
from contextlib import contextmanager
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

source, bundle = (Path(s).resolve() for s in sys.argv[1:])
home = source.parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(home/'src')]
from one_dragon.utils import os_utils
from drive_disc_manager import game_data
from drive_disc_manager.disc_order import trusted_ranks
from drive_disc_manager.round_revision import activate, load_manifest, prepare, reconcile_before_revision, restore_parent
from drive_disc_manager.incremental_marks import FILE
from drive_disc_manager.scanner_ocr.adapter import wiki_path
from drive_disc_manager.single_pass import run_ranked
from drive_disc_manager.store import config, fingerprint, read, save

os_utils.set_work_dir(str(home))
wiki = wiki_path()
manifest = load_manifest(bundle)
with TemporaryDirectory() as tmp:
    root = Path(tmp)/source.name
    for name, value in manifest['inputDigests'].items():
        if value and name != 'wiki':
            origin = source/name if name != 'gameData' else source.parent/'_reader'/'game-data.json'
            dest = root/name if name != 'gameData' else root.parent/'_reader'/'game-data.json'
            dest.parent.mkdir(parents=True,exist_ok=True)
            copy2(origin,dest)
    game_data.attach(root)
    latest = root/'upgrade-result.json'
    original = read(latest)
    assert original['status'] == 'verified'
    save(latest,dict(original,status='pending'))
    for action in (lambda: prepare(root,wiki,root.parent/'incomplete'), lambda: activate(root,wiki,bundle)):
        try:
            action()
        except ValueError:
            assert read(root/FILE)['startedNs'] == manifest['parent']
        else:
            raise AssertionError('Unverified spend permitted a replacement')
    exported = read(root/'cn-inventory.json')
    base = read(root/FILE)
    marker_file = root/'markers.json'
    original_markers = read(marker_file)
    @contextmanager
    def unreadable(*_):
        def locate(*args, **kwargs):
            raise ValueError('实物尚未读清')
        yield locate
    with patch('drive_disc_manager.uid_reposition.uid_reader', unreadable):
        try:
            reconcile_before_revision(root,None,exported,trusted_ranks(root,exported),base,wiki,lambda: None)
        except ValueError as exc:
            assert '实物尚未读清' in str(exc), exc
        else:
            raise AssertionError('Unreadable physical item settled a submitted tier')
    assert read(latest)['status'] == 'pending' and read(marker_file) == original_markers
    copy2(source/latest.name,latest)
    checkpoint = activate(root,wiki,bundle)
    assert restore_parent(root,wiki,bundle)['startedNs'] == manifest['parent']
    checkpoint = activate(root,wiki,bundle)
    again = activate(root,wiki,bundle)
    assert again == checkpoint and checkpoint['startedNs'] != manifest['parent']
    print('PASS pending spend stops preparation and activation, repeated activation resumes the same round')

    directory = root/'mark-actions'/str(checkpoint['startedNs'])
    exported = read(root/'cn-inventory.json')
    physical = {d['id']:d for d in read(directory/'working-inventory.json')['discs']}
    queue = read(directory/'queue.json')
    old = read(directory/'parent-checkpoint.json')
    assert set(checkpoint['protected']) == set(old['protected'])
    terminal = [d['id'] for d in exported['discs'] if d['level'] < 15 and physical[d['id']]['level'] == 15]
    assert terminal and not set(terminal).intersection(checkpoint['protected'])
    assert not set(queue['work']) & (set(old['review']) | set(old['protected']) | set(queue['carriedDone']))
    parent = root/'mark-actions'/str(old['startedNs'])
    found = [read(p) for p in parent.glob('uid-*.json')]
    assert set(queue['carriedDone']) <= {r['uid'] for r in found if r['stage'] == 'done'}
    assert fingerprint(physical[original['uid']]) == fingerprint(original['after'])
    print('PASS verified spend after a stale UID receipt survives, original +15 set and reviewed marks remain excluded')

    class StopBeforeInput(Exception):
        pass
    seen = []
    @contextmanager
    def reader(*_):
        def locate(uid, rank, expected, **kwargs):
            seen.append(uid)
            assert uid == queue['work'][0] and fingerprint(expected) == fingerprint(physical[uid])
            raise StopBeforeInput()
        yield locate
    app = SimpleNamespace(root=root, account=int(root.name), ctx=SimpleNamespace(current_instance_idx=int(root.name),
                          run_context=SimpleNamespace(is_context_running=True), controller=SimpleNamespace(game_win=SimpleNamespace(is_win_active=True))))
    pinned = (config(root),read(root/'rules.json'),[])
    with (patch('drive_disc_manager.live.Marker') as marker, patch('drive_disc_manager.current_actions.UpgradeUI'),
          patch('drive_disc_manager.uid_reposition.uid_reader',reader), patch('drive_disc_manager.dismantle.start_single_pass'),
          patch('drive_disc_manager.dismantle.finalize_single_pass')):
        def run():
            run_ranked(app,None,exported,{},pinned,wiki,None,read(root/FILE),trusted_ranks(root,exported))
        for _ in range(2):
            try:
                run()
            except StopBeforeInput:
                pass
        assert seen == queue['work'][:1]*2
        try:
            restore_parent(root,wiki,bundle)
        except ValueError:
            assert read(root/FILE) == checkpoint
        else:
            raise AssertionError('Restore of a parent checkpoint erased new progress')
        old_receipt = found[0]
        save(directory/f"uid-{old_receipt['uid']}.json",old_receipt)
        try:
            run()
        except ValueError as exc:
            assert '断点' in str(exc), exc
        else:
            raise AssertionError('Receipt from a different plan was accepted')
    print('PASS ranked entry twice selected the new queue and rejected an old-row receipt before input')
