"""ویجت نمایش ترمینال با پشتیبانی کامل از متن راست‌به‌چپ.

سطرهایی که فقط متن چپ‌به‌راست دارند روی شبکهٔ ثابت خانه‌ها کشیده می‌شوند
(تا برنامه‌هایی مثل vim و htop دقیق بمانند). هر سطری که حرف راست‌به‌چپ دارد
یک‌جا به Pango داده می‌شود تا الگوریتم دوسویهٔ یونیکد، اتصال حروف (HarfBuzz)
و فونت فارسی کامل اعمال شود؛ مکان‌نما و انتخاب متن با نگاشت منطقی↔دیداری
روی همان چیدمان قرار می‌گیرند.
"""

import bisect
import codecs
import fcntl
import html
import locale
import math
import os
import pwd
import re
import shlex
import signal
import struct
import subprocess
import termios
import time
import unicodedata

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Pango', '1.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango, PangoCairo  # noqa: E402

from settings import THEME_COLORS  # noqa: E402
from vt import (BLINK, BOLD, DIM, HIDDEN, ITALIC, OVERLINE, REVERSE, STRIKE,  # noqa: E402
                UL_CURLY, UL_DOUBLE, UNDERLINE, Terminal)

SCALE = Pango.SCALE
PAD = 6
# نوع اتصال حروف عربی‌نویس (ArabicShaping.txt یونیکد): «R» فقط به حرف پیشین می‌چسبد
# (ا د ر ز ژ و …)، «D» به هر دو سو؛ تطویل و ZWJ هر دو سو را وصل می‌کنند
_JOIN_R = frozenset(map(chr, (
    *range(0x622, 0x626), 0x627, 0x629, *range(0x62F, 0x633), 0x648, *range(0x671, 0x674),
    *range(0x675, 0x678), *range(0x688, 0x69A), 0x6C0, *range(0x6C3, 0x6CC), 0x6CD, 0x6CF,
    0x6D2, 0x6D3, 0x6D5, 0x6EE, 0x6EF, *range(0x759, 0x75C), 0x76B, 0x76C, 0x771, 0x773,
    0x774, 0x778, 0x779)))
_JOIN_D = frozenset(map(chr, (
    0x620, 0x626, 0x628, *range(0x62A, 0x62F), *range(0x633, 0x640), *range(0x641, 0x648),
    0x649, 0x64A, 0x66E, 0x66F, *range(0x678, 0x688), *range(0x69A, 0x6C0), 0x6C1, 0x6C2,
    0x6CC, 0x6CE, 0x6D0, 0x6D1, *range(0x6FA, 0x6FD), 0x6FF, *range(0x750, 0x780)))) - _JOIN_R
_JOIN_C = frozenset('ـ‍')

RTL_RE = re.compile('[֐-ࣿיִ-﷿ﹰ-ﻼ\U00010800-\U00010fff\U0001e800-\U0001efff]')
# نشانهٔ آغاز سطر: واژهٔ نخست و پس از آن فاصله
LEAD_RE = re.compile('([^ \u00a0]+)[ \u00a0]+')
# نویسه‌های اعلان؛ عدد و نشانه‌های دیگر آغاز سطر (۱۲، ?، (1)، - …) بخشی از خود متن‌اند
# و همراه آن جابه‌جا می‌شوند
# نشانهٔ فهرست در آغاز متن: همراه متن جابه‌جا می‌شود ولی بیرون لبهٔ متن می‌ماند
HANG_RE = re.compile(r'(?:[•◦▪‣·∙*+\-–]|[0-9۰-۹]{1,3}[.)])[ \u00a0]+')
PROMPT_CHARS = frozenset('❯›»>$#%⎿⏺●➜λ❱▶➤→')

# نشانی‌هایی که با Ctrl+کلیک باز می‌شوند (مثل VTE)
URL_RE = re.compile(
    r"(?:(?:https?|ftp|sftp|ssh|file|git|news|telnet)://|www\d{0,3}\.|ftp\.|mailto:)"
    r"[^\s<>\"'`‌-‏]*[^\s<>\"'`.,;:!?‌-‏)\]}»؛،]"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

# فرم‌های نمایشی عربی (U+FB50–FDFF، U+FE70–FEFF) را برنامه‌هایی مثل vim خودشان
# می‌سازند؛ آن‌ها را به حرف پایه برمی‌گردانیم تا HarfBuzz درست شکل‌دهی کند.
PRESENTATION_RE = re.compile('[ﭐ-﷿ﹰ-ﻼ]')

ZOOM_STEPS = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.33, 1.44, 1.6, 1.8,
              2.0, 2.5, 3.0]


def unshape(text):
    if PRESENTATION_RE.search(text):
        return PRESENTATION_RE.sub(lambda m: unicodedata.normalize('NFKC', m.group()), text)
    return text


def join_kind(cell):
    """(می‌تواند به حرف پیشین بچسبد؟، به حرف بعدی؟) برای متن یک خانه؛ اعراب نادیده
    گرفته می‌شوند و نیم‌فاصلهٔ پس از حرف اتصال به بعدی را می‌بُرد. «لا» ساخته‌شده
    (فرم نمایشی) دو حرف در یک خانه است: سر و تهش جدا سنجیده می‌شوند."""
    text = unshape(cell)
    letters = [ch for ch in text if not unicodedata.combining(ch) and ch not in '‌‎‏']
    if not letters:
        return False, False
    first, last = letters[0], letters[-1]
    back = first in _JOIN_D or first in _JOIN_R or first in _JOIN_C
    fwd = (last in _JOIN_D or last in _JOIN_C) and '‌' not in text
    return back, fwd


IS_DARK = True


def apply_theme(dark):
    """تیره/روشن بودن تم؛ پس از آن هر نما refresh_theme() می‌شود."""
    global IS_DARK
    IS_DARK = dark


def _hex(c):
    return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))


def _to_hex(rgb):
    return '#%02x%02x%02x' % tuple(round(v * 255) for v in rgb)


def _build_palette(pal16):
    pal = [_hex(c) for c in pal16]
    steps = [0, 95, 135, 175, 215, 255]
    for r in steps:
        for g in steps:
            for b in steps:
                pal.append((r / 255, g / 255, b / 255))
    for i in range(24):
        v = (8 + i * 10) / 255
        pal.append((v, v, v))
    return pal


def _luminance(rgb):
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


# نمایش چندخانه‌ای یک نویسهٔ نامرئی: vim نیم‌فاصله را «<200c>» و پایتون «\\u200c»
# نشان می‌دهد؛ مکان‌نما با یک کلید از روی کل آن رد می‌شود
ESCAPED_CHAR_RE = re.compile(r'<(?:20[0-6][0-9a-f]|feff)>|\\u(?:20[0-6][0-9a-f]|feff)', re.I)

CURSOR_KEYS = {'Up': 'A', 'Down': 'B', 'Right': 'C', 'Left': 'D', 'Home': 'H', 'End': 'F',
               'KP_Up': 'A', 'KP_Down': 'B', 'KP_Right': 'C', 'KP_Left': 'D',
               'KP_Home': 'H', 'KP_End': 'F'}
TILDE_KEYS = {'Insert': 2, 'Page_Up': 5, 'Page_Down': 6,
              'KP_Insert': 2, 'KP_Page_Up': 5, 'KP_Page_Down': 6,
              'F5': 15, 'F6': 17, 'F7': 18, 'F8': 19, 'F9': 20, 'F10': 21,
              'F11': 23, 'F12': 24}
SS3_KEYS = {'F1': 'P', 'F2': 'Q', 'F3': 'R', 'F4': 'S'}
# صفحه‌کلید عددی در حالت «برنامه» (DECKPAM)
KEYPAD_APP = {'KP_Enter': 'M', 'KP_Add': 'k', 'KP_Subtract': 'm', 'KP_Multiply': 'j',
              'KP_Divide': 'o', 'KP_Separator': 'l', 'KP_Equal': 'X'}
CTRL_SYMBOLS = {'@': '\x00', ' ': '\x00', '2': '\x00', '`': '\x00', '[': '\x1b', '3': '\x1b',
                '\\': '\x1c', '4': '\x1c', ']': '\x1d', '5': '\x1d', '^': '\x1e', '6': '\x1e',
                '~': '\x1e', '_': '\x1f', '7': '\x1f', '/': '\x1f', '-': '\x1f', '8': '\x7f',
                '?': '\x7f'}
CURSOR_SHAPES = {'block': 2, 'underline': 4, 'ibeam': 6}


def lead_marker(text, gutter=False):
    """طول نشانهٔ آغاز سطر یا 0: اعلان («$ »، «❯ »، «> ») یا شمارهٔ سطر ستون vim. نشانه
    جهت ندارد؛ برنامه آن را در ستون خودش گذاشته و همان‌جا می‌ماند. عددی که کاربر اول
    متن نوشته نشانه نیست، پس عدد تنها وقتی شمارهٔ سطر است که gutter باشد (تورفته و
    رنگش با متن پس از آن فرق دارد)."""
    m = LEAD_RE.match(text)
    if not m:
        return 0
    token = m.group(1)
    if all(ch in PROMPT_CHARS for ch in token):
        return m.end()
    if gutter and token.isascii() and token.isdigit():
        return m.end()
    return 0


def paragraph_is_rtl(text, mode):
    """جهت پاراگراف: auto بر اساس نخستین حرف قوی؛ متن تایپ‌شده پس از اعلان بر اساس
    بیشتر واژه‌ها (اعلان سر جایش در چپ می‌ماند و فقط متن پس از آن جابه‌جا می‌شود)."""
    if mode == 'rtl':
        return True
    if mode == 'ltr':
        return False
    s = text.lstrip()
    if not s:
        return False
    k = lead_marker(s)
    if k:
        return words_rtl(s[k:])
    for ch in s:
        d = unicodedata.bidirectional(ch[0])
        if d == 'L':
            return False
        if d in ('R', 'AL'):
            return True
    return False


def words_rtl(text):
    """جهت بر اساس بیشتر واژه‌ها، نه نخستین حرف: «farsiterm رو ببین» راست‌به‌چپ است."""
    if '\u200f' in text or '\u200e' in text:
        return paragraph_is_rtl(text, 'auto')
    r = l = 0
    for word in text.split():
        # جهت واژه از نخستین حرف قوی‌اش: print("سلام") لاتین است
        d = next((d for d in map(unicodedata.bidirectional, word) if d in ('L', 'R', 'AL')), None)
        if d in ('R', 'AL'):
            r += 1
        elif d == 'L':
            l += 1
    return r > 0 and r >= l


def _locale_utf8(name):
    """آیا این locale روی سیستم نصب است و نویسه‌هایش UTF-8 است؟"""
    old = locale.setlocale(locale.LC_CTYPE)
    try:
        locale.setlocale(locale.LC_CTYPE, name)
        return locale.nl_langinfo(locale.CODESET).upper().replace('-', '') == 'UTF8'
    except locale.Error:
        return False
    finally:
        locale.setlocale(locale.LC_CTYPE, old)


def utf8_ctype(env, encoding):
    """اگر locale نویسه‌ای پوسته کار نکند (مثلاً LANG=fa_IR.UTF-8 بدون بستهٔ
    glibc-langpack-fa) یا UTF-8 نباشد، bash هر حرف فارسی را دو ستون می‌شمارد و سطر
    را زود و به‌هم‌ریخته می‌شکند؛ پس LC_CTYPE را C.UTF-8 می‌کنیم (پیام‌ها و قالب‌ها
    دست نمی‌خورند)."""
    if encoding.upper().replace('-', '') != 'UTF8':
        return
    var = next((k for k in ('LC_ALL', 'LC_CTYPE', 'LANG') if env.get(k)), None)
    if var and _locale_utf8(env[var]):
        return
    for name in ('C.UTF-8', 'en_US.UTF-8'):
        if _locale_utf8(name):
            env['LC_ALL' if var == 'LC_ALL' else 'LC_CTYPE'] = name
            return


def _normalize_url(url):
    if '://' in url or url.startswith('mailto:'):
        return url
    if '@' in url and not url.startswith(('www', 'ftp.')):
        return 'mailto:' + url
    return ('ftp://' if url.startswith('ftp.') else 'http://') + url



def latin_key(display, keyval, keycode, state):
    """keyval همان کلید فیزیکی در نخستین چیدمان لاتینِ فعال (مثلاً us وقتی چیدمان
    فارسی است) و مادیفایرهای مصرف‌شده‌اش؛ اگر کلید خودش لاتین است دست نمی‌خورد."""
    if keyval < 0x100 or Gdk.keyval_to_unicode(keyval) < 0x80:
        return keyval, 0
    for group in range(4):
        ok, kv, _g, _lvl, consumed = display.translate_key(keycode, state, group)
        if ok and 0x20 < kv < 0x100:
            return kv, consumed
    return keyval, 0

class TerminalView(Gtk.DrawingArea):
    __gsignals__ = {
        'title-changed': (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        'child-exited': (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        'scroll-changed': (GObject.SignalFlags.RUN_FIRST, None, ()),
        'bell': (GObject.SignalFlags.RUN_FIRST, None, ()),
        'notification': (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        'read-only-changed': (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, settings, profile, cwd=None, command=None, zoom=1.0):
        super().__init__()
        self.settings = settings     # تنظیمات سراسری (جهت پاراگراف و …)
        self.profile = profile
        self.zoom = zoom
        self.set_focusable(True)
        self.set_can_focus(True)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._pointer = 'text'
        self.set_cursor_from_name('text')

        p = profile
        self.term = Terminal(80, 24, p['scrollback'] if p['limit_scrollback'] else None)
        self.term.respond = self.write
        self.term.on_title = lambda t: self.emit('title-changed', t)
        self.term.on_bell = self._bell
        self.term.on_notify = lambda title, body: self.emit('notification', title, body)
        self.term.on_colors = self._colors_changed
        self.term.query_color = self._query_color
        self.term.parse_color_name = self._parse_color_name
        self.term.dark = IS_DARK
        self.scroll_offset = 0
        self.focused = False
        self.read_only = False
        self.sel_anchor = None
        self.sel_end = None
        self.sel_block = False
        self.selecting = False
        self.row_info = []
        self.row_segs = []
        self._out_seq = 0           # شمار خروجی‌های برنامه (برای کلیدهای جهت‌نما)
        self._arrow_last = None     # آخرین جابه‌جایی دیداری که هنوز شاید پاسخ نگرفته
        self._no_end = None         # سطری که برنامه مکان‌نما را پس از آخرین حرفش نمی‌گذارد
        self._edges = {}
        self._walls = frozenset()
        self.hover = None             # (شروع، پایان، نشانی) پیوند زیر ماوس
        self.search_re = None
        self.exited = False
        self._scroll_acc = 0.0
        self._outbuf = b''
        self._out_watch = None
        self._io_watch = None
        self._sync_timer = None
        self._resize_timer = None
        self._pending_size = None
        self._flash = False
        self._blink_visible = True
        self._text_blink_off = False
        self._has_blink = False
        self._last_activity = time.monotonic()
        self._press = None
        self._mouse_button = None
        self._last_motion = None
        self._last_xy = (0, 0)
        self.fd = None
        self.proc = None
        self._attr_cache = {}
        self._cell_cache = {}         # چیدمان نویسه‌ها میان فریم‌ها (تایپ سریع‌تر)
        self._cwd_arg, self._command = cwd, command
        self.extra_menu = None        # بخش‌های اضافهٔ منوی راست‌کلیک (از پنجره)

        self._compute_colors()
        self.update_font()
        self.set_draw_func(self._draw)
        self.connect('resize', self._on_resize)

        self.im = Gtk.IMMulticontext()
        self.im.set_client_widget(self)
        self.im.set_use_preedit(False)
        self.im.connect('commit', lambda im, s: self._user_input(s))

        key = Gtk.EventControllerKey()
        key.connect('key-pressed', self._on_key_pressed)
        key.connect('key-released', self._on_key_released)
        self.add_controller(key)

        focus = Gtk.EventControllerFocus()
        focus.connect('enter', self._on_focus_in)
        focus.connect('leave', self._on_focus_out)
        self.add_controller(focus)

        click = Gtk.GestureClick(button=0)
        click.connect('pressed', self._on_pressed)
        click.connect('released', self._on_released)
        self.add_controller(click)

        motion = Gtk.EventControllerMotion()
        motion.connect('motion', self._on_motion)
        motion.connect('leave', lambda *a: self._set_hover(None))
        self.add_controller(motion)

        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect('scroll', self._on_scroll)
        self.add_controller(scroll)

        drop = Gtk.DropTarget.new(GObject.TYPE_NONE, Gdk.DragAction.COPY)
        drop.set_gtypes([Gdk.FileList, GObject.TYPE_STRING])
        drop.connect('drop', self._on_drop)
        self.add_controller(drop)

        self._setup_context_menu()
        self._blink_timer = GLib.timeout_add(self._blink_interval(), self._on_blink)
        self.connect('destroy', lambda *a: self._stop_timers())
        self._spawn()

    # ------------------------------------------------------------ فرایند
    def _argv(self):
        p = self.profile
        if self._command:
            return list(self._command)
        if p['use_custom_command'] and p['custom_command'].strip():
            try:
                return shlex.split(p['custom_command'])
            except ValueError:
                pass
        shell = os.environ.get('SHELL') or pwd.getpwuid(os.getuid()).pw_shell or '/bin/bash'
        return [shell, '-l'] if p['login_shell'] else [shell]

    def _spawn(self):
        master, slave = os.openpty()
        self.fd = None
        self._set_winsize(slave)
        env = dict(os.environ)
        env.update(TERM='xterm-256color', COLORTERM='truecolor', TERM_PROGRAM='farsiterm')
        for k in ('VTE_VERSION', 'COLUMNS', 'LINES'):
            env.pop(k, None)
        utf8_ctype(env, self.profile.get('encoding') or 'UTF-8')
        cwd = self._cwd_arg
        if not cwd or not os.path.isdir(cwd):
            cwd = os.path.expanduser('~')
        # setsid -c: نشست جدید و ترمینال کنترلی روی pty (بدون fork در پایتونِ چندنخی)
        try:
            self.proc = subprocess.Popen(['setsid', '-c'] + self._argv(), stdin=slave,
                                         stdout=slave, stderr=slave, cwd=cwd, env=env,
                                         close_fds=True)
        except OSError as e:
            os.close(slave)
            os.close(master)
            self.proc = None
            self.term.feed('\x1b[31m%s\x1b[0m\r\n' % e)
            GLib.idle_add(lambda: self._child_gone() and False)
            return
        os.close(slave)
        os.set_blocking(master, False)
        self.fd = master
        self.exited = False
        self._setup_encoding()
        self._junk_tail = b''
        self._io_watch = GLib.unix_fd_add_full(
            GLib.PRIORITY_DEFAULT, master,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR, self._on_io)

    def _setup_encoding(self):
        enc = self.profile.get('encoding') or 'UTF-8'
        try:
            codecs.lookup(enc)
        except LookupError:
            enc = 'UTF-8'
        self.encoding = enc
        self._utf8 = codecs.lookup(enc).name == 'utf-8'
        self._decoder = codecs.getincrementaldecoder(enc)('replace')

    def respawn(self):
        """اجرای دوبارهٔ فرمان (برای «اجرای دوباره» پس از پایان فرایند)."""
        self.close()
        self.term.feed('\x1b[0m\r\n')
        self._spawn()
        self.queue_draw()

    def _drop_vim_junk(self, data):
        """ترمینال درونی vim پس از نویسه‌های قالب بی‌پهنا (نیم‌فاصله، ZWJ، RLM…)
        بایت‌های نامعتبر «FF 00» می‌فرستد که به شکل «??» دیده می‌شدند؛ FF هرگز در
        UTF-8 نمی‌آید، پس دور ریختنش بی‌خطر است."""
        if not self._utf8:
            return data
        data = self._junk_tail + data
        self._junk_tail = b''
        if data.endswith(b'\xff'):
            data, self._junk_tail = data[:-1], b'\xff'
        return data.replace(b'\xff\x00', b'').replace(b'\xff', b'')

    def _set_winsize(self, fd=None):
        fd = self.fd if fd is None else fd
        if fd is None:
            return
        t = self.term
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack(
                'HHHH', t.rows, t.cols, int(t.cols * self.cell_w), int(t.rows * self.cell_h)))
        except OSError:
            pass

    def _on_io(self, fd, cond):
        try:
            data = os.read(fd, 1 << 16)
        except BlockingIOError:
            return True
        except OSError:
            data = b''
        if not data:
            self._io_watch = None
            self._child_gone()
            return False
        before = self.term.history_pushed
        self.term.feed(self._decoder.decode(self._drop_vim_junk(data)))
        self._out_seq += 1
        pushed = self.term.history_pushed - before
        if self.scroll_offset and pushed > 0:
            if self.profile['scroll_on_output']:
                self.scroll_offset = 0
            else:
                self.scroll_offset = min(self.scroll_offset + pushed, len(self.term.history))
        elif self.scroll_offset and self.profile['scroll_on_output']:
            self.scroll_offset = 0
            pushed = 1
        if pushed:
            self.emit('scroll-changed')
        if pushed or self.sel_anchor:
            self._clamp_selection()
        self._request_draw()
        return True

    def _request_draw(self):
        # حالت 2026 (خروجی هم‌گام): تا پایان به‌روزرسانی برنامه صبر کن، حداکثر ۲۰۰ میلی‌ثانیه
        if self.term.synchronized:
            if self._sync_timer is None:
                self._sync_timer = GLib.timeout_add(200, self._sync_timeout)
            return
        if self._sync_timer is not None:
            GLib.source_remove(self._sync_timer)
            self._sync_timer = None
        self.queue_draw()

    def _sync_timeout(self):
        self._sync_timer = None
        self.queue_draw()
        return False

    def _child_gone(self):
        status = 0
        if self.proc:
            try:
                rc = self.proc.wait(timeout=1)
                status = rc if rc is not None else 0
            except subprocess.TimeoutExpired:
                pass
        else:
            status = 127
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.exited = True
        self.emit('child-exited', status)

    def write(self, data):
        if self.fd is None:
            return
        if isinstance(data, str):
            data = data.encode(self.encoding, 'replace')
        self._outbuf += data
        self._flush_out()

    def _flush_out(self, *args):
        while self._outbuf:
            try:
                n = os.write(self.fd, self._outbuf)
            except BlockingIOError:
                break
            except OSError:
                self._outbuf = b''
                break
            self._outbuf = self._outbuf[n:]
        if self._outbuf and self._out_watch is None:
            self._out_watch = GLib.unix_fd_add_full(
                GLib.PRIORITY_DEFAULT, self.fd, GLib.IOCondition.OUT, self._on_writable)
        return False

    def _on_writable(self, fd, cond):
        self._out_watch = None
        self._flush_out()
        return False

    def cwd(self):
        try:
            return os.readlink('/proc/%d/cwd' % self.proc.pid)
        except (OSError, AttributeError):
            return self.term.cwd

    def has_foreground_job(self):
        if self.fd is None or self.exited:
            return False
        try:
            return os.tcgetpgrp(self.fd) != self.proc.pid
        except (OSError, AttributeError, TypeError):
            return False

    def foreground_name(self):
        try:
            pgrp = os.tcgetpgrp(self.fd)
            with open('/proc/%d/comm' % pgrp) as f:
                return f.read().strip()
        except (OSError, TypeError):
            return ''

    def close(self):
        for w in (self._io_watch, self._out_watch):
            if w:
                GLib.source_remove(w)
        self._io_watch = self._out_watch = None
        self._outbuf = b''
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGHUP)
            except OSError:
                pass
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def dispose_menus(self):
        self._stop_timers()
        self.im.focus_out()
        self.im.set_client_widget(None)
        if self.popover.get_parent() is not None:
            self.popover.unparent()

    def _stop_timers(self):
        for name in ('_blink_timer', '_sync_timer', '_resize_timer'):
            t = getattr(self, name, None)
            if t:
                GLib.source_remove(t)
                setattr(self, name, None)

    # ------------------------------------------------------------ نمایه
    def set_profile(self, profile):
        old_enc = self.profile.get('encoding')
        self.profile = profile
        if profile.get('encoding') != old_enc and self.fd is not None:
            self._setup_encoding()
        self.apply_profile()

    def apply_profile(self):
        """پس از هر تغییر نمایه: فونت، رنگ، تاریخچه و … دوباره خوانده می‌شوند."""
        p = self.profile
        self.term.ambiguous_wide = p['ambiguous_width'] == 'wide'
        self.set_scrollback(p['scrollback'] if p['limit_scrollback'] else None)
        if p.get('encoding') != getattr(self, 'encoding', None) and self.fd is not None:
            self._setup_encoding()
        self._compute_colors()
        self.update_font()

    # ------------------------------------------------------------ فونت و اندازه
    def update_font(self):
        p = self.profile
        size = max(4.0, p['font_size'] * self.zoom)
        self.font = Pango.FontDescription.from_string(
            '%s, %s %s' % (p['latin_font'], p['persian_font'], round(size, 1)))
        layout = self.create_pango_layout('M' * 100)
        layout.set_font_description(self.font)
        natural_w = layout.get_size()[0] / SCALE / 100
        # ارتفاع خانه با در نظر گرفتن فونت فارسی (دندانه‌ها و نقطه‌های زیر حروف)
        layout.set_text('Mgژگیچ|', -1)
        asc = layout.get_baseline() / SCALE
        desc = layout.get_size()[1] / SCALE - asc
        # نقطه‌های زیر «پ» و دندانه‌ها در Vazirmatn از فرورفتگی اسمی فونت پایین‌ترند؛
        # جوهر واقعی حروف فارسی هم در ارتفاع خانه حساب می‌شود تا بریده نشوند
        fa = self.create_pango_layout('‏آگژپچجیقﭘﭙ')
        fa.set_font_description(Pango.FontDescription.from_string(
            '%s %s' % (p['persian_font'], round(size, 1))))
        ink = fa.get_extents()[0]
        fa_base = fa.get_baseline() / SCALE
        asc = max(asc, fa_base - ink.y / SCALE)
        desc = max(desc, (ink.y + ink.height) / SCALE - fa_base)
        natural_h = max(1, math.ceil(asc + desc))
        self.cell_w = natural_w * max(1.0, float(p['cell_width_scale']))
        self.cell_h = max(1, round(natural_h * max(1.0, float(p['cell_height_scale']))))
        self.baseline = asc + (self.cell_h - natural_h) / 2
        self._spacing = self.cell_w - natural_w
        self.term.cell_size = (self.cell_w, self.cell_h)
        self._attr_cache.clear()
        self._cell_cache.clear()
        self._on_resize(self, self.get_width(), self.get_height())
        self.queue_draw()

    def set_zoom(self, zoom):
        self.zoom = min(max(zoom, ZOOM_STEPS[0]), ZOOM_STEPS[-1])
        self.update_font()

    def zoom_step(self, direction):
        if direction == 0:
            return self.set_zoom(1.0)
        if direction > 0:
            nxt = [z for z in ZOOM_STEPS if z > self.zoom + 1e-6]
        else:
            nxt = [z for z in ZOOM_STEPS if z < self.zoom - 1e-6]
        if nxt:
            self.set_zoom(nxt[0] if direction > 0 else nxt[-1])

    def natural_size(self, cols=80, rows=24):
        return int(cols * self.cell_w + 2 * PAD), int(rows * self.cell_h + 2 * PAD)

    def _on_resize(self, area, width, height):
        if width <= 0 or height <= 0:
            return
        cols = max(2, int((width - 2 * PAD) // self.cell_w))
        rows = max(1, int((height - 2 * PAD) // self.cell_h))
        # بازپیچی تاریخچهٔ بزرگ گران است: هنگام کشیدن لبهٔ پنجره حداکثر هر ۱۰۰
        # میلی‌ثانیه یک بار انجام می‌شود و اندازهٔ نهایی همیشه اعمال می‌شود
        self._pending_size = (cols, rows)
        if self._resize_timer is not None:
            return
        self._apply_size()
        if len(self.term.history) > 2000:
            self._resize_timer = GLib.timeout_add(100, self._resize_tick)

    def _resize_tick(self):
        self._resize_timer = None
        if self._pending_size != (self.term.cols, self.term.rows):
            self._apply_size()
            self._resize_timer = GLib.timeout_add(100, self._resize_tick)
        return False

    def _apply_size(self):
        cols, rows = self._pending_size
        if (cols, rows) != (self.term.cols, self.term.rows):
            reflowed = cols != self.term.cols
            self.term.resize(cols, rows)
            self._set_winsize()
            self.scroll_offset = min(self.scroll_offset, len(self.term.history))
            if reflowed:
                self.sel_anchor = self.sel_end = None
                self.hover = None
            self.emit('scroll-changed')
        self.queue_draw()

    # ------------------------------------------------------------ رنگ
    def _compute_colors(self):
        p = self.profile
        t = self.term
        if p['use_theme_colors']:
            tc = THEME_COLORS['dark' if IS_DARK else 'light']
            fg, bg = tc['foreground'], tc['background']
        else:
            fg, bg = p['foreground'], p['background']
        fg = t.dynamic_colors.get('10', fg)
        bg = t.dynamic_colors.get('11', bg)
        if t.reverse_video:
            fg, bg = bg, fg
        palette = _build_palette(p['palette'])
        for i, c in t.palette_override.items():
            palette[i] = _hex(c)
        self.palette = palette
        self.c_fg, self.c_bg = _hex(fg), _hex(bg)
        if p['cursor_colors_set']:
            self.c_cursor, self.c_cursor_fg = _hex(p['cursor_background']), _hex(p['cursor_foreground'])
        else:
            self.c_cursor, self.c_cursor_fg = self.c_fg, self.c_bg
        if '12' in t.dynamic_colors:
            self.c_cursor = _hex(t.dynamic_colors['12'])
        if p['highlight_colors_set']:
            self.c_sel_bg, self.c_sel_fg = _hex(p['highlight_background']), _hex(p['highlight_foreground'])
        else:
            dark_bg = _luminance(self.c_bg) < 0.5
            self.c_sel_bg = _hex('#3a5f8f' if dark_bg else '#b4cdef')
            self.c_sel_fg = None
        self.c_bold = None if p['bold_color_same'] else _hex(p['bold_color'])
        self.alpha = (1 - min(max(p['background_transparency'], 0), 100) / 100
                      if p['use_transparent_background'] else 1.0)
        self._attr_cache.clear()
        self._cell_cache.clear()

    def _colors_changed(self):
        if hasattr(self, 'c_fg'):
            self._compute_colors()
            self.queue_draw()

    def _query_color(self, key):
        if isinstance(key, int):
            return _to_hex(self.palette[key])
        return _to_hex({'10': self.c_fg, '11': self.c_bg, '12': self.c_cursor}[key])

    @staticmethod
    def _parse_color_name(name):
        rgba = Gdk.RGBA()
        if rgba.parse(name):
            return _to_hex((rgba.red, rgba.green, rgba.blue))
        return None

    def refresh_theme(self):
        self.term.set_dark(IS_DARK)
        self._compute_colors()
        self.queue_draw()

    def set_scrollback(self, n):
        t = self.term
        if t.history.maxlen != n:
            t.set_scrollback(n)
            self.scroll_offset = min(self.scroll_offset, len(t.history))
            self.emit('scroll-changed')

    def _color(self, c, default):
        if c is None:
            return default
        if isinstance(c, tuple):
            return (c[0] / 255, c[1] / 255, c[2] / 255)
        return self.palette[c]

    def _resolve(self, attr, selected):
        """(رنگ متن، رنگ زمینه، زمینه پیش‌فرض است؟، رنگ زیرخط) برای یک خانه."""
        key = (attr, selected, self._text_blink_off)
        r = self._attr_cache.get(key)
        if r is None:
            fg, bg, fl, ulc = attr[0], attr[1], attr[2], attr[3]
            if fl & BOLD and isinstance(fg, int) and fg < 8 and self.profile['bold_is_bright']:
                fg += 8
            fgc = self._color(fg, self.c_fg)
            if fl & BOLD and fg is None and self.c_bold:
                fgc = self.c_bold
            bgc = self._color(bg, self.c_bg)
            bg_default = bg is None
            if fl & DIM:
                fgc = tuple((a + b) / 2 for a, b in zip(fgc, bgc))
            if fl & REVERSE:
                fgc, bgc = bgc, fgc
                bg_default = False
            if selected:
                bgc = self.c_sel_bg
                if self.c_sel_fg:
                    fgc = self.c_sel_fg
                bg_default = False
            if fl & HIDDEN or (fl & BLINK and self._text_blink_off):
                fgc = bgc
            ulcc = None if ulc is None else self._color(ulc, fgc)
            r = self._attr_cache[key] = (fgc, bgc, bg_default, ulcc)
        return r

    def _font_attrs(self, a, start=0, end=0xFFFFFFFF):
        fl = a[2]
        attrs = []
        if fl & BOLD and self.profile['allow_bold']:
            attrs.append(Pango.attr_weight_new(Pango.Weight.BOLD))
        if fl & ITALIC:
            attrs.append(Pango.attr_style_new(Pango.Style.ITALIC))
        if fl & UNDERLINE:
            style = (Pango.Underline.DOUBLE if fl & UL_DOUBLE else
                     Pango.Underline.ERROR if fl & UL_CURLY else Pango.Underline.SINGLE)
            attrs.append(Pango.attr_underline_new(style))
            if a[3] is not None:
                c = self._color(a[3], self.c_fg)
                attrs.append(Pango.attr_underline_color_new(*(int(v * 65535) for v in c)))
        if fl & STRIKE:
            attrs.append(Pango.attr_strikethrough_new(True))
        if fl & OVERLINE:
            attrs.append(Pango.attr_overline_new(Pango.Overline.SINGLE))
        for at in attrs:
            at.start_index, at.end_index = start, end
        return attrs

    def _eff_attr(self, a, abs_row, col):
        """زیرخط پیوندِ زیر ماوس."""
        h = self.hover
        if h and h[0] <= (abs_row, col) < h[1]:
            return (a[0], a[1], a[2] | UNDERLINE, a[3], a[4])
        return a

    # ------------------------------------------------------------ دسترسی به سطرها
    def _dropped(self):
        return self.term.history_pushed - len(self.term.history)

    def _visible_line(self, r):
        hist = self.term.history
        idx = len(hist) - self.scroll_offset + r
        line = hist[idx] if idx < len(hist) else self.term.lines[idx - len(hist)]
        return line, self._dropped() + idx

    def _line_by_abs(self, abs_row):
        idx = abs_row - self._dropped()
        hist = self.term.history
        if idx < 0:
            return None
        if idx < len(hist):
            return hist[idx]
        idx -= len(hist)
        return self.term.lines[idx] if idx < len(self.term.lines) else None

    def _first_abs(self):
        return self._dropped()

    def _last_abs(self):
        return self._dropped() + len(self.term.history) + self.term.rows - 1

    def _paragraph_text(self, abs_row, line):
        """متن کل پاراگراف منطقی (سطرهای شکسته‌شده) برای تعیین جهت."""
        start = abs_row
        for _ in range(64):
            prev = self._line_by_abs(start - 1)
            if prev is None or not prev.wrapped:
                break
            start -= 1
        parts = []
        r = start
        for _ in range(128):
            ln = line if r == abs_row else self._line_by_abs(r)
            if ln is None:
                break
            parts.append(ln.text())
            if not ln.wrapped:
                break
            r += 1
        return ''.join(parts)

    def _paragraph_map(self, start, limit=None):
        """متن پاراگراف منطقی که از سطر start شروع می‌شود + نگاشت نویسه‌ها به خانه‌ها.
        خروجی: (متن، بخش‌ها، سطر بعدی)؛ هر بخش (آغاز در متن، سطر، ستون‌ها یا None
        وقتی هر خانه دقیقاً یک نویسه است)."""
        texts, segs = [], []
        off, r, last = 0, start, self._last_abs()
        while r <= last:
            line = self._line_by_abs(r)
            if line is None:
                break
            cells = line.cells
            text = ''.join(c[0] for c in cells)
            cols = None
            if len(text) != len(cells) or PRESENTATION_RE.search(text):
                parts, cols = [], []
                for col, (ch, _a) in enumerate(cells):
                    if ch == '':
                        continue
                    u = unshape(ch)
                    parts.append(u)
                    cols.extend([col] * len(u))
                text = ''.join(parts)
            segs.append((off, r, cols))
            texts.append(text)
            off += len(text)
            r += 1
            if not line.wrapped or (limit and r - start >= limit):
                break
        return ''.join(texts), segs, r

    @staticmethod
    def _map_pos(segs, i):
        k = bisect.bisect_right([sg[0] for sg in segs], i) - 1
        off, r, cols = segs[k]
        return (r, i - off if cols is None else cols[i - off])

    @staticmethod
    def _map_index(segs, abs_row, col):
        for off, r, cols in segs:
            if r == abs_row:
                if cols is None:
                    return off + col
                return off + cols.index(col) if col in cols else None
        return None

    def _paragraph_start(self, abs_row):
        start = abs_row
        first = self._first_abs()
        for _ in range(256):
            if start <= first:
                break
            prev = self._line_by_abs(start - 1)
            if prev is None or not prev.wrapped:
                break
            start -= 1
        return start

    def _end_pos(self, pos):
        r, c = pos
        line = self._line_by_abs(r)
        w = 2 if (line and c + 1 < len(line.cells) and line.cells[c + 1][0] == '') else 1
        return (r, c + w)

    def _sel_range(self, abs_row, ncols):
        if not self.sel_anchor or not self.sel_end or self.sel_anchor == self.sel_end:
            return None
        if self.sel_block:
            r0, r1 = sorted((self.sel_anchor[0], self.sel_end[0]))
            if not r0 <= abs_row <= r1:
                return None
            a, b = sorted((self.sel_anchor[1], self.sel_end[1]))
            return (a, b) if b > a else None
        (r0, c0), (r1, c1) = sorted((self.sel_anchor, self.sel_end))
        if abs_row < r0 or abs_row > r1:
            return None
        a = c0 if abs_row == r0 else 0
        b = c1 if abs_row == r1 else ncols
        return (a, b) if b > a else None

    def _clamp_selection(self):
        first = self._first_abs()
        for name in ('sel_anchor', 'sel_end'):
            v = getattr(self, name)
            if v and v[0] < first:
                setattr(self, name, (first, 0))

    # ------------------------------------------------------------ رسم
    def _cursor_blinks(self):
        st = self.term.cursor_style
        if st in (1, 3, 5):
            return True
        if st in (2, 4, 6):
            return False
        if self.term.cursor_blink is not None and self.profile['cursor_blink'] == 'system':
            return self.term.cursor_blink
        mode = self.profile['cursor_blink']
        if mode == 'system':
            return Gtk.Settings.get_default().props.gtk_cursor_blink
        return mode == 'on'

    def _blink_interval(self):
        return max(100, Gtk.Settings.get_default().props.gtk_cursor_blink_time // 2)

    def _text_blinks(self):
        mode = self.profile['text_blink']
        return (mode == 'always' or (mode == 'focused' and self.focused)
                or (mode == 'unfocused' and not self.focused))

    def _on_blink(self):
        text_ok = self._text_blinks()
        timeout = Gtk.Settings.get_default().props.gtk_cursor_blink_timeout
        cursor = (self.focused and self._cursor_blinks()
                  and time.monotonic() - self._last_activity < timeout)
        if cursor or (text_ok and self._has_blink):
            self._blink_visible = not self._blink_visible
            self.queue_draw()
        elif not self._blink_visible:
            self._blink_visible = True
            self.queue_draw()
        return True

    def _draw(self, area, cr, width, height):
        t = self.term
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(*self.c_bg, self.alpha)
        cr.paint()
        cr.restore()
        layout = self.create_pango_layout('')
        layout.set_font_description(self.font)
        self.row_info = [None] * t.rows
        self.row_segs = [None] * t.rows
        self._has_blink = False
        self._text_blink_off = not self._blink_visible and self._text_blinks()
        cursor_row = t.y + self.scroll_offset
        show_cursor = t.cursor_visible and cursor_row < t.rows and not self.exited
        if show_cursor and self.focused and self._cursor_blinks() and not self._blink_visible:
            show_cursor = False
        mode = self.settings['direction']
        # در صفحهٔ جایگزین (vim، less و …) برنامه خودش متن را در ستون‌ها می‌چیند
        # (مثلاً پاسخ فارسی را راست‌چین می‌کند)؛ اینجا فقط ترتیب حروف هر تکه درست
        # می‌شود و جهت پاراگراف از خود متن می‌آید، نه از تنظیم «راست‌به‌چپ»
        pmode = 'ltr' if (t.using_alt and mode == 'ltr') else 'auto' if t.using_alt else mode
        self._walls = self._split_columns() if t.using_alt else frozenset()
        self._edges = self._alt_edges() if pmode == 'auto' and t.using_alt else {}
        for r in range(t.rows):
            line, abs_row = self._visible_line(r)
            y = PAD + r * self.cell_h
            ccol = t.x if (show_cursor and r == cursor_row) else None
            sel = self._sel_range(abs_row, t.cols)
            cr.save()
            cr.rectangle(0, y, width, self.cell_h)
            cr.clip()
            text = line.text()
            if not line.explicit and (RTL_RE.search(text) or (
                    pmode == 'rtl' and (ccol is not None or text.strip()))):
                self._draw_bidi(cr, layout, r, line, y, sel, ccol, abs_row, pmode)
            else:
                self._draw_grid(cr, layout, line, y, sel, ccol, abs_row)
            cr.restore()
        if self._flash:
            cr.set_source_rgba(*self.c_fg, 0.25)
            cr.paint()

    def _show(self, cr, layout, x, y):
        cr.move_to(x, y + self.baseline - layout.get_baseline() / SCALE)
        PangoCairo.show_layout(cr, layout)

    def _draw_grid(self, cr, layout, line, y, sel, ccol, abs_row, skip=()):
        cells = line.cells
        n = min(len(cells), self.term.cols)
        cw, ch_h = self.cell_w, self.cell_h
        runs = []
        col = 0
        while col < n:
            ch, a = cells[col]
            if ch == '' or col in skip:
                col += 1
                continue
            a = self._eff_attr(a, abs_row, col)
            if a[2] & BLINK:
                self._has_blink = True
            s = bool(sel and sel[0] <= col < sel[1])
            w = 2 if (col + 1 < n and cells[col + 1][0] == '') else 1
            # 'a': ASCII تک‌خانه؛ 'r': حروف راست‌به‌چپ در سطر صریح (از قبل چیده‌شده)
            if w == 1 and len(ch) == 1 and ch < '\x7f':
                kind = 'a'
            elif w == 1 and line.explicit and RTL_RE.match(ch):
                kind = 'r'
            else:
                kind = None
            last = runs[-1] if runs else None
            if (kind and last and last[5] == kind and last[3] == a and last[4] == s
                    and last[0] + last[1] == col):
                last[1] += 1
                last[2].append(ch)
            else:
                runs.append([col, w, [ch], a, s, kind])
            col += w
        for col0, ncell, chars, a, s, kind in runs:
            fgc, bgc, bg_default, _ul = self._resolve(a, s)
            x = PAD + col0 * cw
            if not bg_default:
                cr.set_source_rgb(*bgc)
                cr.rectangle(x, y, ncell * cw + 0.5, ch_h)
                cr.fill()
            text = ''.join(chars)
            fl = a[2]
            if text.isspace() and not fl & (UNDERLINE | STRIKE | OVERLINE):
                continue
            if kind == 'r':
                # LRO…PDF: متن را به همان ترتیب دیداری نگه می‌دارد؛ حروف از قبل
                # شکل‌گرفته‌اند و پیوسته کشیده می‌شوند، سپس دقیقاً در خانه‌هایشان جا می‌گیرند
                text = '‭' + text + '‬'
            layout.set_text(text, -1)
            attrs = Pango.AttrList()
            for at in self._font_attrs(a):
                attrs.insert(at)
            if kind == 'a' and self._spacing > 0.05:
                attrs.insert(Pango.attr_letter_spacing_new(int(self._spacing * SCALE)))
            layout.set_attributes(attrs)
            cr.set_source_rgb(*fgc)
            if kind == 'r':
                self._show_fitted(cr, layout, x, y, ncell * cw, align=0.5)
            else:
                self._show(cr, layout, x + self._spacing / 2 * (1 if kind == 'a' else ncell), y)
        if ccol is not None and ccol < n and ccol not in skip:
            if cells[ccol][0] == '' and ccol > 0:
                ccol -= 1
            w = 2 if (ccol + 1 < n and cells[ccol + 1][0] == '') else 1
            ch, a = cells[ccol]
            x = PAD + ccol * cw

            def redraw_char(color):
                if ch.strip():
                    layout.set_text(ch, -1)
                    attrs = Pango.AttrList()
                    for at in self._font_attrs(a):
                        attrs.insert(at)
                    layout.set_attributes(attrs)
                    cr.set_source_rgb(*color)
                    self._show(cr, layout, x + self._spacing / 2, y)
            self._draw_cursor(cr, x, y, w * cw, redraw_char)

    def _show_fitted(self, cr, layout, x, y, avail, align):
        """متن را در پهنای خانه‌هایش جا می‌دهد: اگر بلندتر بود فشرده می‌شود (هرگز کشیده
        نمی‌شود) و اگر کوتاه‌تر بود بر اساس align (۰ چپ، ۱ راست) جای می‌گیرد."""
        lw = layout.get_size()[0] / SCALE
        sx = max(avail / lw, 0.5) if lw > avail else 1.0
        cr.save()
        cr.translate(x + max(0.0, (avail - lw * sx) * align), 0)
        cr.scale(sx, 1)
        self._show(cr, layout, 0, y)
        cr.restore()

    def _cursor_shape(self):
        st = self.term.cursor_style
        if st == 0:
            return CURSOR_SHAPES.get(self.profile['cursor_shape'], 2)
        return st

    def _draw_cursor(self, cr, x, y, w, redraw_char):
        style = self._cursor_shape()
        cr.set_source_rgb(*self.c_cursor)
        if not self.focused:
            cr.set_line_width(1)
            cr.rectangle(x + 0.5, y + 0.5, w - 1, self.cell_h - 1)
            cr.stroke()
        elif style in (5, 6):
            cr.rectangle(x, y, max(2, round(self.cell_w / 8)), self.cell_h)
            cr.fill()
        elif style in (3, 4):
            cr.rectangle(x, y + self.cell_h - 2, w, 2)
            cr.fill()
        else:
            cr.rectangle(x, y, w, self.cell_h)
            cr.fill()
            cr.save()
            cr.rectangle(x, y, w, self.cell_h)
            cr.clip()
            redraw_char(self.c_cursor_fg)
            cr.restore()

    # ------------------------------------------------------------ چیدمان دوسویه روی شبکه
    def _visual_runs(self, cells, s0, s1, rtl):
        """اجراهای متن یک بخش به ترتیب دیداری: [(ستون‌ها به ترتیب منطقی، سطح جهت)].
        ترتیب را الگوریتم دوسویهٔ Pango تعیین می‌کند."""
        prefix = '‏' if rtl else '‎'
        pos = len(prefix.encode())
        parts, starts, cols = [prefix], [], []
        for c in range(s0, s1):
            ch = cells[c][0]
            if ch == '':
                continue
            u = unshape(ch)
            starts.append(pos)
            cols.append(c)
            parts.append(u)
            pos += len(u.encode())
        layout = self.create_pango_layout(''.join(parts))
        layout.set_font_description(self.font)
        layout.set_auto_dir(True)
        runs = []  # [i0, i1, level] روی اندیس‌های cols
        it = layout.get_iter()
        while True:
            run = it.get_run_readonly()
            if run is not None:
                item = run.item
                i0 = bisect.bisect_left(starts, item.offset)
                i1 = bisect.bisect_left(starts, item.offset + item.length)
                lvl = item.analysis.level
                if i1 > i0:
                    last = runs[-1] if runs else None
                    # تکه‌هایی که فقط به خاطر تغییر فونت جدا شده‌اند دوباره یکی می‌شوند
                    if last and last[2] == lvl and lvl % 2 == 0 and last[1] == i0:
                        last[1] = i1
                    elif last and last[2] == lvl and lvl % 2 == 1 and i1 == last[0]:
                        last[0] = i0
                    else:
                        runs.append([i0, i1, lvl])
            if not it.next_run():
                break
        return [(cols[i0:i1], lvl) for i0, i1, lvl in runs]

    @staticmethod
    def _blank(cell):
        return cell[0] in (' ', '')

    @classmethod
    def _fields(cls, cells, n, alt, walls=()):
        """میدان‌های یک سطر: نویسه‌های کادرکشی (│ ╭ ─ …) و «|» ستون جداکنندهٔ پنجره‌ها
        (walls) دیوارند و متن از روی آن‌ها جابه‌جا نمی‌شود. در صفحهٔ جایگزین تغییر رنگ زمینه میان دو فاصلهٔ دوتایی هم مرز
        است (مثل نوار کناری opencode)؛ رنگ زمینهٔ یک واژهٔ درون متن مرز نیست."""
        segs, start = [], 0
        for c in range(n):
            ch = cells[c][0]
            if ch and ('─' <= ch[0] <= '▟' or (ch == '|' and c in walls)):
                if c > start:
                    segs.append((start, c))
                start = c + 1
            elif (alt and c >= start + 2 and c + 2 <= n
                  and cells[c][1][1] != cells[c - 1][1][1]
                  and all(cls._blank(cells[k]) for k in range(c - 2, c + 2))):
                segs.append((start, c))
                start = c
        if start < n:
            segs.append((start, n))
        return segs

    @classmethod
    def _trim(cls, cells, n, o0, o1):
        s0, s1 = o0, o1
        while s0 < s1 and cls._blank(cells[s0]):
            s0 += 1
        while s1 > s0 and cls._blank(cells[s1 - 1]):
            s1 -= 1
        if s1 < n and cells[s1][0] == '':
            s1 += 1  # نیمهٔ دوم نویسهٔ دوخانه‌ای
        return s0, s1

    def _split_columns(self):
        """ستون‌هایی که «|» در بیشتر سطرهای صفحه در آن‌ها آمده: جداکنندهٔ عمودی پنجره‌ها
        در vim (مثلاً کنار NERDTree). بی این دیوار، سطر فارسی پنجرهٔ راست درخت
        فایل‌های پنجرهٔ چپ را هم با خودش راست‌به‌چپ می‌کرد."""
        t = self.term
        count = {}
        for r in range(t.rows):
            cells = self._visible_line(r)[0].cells
            for c in range(min(len(cells), t.cols)):
                if cells[c][0] == '|':
                    count[c] = count.get(c, 0) + 1
        need = max(3, t.rows // 2)
        return frozenset(c for c, k in count.items() if k >= need)

    def _alt_shape(self, cells, o0, o1, s0, s1):
        """شکل یک تکه در صفحهٔ جایگزین: (a, t, b, e, gutter) یا None اگر برنامه خودش
        چیده. a آغاز بخشی که جابه‌جا می‌شود (پس از اعلان)، t آغاز خود متن (پس از
        نشانهٔ فهرست «• »، «- »، «1. » که همراه متن به راست می‌رود و آویزان است)،
        b آغاز تورفتگی و e پایان فاصله‌های پس از متن."""
        text = ''.join(cells[c][0] for c in range(s0, s1))
        # نشانه در آغاز تکه یعنی برنامه خودش چیده؛ نشانهٔ میانی (پس از «› ») فقط جهت را می‌گوید
        if text[:1] in ('\u200f', '\u200e'):
            return None
        # عدد تورفته با رنگی جدا از متن پس از آن، شمارهٔ سطر vim است. اعلان رنگی
        # («● »، «› ») شمارهٔ سطر نیست و تورفتگی‌اش قرینه دارد
        m = LEAD_RE.match(text)
        gutter = (bool(m) and m.group(1).isascii() and m.group(1).isdigit()
                  and s0 > o0 and s0 + m.end() < s1
                  and cells[s0][1][:3] != cells[s0 + m.end()][1][:3])
        k = lead_marker(text, gutter)  # نویسه‌های نشانه تک‌خانه‌ای‌اند
        a = s0 + k
        h = HANG_RE.match(text, k)
        t = s0 + (h.end() if h and h.end() < len(text) else k)
        # فاصله‌های دو سوی متن با رنگ زمینهٔ خودشان سنجیده می‌شوند، نه رنگ حرف کناری:
        # حرف گزیده‌شده (انتخاب Shift در opencode) رنگ دیگری دارد و لبه را نمی‌برد
        b, e = s0, s1
        bg = cells[b - 1][1][1] if b > o0 else None
        while b > o0 and self._blank(cells[b - 1]) and cells[b - 1][1][1] == bg:
            b -= 1
        bg = cells[e][1][1] if e < o1 else None
        while e < o1 and self._blank(cells[e]) and cells[e][1][1] == bg:
            e += 1
        return a, t, b, e, gutter

    def _alt_edges(self):
        """لبهٔ راست متن هر پاراگراف در صفحهٔ جایگزین، برای هر (سطر، میدان). پاراگراف:
        سطرهای پشت‌سرهم یک میدان که متنشان از یک ستون شروع می‌شود؛ سطر اول می‌تواند
        اعلان («● ») یا نشانهٔ فهرست («• ») داشته باشد، سطرهای بعدی زیر متن آن‌اند.
        لبه قرینهٔ تورفتگی متن است، مگر سطری از پاراگراف بلندتر باشد؛ آن‌وقت همهٔ
        سطرها تا لبهٔ همان سطر می‌روند. پس آغاز (سمت راست) همهٔ سطرهای یک پاراگراف
        زیر هم است، چه سطر اول باشد چه سطر آخر کوتاه."""
        t = self.term
        rows = []  # (سطر، میدان، s0، s1، شکل)
        # تورفتگی پایه هر میدان: کمترین ستون آغاز متن راست‌به‌چپ در آن میدان. تورفتگی
        # پایه (مثل «   » یا « › » همهٔ پیام‌های یک گفتگو) قرینه نمی‌شود تا متن به لبهٔ
        # راست بچسبد؛ فقط تورفتگی بیشتر از آن (فهرست تودرتو) فاصله از راست می‌شود
        base = {}
        for r in range(t.rows):
            cells = self._visible_line(r)[0].cells
            n = min(len(cells), t.cols)
            for o0, o1 in self._fields(cells, n, True, self._walls):
                s0, s1 = self._trim(cells, n, o0, o1)
                if s1 <= s0:
                    continue
                shape = self._alt_shape(cells, o0, o1, s0, s1)
                if shape is None or shape[4]:
                    continue
                rows.append((r, o0, o1, s0, s1, shape))
                a = shape[0]
                if words_rtl(''.join(cells[c][0] for c in range(a, s1))):
                    base[(o0, o1)] = min(base.get((o0, o1), a), a)
        edges = {}
        groups = []  # هر گروه: فهرست کلیدها و لبه
        prev = {}  # (o0, o1) ← (سطر، ستون متن، گروه)
        for r, o0, o1, s0, s1, shape in rows:
            a, tc, b, e, _g = shape
            b = max(b, min(base.get((o0, o1), b), a))
            edge = max(e - (tc - b), s1 - (tc - a))
            p = prev.get((o0, o1))
            if p and p[0] == r - 1 and p[1] == tc and s0 == tc:
                g = p[2]
                g[0].append((r, o0, o1))
                g[1] = max(g[1], edge)
            else:
                g = [[(r, o0, o1)], edge]
                groups.append(g)
            prev[(o0, o1)] = (r, tc, g)
        for keys, edge in groups:
            for key in keys:
                edges[key] = edge
        return edges

    def _alt_rtl_span(self, r, cells, o0, o1, s0, s1):
        """حالت خودکار در صفحهٔ جایگزین، یک قاعده برای همهٔ برنامه‌ها: متن راست‌به‌چپی
        که برنامه چپ‌چین نوشته، با فاصله‌های پس از خودش یک‌جا چیده می‌شود تا به سمت
        راست برود؛ لبهٔ راست از _alt_edges است (یک لبه برای کل پاراگراف). نشانهٔ آغاز
        سطر (lead_marker: اعلان ❯ > › ● یا شمارهٔ سطر) سر جایش می‌ماند و فقط متن پس از
        آن جابه‌جا می‌شود؛ نشانهٔ فهرست همراه متن به راست می‌رود و بیرون لبهٔ متن آویزان
        است. متنی که برنامه خودش چیده (RLM/LRM در آغاز) دست نمی‌خورد."""
        shape = self._alt_shape(cells, o0, o1, s0, s1)
        if shape is None:
            return s0, s1
        a, tc, b, e, gutter = shape
        text = ''.join(cells[c][0] for c in range(a, s1))
        if not text or not words_rtl(text):
            return s0, s1
        # تورفتگی پیش از شمارهٔ سطر vim (ستون راست‌چین) قرینه ندارد
        if gutter and a > s0:
            return a, e
        edge = self._edges.get((r, o0, o1), e - (tc - b))
        return a, max(s1, min(edge + (tc - a), e))

    def _draw_bidi(self, cr, layout, r, line, y, sel, ccol, abs_row, pmode):
        """سطر دارای متن راست‌به‌چپ: ترتیب دیداری با الگوریتم دوسویه، ولی هر اجرا
        دقیقاً در خانه‌های خودش؛ پس پهنای سطر، کادرها و ستون‌ها جابه‌جا نمی‌شوند."""
        cells = line.cells
        n = min(len(cells), self.term.cols)
        segs = self._fields(cells, n, self.term.using_alt, self._walls)
        whole = segs == [(0, n)]
        if self.term.using_alt:
            # فاصله‌های دو طرف تکه سر جایشان می‌مانند: چیدمان ستونی مال برنامه است
            whole = False
            trimmed = []
            for o0, o1 in segs:
                s0, s1 = self._trim(cells, n, o0, o1)
                if s1 > s0:
                    if pmode == 'auto':
                        s0, s1 = self._alt_rtl_span(r, cells, o0, o1, s0, s1)
                    trimmed.append((s0, s1))
            segs = trimmed
        # ردیف جدول (دست‌کم دو سلول میان نویسه‌های کادر) که سلولی راست‌به‌چپ دارد:
        # همهٔ سلول‌های پر ردیف راست‌چین می‌شوند، وگرنه سلول عددی یا انگلیسی چپ‌چین
        # می‌ماند و کنار سلول‌های فارسی ردیف را به‌هم‌ریخته نشان می‌دهد
        table_rtl = (pmode == 'auto' and not self.term.using_alt and len(segs) >= 2
                     and any(RTL_RE.search(t) and paragraph_is_rtl(t, 'auto') for t in
                             (''.join(cells[c][0] for c in range(a, b)) for a, b in segs)))
        vis2log = list(range(n))
        odd = [False] * n
        handled = set()
        placed = []  # هر تکه: (آغاز دیداری، پایان دیداری، جهت پاراگراف، اجراها)
        for s0, s1 in segs:
            seg_text = ''.join(cells[c][0] for c in range(s0, s1))
            if not RTL_RE.search(seg_text):
                if table_rtl and seg_text.strip():
                    pass
                elif pmode != 'rtl' or not (seg_text.strip() or (ccol is not None and s0 <= ccol < s1)):
                    continue
            if table_rtl:
                rtl = True
            elif pmode == 'auto' and self.term.using_alt:
                rtl = words_rtl(seg_text)
            else:
                rtl = paragraph_is_rtl(
                    self._paragraph_text(abs_row, line) if whole else seg_text, pmode)
            if rtl and pmode == 'auto' and not self.term.using_alt and not table_rtl and (
                    not whole or self._paragraph_start(abs_row) == abs_row):
                # اعلان (‎«> »‎ در Claude Code) در چپ می‌ماند و متن فارسی پس از آن راست‌چین می‌شود
                b = s0
                while b < s1 and self._blank(cells[b]):
                    b += 1
                k = lead_marker(''.join(cells[c][0] for c in range(b, s1)))
                if k:
                    s0 = b + k
            if rtl and whole and not self.term.using_alt:
                # فاصله‌های آغاز سطر (تورفتگی یا فاصلهٔ مرز شکست سطر) در متن راست‌به‌چپ سمت
                # راست می‌افتند و آغاز سطر را از لبه عقب می‌برند؛ کنار گذاشته می‌شوند تا
                # همهٔ سطرها از یک لبهٔ راست شروع شوند
                b = s0
                while b < s1 and self._blank(cells[b]):
                    b += 1
                if b < s1:
                    s0 = b
            vx = s0
            runs = []
            for cols, lvl in self._visual_runs(cells, s0, s1, rtl):
                rstart = vx
                for c in (cols[::-1] if lvl % 2 else cols):
                    w = 2 if (c + 1 < n and cells[c + 1][0] == '') else 1
                    for k in range(w):
                        if vx + k < n:
                            vis2log[vx + k] = c
                            odd[vx + k] = bool(lvl % 2)
                    vx += w
                runs.append((rstart, cols, lvl))
            placed.append((s0, min(vx, n), rtl, runs))
            handled.update(range(s0, s1))

        cw = self.cell_w
        xl = [PAD + i * cw for i in range(n)]
        xr = [PAD + (i + 1) * cw for i in range(n)]
        self._draw_grid(cr, layout, line, y, sel, ccol, abs_row, skip=handled)
        for seg in placed:
            self._draw_seg(cr, cells, n, seg, xl, xr, vis2log, y, sel, ccol, abs_row)
        self.row_info[r] = (vis2log, odd, xl, xr)
        self.row_segs[r] = [(s0, s1, rtl) for s0, s1, rtl, _runs in placed]

    def _cell_layout(self, text, a, persian):
        """چیدمان یک خانه و پهنای طبیعی‌اش. با هر کلید کل صفحه دوباره کشیده می‌شود و
        ساختن چیدمان گران است، پس از حافظهٔ موقت می‌آید."""
        key = (text, a[2], a[3], persian)
        hit = self._cell_cache.get(key)
        if hit is not None:
            return hit
        sub = self.create_pango_layout(text)
        sub.set_font_description(self.font)
        sub.set_auto_dir(True)
        attrs = Pango.AttrList()
        lst = self._font_attrs(a)
        # نشانه‌های خنثی درون متن فارسی با فونت فارسی (فاصله‌گذاری طبیعی)
        if persian:
            fam = Pango.attr_family_new(self.profile['persian_font'])
            fam.start_index, fam.end_index = 0, 0xFFFFFFFF
            lst.append(fam)
        for at in lst:
            attrs.insert(at)
        sub.set_attributes(attrs)
        if len(self._cell_cache) > 8192:
            self._cell_cache.clear()
        hit = self._cell_cache[key] = (sub, sub.get_size()[0] / SCALE)
        return hit

    def _draw_seg(self, cr, cells, n, seg, xl, xr, vis2log, y, sel, ccol, abs_row):
        """یک تکهٔ دوسویه مثل GNOME Terminal (VTE): هر نویسه دقیقاً در خانهٔ خودش، پس
        سطر همیشه به اندازهٔ خانه‌هایش است و همان‌جا که برنامه می‌شکند به لبه می‌رسد.
        حرف فارسی شکل اول/میانی/پایانی‌اش را با ZWJ از فونت می‌گیرد و وسط خانه می‌نشیند؛
        جای خالی هر سویی که به حرف کناری وصل است با کشیدهٔ «ـ» پر می‌شود تا اتصال بریده
        نشود. نویسهٔ پهن‌تر از خانه فشرده می‌شود."""
        v0, v1, _prtl, runs = seg
        cw = self.cell_w

        def width(c):
            return 2 if (c + 1 < n and cells[c + 1][0] == '') else 1

        joins = {}  # ستون ← (به حرف پیشین می‌چسبد؟، به حرف بعدی؟)
        for _rstart, cols, lvl in runs:
            if lvl % 2:
                kinds = [join_kind(cells[c][0]) for c in cols]
                for i, c in enumerate(cols):
                    back, fwd = kinds[i]
                    prev = i > 0 and cols[i - 1] == c - 1 and kinds[i - 1][1]
                    nxt = i + 1 < len(cols) and cols[i + 1] == c + 1 and kinds[i + 1][0]
                    joins[c] = (back and prev, fwd and nxt)

        for vc in range(v0, v1):
            c = vis2log[vc]
            _fg, bgc, bg_default, _ul = self._resolve(cells[c][1], bool(sel and sel[0] <= c < sel[1]))
            if not bg_default:
                cr.set_source_rgb(*bgc)
                cr.rectangle(xl[vc], y, xr[vc] - xl[vc] + 0.5, self.cell_h)
                cr.fill()

        def show(sub, x0, sx):
            cr.save()
            cr.translate(x0, 0)
            cr.scale(sx, 1)
            self._show(cr, sub, 0, y)
            cr.restore()

        def draw(c, vx, rtl, color):
            ch, a = cells[c]
            ch = unshape(ch)
            if not ch.strip(' ‌‍‎‏'):
                if not (ch.startswith(' ') and a[2] & (UNDERLINE | STRIKE | OVERLINE)):
                    return
            a = self._eff_attr(a, abs_row, c)
            if a[2] & BLINK:
                self._has_blink = True
            cr.set_source_rgb(*(color or self._resolve(a, bool(sel and sel[0] <= c < sel[1]))[0]))
            x0, avail = xl[vx], width(c) * cw
            jp, jn = joins.get(c, (False, False))
            text = ('‏' if rtl else '') + ('‍' if jp else '') + ch + ('‍' if jn else '')
            sub, lw = self._cell_layout(text, a, rtl or bool(RTL_RE.match(ch)))
            sx = min(1.0, avail / lw) if lw > 0 else 1.0
            gap = (avail - lw * sx) / 2
            show(sub, x0 + gap, sx)
            if (jp or jn) and gap > 0.25:
                tat, tw = self._cell_layout('‏‍ـ‍', a, True)
                if tw > 0:
                    if jn:
                        show(tat, x0, (gap + 0.5) / tw)
                    if jp:
                        show(tat, x0 + avail - gap - 0.5, (gap + 0.5) / tw)

        cpos = None
        for rstart, cols, lvl in runs:
            rtl = lvl % 2 == 1
            vx = rstart
            for c in (cols[::-1] if rtl else cols):
                draw(c, vx, rtl, None)
                if c == ccol:
                    cpos = (c, vx, rtl)
                vx += width(c)
        if cpos is not None:
            c, vx, rtl = cpos
            self._draw_cursor(cr, xl[vx], y, width(c) * cw, lambda color: draw(c, vx, rtl, color))

    # ------------------------------------------------------------ مختصات
    def _point_to_cell(self, x, y, boundary=True):
        """تبدیل نقطهٔ صفحه به (سطر مطلق، ستون منطقی) با در نظر گرفتن چیدمان دوسویه."""
        t = self.term
        r = min(max(int((y - PAD) // self.cell_h), 0), t.rows - 1)
        _line, abs_row = self._visible_line(r)
        info = self.row_info[r] if r < len(self.row_info) else None
        fx = (x - PAD) / self.cell_w
        if info is not None:
            fx = min(max(fx, 0.0), len(info[0]) - 0.001)
        if info is None:
            col = round(fx) if boundary else int(fx)
            return abs_row, min(max(col, 0), t.cols if boundary else t.cols - 1), r
        vis2log, odd, xl, xr = info
        # خانه‌ها در متن دوسویه پهنای یکسان ندارند: نزدیک‌ترین خانه به نقطه
        vc = min(range(len(xl)), key=lambda i: 0 if xl[i] <= x < xr[i]
                 else min(abs(x - xl[i]), abs(x - xr[i])))
        frac = (x - xl[vc]) / (xr[vc] - xl[vc]) if xr[vc] > xl[vc] else 0.0
        col = vis2log[vc]
        if boundary:
            # نیمهٔ «بعدی» خانه در متن راست‌به‌چپ، نیمهٔ چپ آن است
            after = (frac >= 0.5) != odd[vc]
            if after:
                col += 2 if (col + 1 < len(_line.cells) and _line.cells[col + 1][0] == '') else 1
        return abs_row, min(max(col, 0), t.cols if boundary else t.cols - 1), r

    # ------------------------------------------------------------ انتخاب و کپی
    def _selected_rows(self):
        """[(سطر، ستون آغاز، ستون پایان، پایان پاراگراف؟)] برای متن انتخاب‌شده."""
        if not self.sel_anchor or not self.sel_end or self.sel_anchor == self.sel_end:
            return []
        out = []
        if self.sel_block:
            r0, r1 = sorted((self.sel_anchor[0], self.sel_end[0]))
            a, b = sorted((self.sel_anchor[1], self.sel_end[1]))
            for row in range(r0, r1 + 1):
                line = self._line_by_abs(row)
                if line is not None:
                    out.append((row, line, a, b, True))
            return out
        (r0, c0), (r1, c1) = sorted((self.sel_anchor, self.sel_end))
        for row in range(r0, r1 + 1):
            line = self._line_by_abs(row)
            if line is None:
                continue
            a = c0 if row == r0 else 0
            b = c1 if row == r1 else len(line.cells)
            out.append((row, line, a, b, row == r1 or not line.wrapped))
        return out

    def selected_text(self):
        out = []
        rows = self._selected_rows()
        for i, (row, line, a, b, brk) in enumerate(rows):
            text = unshape(line.text(a, b))
            if brk:
                text = text.rstrip(' ')
            out.append(text)
            if brk and i < len(rows) - 1:
                out.append('\n')
        return ''.join(out)

    def selected_html(self):
        rows = self._selected_rows()
        if not rows:
            return ''
        parts = ['<pre style="font-family:%s,monospace;color:%s;background-color:%s">' % (
            html.escape(self.profile['latin_font']), _to_hex(self.c_fg), _to_hex(self.c_bg))]
        for i, (row, line, a, b, brk) in enumerate(rows):
            cells = line.cells[a:b]
            if brk:
                while cells and cells[-1][0] in (' ', '') and cells[-1][1][1] is None:
                    cells = cells[:-1]
            run_attr, run = None, []

            def flush():
                if not run:
                    return
                fgc, bgc, bg_default, _ul = self._resolve(run_attr, False)
                style = ['color:%s' % _to_hex(fgc)]
                if not bg_default:
                    style.append('background-color:%s' % _to_hex(bgc))
                fl = run_attr[2]
                if fl & BOLD:
                    style.append('font-weight:bold')
                if fl & ITALIC:
                    style.append('font-style:italic')
                deco = [d for f, d in ((UNDERLINE, 'underline'), (STRIKE, 'line-through'),
                                       (OVERLINE, 'overline')) if fl & f]
                if deco:
                    style.append('text-decoration:' + ' '.join(deco))
                text = html.escape(unshape(''.join(run)))
                if run_attr[4]:
                    text = '<a href="%s">%s</a>' % (html.escape(run_attr[4]), text)
                parts.append('<span style="%s">%s</span>' % (';'.join(style), text))
            for ch, at in cells:
                if at != run_attr:
                    flush()
                    run_attr, run = at, []
                run.append(ch)
            flush()
            if brk and i < len(rows) - 1:
                parts.append('\n')
        parts.append('</pre>')
        return ''.join(parts)

    def copy_clipboard(self):
        text = self.selected_text()
        if text:
            self.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))

    def copy_html(self):
        text = self.selected_text()
        if not text:
            return
        markup = self.selected_html()
        provider = Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_bytes('text/html', GLib.Bytes.new(markup.encode())),
            Gdk.ContentProvider.new_for_value(text)])
        self.get_clipboard().set_content(provider)

    def paste_clipboard(self, primary=False):
        cb = self.get_primary_clipboard() if primary else self.get_clipboard()
        cb.read_text_async(None, self._on_paste)

    def _on_paste(self, cb, res):
        try:
            text = cb.read_text_finish(res)
        except GLib.Error:
            return
        if text:
            self.paste_text(text)

    def paste_text(self, text):
        if self.read_only:
            return
        text = text.replace('\r\n', '\r').replace('\n', '\r')
        if self.term.bracketed_paste:
            text = '\x1b[200~' + text.replace('\x1b[201~', '') + '\x1b[201~'
        self._user_input(text)

    def _set_primary(self):
        text = self.selected_text()
        if text:
            self.get_primary_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))

    def select_all(self):
        self.sel_block = False
        self.sel_anchor = (self._dropped(), 0)
        self.sel_end = (self._last_abs(), self.term.cols)
        self._set_primary()
        self.queue_draw()

    def select_none(self):
        self.sel_anchor = self.sel_end = None
        self.queue_draw()

    def _is_word_char(self, ch):
        if ch in ('', ' '):
            return False
        c = ch[0]
        return c.isalnum() or c in self.profile['word_chars'] or (
            ord(c) > 127 and unicodedata.category(c)[0] in 'LMN')

    def _select_word(self, abs_row, col):
        line = self._line_by_abs(abs_row)
        if line is None:
            return
        cells = line.cells
        col = min(col, len(cells) - 1)
        if cells[col][0] == '' and col > 0:
            col -= 1
        if not self._is_word_char(cells[col][0]):
            self.sel_anchor, self.sel_end = (abs_row, col), self._end_pos((abs_row, col))
            return
        a = col
        while a > 0 and (self._is_word_char(cells[a - 1][0]) or cells[a - 1][0] == ''):
            a -= 1
        b = col
        while b < len(cells) and (self._is_word_char(cells[b][0]) or cells[b][0] == ''):
            b += 1
        self.sel_anchor, self.sel_end = (abs_row, a), (abs_row, b)

    # ------------------------------------------------------------ جست‌وجو
    def set_search(self, pattern, match_case=False, whole_word=False, regex=False):
        """الگوی جست‌وجو؛ اگر عبارت باقاعده نامعتبر باشد False برمی‌گردد."""
        if not pattern:
            self.search_re = None
            return True
        src = pattern if regex else re.escape(pattern)
        if whole_word:
            src = r'(?<!\w)(?:%s)(?!\w)' % src
        try:
            self.search_re = re.compile(src, 0 if match_case else re.IGNORECASE)
        except re.error:
            self.search_re = None
            return False
        return True

    def _all_matches(self):
        matches = []
        row, last = self._first_abs(), self._last_abs()
        while row <= last:
            text, segs, nxt = self._paragraph_map(row)
            if text.strip():
                for m in self.search_re.finditer(text):
                    if m.end() > m.start():
                        matches.append((self._map_pos(segs, m.start()),
                                        self._end_pos(self._map_pos(segs, m.end() - 1))))
            row = max(nxt, row + 1)
        return matches

    def find(self, backward=True, wrap=True):
        if not self.search_re:
            return False
        matches = self._all_matches()
        if not matches:
            return False
        cur = None
        if self.sel_anchor and self.sel_end:
            cur = tuple(sorted((self.sel_anchor, self.sel_end)))
        starts = [m[0] for m in matches]
        if backward:
            ref = cur[0] if cur else (self._last_abs() + 1, 0)
            i = bisect.bisect_left(starts, ref) - 1
            if i < 0:
                if not wrap:
                    return False
                i = len(matches) - 1
        else:
            ref = cur[0] if cur else (self._first_abs() - 1, 0)
            i = bisect.bisect_right(starts, ref)
            if i >= len(matches):
                if not wrap:
                    return False
                i = 0
        start, end = matches[i]
        self.sel_block = False
        self.sel_anchor, self.sel_end = start, end
        self._reveal(start[0])
        self.queue_draw()
        return True

    def _reveal(self, abs_row):
        hist = len(self.term.history)
        idx = abs_row - self._dropped()
        top = hist - self.scroll_offset
        if idx < top or idx >= top + self.term.rows:
            new_top = min(max(idx - self.term.rows // 2, 0), hist)
            self.scroll_to(hist - new_top)

    # ------------------------------------------------------------ پیوندها
    def _link_at(self, abs_row, col):
        """(شروع، پایان، نشانی) پیوندی که خانهٔ داده‌شده روی آن است، یا None."""
        line = self._line_by_abs(abs_row)
        if line is None or col >= len(line.cells):
            return None
        cells = line.cells
        if cells[col][0] == '' and col > 0:
            col -= 1
        uri = cells[col][1][4]
        if uri:  # پیوند صریح OSC 8
            a = col
            while a > 0 and cells[a - 1][1][4] == uri:
                a -= 1
            b = col
            while b < len(cells) and cells[b][1][4] == uri:
                b += 1
            return ((abs_row, a), (abs_row, b), uri)
        if cells[col][0] in (' ', ''):
            return None
        start = self._paragraph_start(abs_row)
        text, segs, _nxt = self._paragraph_map(start, limit=64)
        i = self._map_index(segs, abs_row, col)
        if i is None:
            return None
        for m in URL_RE.finditer(text):
            if m.start() <= i < m.end():
                return (self._map_pos(segs, m.start()),
                        self._end_pos(self._map_pos(segs, m.end() - 1)),
                        _normalize_url(m.group()))
            if m.start() > i:
                break
        return None

    def _set_hover(self, link):
        if link != self.hover:
            self.hover = link
            self._set_pointer('pointer' if link else 'text')
            self.queue_draw()

    def _set_pointer(self, name):
        if name != self._pointer:
            self._pointer = name
            self.set_cursor_from_name(name)

    def open_uri(self, uri):
        Gtk.UriLauncher.new(uri).launch(self.get_root(), None, None, None)

    def link_at_point(self, x, y):
        abs_row, col, _r = self._point_to_cell(x, y, boundary=False)
        return self._link_at(abs_row, col)

    # ------------------------------------------------------------ کشیدن و رها کردن
    def _on_drop(self, target, value, x, y):
        if isinstance(value, Gdk.FileList):
            paths = [f.get_path() or f.get_uri() for f in value.get_files()]
            text = ' '.join(shlex.quote(p) for p in paths if p) + ' '
        elif isinstance(value, str):
            text = value
        else:
            return False
        self.grab_focus()
        self.paste_text(text)
        return True

    # ------------------------------------------------------------ ماوس
    def _mouse_reporting(self, state):
        return self.term.mouse_mode and not (state & Gdk.ModifierType.SHIFT_MASK) \
            and not self.read_only

    def _send_mouse(self, button, col, row, press=True, state=0):
        t = self.term
        b = button
        if state & Gdk.ModifierType.SHIFT_MASK:
            b |= 4
        if state & Gdk.ModifierType.ALT_MASK:
            b |= 8
        if state & Gdk.ModifierType.CONTROL_MASK:
            b |= 16
        if t.mouse_sgr:
            self.write('\x1b[<%d;%d;%d%s' % (b, col + 1, row + 1, 'M' if press else 'm'))
            return
        if not press:
            b = (b & ~3) | 3
        if t.mouse_urxvt:
            self.write('\x1b[%d;%d;%dM' % (32 + b, col + 1, row + 1))
        elif t.mouse_utf8:
            if col < 2015 and row < 2015:
                self.write('\x1b[M' + chr(32 + b) + chr(33 + col) + chr(33 + row))
        elif col < 223 and row < 223:
            self.write(b'\x1b[M' + bytes([32 + b, 33 + col, 33 + row]))

    def _on_pressed(self, gesture, n_press, x, y):
        self.grab_focus()
        button = gesture.get_current_button()
        state = gesture.get_current_event_state()
        abs_row, col, r = self._point_to_cell(x, y, boundary=False)
        if self._mouse_reporting(state) and button in (1, 2, 3):
            self._send_mouse({1: 0, 2: 1, 3: 2}[button], col, r, True, state)
            self._mouse_button = button
            return
        if button == 1:
            self._press = (x, y, bool(state & Gdk.ModifierType.CONTROL_MASK))
            if n_press == 2:
                self.sel_block = False
                self._select_word(abs_row, col)
                self._set_primary()
            elif n_press >= 3:
                self.sel_block = False
                start = self._paragraph_start(abs_row)
                end = start
                while True:
                    ln = self._line_by_abs(end)
                    if ln is None or not ln.wrapped:
                        break
                    end += 1
                self.sel_anchor, self.sel_end = (start, 0), (end, self.term.cols)
                self._set_primary()
            else:
                abs_row, col, r = self._point_to_cell(x, y, boundary=True)
                if state & Gdk.ModifierType.SHIFT_MASK and self.sel_anchor:
                    self.sel_end = (abs_row, col)
                else:
                    self.sel_anchor = self.sel_end = (abs_row, col)
                    self.sel_block = bool(state & Gdk.ModifierType.CONTROL_MASK)
                self.selecting = True
            self.queue_draw()
        elif button == 2:
            self.paste_clipboard(primary=True)
        elif button == 3:
            self._popup_menu(x, y)

    def _on_released(self, gesture, n_press, x, y):
        button = gesture.get_current_button()
        state = gesture.get_current_event_state()
        if self._mouse_button == button and self.term.mouse_mode:
            _abs, col, r = self._point_to_cell(x, y, boundary=False)
            self._send_mouse({1: 0, 2: 1, 3: 2}[button], col, r, False, state)
            self._mouse_button = None
            return
        if button == 1:
            press, self._press = self._press, None
            # Ctrl+کلیک (بدون کشیدن) روی پیوند آن را باز می‌کند
            if press and press[2] and abs(press[0] - x) < 4 and abs(press[1] - y) < 4:
                link = self.link_at_point(x, y)
                if link:
                    self.selecting = False
                    self.sel_anchor = self.sel_end = None
                    self.open_uri(link[2])
                    self.queue_draw()
                    return
            if self.selecting:
                self.selecting = False
                self._set_primary()

    def _on_motion(self, ctrl, x, y):
        state = ctrl.get_current_event_state()
        t = self.term
        if self._pointer == 'none':
            self._set_pointer('pointer' if self.hover else 'text')
        self._last_xy = (x, y)
        if t.mouse_mode in (1002, 1003) and self._mouse_button:
            _abs, col, r = self._point_to_cell(x, y, boundary=False)
            if (col, r) != self._last_motion:
                self._last_motion = (col, r)
                self._send_mouse(32 + {1: 0, 2: 1, 3: 2}[self._mouse_button], col, r, True, state)
            return
        if t.mouse_mode == 1003 and not self.selecting and self._mouse_reporting(state):
            _abs, col, r = self._point_to_cell(x, y, boundary=False)
            if (col, r) != self._last_motion:
                self._last_motion = (col, r)
                self._send_mouse(35, col, r, True, state)
            return
        if self.selecting and state & Gdk.ModifierType.BUTTON1_MASK:
            if y < 0:
                self.scroll_lines(1)
            elif y > self.get_height():
                self.scroll_lines(-1)
            abs_row, col, _r = self._point_to_cell(x, y, boundary=True)
            if (abs_row, col) != self.sel_end:
                self.sel_end = (abs_row, col)
                self.queue_draw()
            return
        abs_row, col, _r = self._point_to_cell(x, y, boundary=False)
        if (abs_row, col) != getattr(self, '_hover_cell', None):
            self._hover_cell = (abs_row, col)
            self._set_hover(self._link_at(abs_row, col))

    def _on_scroll(self, ctrl, dx, dy):
        t = self.term
        state = ctrl.get_current_event_state()
        unit = ctrl.get_unit()
        if unit == Gdk.ScrollUnit.WHEEL:
            self._scroll_acc += dy * 3
        else:
            self._scroll_acc += dy / max(self.cell_h, 1)
        lines = int(self._scroll_acc)
        if not lines:
            return True
        self._scroll_acc -= lines
        if state & Gdk.ModifierType.CONTROL_MASK and unit == Gdk.ScrollUnit.WHEEL:
            self.zoom_step(-1 if lines > 0 else 1)
            return True
        if self._mouse_reporting(state):
            x, y = self._last_xy
            _abs, col, r = self._point_to_cell(x, y, boundary=False)
            for _ in range(min(abs(lines), 10)):
                self._send_mouse(65 if lines > 0 else 64, col, r, True, state)
            return True
        if t.using_alt and t.alt_scroll:
            if not self.read_only:
                key = ('\x1bO' if t.app_cursor else '\x1b[') + ('B' if lines > 0 else 'A')
                self.write(key * abs(lines))
            return True
        self.scroll_lines(-lines)
        return True

    def scroll_lines(self, n):
        """n>0 به سمت تاریخچه (بالا)، n<0 به پایین."""
        new = min(max(self.scroll_offset + n, 0), len(self.term.history))
        if new != self.scroll_offset:
            self.scroll_offset = new
            self.emit('scroll-changed')
            self.queue_draw()

    def scroll_to(self, offset):
        self.scroll_lines(int(offset) - self.scroll_offset)

    # ------------------------------------------------------------ منوی راست‌کلیک
    def _setup_context_menu(self):
        group = Gio.SimpleActionGroup()
        for name, cb in (('copy', lambda *a: self.copy_clipboard()),
                         ('copy-html', lambda *a: self.copy_html()),
                         ('paste', lambda *a: self.paste_clipboard()),
                         ('select-all', lambda *a: self.select_all()),
                         ('open-link', lambda *a: self._menu_link and
                          self.open_uri(self._menu_link)),
                         ('copy-link', lambda *a: self._menu_link and self._copy_link())):
            act = Gio.SimpleAction.new(name, None)
            act.connect('activate', cb)
            group.add_action(act)
        self.insert_action_group('term', group)
        self._menu_link = None
        self.popover = Gtk.PopoverMenu()
        self.popover.set_parent(self)
        self.popover.set_has_arrow(False)
        self.popover.set_halign(Gtk.Align.START)

    def _copy_link(self):
        link = self._menu_link
        if link.startswith('mailto:'):
            link = link[7:]
        self.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(link))

    def _popup_menu(self, x, y):
        link = self.link_at_point(x, y)
        self._menu_link = link[2] if link else None
        menu = Gio.Menu()
        if link:
            sec = Gio.Menu()
            if self._menu_link.startswith('mailto:'):
                sec.append('Send Mail To…', 'term.open-link')
                sec.append('Copy E-mail Address', 'term.copy-link')
            else:
                sec.append('Open Link', 'term.open-link')
                sec.append('Copy Link Address', 'term.copy-link')
            menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append('Copy', 'term.copy')
        sec.append('Copy as HTML', 'term.copy-html')
        sec.append('Paste', 'term.paste')
        sec.append('Select All', 'term.select-all')
        menu.append_section(None, sec)
        if self.extra_menu is not None:
            for i in range(self.extra_menu.get_n_items()):
                section = self.extra_menu.get_item_link(i, Gio.MENU_LINK_SECTION)
                if section is not None:
                    menu.append_section(None, section)
        self.popover.set_menu_model(menu)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        self.popover.set_pointing_to(rect)
        self.popover.popup()

    # ------------------------------------------------------------ بازنشانی
    def reset(self, clear=False):
        t = self.term
        if clear:
            t.full_reset()
            t.clear_history()
            self.scroll_offset = 0
            self.sel_anchor = self.sel_end = None
            self.write('\x0c')
        else:
            main = list(t.main)
            x, y = t.x, t.y
            if t.using_alt:
                s = t.saved[False]
                x, y = (s[0], s[1]) if s else (0, t.rows - 1)
            t.full_reset()
            t.main[:] = main
            t.x, t.y = x, y
        self.emit('scroll-changed')
        self.queue_draw()

    def set_read_only(self, ro):
        if ro != self.read_only:
            self.read_only = ro
            self.emit('read-only-changed')

    # ------------------------------------------------------------ صفحه‌کلید
    def _on_focus_in(self, *a):
        self.focused = True
        self._last_activity = time.monotonic()
        self._blink_visible = True
        self.im.focus_in()
        if self.term.focus_events:
            self.write('\x1b[I')
        self.queue_draw()

    def _on_focus_out(self, *a):
        self.focused = False
        self.im.focus_out()
        if self.term.focus_events:
            self.write('\x1b[O')
        self.queue_draw()

    def _bell(self):
        p = self.profile
        if p['audible_bell']:
            display = self.get_display()
            if display:
                display.beep()
        if p['visual_bell'] and not self._flash:
            self._flash = True
            self.queue_draw()

            def off():
                self._flash = False
                self.queue_draw()
                return False
            GLib.timeout_add(120, off)
        self.emit('bell')

    def _user_input(self, text):
        if self.read_only:
            return
        if self.scroll_offset and self.profile['scroll_on_keystroke']:
            self.scroll_offset = 0
            self.emit('scroll-changed')
        self.write(text)
        self.queue_draw()

    def _latin_keyval(self, keyval, keycode, state):
        """کلید معادل در چیدمان انگلیسی، تا Ctrl+C و … با چیدمان فارسی هم کار کنند."""
        return latin_key(self.get_display(), keyval, keycode, state)[0]

    def _on_key_released(self, ctrl, keyval, keycode, state):
        ev = ctrl.get_current_event()
        if ev is not None:
            self.im.filter_keypress(ev)

    def _erase_binding(self, binding, default):
        if binding == 'auto':
            binding = default
        if binding == 'ascii-backspace':
            return '\x08'
        if binding == 'ascii-delete':
            return '\x7f'
        if binding == 'delete-sequence':
            return '\x1b[3~'
        if binding == 'tty':
            try:
                c = termios.tcgetattr(self.fd)[6][termios.VERASE]
                return c.decode() if isinstance(c, bytes) else chr(c)
            except (termios.error, TypeError):
                return '\x7f'
        return '\x7f'

    def _bidi_cursor(self, c=None):
        """جای مکان‌نما در سطری که farsiterm با چیدمان دوسویه کشیده است، یا None.
        خروجی: (خانه‌ها، ستون مکان‌نما، جاهای مجاز به ترتیب دیداری، آیا کنار مکان‌نما
        راست‌به‌چپ است). جاهای مجاز همهٔ خانه‌های تکه تا یک خانه پس از آخرین حرف‌اند
        (جای مکان‌نما هنگام نوشتن)."""
        t = self.term
        r = t.y + self.scroll_offset
        if not (0 <= r < len(self.row_segs)) or not self.row_segs[r] or \
                r >= len(self.row_info) or self.row_info[r] is None:
            return None
        line, _abs = self._visible_line(r)
        cells = line.cells
        n = min(len(cells), t.cols)
        if c is None:
            c = t.x
        if not 0 <= c < n:
            return None
        segs = self.row_segs[r]
        seg = next(((a, b, rtl) for a, b, rtl in segs if a <= c < b), None) or \
            next(((a, b, rtl) for a, b, rtl in segs if b == c), None) or \
            next(((a, b, rtl) for a, b, rtl in segs if c < a and
                  all(self._blank(cells[i]) for i in range(c, a))), None)
        if seg is None:
            return None
        a, b, seg_rtl = seg
        vis2log, odd = self.row_info[r][0], self.row_info[r][1]
        log2vis, level = {}, {}
        for vx, lc in enumerate(vis2log):
            if lc not in log2vis:
                log2vis[lc] = vx
                level[lc] = odd[vx]
        e = a
        for i in range(a, b):
            if not self._blank(cells[i]):
                e = i + 1
        e = min(max(e, c), n - 1)
        slot = e if self._blank(cells[e]) else None   # جای مکان‌نما پس از آخرین حرف
        row_key = (t.y, line.text())
        if c < a:
            # فاصلهٔ پیش از آغاز تکه (مثلاً فاصله‌ای که vim با شکستن سطر به آغاز سطر
            # بعد می‌برد): پیش از نخستین خانه، در سمتی که متن از آن آغاز می‌شود
            if a not in log2vis:
                return None
            log2vis[c] = log2vis[a] + (0.5 if level.get(a) else -0.5)
            level[c] = level.get(a)
        elif c not in log2vis:
            # درست پس از پایان تکه: کنار آخرین خانهٔ تکه، در سمتی که متن پیش می‌رود
            if c - 1 not in log2vis:
                return None
            log2vis[c] = log2vis[c - 1] + (-0.5 if level.get(c - 1) else 0.5)
        # خانه‌هایی که بخشی از یک نویسه‌اند و مکان‌نما رویشان نمی‌نشیند: نیمهٔ دوم
        # نویسهٔ دوخانه‌ای، و درون نمایش‌هایی مثل «<200c>»
        inner = {p for p in range(a, e + 1) if cells[p][0] == ''}
        text = ''.join(cells[p][0][:1] or '\0' for p in range(a, e + 1))
        for mt in ESCAPED_CHAR_RE.finditer(text):
            inner.update(range(a + mt.start() + 1, a + mt.end()))
        pos = [p for p in range(min(a, c), e + 1) if p in log2vis and (p not in inner or p == c)]
        if slot is not None and slot != c and self._no_end == row_key and slot in pos:
            pos.remove(slot)
        pos.sort(key=lambda p: log2vis[p])

        def strong(i):
            ch = cells[i][0]
            return ch and unicodedata.bidirectional(ch[0]) in ('L', 'R', 'AL')
        # جهت کنار مکان‌نما: نزدیک‌ترین حرف قوی (واژهٔ انگلیسی میان متن فارسی
        # چپ‌به‌راست است)؛ وگرنه جهت پاراگراف تکه
        rtl = seg_rtl
        for i in list(range(min(c, b - 1), a - 1, -1)) + list(range(c + 1, b)):
            if strong(i) and i in level:
                rtl = level[i]
                break
        # دنبالهٔ سطر شکسته‌شده: فاصله‌های آغاز این سطر و پایان سطر شکسته جزو متن‌اند
        # و کلید لبه از رویشان رد می‌شود
        prev_line = self._visible_line(r - 1)[0] if r > 0 else None
        cont_prev = prev_line is not None and prev_line.wrapped
        lead = min(pos)
        if cont_prev and all(self._blank(cells[i]) for i in range(0, lead)):
            lead = 0
        tail = max(pos)
        if line.wrapped and all(self._blank(cells[i]) for i in range(tail + 1, n)):
            tail = n - 1
        # فاصله‌هایی که پس از گذر از مرز شکست در سطر کناری می‌افتند (آغاز سطر بعد،
        # پایان سطر قبل) جدا از متن کشیده می‌شوند؛ گام لبه از رویشان هم رد می‌شود
        skip_next = skip_prev = 0
        if line.wrapped and r + 1 < t.rows:
            nc = self._visible_line(r + 1)[0].cells[:n]
            while skip_next < len(nc) - 1 and self._blank(nc[skip_next]):
                skip_next += 1
            if skip_next == len(nc) - 1:
                skip_next = 0
        if prev_line is not None and prev_line.wrapped:
            pc = prev_line.cells[:n]
            while skip_prev < len(pc) - 1 and self._blank(pc[len(pc) - 1 - skip_prev]):
                skip_prev += 1
            if skip_prev == len(pc) - 1:
                skip_prev = 0
        return (cells, c, pos, rtl, seg_rtl, inner, slot, row_key, lead, tail,
                skip_next, skip_prev, cont_prev, line.wrapped)

    def _arrow_keys(self, c, shift, alt, control):
        """کلید چپ/راست روی متنی که راست‌به‌چپ کشیده شده. برنامه‌ها مکان‌نما را به
        ترتیب منطقی متن حرکت می‌دهند (راست = حرف بعدی) و در متن فارسی این یعنی حرکت
        برعکس روی صفحه، و در مرز فارسی و انگلیسی پرش و رفت‌وبرگشت. پس مقصد روی صفحه
        پیدا می‌شود — خانهٔ کناری، یا با Ctrl لبهٔ واژهٔ کناری — و به اندازهٔ فاصلهٔ
        منطقی‌اش کلید یک‌حرفی فرستاده می‌شود (Shift برای گزینش نگه داشته می‌شود).
        None یعنی سطر دوسویه نیست و کلید دست‌نخورده می‌رود."""
        t = self.term
        # مکان‌نمای پنهان: برنامه مکان‌نمای خودش را می‌کشد و جای مکان‌نمای ترمینال
        # چیزی نمی‌گوید
        ctx = self._bidi_cursor() if t.cursor_visible else None
        if ctx is None:
            self._arrow_last = None
            return None
        row_key = ctx[7]
        last, self._arrow_last = self._arrow_last, None
        if last and last[0] == row_key:
            _k, from_x, target, out_seq, when = last
            if out_seq == self._out_seq and t.x == from_x and time.monotonic() - when < 0.5:
                # برنامه هنوز به کلیدهای قبلی پاسخ نداده (کلید نگه داشته شده یا اتصال
                # کند است): از جایی حساب می‌شود که مکان‌نما به آن می‌رسد
                ctx = self._bidi_cursor(target) or ctx
            elif out_seq != self._out_seq and target == ctx[6] and t.x != target:
                # برنامه مکان‌نما را پس از آخرین حرف نگذاشت (حالت عادی vim): آن جا
                # در این سطر کنار گذاشته می‌شود، وگرنه هر بار همان‌جا را هدف می‌گیرد
                self._no_end = row_key
                ctx = self._bidi_cursor()
        if t.x == ctx[6]:
            self._no_end = None
        (cells, cur, pos, rtl, para_rtl, inner, slot, row_key, lead, tail,
         skip_next, skip_prev, cont_prev, cont_next) = ctx
        step = 1 if c == 'C' else -1

        def seq(key, mods):
            if mods > 1:
                return '\x1b[1;%d%s' % (mods, key)
            return ('\x1bO' if t.app_cursor else '\x1b[') + key
        m = 1 + shift + 2 * alt + 4 * control
        logical = ('D' if c == 'C' else 'C') if rtl else c
        if alt or cur not in pos:
            # معنای Alt با جهت‌نما به برنامه بستگی دارد: فقط جهت درست می‌شود
            return seq(logical, m)
        i = pos.index(cur)
        j = i + step
        if control:
            blank = lambda p: self._blank(cells[p])
            while 0 <= j < len(pos) and blank(pos[j]):
                j += step
            if 0 <= j < len(pos):
                while 0 <= j + step < len(pos) and not blank(pos[j + step]):
                    j += step
        if not 0 <= j < len(pos):
            # لبهٔ سطر روی صفحه: به سطر کناری در جهت خواندن پاراگراف (در متن راست‌به‌چپ
            # چپ = سطر بعد)
            key = ('D' if c == 'C' else 'C') if para_rtl else c
            end = tail if key == 'C' else lead
            if (cont_next if key == 'C' else cont_prev):
                # سطر شکسته‌شده: لبهٔ دیداری همیشه آغاز یا پایان منطقی سطر نیست (واژهٔ
                # انگلیسی در لبه)، پس تا آن‌جا و یک گام بیشتر تا سطر کناری
                lo, hi = min(cur, end), max(cur, end)
                k = sum(1 for x in range(lo, hi) if x not in inner) + 1 + \
                    (skip_next if key == 'C' else skip_prev)
                return seq(key, 1 + shift) * k
            if not shift and cur == (max(pos) if key == 'C' else min(pos)):
                # آغاز یا پایان خود سطر: یک گام، تا برنامه اگر سطر دیگری دارد (ورودی
                # چندخطی، vim با whichwrap) به آن برود
                return seq(key, m)
            # لبهٔ دیداری وسط متن منطقی: گام منطقی مکان‌نما را روی صفحه به عقب می‌برد
            return ''
        p = pos[j]
        lo, hi = min(cur, p), max(cur, p)
        k = sum(1 for x in range(lo, hi) if x not in inner)
        self._arrow_last = (row_key, t.x, p, self._out_seq, time.monotonic())
        return seq('C' if p > cur else 'D', 1 + shift) * k

    def _on_key_pressed(self, ctrl, keyval, keycode, state):
        M = Gdk.ModifierType
        shift = bool(state & M.SHIFT_MASK)
        control = bool(state & M.CONTROL_MASK)
        alt = bool(state & M.ALT_MASK)
        name = Gdk.keyval_name(keyval) or ''
        t = self.term
        self._last_activity = time.monotonic()
        if not self._blink_visible:
            self._blink_visible = True
            self.queue_draw()

        if shift and not alt:
            rows = max(1, t.rows - 1)
            if not control:
                if name in ('Page_Up', 'KP_Page_Up'):
                    self.scroll_lines(rows)
                    return True
                if name in ('Page_Down', 'KP_Page_Down'):
                    self.scroll_lines(-rows)
                    return True
                if name == 'Home' and not t.using_alt:
                    self.scroll_lines(len(t.history))
                    return True
                if name == 'End' and not t.using_alt:
                    self.scroll_lines(-len(t.history))
                    return True
                if name == 'Insert':
                    self.paste_clipboard()
                    return True
            else:
                if name == 'Up':
                    self.scroll_lines(1)
                    return True
                if name == 'Down':
                    self.scroll_lines(-1)
                    return True

        if self.read_only:
            return name not in ('Tab', 'ISO_Left_Tab')

        if Gdk.keyval_to_unicode(keyval) or name in ('Return', 'space'):
            self._set_pointer('none')

        if not control and not alt:
            ev = ctrl.get_current_event()
            if ev is not None and name not in ('Return', 'KP_Enter', 'BackSpace', 'Tab',
                                               'ISO_Left_Tab', 'Escape', 'Delete',
                                               'KP_Delete') \
                    and not (t.app_keypad and name in KEYPAD_APP) \
                    and self.im.filter_keypress(ev):
                return True

        m = 1 + shift + 2 * alt + 4 * control
        s = None
        if name in CURSOR_KEYS:
            c = CURSOR_KEYS[name]
            if c in 'CD':
                s = self._arrow_keys(c, shift, alt, control)
                if s is not None:
                    if s:
                        self._user_input(s)
                    return True
            if m > 1:
                s = '\x1b[1;%d%s' % (m, c)
            else:
                s = ('\x1bO' if t.app_cursor else '\x1b[') + c
        elif name in ('Delete', 'KP_Delete'):
            if m > 1:
                s = '\x1b[3;%d~' % m
            else:
                s = self._erase_binding(self.profile['delete_binding'], 'delete-sequence')
        elif name in TILDE_KEYS:
            n = TILDE_KEYS[name]
            s = '\x1b[%d;%d~' % (n, m) if m > 1 else '\x1b[%d~' % n
        elif name in SS3_KEYS:
            c = SS3_KEYS[name]
            s = '\x1b[1;%d%s' % (m, c) if m > 1 else '\x1bO' + c
        elif t.app_keypad and name in KEYPAD_APP and not control:
            s = '\x1bO' + KEYPAD_APP[name]
        elif name == 'BackSpace':
            s = self._erase_binding(self.profile['backspace_binding'], 'ascii-delete')
            if control:
                s = '\x08' if s == '\x7f' else '\x7f'
            if alt:
                s = '\x1b' + s
        elif name in ('Return', 'KP_Enter'):
            if t.modify_other_keys and (shift or control):
                s = '\x1b[27;%d;13~' % m
            else:
                s = '\x1b\r' if alt else '\r'
                if t.lnm:
                    s += '\n'
        elif name == 'Tab':
            s = '\x1b\t' if alt else '\t'
        elif name == 'ISO_Left_Tab':
            s = '\x1b[Z'
        elif name == 'Escape':
            s = '\x1b'
        elif control:
            base = self._latin_keyval(keyval, keycode, state)
            u = Gdk.keyval_to_unicode(Gdk.keyval_to_lower(base))
            ch = chr(u) if u else ''
            if 'a' <= ch <= 'z':
                s = chr(ord(ch) - 96)
            elif ch in CTRL_SYMBOLS:
                s = CTRL_SYMBOLS[ch]
            if s and alt:
                s = '\x1b' + s
        else:
            u = Gdk.keyval_to_unicode(keyval)
            if u:
                s = ('\x1b' if alt else '') + chr(u)
        if s:
            self._user_input(s)
            return True
        return False
