"""تنظیمات سراسری و نمایه‌ها (profile) به سبک ترمینال گنوم."""

import copy
import json
import os
import uuid

from gi.repository import GLib

CONFIG = os.path.join(GLib.get_user_config_dir(), 'farsiterm', 'config.json')

# رنگ‌های «تم سیستم» (وقتی نمایه از رنگ‌های تم استفاده می‌کند)
THEME_COLORS = {
    'dark': {'foreground': '#deddda', 'background': '#1e1e1e'},
    'light': {'foreground': '#241f31', 'background': '#fafafa'},
}

# طرح‌های رنگ متن/زمینهٔ ترمینال گنوم
COLOR_SCHEMES = [
    ('black-on-yellow', 'Black on light yellow', '#000000', '#ffffdd'),
    ('black-on-white', 'Black on white', '#000000', '#ffffff'),
    ('gray-on-black', 'Gray on black', '#aaaaaa', '#000000'),
    ('green-on-black', 'Green on black', '#00ff00', '#000000'),
    ('white-on-black', 'White on black', '#ffffff', '#000000'),
    ('gnome-light', 'GNOME light', '#171421', '#ffffff'),
    ('gnome-dark', 'GNOME dark', '#d0cfcc', '#171421'),
    ('tango-light', 'Tango light', '#2e3436', '#eeeeec'),
    ('tango-dark', 'Tango dark', '#d3d7cf', '#2e3436'),
    ('solarized-light', 'Solarized light', '#657b83', '#fdf6e3'),
    ('solarized-dark', 'Solarized dark', '#839496', '#002b36'),
]

PALETTES = [
    ('gnome', 'GNOME', ['#171421', '#c01c28', '#26a269', '#a2734c', '#12488b', '#a347ba',
                       '#2aa1b3', '#d0cfcc', '#5e5c64', '#f66151', '#33d17a', '#e9ad0c',
                       '#2a7bde', '#c061cb', '#33c7de', '#ffffff']),
    ('tango', 'Tango', ['#2e3436', '#cc0000', '#4e9a06', '#c4a000', '#3465a4', '#75507b',
                        '#06989a', '#d3d7cf', '#555753', '#ef2929', '#8ae234', '#fce94f',
                        '#729fcf', '#ad7fa8', '#34e2e2', '#eeeeec']),
    ('linux', 'Linux console', ['#000000', '#aa0000', '#00aa00', '#aa5500', '#0000aa',
                               '#aa00aa', '#00aaaa', '#aaaaaa', '#555555', '#ff5555',
                               '#55ff55', '#ffff55', '#5555ff', '#ff55ff', '#55ffff',
                               '#ffffff']),
    ('xterm', 'XTerm', ['#000000', '#cd0000', '#00cd00', '#cdcd00', '#0000ee', '#cd00cd',
                        '#00cdcd', '#e5e5e5', '#7f7f7f', '#ff0000', '#00ff00', '#ffff00',
                        '#5c5cff', '#ff00ff', '#00ffff', '#ffffff']),
    ('rxvt', 'Rxvt', ['#000000', '#cd0000', '#00cd00', '#cdcd00', '#0000cd', '#cd00cd',
                      '#00cdcd', '#faebd7', '#404040', '#ff0000', '#00ff00', '#ffff00',
                      '#0000ff', '#ff00ff', '#00ffff', '#ffffff']),
    ('solarized', 'Solarized', ['#073642', '#dc322f', '#859900', '#b58900', '#268bd2',
                                '#d33682', '#2aa198', '#eee8d5', '#002b36', '#cb4b16',
                                '#586e75', '#657b83', '#839496', '#6c71c4', '#93a1a1',
                                '#fdf6e3']),
]

ENCODINGS = [
    ('UTF-8', 'Unicode (UTF-8)'),
    ('windows-1256', 'Arabic/Persian (Windows-1256)'),
    ('iso-8859-6', 'Arabic (ISO-8859-6)'),
    ('iso-8859-1', 'Western (ISO-8859-1)'),
    ('windows-1252', 'Western (Windows-1252)'),
    ('iso-8859-15', 'Western (ISO-8859-15)'),
    ('koi8-r', 'Cyrillic (KOI8-R)'),
    ('windows-1251', 'Cyrillic (Windows-1251)'),
    ('iso-8859-7', 'Greek (ISO-8859-7)'),
    ('iso-8859-8', 'Hebrew (ISO-8859-8)'),
    ('iso-8859-9', 'Turkish (ISO-8859-9)'),
    ('gb18030', 'Chinese Simplified (GB18030)'),
    ('big5', 'Chinese Traditional (Big5)'),
    ('shift_jis', 'Japanese (Shift_JIS)'),
    ('euc-jp', 'Japanese (EUC-JP)'),
    ('euc-kr', 'Korean (EUC-KR)'),
]

PROFILE_DEFAULTS = {
    'name': 'Unnamed',
    # متن
    'width': 80,
    'height': 24,
    'latin_font': 'DejaVu Sans Mono',
    'persian_font': 'Vazirmatn',
    'font_size': 12,
    'cell_width_scale': 1.0,
    'cell_height_scale': 1.0,
    'allow_bold': True,
    'text_blink': 'always',          # never | focused | unfocused | always
    'cursor_shape': 'block',         # block | ibeam | underline
    'cursor_blink': 'system',        # system | on | off
    'audible_bell': True,
    'visual_bell': False,
    # رنگ‌ها
    'use_theme_colors': True,
    'foreground': '#171421',
    'background': '#ffffff',
    'palette': list(PALETTES[0][2]),
    'bold_is_bright': False,
    'bold_color_same': True,
    'bold_color': '#000000',
    'cursor_colors_set': False,
    'cursor_background': '#000000',
    'cursor_foreground': '#ffffff',
    'highlight_colors_set': False,
    'highlight_background': '#3a5f8f',
    'highlight_foreground': '#ffffff',
    'use_transparent_background': False,
    'background_transparency': 20,   # درصد
    # پیمایش
    'show_scrollbar': True,
    'scroll_on_output': False,
    'scroll_on_keystroke': True,
    'limit_scrollback': True,
    'scrollback': 10000,
    # فرمان
    'login_shell': False,
    'use_custom_command': False,
    'custom_command': '',
    'preserve_cwd': 'safe',          # never | safe | always
    'exit_action': 'close',          # close | restart | hold
    # سازگاری
    'backspace_binding': 'ascii-delete',
    'delete_binding': 'delete-sequence',
    'encoding': 'UTF-8',
    'ambiguous_width': 'narrow',     # narrow | wide
    'word_chars': '-#%&+,./:=?@_~',
}

GLOBAL_DEFAULTS = {
    'theme': 'system',               # system | dark | light
    'direction': 'auto',             # auto | ltr | rtl
    'new_terminal_mode': 'window',   # window | tab
    'new_tab_position': 'last',      # last | next
    'always_show_tabs': False,
    'show_menubar': False,
    'confirm_close': True,
    'shortcuts_enabled': True,
    'menu_accel_enabled': True,      # F10
    'shortcuts': {},                 # کنش ← میان‌بر (فقط موارد تغییرکرده)
    'default_profile': 'default',
    'profiles': {},
}

# کلیدهای نسخه‌های قبلی که به نمایهٔ پیش‌فرض منتقل می‌شوند
_LEGACY_PROFILE_KEYS = ('latin_font', 'persian_font', 'font_size', 'scrollback',
                        'bold_is_bright', 'width', 'height')


class Settings(dict):
    def __init__(self):
        super().__init__(copy.deepcopy(GLOBAL_DEFAULTS))
        try:
            with open(CONFIG) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        legacy = {k: data.pop(k) for k in _LEGACY_PROFILE_KEYS if k in data}
        self.update(data)
        if not self['profiles']:
            p = dict(PROFILE_DEFAULTS, name='Default')
            p['palette'] = list(p['palette'])
            p.update(legacy)
            self['profiles'] = {'default': p}
            self['default_profile'] = 'default'
        for pid, p in self['profiles'].items():
            for k, v in PROFILE_DEFAULTS.items():
                p.setdefault(k, copy.deepcopy(v))
            if p['name'] == 'پیش‌فرض':  # نام نسخه‌های فارسی
                p['name'] = 'Default'
        if self['default_profile'] not in self['profiles']:
            self['default_profile'] = next(iter(self['profiles']))

    def save(self):
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        tmp = CONFIG + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(dict(self), f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG)

    # ---------------------------------------------------------------- نمایه‌ها
    @property
    def profiles(self):
        return self['profiles']

    def profile(self, pid=None):
        return self.profiles.get(pid) or self.profiles[self['default_profile']]

    def profile_id(self, profile):
        for pid, p in self.profiles.items():
            if p is profile:
                return pid
        return self['default_profile']

    def find_profile(self, name_or_id):
        if name_or_id in self.profiles:
            return name_or_id
        for pid, p in self.profiles.items():
            if p['name'] == name_or_id:
                return pid
        return None

    def sorted_profiles(self):
        return sorted(self.profiles.items(), key=lambda kv: kv[1]['name'])

    def new_profile(self, name, base=None):
        p = copy.deepcopy(base) if base else copy.deepcopy(PROFILE_DEFAULTS)
        p['name'] = name
        pid = uuid.uuid4().hex[:12]
        self.profiles[pid] = p
        return pid

    def delete_profile(self, pid):
        if len(self.profiles) > 1 and pid in self.profiles:
            del self.profiles[pid]
            if self['default_profile'] == pid:
                self['default_profile'] = next(iter(self.profiles))


# کنش‌ها و میان‌برهای پیش‌فرض (همان ترمینال گنوم)؛ پنجرهٔ ترجیحات اینها را ویرایش می‌کند
ACTIONS = [
    ('File', [
        ('win.new-tab', 'New Tab', '<Ctrl><Shift>t'),
        ('app.new-window', 'New Window', '<Ctrl><Shift>n'),
        ('win.close-tab', 'Close Tab', '<Ctrl><Shift>w'),
        ('win.close-window', 'Close Window', '<Ctrl><Shift>q'),
    ]),
    ('Edit', [
        ('win.copy', 'Copy', '<Ctrl><Shift>c'),
        ('win.copy-html', 'Copy as HTML', ''),
        ('win.paste', 'Paste', '<Ctrl><Shift>v'),
        ('win.select-all', 'Select All', '<Ctrl><Shift>a'),
        ('app.preferences', 'Preferences', '<Ctrl>comma'),
    ]),
    ('View', [
        ('win.show-menubar', 'Show Menubar', ''),
        ('win.fullscreen', 'Full Screen', 'F11'),
        ('win.zoom-in', 'Zoom In', '<Ctrl>plus'),
        ('win.zoom-out', 'Zoom Out', '<Ctrl>minus'),
        ('win.zoom-normal', 'Normal Size', '<Ctrl>0'),
    ]),
    ('Search', [
        ('win.find', 'Find', '<Ctrl><Shift>f'),
        ('win.find-next', 'Find Next', '<Ctrl><Shift>g'),
        ('win.find-previous', 'Find Previous', '<Ctrl><Shift>h'),
        ('win.find-clear', 'Clear Highlight', '<Ctrl><Shift>j'),
    ]),
    ('Terminal', [
        ('win.set-title', 'Set Title', ''),
        ('win.read-only', 'Read-Only', ''),
        ('win.reset', 'Reset', ''),
        ('win.reset-clear', 'Reset and Clear', ''),
        ('win.cycle-direction', 'Next Paragraph Direction', '<Ctrl><Shift>d'),
    ]),
    ('Tabs', [
        ('win.prev-tab', 'Previous Tab', '<Ctrl>Page_Up'),
        ('win.next-tab', 'Next Tab', '<Ctrl>Page_Down'),
        ('win.move-tab-left', 'Move Tab Left', '<Ctrl><Shift>Page_Up'),
        ('win.move-tab-right', 'Move Tab Right', '<Ctrl><Shift>Page_Down'),
        ('win.detach-tab', 'Detach Tab', ''),
    ] + [('win.switch-tab::%d' % i, 'Switch to Tab %d' % i, '<Alt>%d' % (i % 10))
         for i in range(1, 11)]),
]
# میان‌برهای جایگزین ثابت
EXTRA_ACCELS = {'win.zoom-in': ['<Ctrl>equal', '<Ctrl>KP_Add'],
                'win.zoom-out': ['<Ctrl>KP_Subtract'], 'win.zoom-normal': ['<Ctrl>KP_0']}
