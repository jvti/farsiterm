"""هستهٔ شبیه‌ساز ترمینال (سازگار با xterm-256color).

این ماژول هیچ وابستگی گرافیکی ندارد: بایت‌های خروجی برنامه را تجزیه می‌کند و
یک شبکهٔ منطقی از خانه‌ها نگه می‌دارد. ترتیب منطقی متن دست‌نخورده می‌ماند؛
چیدمان دوسویه (BiDi) و اتصال حروف فارسی در لایهٔ نمایش انجام می‌شود.
"""

import bisect
import re
import unicodedata
import urllib.parse
from collections import deque
from functools import lru_cache

BOLD, DIM, ITALIC, UNDERLINE, BLINK, REVERSE, HIDDEN, STRIKE = (
    1, 2, 4, 8, 16, 32, 64, 128)
OVERLINE = 256
# سبک زیرخط (همراه با UNDERLINE): دوتایی، موج‌دار، نقطه‌چین، خط‌چین
UL_DOUBLE, UL_CURLY, UL_DOTTED, UL_DASHED = 512, 1024, 2048, 4096
UL_STYLES = UL_DOUBLE | UL_CURLY | UL_DOTTED | UL_DASHED

# (رنگ متن، رنگ زمینه، پرچم‌ها، رنگ زیرخط، پیوند OSC 8)
# رنگ: None=پیش‌فرض، int=پالت ۲۵۶تایی، tuple=RGB
DEFAULT_ATTR = (None, None, 0, None, None)

_ZERO_WIDTH = {0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x2060, 0xFEFF}

# ترمینال درونی vim نیم‌فاصله، RLM و دیگر نویسه‌های قالب را «چاپ‌نشدنی» می‌داند و
# سطر را به هم می‌ریزد؛ پلاگین vim-claude-chat آن‌ها را با گزینش‌گرهای گونه‌ای
# U+E0100+i (نویسهٔ ترکیبی نامرئی، بی‌پهنا) می‌فرستد که vim دست‌نخورده رد می‌کند و
# ترمینال‌های دیگر (VTE و …) اصلاً نشان نمی‌دهند. اینجا نویسهٔ اصلی برمی‌گردد.
VIM_SAFE_CODES = [*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2060, 0x2070), 0xFEFF]
VIM_SAFE = {chr(0xE0100 + i): chr(cp) for i, cp in enumerate(VIM_SAFE_CODES)}
# نیم‌فاصله استثناست: به شکل «فاصلهٔ مویی» یک‌خانه‌ای (U+200A) می‌آید تا ترمینال‌های
# دیگر حروف را از هم جدا نشان دهند؛ اینجا نیم‌فاصله می‌شود ولی یک خانه می‌ماند.
HAIR_ZWNJ = '\u200a'
# جانشین‌های قدیمی یک‌خانه‌ای از صفحهٔ ۱۶ (U+100000 + کد)
VIM_SAFE_OLD = {chr(0x100000 + cp): chr(cp) for cp in VIM_SAFE_CODES}

@lru_cache(maxsize=8192)
def char_width(ch):
    """پهنای کاراکتر به تعداد خانه، هم‌خوان با wcwidth در glibc."""
    o = ord(ch)
    if 0x20 <= o < 0x300:
        return 1
    if o in _ZERO_WIDTH or 0x202A <= o <= 0x202E or 0x2066 <= o <= 0x2069:
        return 0
    if unicodedata.category(ch) in ('Mn', 'Me', 'Cf') or 0x1160 <= o <= 0x11FF:
        return 0
    if unicodedata.east_asian_width(ch) in ('W', 'F'):
        return 2
    return 1


@lru_cache(maxsize=8192)
def char_width_wide_ambiguous(ch):
    """مثل char_width ولی نویسه‌های «مبهم» آسیای شرقی دوخانه‌ای‌اند (تنظیم CJK)."""
    w = char_width(ch)
    if w == 1 and ord(ch) >= 0xA1 and unicodedata.east_asian_width(ch) == 'A':
        return 2
    return w


def parse_color(spec):
    """rgb:R/G/B (۱ تا ۴ رقم شانزده‌شانزدهی) یا #RGB… به ‎#rrggbb؛ نام رنگ → None."""
    spec = spec.strip()
    if spec.startswith('rgb:'):
        parts = spec[4:].split('/')
    elif spec.startswith('#') and len(spec) - 1 in (3, 6, 9, 12):
        n = (len(spec) - 1) // 3
        parts = [spec[1 + i * n:1 + (i + 1) * n] for i in range(3)]
    else:
        return None
    if len(parts) != 3 or not all(1 <= len(p) <= 4 for p in parts):
        return None
    try:
        vals = [int(p, 16) / ((1 << (4 * len(p))) - 1) for p in parts]
    except ValueError:
        return None
    return '#%02x%02x%02x' % tuple(round(v * 255) for v in vals)


DEC_GRAPHICS = dict(zip(
    '`abcdefghijklmnopqrstuvwxyz{|}~',
    '◆▒␉␌␍␊°±␤␋┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·'))

_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]')


def _blank_cell(c):
    a = c[1]
    return c[0] == ' ' and a[1] is None and not a[2] & (REVERSE | UNDERLINE | STRIKE | OVERLINE)


def content_len(cells):
    """تعداد خانه‌ها تا آخرین خانهٔ غیرخالی."""
    n = len(cells)
    while n and _blank_cell(cells[n - 1]):
        n -= 1
    return n


class Line:
    # explicit: سطر در حالت BDSM صریح (CSI 8 l) نوشته شده؛ برنامه خودش ترتیب دیداری
    # و شکل حروف را ساخته و نمایش نباید دوباره آن را بچیند.
    # clen: طول محتوای سطرهای تاریخچه (حافظهٔ موقت برای بازپیچی؛ ‎-1 یعنی نامعلوم)
    __slots__ = ('cells', 'wrapped', 'explicit', 'clen')

    def __init__(self, cols, attr=DEFAULT_ATTR):
        self.cells = [[' ', attr] for _ in range(cols)]
        self.wrapped = False
        self.explicit = False
        self.clen = -1

    def resize(self, cols):
        n = len(self.cells)
        if cols < n:
            del self.cells[cols:]
            if cols and self.cells[-1][0] and n > cols and char_width(self.cells[-1][0][0]) == 2:
                self.cells[-1][0] = ' '
        elif cols > n:
            self.cells.extend([' ', DEFAULT_ATTR] for _ in range(cols - n))

    def text(self, start=0, end=None):
        return ''.join(c[0] for c in self.cells[start:end])


# حالت‌های خصوصی DEC که DECRQM می‌تواند گزارش کند
_PRIVATE_MODES = (1, 5, 6, 7, 9, 12, 25, 47, 1000, 1002, 1003, 1004, 1005, 1006, 1007,
                  1015, 1047, 1049, 2004, 2026, 2031)


class Terminal:
    def __init__(self, cols=80, rows=24, scrollback=10000):
        self.cols, self.rows = cols, rows
        self.history = deque(maxlen=scrollback)
        self.history_pushed = 0          # شمارندهٔ یکنوا برای پایدار ماندن اسکرول و انتخاب
        self.respond = lambda data: None  # پاسخ به برنامه (DA، DSR و …)
        self.on_title = lambda title: None
        self.on_bell = lambda: None
        self.on_cwd = lambda path: None            # OSC 7
        self.on_notify = lambda title, body: None  # OSC 777;notify
        self.on_colors = lambda: None               # رنگ‌ها با OSC 4/10/11/12 عوض شدند
        # رنگ فعلی برای پاسخ به پرسش‌های OSC 4/10/11/12: کلید int (پالت) یا '10'/'11'/'12'
        self.query_color = lambda key: None
        self.parse_color_name = lambda name: None  # نام رنگ X11 (لایهٔ نمایش پر می‌کند)
        self.dark = True
        self.theme_reports = False       # حالت 2031: خبر دادن تغییر تم به برنامه
        self.ambiguous_wide = False
        self.title = ''
        self.cwd = None
        self._state = 'ground'
        self._buf = ''
        self._esc_inter = ''
        self._last_char = ' '
        self.full_reset()

    # ------------------------------------------------------------ وضعیت
    def full_reset(self):
        self.main = [Line(self.cols) for _ in range(self.rows)]
        self.alt = [Line(self.cols) for _ in range(self.rows)]
        self.lines = self.main
        self.using_alt = False
        self.x = self.y = 0
        self.tabs = set(range(8, self.cols, 8))
        self.saved = {False: None, True: None}
        self.mouse_mode = 0
        self.mouse_sgr = False
        self.mouse_utf8 = False
        self.mouse_urxvt = False
        self.alt_scroll = True           # حالت 1007: چرخ ماوس در صفحهٔ جایگزین = کلید جهت
        self.bracketed_paste = False
        self.app_cursor = False
        self.app_keypad = False
        self.focus_events = False
        self.cursor_style = 0
        self.cursor_blink = None         # حالت 12؛ None یعنی طبق نمایه
        self.reverse_video = False
        self.synchronized = False        # حالت 2026
        self.title_stack = []
        self.palette_override = {}       # OSC 4
        self.dynamic_colors = {}         # OSC 10/11/12
        self.soft_reset()
        self.on_colors()

    def soft_reset(self):
        self.attr = DEFAULT_ATTR
        self.link = None
        self.top, self.bottom = 0, self.rows - 1
        self.autowrap = True
        self.origin = False
        self.insert = False
        self.lnm = False
        self.modify_other_keys = 0     # xterm CSI > 4 ; n m
        self.wrap_pending = False
        self.charsets = ['B', 'B']
        self.gl = 0
        self.cursor_visible = True
        self.bidi_explicit = False

    def _width(self, ch):
        return char_width_wide_ambiguous(ch) if self.ambiguous_wide else char_width(ch)

    def _blank_attr(self):
        # Background Color Erase: خانه‌های پاک‌شده رنگ زمینهٔ فعلی را می‌گیرند
        bg = self.attr[1]
        return DEFAULT_ATTR if bg is None else (None, bg, 0, None, None)

    def _blank_line(self):
        return Line(self.cols, self._blank_attr())

    # ------------------------------------------------------------ ورودی
    def feed(self, data):
        i, n = 0, len(data)
        while i < n:
            st = self._state
            if st == 'ground':
                m = _CTRL_RE.search(data, i)
                end = m.start() if m else n
                if end > i:
                    put = self._put
                    for ch in data[i:end]:
                        put(ch)
                if not m:
                    break
                self._control(data[end])
                i = end + 1
                continue
            ch = data[i]
            i += 1
            if st == 'csi':
                self._csi_char(ch)
            elif st == 'esc':
                self._esc(ch)
            elif st == 'osc':
                self._osc_char(ch)
            elif st == 'esc_int':
                self._esc_int(ch)
            else:  # 'str': DCS/APC/PM/SOS را نادیده می‌گیریم
                self._str_char(ch)

    def _control(self, ch):
        o = ord(ch)
        if o == 0x1b:
            self._state = 'esc'
            self._buf = ''
        elif o == 0x0a or o == 0x0b or o == 0x0c:
            self.linefeed()
        elif o == 0x0d:
            self.x = 0
            self.wrap_pending = False
        elif o == 0x08:
            if self.x > 0:
                self.x -= 1
            self.wrap_pending = False
        elif o == 0x09:
            self._tab_forward(1)
        elif o == 0x07:
            self.on_bell()
        elif o == 0x0e:
            self.gl = 1
        elif o == 0x0f:
            self.gl = 0
        elif o == 0x18 or o == 0x1a:
            self._state = 'ground'

    def _esc(self, ch):
        self._state = 'ground'
        if ch == '[':
            self._state = 'csi'
            self._buf = ''
        elif ch == ']':
            self._state = 'osc'
            self._buf = ''
        elif ch in 'P_^X':
            self._state = 'str'
        elif ch in '()*+-./#% ':
            self._state = 'esc_int'
            self._esc_inter = ch
        elif ch == '7':
            self.save_cursor()
        elif ch == '8':
            self.restore_cursor()
        elif ch == 'D':
            self.index()
        elif ch == 'E':
            self.x = 0
            self.index()
        elif ch == 'M':
            self.reverse_index()
        elif ch == 'H':
            self.tabs.add(self.x)
        elif ch == 'c':
            self.full_reset()
        elif ch == '=':
            self.app_keypad = True
        elif ch == '>':
            self.app_keypad = False
        elif ord(ch) < 0x20:
            self._control(ch)

    def _esc_int(self, ch):
        self._state = 'ground'
        inter = self._esc_inter
        if inter in '()':
            self.charsets[0 if inter == '(' else 1] = ch
        elif inter == '#' and ch == '8':
            for line in self.lines:
                line.cells = [['E', DEFAULT_ATTR] for _ in range(self.cols)]

    def _str_char(self, ch):
        if self._state == 'str_esc':
            self._state = 'ground' if ch == '\\' else 'str'
        elif ch == '\x1b':
            self._state = 'str_esc'
        elif ch in '\x07\x18\x1a\x9c':
            self._state = 'ground'

    def _osc_char(self, ch):
        if ch == '\x07' or ch == '\x9c':
            self._dispatch_osc(self._buf)
            self._state = 'ground'
        elif ch == '\x1b':
            # ESC \ پایان رشته است؛ کاراکتر بعدی را مصرف می‌کنیم
            self._dispatch_osc(self._buf)
            self._state = 'esc'
        elif ch in '\x18\x1a':
            self._state = 'ground'
        elif len(self._buf) < 8192:
            self._buf += ch

    def _color_spec(self, spec):
        return parse_color(spec) or self.parse_color_name(spec)

    def _report_color(self, code, key):
        color = self.query_color(key)
        if color:
            r, g, b = color[1:3], color[3:5], color[5:7]
            self.respond('\x1b]%s;rgb:%s%s/%s%s/%s%s\x1b\\' % (code, r, r, g, g, b, b))

    def _dispatch_osc(self, s):
        code, _, arg = s.partition(';')
        if code in ('0', '2'):
            self.title = arg
            self.on_title(arg)
        elif code == '7':
            u = urllib.parse.urlparse(arg)
            if u.scheme in ('file', 'kitty-shell-cwd') and u.path:
                self.cwd = urllib.parse.unquote(u.path)
                self.on_cwd(self.cwd)
        elif code == '8':
            _params, _, uri = arg.partition(';')
            self.link = uri or None
            fg, bg, fl, ulc, _old = self.attr
            self.attr = (fg, bg, fl, ulc, self.link)
        elif code == '4':
            parts = arg.split(';')
            changed = False
            for i in range(0, len(parts) - 1, 2):
                if not parts[i].isdigit() or int(parts[i]) > 255:
                    continue
                idx = int(parts[i])
                if parts[i + 1] == '?':
                    self._report_color('4;%d' % idx, idx)
                else:
                    c = self._color_spec(parts[i + 1])
                    if c:
                        self.palette_override[idx] = c
                        changed = True
            if changed:
                self.on_colors()
        elif code == '104':
            if arg:
                for p in arg.split(';'):
                    if p.isdigit():
                        self.palette_override.pop(int(p), None)
            else:
                self.palette_override.clear()
            self.on_colors()
        elif code in ('10', '11', '12'):
            # «OSC 10;a;b» یعنی 10=a و 11=b
            n = int(code)
            changed = False
            for spec in arg.split(';'):
                if n > 12:
                    break
                if spec == '?':
                    self._report_color(str(n), str(n))
                else:
                    c = self._color_spec(spec)
                    if c:
                        self.dynamic_colors[str(n)] = c
                        changed = True
                n += 1
            if changed:
                self.on_colors()
        elif code in ('110', '111', '112'):
            self.dynamic_colors.pop(str(int(code) - 100), None)
            self.on_colors()
        elif code == '777':
            parts = arg.split(';', 2)
            if parts[0] == 'notify' and len(parts) >= 2:
                self.on_notify(parts[1], parts[2] if len(parts) > 2 else '')

    def _csi_char(self, ch):
        o = ord(ch)
        if o < 0x20:
            if o == 0x1b:
                self._state = 'esc'
            elif o in (0x18, 0x1a):
                self._state = 'ground'
            else:
                self._control(ch)
        elif 0x40 <= o <= 0x7e:
            self._state = 'ground'
            self._dispatch_csi(self._buf, ch)
        else:
            self._buf += ch
            if len(self._buf) > 256:
                self._state = 'ground'

    # ------------------------------------------------------------ CSI
    def _dispatch_csi(self, raw, final):
        private = ''
        if raw and raw[0] in '<=>?':
            private, raw = raw[0], raw[1:]
        inter = ''
        while raw and raw[-1] in ' !"#$%&\'()*+,-./':
            inter = raw[-1] + inter
            raw = raw[:-1]
        sgr_raw = raw
        params = []
        if raw:
            for p in raw.split(';'):
                p = p.split(':')[0]
                params.append(int(p) if p.isdigit() else 0)

        def P(i=0, default=1):
            v = params[i] if i < len(params) else 0
            return v if v else default

        if inter:
            if inter == '$' and final == 'p':
                self._report_mode(P(0, 0), private == '?')
            elif private:
                pass
            elif inter == '!' and final == 'p':
                self.soft_reset()
            elif inter == ' ' and final == 'q':
                self.cursor_style = P(0, 0)
            return
        if private == '?':
            if final in 'hl':
                for m in params:
                    self._set_private_mode(m, final == 'h')
            elif final == 'n' and P(0, 0) == 6:
                self.respond('\x1b[?%d;%dR' % (self._report_row(), self.x + 1))
            elif final == 'n' and P(0, 0) == 996:
                self._report_theme()
            elif final == 'J':
                self.erase_display(P(0, 0))
            elif final == 'K':
                self.erase_line(P(0, 0))
            return
        if private == '>':
            if final == 'c':
                self.respond('\x1b[>1;10;0c')
            elif final == 'q' and P(0, 0) == 0:
                self.respond('\x1bP>|farsiterm(2.0)\x1b\\')
            elif final == 'm' and P(0, 0) == 4:
                # modifyOtherKeys (Vim روشنش می‌کند) تا Shift+Enter از Enter جدا شود
                self.modify_other_keys = P(1, 0)
            elif final == 'n' and P(0, 0) == 4:
                self.modify_other_keys = 0
            return
        if private:
            return

        if final == 'm':
            self._sgr(sgr_raw)
        elif final in 'Hf':
            self.cursor_position(P(0), P(1))
        elif final == 'A':
            self.cursor_up(P())
        elif final in 'Be':
            self.cursor_down(P())
        elif final in 'Ca':
            self.cursor_forward(P())
        elif final == 'D':
            self.cursor_back(P())
        elif final == 'E':
            self.cursor_down(P())
            self.x = 0
        elif final == 'F':
            self.cursor_up(P())
            self.x = 0
        elif final in 'G`':
            self.x = min(max(P() - 1, 0), self.cols - 1)
            self.wrap_pending = False
        elif final == 'd':
            self.cursor_position(P(), self.x + 1)
        elif final == 'J':
            self.erase_display(P(0, 0))
        elif final == 'K':
            self.erase_line(P(0, 0))
        elif final == '@':
            self.insert_chars(P())
        elif final == 'P':
            self.delete_chars(P())
        elif final == 'X':
            self.erase_chars(P())
        elif final == 'L':
            self.insert_lines(P())
        elif final == 'M':
            self.delete_lines(P())
        elif final == 'S':
            self.scroll_up(P())
        elif final == 'T':
            if len(params) <= 1:
                self.scroll_down(P())
        elif final == 'I':
            self._tab_forward(P())
        elif final == 'Z':
            self._tab_back(P())
        elif final == 'b':
            for _ in range(min(P(), self.cols * self.rows)):
                self._put(self._last_char)
        elif final == 'c':
            if P(0, 0) == 0:
                self.respond('\x1b[?62;22c')
        elif final == 'g':
            if P(0, 0) == 0:
                self.tabs.discard(self.x)
            elif P(0, 0) == 3:
                self.tabs.clear()
        elif final in 'hl':
            on = final == 'h'
            for m in params:
                if m == 4:
                    self.insert = on
                elif m == 8:
                    # BDSM (ECMA-48): h = ضمنی (ترمینال می‌چیند)، l = صریح (برنامه چیده)
                    self.bidi_explicit = not on
                elif m == 20:
                    self.lnm = on
        elif final == 'n':
            if P(0, 0) == 5:
                self.respond('\x1b[0n')
            elif P(0, 0) == 6:
                self.respond('\x1b[%d;%dR' % (self._report_row(), self.x + 1))
        elif final == 'r':
            top, bottom = P(0) - 1, P(1, self.rows) - 1
            bottom = min(bottom, self.rows - 1)
            if top < bottom:
                self.top, self.bottom = top, bottom
                self.cursor_position(1, 1)
        elif final == 's':
            self.save_cursor()
        elif final == 'u':
            self.restore_cursor()
        elif final == 't':
            self._window_op(params)

    def _window_op(self, params):
        op = params[0] if params else 0
        if op == 18:
            self.respond('\x1b[8;%d;%dt' % (self.rows, self.cols))
        elif op == 14:
            w, h = self.cell_size
            self.respond('\x1b[4;%d;%dt' % (int(self.rows * h), int(self.cols * w)))
        elif op == 16:
            w, h = self.cell_size
            self.respond('\x1b[6;%d;%dt' % (int(h), int(w)))
        elif op == 22:
            if len(self.title_stack) < 10:
                self.title_stack.append(self.title)
        elif op == 23:
            if self.title_stack:
                self.title = self.title_stack.pop()
                self.on_title(self.title)

    cell_size = (8, 16)  # لایهٔ نمایش اندازهٔ واقعی خانه را می‌گذارد

    def _report_mode(self, m, private):
        if private:
            values = {
                1: self.app_cursor, 5: self.reverse_video, 6: self.origin, 7: self.autowrap,
                9: self.mouse_mode == 9, 12: bool(self.cursor_blink), 25: self.cursor_visible,
                47: self.using_alt, 1047: self.using_alt, 1049: self.using_alt,
                1000: self.mouse_mode == 1000, 1002: self.mouse_mode == 1002,
                1003: self.mouse_mode == 1003, 1004: self.focus_events,
                1005: self.mouse_utf8, 1006: self.mouse_sgr, 1007: self.alt_scroll,
                1015: self.mouse_urxvt, 2004: self.bracketed_paste,
                2026: self.synchronized, 2031: self.theme_reports}
            state = (1 if values[m] else 2) if m in values else 0
            self.respond('\x1b[?%d;%d$y' % (m, state))
        else:
            values = {4: self.insert, 8: not self.bidi_explicit, 20: self.lnm}
            state = (1 if values[m] else 2) if m in values else 0
            self.respond('\x1b[%d;%d$y' % (m, state))

    def _report_row(self):
        return self.y + 1 - (self.top if self.origin else 0)

    def set_dark(self, dark):
        if dark != self.dark:
            self.dark = dark
            if self.theme_reports:
                self._report_theme()

    def _report_theme(self):
        self.respond('\x1b[?997;%dn' % (1 if self.dark else 2))

    def _set_private_mode(self, m, on):
        if m == 2031:
            self.theme_reports = on
        elif m == 1:
            self.app_cursor = on
        elif m == 5:
            if self.reverse_video != on:
                self.reverse_video = on
                self.on_colors()
        elif m == 6:
            self.origin = on
            self.cursor_position(1, 1)
        elif m == 7:
            self.autowrap = on
        elif m == 12:
            self.cursor_blink = on
        elif m == 25:
            self.cursor_visible = on
        elif m in (47, 1047):
            self._switch_screen(on, clear=(m == 1047))
        elif m == 1049:
            if on:
                self.save_cursor()
                self._switch_screen(True, clear=True)
            else:
                self._switch_screen(False)
                self.restore_cursor()
        elif m in (9, 1000, 1002, 1003):
            self.mouse_mode = m if on else 0
        elif m == 1005:
            self.mouse_utf8 = on
        elif m == 1006:
            self.mouse_sgr = on
        elif m == 1015:
            self.mouse_urxvt = on
        elif m == 1007:
            self.alt_scroll = on
        elif m == 1004:
            self.focus_events = on
        elif m == 2004:
            self.bracketed_paste = on
        elif m == 2026:
            self.synchronized = on

    def _switch_screen(self, alt, clear=False):
        if alt == self.using_alt:
            return
        self.using_alt = alt
        self.lines = self.alt if alt else self.main
        if alt and clear:
            for i in range(self.rows):
                self.alt[i] = Line(self.cols)
        self.wrap_pending = False

    def _sgr(self, raw):
        fg, bg, fl, ulc, link = self.attr
        parts = raw.split(';') if raw else ['0']
        i = 0
        while i < len(parts):
            part = parts[i]
            i += 1
            if ':' in part:
                sub = [int(s) if s.isdigit() else 0 for s in part.split(':')]
                code = sub[0]
                if code in (38, 48, 58):
                    color = None
                    if len(sub) >= 3 and sub[1] == 5:
                        color = sub[2] & 255
                    elif len(sub) >= 5 and sub[1] == 2:
                        rgb = sub[3:6] if len(sub) >= 6 else sub[2:5]
                        color = tuple(v & 255 for v in rgb)
                    if code == 38:
                        fg = color
                    elif code == 48:
                        bg = color
                    else:
                        ulc = color
                elif code == 4:
                    style = sub[1] if len(sub) > 1 else 1
                    fl &= ~(UNDERLINE | UL_STYLES)
                    if style:
                        fl |= UNDERLINE | {2: UL_DOUBLE, 3: UL_CURLY, 4: UL_DOTTED,
                                           5: UL_DASHED}.get(style, 0)
                continue
            code = int(part) if part.isdigit() else 0
            if code in (38, 48, 58):
                color = None
                if i < len(parts) and parts[i] == '5' and i + 1 < len(parts):
                    color = int(parts[i + 1] or 0) & 255
                    i += 2
                elif i < len(parts) and parts[i] == '2' and i + 3 < len(parts):
                    color = tuple(int(v or 0) & 255 for v in parts[i + 1:i + 4])
                    i += 4
                else:
                    continue
                if code == 38:
                    fg = color
                elif code == 48:
                    bg = color
                else:
                    ulc = color
            elif code == 0:
                fg, bg, fl, ulc = None, None, 0, None
            elif code == 1:
                fl |= BOLD
            elif code == 2:
                fl |= DIM
            elif code == 3:
                fl |= ITALIC
            elif code == 4:
                fl = (fl & ~UL_STYLES) | UNDERLINE
            elif code == 21:
                fl = (fl & ~UL_STYLES) | UNDERLINE | UL_DOUBLE
            elif code in (5, 6):
                fl |= BLINK
            elif code == 7:
                fl |= REVERSE
            elif code == 8:
                fl |= HIDDEN
            elif code == 9:
                fl |= STRIKE
            elif code == 22:
                fl &= ~(BOLD | DIM)
            elif code == 23:
                fl &= ~ITALIC
            elif code == 24:
                fl &= ~(UNDERLINE | UL_STYLES)
            elif code == 25:
                fl &= ~BLINK
            elif code == 27:
                fl &= ~REVERSE
            elif code == 28:
                fl &= ~HIDDEN
            elif code == 29:
                fl &= ~STRIKE
            elif code == 53:
                fl |= OVERLINE
            elif code == 55:
                fl &= ~OVERLINE
            elif code == 59:
                ulc = None
            elif 30 <= code <= 37:
                fg = code - 30
            elif code == 39:
                fg = None
            elif 40 <= code <= 47:
                bg = code - 40
            elif code == 49:
                bg = None
            elif 90 <= code <= 97:
                fg = code - 90 + 8
            elif 100 <= code <= 107:
                bg = code - 100 + 8
        self.attr = (fg, bg, fl, ulc, link)

    # ------------------------------------------------------------ نوشتن
    def _put(self, ch):
        if ch in VIM_SAFE:
            ch, w = VIM_SAFE[ch], 0
        elif ch == HAIR_ZWNJ:
            ch, w = '\u200c', 1
        elif ch in VIM_SAFE_OLD:
            ch, w = VIM_SAFE_OLD[ch], 1
        else:
            w = self._width(ch)
        if w == 0:
            self._combine(ch)
            return
        if self.charsets[self.gl] == '0':
            ch = DEC_GRAPHICS.get(ch, ch)
        cols = self.cols
        if self.wrap_pending:
            self.wrap_pending = False
            if self.autowrap:
                self.lines[self.y].wrapped = True
                self.x = 0
                self.index()
        if w == 2 and self.x >= cols - 1:
            if self.autowrap and cols > 1:
                self.lines[self.y].cells[self.x] = [' ', self.attr]
                self.lines[self.y].wrapped = True
                self.x = 0
                self.index()
            else:
                ch, w = ' ', 1
        line = self.lines[self.y]
        line.explicit = self.bidi_explicit
        cells = line.cells
        x = self.x
        if self.insert:
            cells[x:x] = [[' ', self.attr] for _ in range(w)]
            del cells[cols:]
        # اگر نیمی از یک کاراکتر دوخانه‌ای بازنویسی شود، نیمهٔ دیگر را پاک کن
        if cells[x][0] == '' and x > 0:
            cells[x - 1][0] = ' '
        if x + w < cols and cells[x + w][0] == '':
            cells[x + w][0] = ' '
        cells[x] = [ch, self.attr]
        if w == 2:
            cells[x + 1] = ['', self.attr]
        self._last_char = ch
        nx = x + w
        if nx >= cols:
            self.x = cols - 1
            self.wrap_pending = True
        else:
            self.x = nx

    def _combine(self, ch):
        """اعراب، نیم‌فاصله (ZWNJ)، ZWJ و نشانه‌های جهت به خانهٔ قبلی می‌چسبند
        تا در شکل‌دهی حروف از دست نروند."""
        x = self.x if self.wrap_pending else self.x - 1
        line = self.lines[self.y]
        if x < 0:
            # ابتدای سطر: اگر سطر قبلی به این سطر شکسته شده، به انتهای آن بچسبان
            if self.y > 0 and self.lines[self.y - 1].wrapped:
                line = self.lines[self.y - 1]
                x = self.cols - 1
            else:
                return
        cell = line.cells[x]
        if cell[0] == '' and x > 0:
            cell = line.cells[x - 1]
        if len(cell[0]) < 32:
            cell[0] += ch

    # ------------------------------------------------------------ حرکت
    def linefeed(self):
        self.index()
        if self.lnm:
            self.x = 0

    def index(self):
        self.wrap_pending = False
        if self.y == self.bottom:
            self.scroll_up(1)
        elif self.y < self.rows - 1:
            self.y += 1

    def reverse_index(self):
        self.wrap_pending = False
        if self.y == self.top:
            self.scroll_down(1)
        elif self.y > 0:
            self.y -= 1

    def _push_history(self, line):
        line.clen = -1
        self.history.append(line)
        self.history_pushed += 1

    def scroll_up(self, n):
        n = min(n, self.bottom - self.top + 1)
        lines = self.lines
        for _ in range(n):
            line = lines.pop(self.top)
            if self.top == 0 and not self.using_alt:
                self._push_history(line)
            lines.insert(self.bottom, self._blank_line())

    def scroll_down(self, n):
        n = min(n, self.bottom - self.top + 1)
        lines = self.lines
        for _ in range(n):
            lines.pop(self.bottom)
            lines.insert(self.top, self._blank_line())

    def cursor_position(self, row, col):
        row -= 1
        if self.origin:
            row = min(max(row + self.top, self.top), self.bottom)
        else:
            row = min(max(row, 0), self.rows - 1)
        self.y = row
        self.x = min(max(col - 1, 0), self.cols - 1)
        self.wrap_pending = False

    def cursor_up(self, n):
        lim = self.top if self.y >= self.top else 0
        self.y = max(lim, self.y - n)
        self.wrap_pending = False

    def cursor_down(self, n):
        lim = self.bottom if self.y <= self.bottom else self.rows - 1
        self.y = min(lim, self.y + n)
        self.wrap_pending = False

    def cursor_forward(self, n):
        self.x = min(self.cols - 1, self.x + n)
        self.wrap_pending = False

    def cursor_back(self, n):
        self.x = max(0, self.x - n)
        self.wrap_pending = False

    def _tab_forward(self, n):
        for _ in range(n):
            stops = [t for t in self.tabs if t > self.x]
            self.x = min(stops) if stops else self.cols - 1
        self.x = min(self.x, self.cols - 1)
        self.wrap_pending = False

    def _tab_back(self, n):
        for _ in range(n):
            stops = [t for t in self.tabs if t < self.x]
            self.x = max(stops) if stops else 0
        self.wrap_pending = False

    def save_cursor(self):
        self.saved[self.using_alt] = (
            self.x, self.y, self.attr, self.origin, self.wrap_pending,
            list(self.charsets), self.gl, self.autowrap)

    def restore_cursor(self):
        s = self.saved[self.using_alt]
        if s is None:
            self.x = self.y = 0
            self.attr = DEFAULT_ATTR
            self.wrap_pending = False
            return
        (x, y, self.attr, self.origin, self.wrap_pending,
         charsets, self.gl, self.autowrap) = s
        self.charsets = list(charsets)
        self.x = min(x, self.cols - 1)
        self.y = min(y, self.rows - 1)

    # ------------------------------------------------------------ پاک‌کردن
    def _blank_cells(self, n):
        a = self._blank_attr()
        return [[' ', a] for _ in range(n)]

    def erase_line(self, mode):
        line = self.lines[self.y]
        cells = line.cells
        if mode == 0:
            cells[self.x:] = self._blank_cells(self.cols - self.x)
            line.wrapped = False
        elif mode == 1:
            cells[:self.x + 1] = self._blank_cells(self.x + 1)
        elif mode == 2:
            line.cells = self._blank_cells(self.cols)
            line.wrapped = False
        self.wrap_pending = False

    def erase_display(self, mode):
        if mode == 0:
            self.erase_line(0)
            for i in range(self.y + 1, self.rows):
                self.lines[i] = self._blank_line()
        elif mode == 1:
            self.erase_line(1)
            for i in range(self.y):
                self.lines[i] = self._blank_line()
        elif mode == 2:
            for i in range(self.rows):
                self.lines[i] = self._blank_line()
        elif mode == 3:
            self.history.clear()

    def clear_history(self):
        self.history.clear()

    def insert_chars(self, n):
        cells = self.lines[self.y].cells
        cells[self.x:self.x] = self._blank_cells(min(n, self.cols - self.x))
        del cells[self.cols:]
        self.wrap_pending = False

    def delete_chars(self, n):
        cells = self.lines[self.y].cells
        n = min(n, self.cols - self.x)
        del cells[self.x:self.x + n]
        cells.extend(self._blank_cells(n))
        self.wrap_pending = False

    def erase_chars(self, n):
        n = min(n, self.cols - self.x)
        self.lines[self.y].cells[self.x:self.x + n] = self._blank_cells(n)
        self.wrap_pending = False

    def insert_lines(self, n):
        if not (self.top <= self.y <= self.bottom):
            return
        for _ in range(min(n, self.bottom - self.y + 1)):
            self.lines.pop(self.bottom)
            self.lines.insert(self.y, self._blank_line())
        self.x = 0
        self.wrap_pending = False

    def delete_lines(self, n):
        if not (self.top <= self.y <= self.bottom):
            return
        for _ in range(min(n, self.bottom - self.y + 1)):
            self.lines.pop(self.y)
            self.lines.insert(self.bottom, self._blank_line())
        self.x = 0
        self.wrap_pending = False

    # ------------------------------------------------------------ اندازه
    def set_scrollback(self, n):
        """n=None یعنی تاریخچهٔ نامحدود."""
        if self.history.maxlen != n:
            self.history = deque(self.history, maxlen=n)

    def resize(self, cols, rows):
        if cols == self.cols and rows == self.rows:
            return
        self._resize_alt(cols, rows)
        self._reflow_main(cols, rows)
        self.cols, self.rows = cols, rows
        self.top, self.bottom = 0, rows - 1
        self.x = min(self.x, cols - 1)
        self.y = min(max(self.y, 0), rows - 1)
        self.wrap_pending = False
        self.tabs = set(range(8, cols, 8))
        s = self.saved[True]
        if s is not None:
            self.saved[True] = (min(s[0], cols - 1), min(s[1], rows - 1)) + s[2:]

    def _resize_alt(self, cols, rows):
        buf = self.alt
        for line in buf:
            line.resize(cols)
        active = self.using_alt
        cur_y = self.y if active else len(buf) - 1
        if rows < len(buf):
            excess = len(buf) - rows
            drop_bottom = min(excess, len(buf) - 1 - cur_y)
            if drop_bottom:
                del buf[len(buf) - drop_bottom:]
            drop_top = excess - drop_bottom
            del buf[:drop_top]
            if active:
                self.y -= drop_top
        elif rows > len(buf):
            buf.extend(Line(cols) for _ in range(rows - len(buf)))

    def _clen(self, line, cache):
        if not cache:
            return content_len(line.cells)
        if line.clen < 0:
            line.clen = content_len(line.cells)
        return line.clen

    def _reflow_main(self, cols, rows):
        """بازپیچی صفحهٔ اصلی و تاریخچه با پهنای تازه (مثل VTE): سطرهای منطقی که
        شکسته شده بودند دوباره به هم می‌چسبند و با پهنای جدید شکسته می‌شوند."""
        active = not self.using_alt
        if active:
            cx, cy = self.x, self.y
        else:
            s = self.saved[False]
            cx, cy = (s[0], s[1]) if s else (0, 0)
        hist = self.history
        dropped = self.history_pushed - len(hist)
        screen = self.main
        cy = min(cy, len(screen) - 1)
        last = len(screen) - 1
        # سطرهای خالی زیر مکان‌نما دور ریخته می‌شوند (بعداً دوباره ساخته می‌شوند)
        while last > cy and not screen[last - 1].wrapped and content_len(screen[last].cells) == 0:
            last -= 1
        nh = len(hist)
        src = list(hist)
        src.extend(screen[:last + 1])
        cur = nh + cy
        out = []
        cur_out = None
        i, n = 0, len(src)
        while i < n:
            j = i
            while j < n - 1 and src[j].wrapped:
                j += 1
            if i == j and i != cur:
                ln = src[i]
                if len(ln.cells) <= cols or self._clen(ln, i < nh) <= cols:
                    ln.wrapped = False
                    out.append(ln)
                    i += 1
                    continue
            cells = []
            off = None
            for k in range(i, j + 1):
                if k == cur:
                    off = len(cells) + cx
                cells.extend(src[k].cells)
            end = content_len(cells)
            if off is not None:
                end = max(end, min(off, len(cells)))
            del cells[end:]
            explicit = src[i].explicit
            starts = []
            pos, L = 0, len(cells)
            while True:
                e = pos + cols
                if e < L and cells[e][0] == '' and e - 1 > pos:
                    e -= 1  # نویسهٔ دوخانه‌ای دو تکه نمی‌شود
                piece = cells[pos:e]
                if len(piece) < cols:
                    piece.extend([' ', DEFAULT_ATTR] for _ in range(cols - len(piece)))
                line = Line(0)
                line.cells = piece
                line.explicit = explicit
                starts.append(pos)
                out.append(line)
                if e >= L:
                    break
                line.wrapped = True
                pos = e
            if off is not None:
                k = bisect.bisect_right(starts, off) - 1
                x = off - starts[k]
                idx = len(out) - len(starts) + k
                if x >= cols:
                    out[idx].wrapped = True
                    out.insert(idx + 1, Line(cols))
                    idx, x = idx + 1, x - cols
                cur_out = (idx, min(x, cols - 1))
            i = j + 1
        total = len(out)
        start = max(0, total - rows)
        if cur_out is not None and cur_out[0] < start:
            start = cur_out[0]
        screen_lines = out[start:start + rows]
        for ln in screen_lines:
            ln.resize(cols)
        while len(screen_lines) < rows:
            screen_lines.append(Line(cols))
        new_hist = out[:start]
        self.history = deque(new_hist, maxlen=hist.maxlen)
        self.history_pushed = dropped + len(new_hist)
        self.main[:] = screen_lines
        if cur_out is None:
            cur_out = (start, 0)
        ny, nx = cur_out[0] - start, cur_out[1]
        if active:
            self.y, self.x = ny, nx
        elif self.saved[False] is not None:
            self.saved[False] = (nx, ny) + self.saved[False][2:]
