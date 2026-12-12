"""Arm the managed CN reader before a scheduled or requested OneDragon login.

OneDragon calls the factory's before_enter_game in its run thread once per login, and waits for it: before it
starts the game process when it opens and logs in, and before it logs out when it switches to this account. The
reader has to be started before the game process: on 2026-12-03 two readers started right after the game process
had launched, listening about 20 s before OneDragon clicked to enter, held only the first 10 messages of the login
and no inventory, while readers started before the game read the whole login. Every reason not to arm is logged
and the run goes on; OhMyZZZ then falls back to the daily read.
"""
import time

from one_dragon.base.operation.application.application_const import DEFAULT_GROUP_ID, ONE_DRAGON_APP_ID
from one_dragon.utils.log_utils import log

from .drive_disc_manager_const import APP_ID

# The exporter creates its capture folder as it starts listening: 0.2-2.4 s after start on this machine.
CAPTURE_WAIT_SECONDS = 15


def scheduled(ctx, account):
    """True when this run goes on to OhMyZZZ's daily task for the account."""
    run = ctx.run_context
    # The manual equip and scan groups never calibrate.
    if run.current_group_id != DEFAULT_GROUP_ID:
        return False
    if run.current_app_id == APP_ID:
        return True
    if run.current_app_id != ONE_DRAGON_APP_ID:
        return False
    group = ctx.app_group_manager.get_group_config(instance_idx=account, group_id=DEFAULT_GROUP_ID)
    if group is None or not any(item.app_id == APP_ID and item.enabled for item in group.app_list):
        return False
    # The same check the group makes before it runs OhMyZZZ.
    record = run.get_run_record(app_id=APP_ID, instance_idx=account)
    record.check_and_update_status()
    return not record.is_done


def arm(ctx):
    account = ctx.current_instance_idx
    if not scheduled(ctx, account):
        return
    from .reader_region import align_source, cn_client
    from .store import account_folder, config

    root = account_folder(ctx, account)
    # The run would make the same migration; False also means this is not a CN client.
    if not align_source(ctx, root):
        return
    cfg = config(root)
    if cfg['inventorySource'] != 'cn_export' or not cfg['run_scanner']:
        return
    from .frequency import calibrated_logins, calibration_request, network_week

    week = network_week(time.time(), ctx.game_account_config.game_refresh_hour_offset)
    limit = cfg['networkWeeklyLimit']
    if not limit or (not calibration_request(root) and len(calibrated_logins(root, week)) >= limit):
        return
    from . import cn_reader
    from .maintenance import Deferred

    if cn_reader.following(root):
        # Only one reader captures at a time: this account logging in again (the game reopened mid-run) keeps it.
        log.info('OhMyZZZ 本周国服校准：本账号的读取器已在监听，继续登录')
        return
    if not cn_reader.elevated():
        # Asking for rights would hold the login until someone answers the consent prompt.
        log.warning('OhMyZZZ 本周国服校准：一条龙没有管理员权限，登录前不启动读取器')
        return
    cn_reader.retire(root)
    try:
        record = cn_reader.start_current(root, lambda: cn_client(ctx), automatic=True)
    except (ValueError, Deferred) as exc:
        log.warning('OhMyZZZ 本周国服校准：登录前没有启动读取器 · %s', exc)
        return
    from .cn_equip import captures, started_at

    deadline = time.monotonic() + CAPTURE_WAIT_SECONDS
    while ctx.run_context.is_context_running and cn_reader.waiting(root, record['pid']):
        newest = captures(root)[:1]
        if newest and (began := started_at(newest[0])) is not None and began >= record['started'] - 1:
            log.info('OhMyZZZ 本周国服校准：读取器已开始监听，继续登录')
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    log.warning('OhMyZZZ 本周国服校准：读取器启动后没有开始监听，本次登录可能读不到库存')
