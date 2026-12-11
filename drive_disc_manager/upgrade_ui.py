"""OneDragon adapter for the warehouse's 查看 → 驱动升级 flow."""
import re
from functools import wraps
from time import monotonic, perf_counter, sleep
from unicodedata import normalize

from .disc_probe import read_selected
from .warehouse import warehouse_header


class TrialPaused(ValueError):
    """Spending stopped before any click: a configured step limit leaves this disc at its verified tier."""


class MaterialShortage(TrialPaused):
    """Two equal frames of the game's own picker showed the held plating cannot buy the next tier. Nothing was spent."""


class PickerIdentityError(ValueError):
    """The material picker reading could not verify the selected disc."""


def _stage(name):
    """Add the method's wall time to ``self.stages[name]`` (seconds), for the per-UID receipt."""
    def wrap(method):
        @wraps(method)
        def timed(self, *args, **kwargs):
            start = perf_counter()
            try:
                return method(self, *args, **kwargs)
            finally:
                self.stages[name] = round(self.stages.get(name, 0) + perf_counter() - start, 3)
        return timed
    return wrap


def tokens(ocr, frame):
    return [(normalize('NFKC', ''.join(text.split())), box.center.x, box.center.y)
            for text, boxes in (ocr.run_ocr(frame) or {}).items() for box in boxes if box.confidence >= .88]


def one(words, labels):
    hits = [(x, y) for word, x, y in words if word in labels]
    return hits[0] if len(hits) == 1 else None


def stage(words):
    add = one(words, {'阶段添加'})
    confirm = one(words, {'升级'})
    title = one(words, {'驱动升级'}) or (any(re.fullmatch(r'.+\[[1-6]\]', t) for t, _, _ in words)
                                         and one(words, {'主属性'}) and one(words, {'副属性'}))
    if not title or not add or not confirm or confirm[0] <= add[0] or abs(confirm[1] - add[1]) > 35:
        return None
    return add, confirm


def back_button(words, shot, title=None):
    """Identify the material picker's close button or the disc detail's back button."""
    if title and not one(words, {title}):
        return None
    if stage(words):
        x, y = 1657, 210
        dark_cross = all(max(shot[y+dy, x+dx]) < 65 for dx, dy in ((0, 0), (6, 6), (-6, 6)))
        orange = all(int(shot[y+dy, x+dx, 0]) > int(shot[y+dy, x+dx, 1]) + 75
                     for dx, dy in ((8, 0), (0, -8), (-8, 0)))
        if not dark_cross or not orange:
            raise ValueError('没找到强化窗口右上角的关闭按钮')
        return x, y
    if (one(words, {'套装效果'}) and one(words, {'副属性'}) and
            any(re.fullmatch(r'.+\[[1-6]\]', text) and x < 800 and y < 190 for text, x, y in words)):
        return 112, 50
    return None


def materials(words):
    buttons = stage(words)
    if not buttons:
        return None
    rows = [(int(m[1]), int(m[2]), x, y) for t, x, y in words
            if (m := re.fullmatch(r'([0-9]+)/([0-9]+)', t)) and y < buttons[0][1]]
    for _, _, _, y in sorted(rows, key=lambda item: -item[3]):
        line = [r for r in rows if abs(r[3]-y) <= 15]
        if len(line) == 3 and all(n <= held for n, held, _, _ in line):
            return line
    return None


def preview_levels(words):
    buttons = stage(words)
    line = materials(words)
    if not buttons or not line or not any(n for n, _, _, _ in line):
        return None
    # The experience fraction sits between the two levels. Material counts also
    # use fractions, but are in a separate row below the level bar.
    pairs = []
    fractions = [(x, y) for word, x, y in words if re.fullmatch(r'[0-9]+/[1-9][0-9]*', word)]
    for x, y in fractions:
        levels = [(int(t), px) for t, px, py in words if re.fullmatch(r'(?:[0-9]|1[0-5])', t) and abs(py-y) <= 18]
        left = [n for n, px in levels if px < x]
        right = [n for n, px in levels if px > x]
        if len(left) == len(right) == 1 and y + 30 < min(item[3] for item in line):
            pairs.append((left[0], right[0]))
    return pairs[0] if len(pairs) == 1 else None


def stage_reading(ocr, shot):
    words = tokens(ocr, shot)
    pair = preview_levels(words)
    buttons, line = stage(words), materials(words)
    if pair or not buttons or not line:
        return pair, buttons
    # Full-frame detection sometimes misses a single white 0. Re-detect the XP
    # strip at its own scale, anchored to the fraction and material row.
    width = buttons[1][0] - buttons[0][0]
    fractions = [(x,y) for t,x,y in words if re.fullmatch(r'[0-9]+/[1-9][0-9]*', t)
                 and buttons[0][0]-width < x < buttons[1][0] and y+30 < min(v[3] for v in line)]
    if len(fractions) == 1:
        x,y = fractions[0]
        reach = round(width * 1.65)
        left, top = max(0, x-reach), max(0, y-35)
        strip = tokens(ocr, shot[top:y+36, left:x+reach])
        words = [w for w in words if abs(w[2]-y) > 18] + [(t,left+px,top+py) for t,px,py in strip]
    return preview_levels(words), buttons


def picker_values(ocr, shot, parser, *, detail=False):
    """Read the current white stat values in the material picker or disc detail."""
    from .stat_reading import label_maps
    labels = label_maps(parser)
    panel = shot[295:501, 1155:1800] if detail else shot[320:515, 870:1700]
    values = _picker_values(tokens(ocr, panel), *labels, detail=detail)
    if values is not None:
        return values
    import cv2
    enlarged = cv2.resize(panel, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return _picker_values([(text, x / 2, y / 2) for text, x, y in tokens(ocr, enlarged)], *labels, detail=detail)


def _picker_values(words, main_labels, sub_labels, *, detail=False):
    from .stat_reading import compact, read_row

    def cell(left, top, labels, *, main=False):
        width = 310 if detail else 410
        entries = sorted((x, compact(t)) for t, x, y in words if left <= x < left+width and top <= y < top+44)
        if [t for _, t in entries] == ['empty']:
            return {}
        # The yellow preview increment follows the white current main stat.
        # OCR may return the two values as one token or separately.
        if main and not detail and entries:
            if len(entries) == 3 and re.fullmatch(r'[+][0-9.]+%?', entries[-1][1]):
                entries.pop()
            x, value = entries[-1]
            entries[-1] = x, re.sub(r'[+][0-9.]+%?$', '', value)
        parsed = read_row([(0, x, x, t, 1) for x, t in entries], labels)
        if parsed is None:
            return None
        key, value, badge = parsed
        if badge:
            from decimal import Decimal
            from .optimizer import STATS
            step = STATS[key][1]
            if main or not step or value != Decimal(str(step)) * (1 + badge):
                return None
        return {key:float(value)}

    main = cell(0, 4, main_labels, main=True)
    subs = {}
    for top in ((100, 153) if detail else (94, 144)):
        for left in ((0, 320) if detail else (0, 420)):
            stat = cell(left, top, sub_labels)
            if stat is None or subs.keys() & stat.keys():
                return None
            subs.update(stat)
    return dict(main=main, subs=subs) if main else None


def _panel_title(words, title, detail):
    # The detector sometimes splits the first character off the set name.
    top, bottom = (115, 168) if detail else (197, 249)
    parts = sorted((x, t) for t, x, y in words if top <= y <= bottom and 60 <= x < 810)
    return ''.join(t for _, t in parts) == title


def _current_level(words, detail):
    if detail:
        bar = ''.join(t for _, t in sorted((x, t) for t, x, y in words
                                           if 1160 <= x < 1390 and 206 <= y <= 244))
        # Some OCR models split off the low-contrast level cap, others merge it.
        match = re.fullmatch(r'S?等级(0[0-9]|1[0-5]|[0-9])(?:/?15)?', bar)
        return int(match[1]) if match else None
    counts = materials(words)
    if not counts or any(n for n, _, _, _ in counts):
        return None
    levels = [int(t) for t, x, y in words if 930 <= x < 1090 and 537 <= y <= 583
              and re.fullmatch(r'(?:0?[0-9]|1[0-5])', t)]
    return levels[0] if len(levels) == 1 else None


def _advanced_reading(before, level, values):
    from .store import fingerprint
    from .upgrade import advanced, rolls
    if level is None or not values or set(values['main']) != {before['mainStatKey']}:
        return None
    old = before['observedValues']['subs']
    new = values['subs']
    changed = [k for k in new if new[k] != old.get(k)]
    if len(changed) != 1 or not old.keys() <= new.keys():
        return None
    hits = rolls(before)
    subs = [dict(key=k, upgrades=hits.get(k, 0) + int(k == changed[0])) for k in new]
    # These screens show no UID. Only identity and unchanged controls survive the
    # confirmed navigation. Every stat and the level come from the post-spend frame.
    after = {k:before[k] for k in ('id', 'exportUid', 'exportSet', 'setKey', 'slotKey', 'rarity', 'mainStatKey',
                                   'lockState', 'markState', 'ownerState', 'location', 'observedGrade', 'lock', 'trash')
             if k in before}
    after.update(level=level, observedValues=values, substats=subs, controlsSource='inherited')
    if not advanced(before, after):
        return None
    if 'mainStatValue' in before:
        after['mainStatValue'] = values['main'][before['mainStatKey']]
    after['fingerprint'] = fingerprint(after)
    return after


class UpgradeUI:
    def __init__(self, scanner, guard, total, names, *, chain=False, diagnostic_dir=None, stages=None):
        self.scanner = scanner
        self.guard = guard
        self.total = total
        self.names = names
        self.ocr = scanner.ctx.ocr
        self.controller = scanner.ctx.controller
        self.chain = chain
        self.diagnostic_dir = diagnostic_dir
        self.page = 'warehouse'
        self.warehouse_reading = None
        self.title = None
        self.stages = {} if stages is None else stages

    def frame(self):
        self.guard()
        shot = self.scanner.screenshot()
        if shot is None or shot.shape[:2] != (1080, 1920):
            raise ValueError('没有读到游戏画面')
        return shot

    def wait(self, read, message, *, words=None):
        # ``words`` is the OCR of a frame captured since the last click: judge it before capturing another.
        if words is not None:
            value = read(words)
            if value is not None:
                return value
        end = monotonic() + 6
        while monotonic() < end:
            value = read(tokens(self.ocr, self.frame()))
            if value is not None:
                return value
            sleep(.2)
        raise ValueError(message)

    def click(self, xy):
        from one_dragon.base.geometry.point import Point
        self.guard()
        if not self.controller.click(Point(*xy)):
            raise ValueError('驱动盘按钮未响应')
        sleep(.5)

    def is_detail(self, words):
        return (_panel_title(words, self.title, True) and one(words, {'套装效果'}) and one(words, {'主属性'})
                and one(words, {'副属性'}) and not stage(words))

    @_stage('prepare')
    def prepare(self, before, target):
        self.target = target
        self.expected_values = before['observedValues']
        title = self.names.get(before['setKey'], before['setKey']) + '[' + str(before['slotKey']) + ']'
        if self.page != 'warehouse' and (title != self.title or before.get('exportUid') != self.before.get('exportUid')):
            raise ValueError('连续强化时选中盘已变化')
        self.before, self.title = before, title
        self.warehouse_reading = None
        self.shortage_seen = None
        shot = self.frame()
        current = None
        if self.page == 'warehouse':
            if warehouse_header(self.ocr, shot) != ('驱动仓库', self.total):
                raise ValueError('已离开驱动仓库')
            button = one(tokens(self.ocr, shot[800:870, 1580:1840]), {'查看'})
            if button is None:
                raise ValueError('没找到选中驱动盘的「查看」')
            self.prepare_source = 'warehouse'
            self.click((1580 + button[0], 800 + button[1]))
            end = monotonic() + 6
            while True:
                shot = self.frame()
                if self.is_detail(tokens(self.ocr, shot)):
                    break
                if monotonic() >= end:
                    raise ValueError('没读到这张盘的详情')
                sleep(.2)
            self._open_picker(shot)
        else:
            words = tokens(self.ocr, shot)
            if self.is_detail(words):
                self.prepare_source = 'detail'
                self._open_picker(shot)
            elif stage(words) and _panel_title(words, self.title, False):
                self.prepare_source = 'material-picker'
                current = words
            else:
                raise ValueError('连续强化时未找到这张盘的详情或升级窗口')
        self.page = 'material-picker'
        self.click(self.wait(self._empty_stage, '没读清本次选择的镀剂', words=current))

    def _open_picker(self, shot):
        # Current CN client: the green double chevron next to the level opens the material picker.
        roi = shot[207:244,1391:1455].astype('int16')
        if ((roi[:,:,1]>100) & (roi[:,:,1]>roi[:,:,2]+40)).sum() < 55:
            raise ValueError('没找到等级旁的升级箭头')
        self.click((1421,226))

    def _empty_stage(self, words):
        buttons = stage(words)
        if not buttons or not _panel_title(words, self.title, False):
            return None
        counts = materials(words)
        if not counts or any(n for n, _, _, _ in counts):
            return None
        if all(held == 0 for _, held, _, _ in counts):
            seen = ('empty', tuple((n, held) for n, held, _, _ in counts))
            if self.shortage_seen == seen:
                raise MaterialShortage('三种镀剂均已用尽，本档未扣料')
            # One frame may still be loading the counts; only a repeated reading is a shortage.
            self.shortage_seen = seen
            return None
        self.shortage_seen = None
        return buttons[0]

    @_stage('preview')
    def preview(self):
        end = monotonic() + 6
        identity_error = None
        while monotonic() < end:
            shot = self.frame()
            pair, _ = stage_reading(self.ocr, shot)
            seen = None
            if pair:
                try:
                    self.check_piece(shot)
                except PickerIdentityError as exc:
                    if identity_error is not None:
                        self._diagnose(shot, 'tier-preview-identity.png')
                        raise
                    identity_error = exc
                    self.shortage_seen = None
                    sleep(.2)
                    continue
                identity_error = None
                counts = (materials(tokens(self.ocr, shot))
                          if pair[0] == self.before['level'] and pair[1] < self.target else None)
                if counts and all(n == held for n, held, _, _ in counts):
                    seen = (pair, tuple((n, held) for n, held, _, _ in counts))
                    if self.shortage_seen == seen:
                        raise MaterialShortage(f'镀剂仅够升到 +{pair[1]}，未达到下一档 +{self.target}，本档未扣料')
                elif pair[0] != pair[1]:
                    self.shortage_seen = None
                    return pair
            # Partial auto-add, an unclear count or an animation frame is never a shortage.
            self.shortage_seen = seen
            sleep(.2)
        if identity_error is not None:
            raise identity_error
        raise ValueError('没读清升级前后的等级')

    def check_piece(self, shot):
        title_parts = sorted((x, t) for t, x, _ in tokens(self.ocr, shot[195:250,215:1020]))
        if ''.join(t for _, t in title_parts) != self.title:
            raise PickerIdentityError('强化窗口的套装或号位与选中盘不符')
        from .scanner_ocr.adapter import parser
        if picker_values(self.ocr, shot, parser(self.scanner)) != self.expected_values:
            raise PickerIdentityError('强化窗口的主副属性与选中盘未对上')

    @_stage('confirm')
    def confirm(self, current, goal, before_click):
        shot = self.frame()
        pair, buttons = stage_reading(self.ocr, shot)
        if pair != (current, goal):
            raise ValueError('强化预览已变化')
        try:
            self.check_piece(shot)
        except PickerIdentityError:
            shot = self.frame()
            pair, buttons = stage_reading(self.ocr, shot)
            if pair != (current, goal):
                raise ValueError('强化预览已变化') from None
            try:
                self.check_piece(shot)
            except PickerIdentityError:
                self._diagnose(shot, 'tier-confirm-identity.png')
                raise
        self.guard()
        before_click()
        self.goal = goal
        self.click(buttons[1])

    @_stage('readback')
    def read_after(self):
        return self._settle(read_tier=self.chain)

    @_stage('finish')
    def finish(self):
        """Return a selected warehouse reading with freshly observed lock/mark controls."""
        result = self.warehouse_reading or self._settle(read_tier=False)
        self.warehouse_reading = None
        return dict(result, readbackSource='warehouse')

    def _diagnose(self, shot, name='tier-readback-unclear.png'):
        if self.diagnostic_dir is None:
            return
        import cv2
        path = self.diagnostic_dir / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            ok, image = cv2.imencode('.png', cv2.cvtColor(shot, cv2.COLOR_RGB2BGR))
            if ok:
                path.write_bytes(image.tobytes())

    def _read_panel(self, shot, words, detail):
        from .scanner_ocr.adapter import parser
        level = _current_level(words, detail)
        if not detail and level is None:
            # Single white digits can be missed by the full-frame detector.
            strip = tokens(self.ocr, shot[530:590, 910:1100])
            surrounding = [w for w in words if not (930 <= w[1] < 1090 and 537 <= w[2] <= 583)]
            level = _current_level(surrounding + [(t, x+910, y+530) for t, x, y in strip], False)
        if level != self.goal:
            return None
        values = picker_values(self.ocr, shot, parser(self.scanner), detail=detail)
        return _advanced_reading(self.before, level, values)

    def _settle(self, *, read_tier):
        from .scanner_ocr.adapter import grid
        end = monotonic() + 14
        left = set()
        unclear = set()
        while monotonic() < end:
            shot = self.frame()
            if warehouse_header(self.ocr, shot) == ('驱动仓库', self.total):
                disc = read_selected(self.scanner, self.total, self.guard, frame=grid(self.scanner).settle(), confirm=False)
                disc.update(controlsSource='warehouse', readbackSource='warehouse-recovery' if read_tier else 'warehouse',
                            prepareSource=getattr(self, 'prepare_source', 'warehouse'))
                self.page = 'warehouse'
                self.warehouse_reading = disc if read_tier else None
                return disc
            words = tokens(self.ocr, shot)
            returned = one(words, {'材料返还'})
            confirm = one(words, {'确认'})
            if returned or confirm:
                if (returned and confirm and 800 <= returned[0] <= 1120 and 360 <= returned[1] <= 490
                        and 800 <= confirm[0] <= 1120 and 680 <= confirm[1] <= 780 and 'refund' not in left):
                    left.add('refund')
                    self.click(confirm)
                # A different confirmation can overlay readable controls on the underlying page.
                sleep(.25)
                continue
            if one(words, {'升级成功', '强化成功'}):
                if 'success' not in left:
                    left.add('success')
                    self.guard()
                    self.controller.keyboard_controller.tap('esc')
                sleep(.25)
                continue
            detail = self.is_detail(words)
            picker = stage(words) and _panel_title(words, self.title, False)
            if detail or picker:
                page = 'detail' if detail else 'material-picker'
                if read_tier and page not in left:
                    reading = self._read_panel(shot, words, bool(detail))
                    if reading:
                        self.page = page
                        return dict(reading, readbackSource=page, prepareSource=self.prepare_source)
                    # A just-clicked preview or an animation can persist for one frame.
                    if page not in unclear:
                        unclear.add(page)
                        sleep(.25)
                        continue
                    self._diagnose(shot)
                back = back_button(words, shot)
                if back and page not in left:
                    left.add(page)
                    self.click(back)
                    continue
            sleep(.25)
        if read_tier:
            self._diagnose(shot)
        raise ValueError('未能核实强化页面或返回驱动仓库，请核对选中的盘')
