#!/usr/bin/env python3
"""ترمینال فارسی — شبیه‌ساز ترمینال با پشتیبانی کامل از متن راست‌به‌چپ."""

import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

import view as termview  # noqa: E402
from settings import ACTIONS, EXTRA_ACCELS, Settings  # noqa: E402
from view import TerminalView  # noqa: E402

APP_ID = 'io.github.jvti.farsiterm'
VERSION = '2.0'
APP_NAME = 'Farsi Terminal'

DIRECTIONS = ['auto', 'ltr', 'rtl']
DIRECTION_LABELS = {'auto': 'Automatic', 'ltr': 'Left to Right', 'rtl': 'Right to Left'}
THEMES = ['system', 'dark', 'light']
THEME_LABELS = {'system': 'Follow System', 'dark': 'Dark', 'light': 'Light'}

CSS = b"""
window.ft-transparent, window.ft-transparent notebook,
window.ft-transparent notebook > stack, window.ft-transparent .ft-page {
    background: none;
}
.ft-zoom-label { min-width: 4em; }
"""


def all_actions():
    for _section, items in ACTIONS:
        yield from items


class SystemTheme:
    """تیره/روشن بودن تم سیستم از پورتال freedesktop (GNOME، KDE و …)، با پشتیبان
    gsettings گنوم؛ on_change هنگام عوض شدن تم سیستم صدا زده می‌شود."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.dark = True
        self._proxy = self._gsettings = None
        try:
            self._proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None,
                'org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop',
                'org.freedesktop.portal.Settings', None)
            self.dark = self._scheme_is_dark(self._read_portal())
            self._proxy.connect('g-signal', self._on_portal_signal)
            return
        except (GLib.Error, TypeError, ValueError):
            self._proxy = None
        src = Gio.SettingsSchemaSource.get_default()
        schema = src and src.lookup('org.gnome.desktop.interface', True)
        if schema and schema.has_key('color-scheme'):
            self._gsettings = Gio.Settings.new('org.gnome.desktop.interface')
            self.dark = self._gsettings.get_string('color-scheme') == 'prefer-dark'
            self._gsettings.connect('changed::color-scheme', self._on_gsettings)

    def _read_portal(self):
        args = GLib.Variant('(ss)', ('org.freedesktop.appearance', 'color-scheme'))
        try:
            return self._proxy.call_sync('ReadOne', args, Gio.DBusCallFlags.NONE, 1000, None)[0]
        except GLib.Error:  # پورتال قدیمی: Read مقدار را دو بار در variant می‌پیچد
            v = self._proxy.call_sync('Read', args, Gio.DBusCallFlags.NONE, 1000, None)[0]
            return v.unpack() if isinstance(v, GLib.Variant) else v

    @staticmethod
    def _scheme_is_dark(value):
        if isinstance(value, GLib.Variant):
            value = value.unpack()
        return value == 1  # ۰: بی‌ترجیح، ۱: تیره، ۲: روشن

    def _on_portal_signal(self, proxy, sender, signal, params):
        if signal != 'SettingChanged':
            return
        ns, key, value = params.unpack()
        if ns == 'org.freedesktop.appearance' and key == 'color-scheme':
            self._set(self._scheme_is_dark(value))

    def _on_gsettings(self, settings, key):
        self._set(settings.get_string(key) == 'prefer-dark')

    def _set(self, dark):
        if dark != self.dark:
            self.dark = dark
            self.on_change()


def focus_later(widget):
    """فوکوس پس از بازگشت به حلقهٔ رویداد؛ فقط یک بار (grab_focus مقدار True
    برمی‌گرداند و idle_add آن را بی‌پایان تکرار می‌کرد)."""
    GLib.idle_add(lambda: widget.grab_focus() and False)


def confirm(parent, heading, body, accept_label, callback):
    """پرسش تأیید (مثل ترمینال گنوم پیش از بستن فرایند در حال اجرا)."""
    dlg = Adw.AlertDialog(heading=heading, body=body)
    dlg.add_response('cancel', 'Cancel')
    dlg.add_response('accept', accept_label)
    dlg.set_response_appearance('accept', Adw.ResponseAppearance.DESTRUCTIVE)
    dlg.set_default_response('cancel')
    dlg.set_close_response('cancel')
    dlg.connect('response', lambda d, r: r == 'accept' and callback())
    dlg.present(parent)


class TermPage(Gtk.Box):
    """یک زبانه: ترمینال + نوار پیمایش + بنر «فرایند پایان یافت» + برچسب زبانه."""

    _next_id = 0

    def __init__(self, app, profile_id, cwd=None, command=None, zoom=1.0, title=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class('ft-page')
        TermPage._next_id += 1
        self.page_id = str(TermPage._next_id)
        self.app = app
        self.profile_id = profile_id if profile_id in app.settings.profiles \
            else app.settings['default_profile']
        self.custom_title = title
        profile = app.settings.profile(self.profile_id)
        self.view = view = TerminalView(app.settings, profile, cwd, command, zoom)
        view.extra_menu = app.context_menu

        self.banner = Adw.Banner(button_label='Relaunch')
        self.banner.connect('button-clicked', lambda b: self.relaunch())
        self.append(self.banner)

        row = Gtk.Box()
        row.append(view)
        self.adj = Gtk.Adjustment()
        self.scrollbar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL,
                                       adjustment=self.adj)
        row.append(self.scrollbar)
        self.append(row)
        self._syncing = False
        view.connect('scroll-changed', lambda v: self._sync_bar())
        self.adj.connect('value-changed', self._on_adj)
        self._sync_bar()

        # برچسب زبانه
        self.bell_icon = Gtk.Image(icon_name='preferences-system-notifications-symbolic',
                                   visible=False)
        self.label = Gtk.Label(label='Terminal', ellipsize=3, width_chars=10,
                               max_width_chars=24)
        close = Gtk.Button(icon_name='window-close-symbolic', has_frame=False,
                           tooltip_text='Close Tab')
        close.connect('clicked', lambda b: self.window and self.window.close_tab(self))
        self.tab = Gtk.Box(spacing=4)
        self.tab.append(self.bell_icon)
        self.tab.append(self.label)
        self.tab.append(close)
        self._setup_tab_menu()

        view.connect('title-changed', lambda v, t: self.update_title())
        view.connect('child-exited', self._on_exit)
        view.connect('bell', self._on_bell)
        view.connect('notification', lambda v, t, b: app.notify(self, t, b))
        view.connect('read-only-changed', lambda v: self.window and
                     self.window.sync_page_state())
        self.apply_profile()

    def dispose(self):
        """پایان کار زبانه: فرایند بسته و پاپ‌اورها از والدشان جدا می‌شوند."""
        self.view.close()
        self.view.dispose_menus()
        self.tab_popover.unparent()

    @property
    def window(self):
        root = self.get_root()
        return root if isinstance(root, TermWindow) else None

    @property
    def profile(self):
        return self.app.settings.profile(self.profile_id)

    # ------------------------------------------------------------ نمایه
    def set_profile(self, pid):
        self.profile_id = pid
        self.view.set_profile(self.profile)
        self.apply_profile()

    def apply_profile(self):
        self.scrollbar.set_visible(self.profile['show_scrollbar'])
        if self.window:
            self.window.update_transparency()

    # ------------------------------------------------------------ نوار پیمایش
    def _sync_bar(self):
        v = self.view
        t = v.term
        nh = len(t.history)
        self._syncing = True
        self.adj.configure(nh - v.scroll_offset, 0, nh + t.rows, 1, t.rows, t.rows)
        self._syncing = False

    def _on_adj(self, *a):
        if not self._syncing:
            self.view.scroll_to(len(self.view.term.history) - round(self.adj.get_value()))

    # ------------------------------------------------------------ عنوان
    def title(self):
        return self.custom_title or self.view.term.title or 'Terminal'

    def update_title(self):
        t = self.title()
        self.label.set_label(t)
        self.tab.set_tooltip_text(t)
        win = self.window
        if win and win.current_page is self:
            win.set_title(t)

    # ------------------------------------------------------------ پایان فرایند
    def _on_exit(self, view, status):
        action = self.profile['exit_action']
        if action == 'restart':
            GLib.idle_add(self.relaunch)
        elif action == 'hold':
            if status < 0:
                msg = 'The child process was aborted by signal %d.' % -status
            elif status:
                msg = 'The child process exited with status %d.' % status
            else:
                msg = 'The child process exited normally.'
            self.banner.set_title(msg)
            self.banner.set_revealed(True)
        elif self.window:
            self.window.close_tab(self, force=True)

    def relaunch(self):
        self.banner.set_revealed(False)
        self.view.respawn()
        self.view.grab_focus()
        return False

    def _on_bell(self, view):
        win = self.window
        if win and (win.current_page is not self or not win.is_active()):
            self.bell_icon.set_visible(True)

    # ------------------------------------------------------------ منوی زبانه
    def _setup_tab_menu(self):
        group = Gio.SimpleActionGroup()
        acts = {
            'set-title': lambda: self.window and self.window.ask_title(self),
            'move-left': lambda: self.window and self.window.move_page(self, -1),
            'move-right': lambda: self.window and self.window.move_page(self, 1),
            'detach': lambda: self.window and self.window.detach_page(self),
            'close': lambda: self.window and self.window.close_tab(self),
        }
        for name, cb in acts.items():
            act = Gio.SimpleAction.new(name, None)
            act.connect('activate', lambda a, p, cb=cb: cb())
            group.add_action(act)
        self.tab.insert_action_group('tab', group)
        menu = Gio.Menu()
        menu.append('Set Title…', 'tab.set-title')
        sec = Gio.Menu()
        sec.append('Move Left', 'tab.move-left')
        sec.append('Move Right', 'tab.move-right')
        sec.append('Detach Terminal', 'tab.detach')
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append('Close Terminal', 'tab.close')
        menu.append_section(None, sec)
        self.tab_popover = pop = Gtk.PopoverMenu.new_from_model(menu)
        pop.set_parent(self.tab)
        pop.set_has_arrow(False)
        click = Gtk.GestureClick(button=0)

        def pressed(g, n, x, y):
            b = g.get_current_button()
            if b == 3:
                pop.popup()
            elif b == 2 and self.window:
                self.window.close_tab(self)
        click.connect('pressed', pressed)
        self.tab.add_controller(click)


class TermWindow(Gtk.ApplicationWindow):
    def __init__(self, app, profile_id=None, cwd=None, command=None, empty=False,
                 title=None, zoom=1.0, geometry=None):
        super().__init__(application=app, title=APP_NAME)
        self.app = app
        self.set_icon_name('utilities-terminal')
        self.set_show_menubar(app.settings['show_menubar'])
        self._closing = False

        header = Gtk.HeaderBar()
        self.set_titlebar(header)
        new_tab = Adw.SplitButton(icon_name='tab-new-symbolic', menu_model=app.new_tab_menu,
                                  tooltip_text='New Tab', dropdown_tooltip='Profiles')
        new_tab.set_action_name('win.new-tab')
        header.pack_start(new_tab)

        self.menu_button = Gtk.MenuButton(icon_name='open-menu-symbolic', primary=True,
                                          menu_model=app.window_menu, tooltip_text='Menu')
        self._add_zoom_widget(self.menu_button.get_popover())
        header.pack_end(self.menu_button)
        find = Gtk.ToggleButton(icon_name='edit-find-symbolic', tooltip_text='Find')
        header.pack_end(find)
        self.dir_button = Gtk.Button(tooltip_text='Paragraph Direction')
        self.dir_button.set_action_name('win.cycle-direction')
        header.pack_end(self.dir_button)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_child(box)
        box.append(self._build_search_bar())
        find.bind_property('active', self.search_bar, 'search-mode-enabled',
                           GObject.BindingFlags.BIDIRECTIONAL)

        self.notebook = Gtk.Notebook(scrollable=True, show_border=False, vexpand=True)
        self.notebook.set_group_name('farsiterm-tabs')
        self.notebook.connect('switch-page', self._on_switch_page)
        self.notebook.connect('page-added', self._on_page_added)
        self.notebook.connect('page-removed', self._on_page_removed)
        self.notebook.connect('create-window', self._on_create_window)
        box.append(self.notebook)
        self._install_actions()
        self._update_dir_button()
        self.connect('notify::fullscreened', lambda *a: self._set_state(
            'fullscreen', self.is_fullscreen()))
        self.connect('notify::is-active', self._on_active)
        # میان‌برها مستقل از چیدمان صفحه‌کلید: با چیدمان فارسی کلید فیزیکی معادل
        # در چیدمان لاتین با میان‌برها مقایسه می‌شود
        key = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        key.connect('key-pressed', self._on_layout_shortcut)
        self.add_controller(key)

        if not empty:
            page = self.new_tab(profile_id, cwd, command, zoom=zoom, title=title)
            p = page.profile
            cols, rows = geometry or (p['width'], p['height'])
            w, h = page.view.natural_size(cols, rows)
            self.set_default_size(w + 14, h + 47)

    def _on_layout_shortcut(self, ctrl, keyval, keycode, state):
        kv, consumed = termview.latin_key(self.get_display(), keyval, keycode, state)
        if kv == keyval:
            return False
        mask = Gtk.accelerator_get_default_mod_mask()
        mods = state & mask
        kv = Gdk.keyval_to_lower(kv)
        for action in self.app.list_action_descriptions():
            for accel in self.app.get_accels_for_action(action):
                ok, akey, amods = Gtk.accelerator_parse(accel)
                if not ok or Gdk.keyval_to_lower(akey) != kv:
                    continue
                if amods & mask in (mods, mods & ~consumed):
                    _ok, name, target = Gio.Action.parse_detailed_name(action)
                    self.activate_action(name, target)
                    return True
        return False

    # ---------------------------------------------------------------- ساخت
    def _add_zoom_widget(self, popover):
        box = Gtk.Box(halign=Gtk.Align.CENTER, spacing=6, margin_start=6, margin_end=6)
        box.add_css_class('linked')
        out = Gtk.Button(icon_name='zoom-out-symbolic', tooltip_text='Zoom Out',
                         action_name='win.zoom-out')
        self.zoom_label = Gtk.Button(label='100%', tooltip_text='Normal Size',
                                     action_name='win.zoom-normal')
        self.zoom_label.add_css_class('ft-zoom-label')
        zin = Gtk.Button(icon_name='zoom-in-symbolic', tooltip_text='Zoom In',
                         action_name='win.zoom-in')
        for b in (out, self.zoom_label, zin):
            b.add_css_class('flat')
            box.append(b)
        popover.add_child(box, 'zoom')

    def _build_search_bar(self):
        self.search_bar = Gtk.SearchBar(show_close_button=True)
        box = Gtk.Box(spacing=6)
        self.search_entry = Gtk.SearchEntry(placeholder_text='Find', width_chars=28)
        self.search_bar.connect_entry(self.search_entry)
        box.append(self.search_entry)
        nav = Gtk.Box()
        nav.add_css_class('linked')
        up = Gtk.Button(icon_name='go-up-symbolic', tooltip_text='Find Previous')
        up.connect('clicked', lambda b: self.find(backward=True))
        down = Gtk.Button(icon_name='go-down-symbolic', tooltip_text='Find Next')
        down.connect('clicked', lambda b: self.find(backward=False))
        nav.append(up)
        nav.append(down)
        box.append(nav)
        self.match_case = Gtk.CheckButton(label='Match Case')
        self.whole_word = Gtk.CheckButton(label='Match Whole Words Only')
        self.use_regex = Gtk.CheckButton(label='Match as Regular Expression')
        self.wrap_search = Gtk.CheckButton(label='Wrap Around', active=True)
        opts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6,
                       margin_bottom=6, margin_start=6, margin_end=6)
        for c in (self.match_case, self.whole_word, self.use_regex, self.wrap_search):
            opts.append(c)
            c.connect('toggled', lambda *a: self._search_changed())
        pop = Gtk.Popover(child=opts)
        box.append(Gtk.MenuButton(icon_name='emblem-system-symbolic', popover=pop,
                                  tooltip_text='Search Options'))
        self.search_bar.set_child(box)
        self.search_entry.connect('search-changed', lambda e: self._search_changed())
        self.search_entry.connect('activate', lambda e: self.find(backward=True))
        self.search_entry.connect('next-match', lambda e: self.find(backward=False))
        self.search_entry.connect('previous-match', lambda e: self.find(backward=True))
        self.search_entry.connect('stop-search', lambda e: self._close_search())
        key = Gtk.EventControllerKey()

        def on_key(c, keyval, code, state):
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and \
                    state & Gdk.ModifierType.SHIFT_MASK:
                self.find(backward=False)
                return True
            return False
        key.connect('key-pressed', on_key)
        self.search_entry.add_controller(key)
        return self.search_bar

    def _install_actions(self):
        simple = {
            'new-tab': lambda: self.new_tab_default(),
            'close-tab': lambda: self.current_page and self.close_tab(self.current_page),
            'close-window': self.close,
            'copy': lambda: self.current and self.current.copy_clipboard(),
            'copy-html': lambda: self.current and self.current.copy_html(),
            'paste': lambda: self.current and self.current.paste_clipboard(),
            'select-all': lambda: self.current and self.current.select_all(),
            'zoom-in': lambda: self._zoom(1),
            'zoom-out': lambda: self._zoom(-1),
            'zoom-normal': lambda: self._zoom(0),
            'find': self.open_search,
            'find-next': lambda: self.find(backward=False),
            'find-previous': lambda: self.find(backward=True),
            'find-clear': self._clear_search,
            'set-title': lambda: self.current_page and self.ask_title(self.current_page),
            'reset': lambda: self.current and self.current.reset(False),
            'reset-clear': lambda: self.current and self.current.reset(True),
            'cycle-direction': self.app.cycle_direction,
            'next-tab': lambda: self._switch_tab(1),
            'prev-tab': lambda: self._switch_tab(-1),
            'move-tab-left': lambda: self.current_page and self.move_page(self.current_page, -1),
            'move-tab-right': lambda: self.current_page and self.move_page(self.current_page, 1),
            'detach-tab': lambda: self.current_page and self.detach_page(self.current_page),
            'show-menu': lambda: self.menu_button.popup(),
            'about': self._about,
        }
        for name, cb in simple.items():
            act = Gio.SimpleAction.new(name, None)
            act.connect('activate', lambda a, p, cb=cb: cb())
            self.add_action(act)

        def stateful(name, vtype, initial, on_change):
            act = Gio.SimpleAction.new_stateful(name, vtype, initial)
            act.connect('change-state', lambda a, v: on_change(v))
            self.add_action(act)

        S = GLib.VariantType.new('s')
        stateful('direction', S, GLib.Variant('s', self.app.settings['direction']),
                 lambda v: self.app.set_direction(v.get_string()))
        stateful('profile', S, GLib.Variant('s', ''),
                 lambda v: self.current_page and self.app.change_page_profile(
                     self.current_page, v.get_string()))
        stateful('read-only', None, GLib.Variant('b', False),
                 lambda v: self.current and self.current.set_read_only(v.get_boolean()))
        stateful('fullscreen', None, GLib.Variant('b', False),
                 lambda v: self.fullscreen() if v.get_boolean() else self.unfullscreen())
        stateful('show-menubar', None, GLib.Variant('b', self.get_show_menubar()),
                 self._set_menubar)
        act = Gio.SimpleAction.new('new-tab-profile', S)
        act.connect('activate', lambda a, v: self.new_tab(v.get_string(), self._new_cwd()))
        self.add_action(act)
        act = Gio.SimpleAction.new('switch-tab', S)
        act.connect('activate', lambda a, v: self._goto_tab(int(v.get_string()) - 1))
        self.add_action(act)

    def _set_state(self, name, value):
        act = self.lookup_action(name)
        if act:
            act.set_state(GLib.Variant('b', value) if isinstance(value, bool)
                          else GLib.Variant('s', value))

    def _set_menubar(self, v):
        self.set_show_menubar(v.get_boolean())
        self._set_state('show-menubar', v.get_boolean())

    def _update_dir_button(self):
        d = self.app.settings['direction']
        self.dir_button.set_label({'auto': 'Auto ⇄', 'ltr': 'LTR →', 'rtl': '← RTL'}[d])
        self._set_state('direction', d)

    # ---------------------------------------------------------------- زبانه‌ها
    @property
    def current_page(self):
        return self.notebook.get_nth_page(self.notebook.get_current_page())

    @property
    def current(self):
        page = self.current_page
        return page.view if page else None

    def pages(self):
        return [self.notebook.get_nth_page(i) for i in range(self.notebook.get_n_pages())]

    def _new_cwd(self):
        page = self.current_page
        if page is None or page.profile['preserve_cwd'] == 'never':
            return None
        return page.view.cwd()

    def new_tab_default(self):
        page = self.current_page
        return self.new_tab(page.profile_id if page else None, self._new_cwd())

    def new_tab(self, profile_id=None, cwd=None, command=None, zoom=None, title=None):
        if zoom is None:
            zoom = self.current.zoom if self.current else 1.0
        page = TermPage(self.app, profile_id or self.app.settings['default_profile'],
                        cwd, command, zoom, title)
        if self.app.settings['new_tab_position'] == 'next' and self.notebook.get_n_pages():
            idx = self.notebook.insert_page(page, page.tab, self.notebook.get_current_page() + 1)
        else:
            idx = self.notebook.append_page(page, page.tab)
        self.notebook.set_current_page(idx)
        page.view.grab_focus()
        focus_later(page.view)
        return page

    def _on_page_added(self, nb, page, num):
        nb.set_tab_reorderable(page, True)
        nb.set_tab_detachable(page, True)
        self.app.views.add(page.view)
        self._update_tabs_visible()
        page.update_title()
        page.apply_profile()

    def _update_tabs_visible(self):
        n = self.notebook.get_n_pages()
        self.notebook.set_show_tabs(n > 1 or self.app.settings['always_show_tabs'])

    def close_tab(self, page, force=False):
        if self.notebook.page_num(page) < 0:
            return
        if not force and self.app.settings['confirm_close'] and page.view.has_foreground_job():
            name = page.view.foreground_name()
            confirm(self, 'Close this terminal?',
                    'The process “%s” is still running in this terminal. Closing the '
                    'terminal will kill it.' % name if name else
                    'There is still a process running in this terminal. Closing the '
                    'terminal will kill it.', 'Close Terminal', lambda: self.close_tab(page, force=True))
            return
        page.dispose()
        self.app.views.discard(page.view)
        self.notebook.remove_page(self.notebook.page_num(page))

    def _switch_tab(self, delta):
        n = self.notebook.get_n_pages()
        if n:
            self.notebook.set_current_page((self.notebook.get_current_page() + delta) % n)

    def _goto_tab(self, idx):
        if 0 <= idx < self.notebook.get_n_pages():
            self.notebook.set_current_page(idx)

    def move_page(self, page, delta):
        n = self.notebook.get_n_pages()
        idx = self.notebook.page_num(page)
        if idx >= 0 and n > 1:
            self.notebook.reorder_child(page, (idx + delta) % n)

    def detach_page(self, page):
        if self.notebook.get_n_pages() < 2:
            return
        w, h = self.get_width(), self.get_height()
        win = TermWindow(self.app, empty=True)
        win.set_default_size(w, h)
        self.notebook.detach_tab(page)
        win.notebook.append_page(page, page.tab)
        win.present()
        focus_later(page.view)

    def _on_create_window(self, nb, page):
        win = TermWindow(self.app, empty=True)
        win.set_default_size(self.get_width(), self.get_height())
        win.present()
        return win.notebook

    def _on_switch_page(self, nb, page, num):
        self.set_title(page.title())
        page.bell_icon.set_visible(False)
        focus_later(page.view)
        GLib.idle_add(self.sync_page_state)

    def sync_page_state(self):
        page = self.current_page
        if page is None:
            return False
        self._set_state('read-only', page.view.read_only)
        self._set_state('profile', page.profile_id)
        self.zoom_label.set_label('%d%%' % round(page.view.zoom * 100))
        self.update_transparency()
        if self.search_bar.get_search_mode():
            self._search_changed()
        return False

    def update_transparency(self):
        page = self.current_page
        if page is not None and page.profile['use_transparent_background']:
            self.add_css_class('ft-transparent')
        else:
            self.remove_css_class('ft-transparent')

    def _on_page_removed(self, nb, child, num):
        if nb.get_n_pages() == 0:
            if not self._closing:
                self._closing = True
                self.destroy()
        else:
            self._update_tabs_visible()

    def _on_active(self, *a):
        if self.is_active() and self.current_page:
            self.current_page.bell_icon.set_visible(False)

    def do_close_request(self):
        if self._closing:
            return False
        busy = [p for p in self.pages() if p.view.has_foreground_job()]
        if busy and self.app.settings['confirm_close']:
            confirm(self, 'Close this window?',
                    'There are still processes running in %d terminals in this window. '
                    'Closing the window will kill all of them.' % len(busy),
                    'Close Window', self._force_close)
            return True
        self._shutdown_pages()
        return False

    def _force_close(self):
        self._shutdown_pages()
        self.close()

    def _shutdown_pages(self):
        # صفحه‌ها پیش از نابودی پنجره از دفترچه برداشته می‌شوند؛ وگرنه برنامه پس از
        # بستن آخرین پنجره باز می‌ماند
        self._closing = True
        for page in self.pages():
            page.dispose()
            self.app.views.discard(page.view)
            self.notebook.remove_page(self.notebook.page_num(page))

    # ---------------------------------------------------------------- بزرگ‌نمایی
    def _zoom(self, direction):
        if self.current:
            self.current.zoom_step(direction)
            self.sync_page_state()

    # ---------------------------------------------------------------- جست‌وجو
    def open_search(self):
        self.search_bar.set_search_mode(True)
        view = self.current
        if view and view.selected_text() and '\n' not in view.selected_text():
            self.search_entry.set_text(view.selected_text())
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)

    def _close_search(self):
        self.search_bar.set_search_mode(False)
        if self.current:
            self.current.grab_focus()

    def _search_changed(self):
        view = self.current
        if view is None:
            return
        ok = view.set_search(self.search_entry.get_text(), self.match_case.get_active(),
                             self.whole_word.get_active(), self.use_regex.get_active())
        if ok:
            self.search_entry.remove_css_class('error')
        else:
            self.search_entry.add_css_class('error')

    def find(self, backward=True):
        view = self.current
        if view is None:
            return
        if not self.search_entry.get_text():
            self.open_search()
            return
        self._search_changed()
        if view.find(backward, self.wrap_search.get_active()):
            self.search_entry.remove_css_class('error')
        else:
            self.search_entry.add_css_class('error')

    def _clear_search(self):
        if self.current:
            self.current.select_none()

    # ---------------------------------------------------------------- عنوان و دیالوگ‌ها
    def ask_title(self, page):
        dlg = Adw.AlertDialog(heading='Set Title')
        entry = Gtk.Entry(text=page.custom_title or page.title(), activates_default=True,
                          placeholder_text='Empty: automatic title')
        dlg.set_extra_child(entry)
        dlg.add_response('cancel', 'Cancel')
        dlg.add_response('set', 'Set')
        dlg.set_response_appearance('set', Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response('set')
        dlg.set_close_response('cancel')

        def on_response(d, r):
            if r == 'set':
                page.custom_title = entry.get_text().strip() or None
                page.update_title()
        dlg.connect('response', on_response)
        dlg.present(self)
        entry.grab_focus()

    def _about(self):
        Adw.AboutDialog(
            application_name=APP_NAME, application_icon='utilities-terminal', version=VERSION,
            comments='A terminal emulator with full right-to-left text support:\n'
                     'Unicode bidi algorithm, Arabic-script shaping, ZWNJ and diacritics.',
            license_type=Gtk.License.GPL_3_0).present(self)



class FarsiTermApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.settings = Settings()
        self.views = set()
        self.system_theme = None

    # ---------------------------------------------------------------- راه‌اندازی
    def do_startup(self):
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.system_theme = SystemTheme(self.apply_theme)
        self.apply_theme()
        for name, cb in {
            'new-window': lambda *a: self.new_window(self._default_profile_of_active(),
                                                     self._active_cwd()),
            'preferences': lambda *a: self.show_preferences(),
            'shortcuts': lambda *a: self.show_preferences('shortcuts'),
            'quit': lambda *a: [w.close() for w in self._windows()],
        }.items():
            act = Gio.SimpleAction.new(name, None)
            act.connect('activate', cb)
            self.add_action(act)
        act = Gio.SimpleAction.new('new-window-profile', GLib.VariantType.new('s'))
        act.connect('activate', lambda a, v: self.new_window(v.get_string(), self._active_cwd()))
        self.add_action(act)
        act = Gio.SimpleAction.new('present-page', GLib.VariantType.new('s'))
        act.connect('activate', lambda a, v: self._present_page(v.get_string()))
        self.add_action(act)
        self._build_menus()
        self.apply_accels()

    def _build_menus(self):
        self.new_tab_menu = Gio.Menu()      # زبانهٔ جدید با نمایه‌ی …
        self.profile_menu = Gio.Menu()      # تغییر نمایهٔ زبانهٔ فعلی
        self._fill_profile_menus()
        direction = Gio.Menu()
        for d in DIRECTIONS:
            direction.append(DIRECTION_LABELS[d], 'win.direction::' + d)

        # منوی اصلی پنجره (دکمهٔ ☰)
        m = Gio.Menu()
        s = Gio.Menu()
        s.append('New Window', 'app.new-window')
        m.append_section(None, s)
        s = Gio.Menu()
        zoom = Gio.MenuItem()
        zoom.set_attribute_value('custom', GLib.Variant('s', 'zoom'))
        s.append_item(zoom)
        m.append_section(None, s)
        s = Gio.Menu()
        s.append('Full Screen', 'win.fullscreen')
        s.append('Find…', 'win.find')
        s.append('Read-Only', 'win.read-only')
        s.append('Show Menubar', 'win.show-menubar')
        m.append_section(None, s)
        s = Gio.Menu()
        s.append('Set Title…', 'win.set-title')
        s.append('Reset', 'win.reset')
        s.append('Reset and Clear', 'win.reset-clear')
        s.append_submenu('Profile', self.profile_menu)
        s.append_submenu('Paragraph Direction', direction)
        m.append_section(None, s)
        s = Gio.Menu()
        s.append('Preferences', 'app.preferences')
        s.append('Keyboard Shortcuts', 'app.shortcuts')
        s.append('About Farsi Terminal', 'win.about')
        m.append_section(None, s)
        self.window_menu = m

        # بخش‌های اضافهٔ منوی راست‌کلیک ترمینال
        c = Gio.Menu()
        s = Gio.Menu()
        s.append('Read-Only', 'win.read-only')
        s.append_submenu('Profile', self.profile_menu)
        s.append_submenu('Paragraph Direction', direction)
        c.append_section(None, s)
        s = Gio.Menu()
        s.append('New Tab', 'win.new-tab')
        s.append('New Window', 'app.new-window')
        s.append('Show Menubar', 'win.show-menubar')
        s.append('Preferences', 'app.preferences')
        c.append_section(None, s)
        s = Gio.Menu()
        s.append('Close Terminal', 'win.close-tab')
        c.append_section(None, s)
        self.context_menu = c

        # نوار منو (اختیاری، مثل ترمینال گنوم)
        bar = Gio.Menu()
        f = Gio.Menu()
        f.append('New Tab', 'win.new-tab')
        f.append('New Window', 'app.new-window')
        f.append_submenu('New Tab with Profile', self.new_tab_menu)
        s = Gio.Menu()
        s.append('Close Tab', 'win.close-tab')
        s.append('Close Window', 'win.close-window')
        f.append_section(None, s)
        bar.append_submenu('_File', f)
        e = Gio.Menu()
        e.append('Copy', 'win.copy')
        e.append('Copy as HTML', 'win.copy-html')
        e.append('Paste', 'win.paste')
        e.append('Select All', 'win.select-all')
        s = Gio.Menu()
        s.append('Preferences', 'app.preferences')
        e.append_section(None, s)
        bar.append_submenu('_Edit', e)
        v = Gio.Menu()
        v.append('Show Menubar', 'win.show-menubar')
        v.append('Full Screen', 'win.fullscreen')
        s = Gio.Menu()
        s.append('Zoom In', 'win.zoom-in')
        s.append('Normal Size', 'win.zoom-normal')
        s.append('Zoom Out', 'win.zoom-out')
        v.append_section(None, s)
        bar.append_submenu('_View', v)
        q = Gio.Menu()
        q.append('Find…', 'win.find')
        q.append('Find Next', 'win.find-next')
        q.append('Find Previous', 'win.find-previous')
        q.append('Clear Highlight', 'win.find-clear')
        bar.append_submenu('_Search', q)
        t = Gio.Menu()
        t.append('Set Title…', 'win.set-title')
        t.append('Read-Only', 'win.read-only')
        s = Gio.Menu()
        s.append('Reset', 'win.reset')
        s.append('Reset and Clear', 'win.reset-clear')
        t.append_section(None, s)
        s = Gio.Menu()
        s.append_submenu('Profile', self.profile_menu)
        s.append_submenu('Paragraph Direction', direction)
        t.append_section(None, s)
        bar.append_submenu('_Terminal', t)
        tb = Gio.Menu()
        tb.append('Previous Tab', 'win.prev-tab')
        tb.append('Next Tab', 'win.next-tab')
        s = Gio.Menu()
        s.append('Move Left', 'win.move-tab-left')
        s.append('Move Right', 'win.move-tab-right')
        s.append('Detach Terminal', 'win.detach-tab')
        tb.append_section(None, s)
        bar.append_submenu('_Tabs', tb)
        h = Gio.Menu()
        h.append('Keyboard Shortcuts', 'app.shortcuts')
        h.append('About', 'win.about')
        bar.append_submenu('_Help', h)
        self.set_menubar(bar)

    def _fill_profile_menus(self):
        self.new_tab_menu.remove_all()
        self.profile_menu.remove_all()
        tabs = Gio.Menu()
        for pid, p in self.settings.sorted_profiles():
            tabs.append(p['name'], 'win.new-tab-profile::' + pid)
            self.profile_menu.append(p['name'], 'win.profile::' + pid)
        self.new_tab_menu.append_section(None, tabs)
        wins = Gio.Menu()
        wins.append('New Window', 'app.new-window')
        self.new_tab_menu.append_section(None, wins)

    def apply_accels(self):
        s = self.settings
        overrides = s.get('shortcuts', {})
        for action, _label, default in all_actions():
            accel = overrides.get(action, default) if s['shortcuts_enabled'] else ''
            accels = [accel] if accel else []
            if s['shortcuts_enabled'] and accel == default:
                accels += EXTRA_ACCELS.get(action, [])
            self.set_accels_for_action(action, accels)
        self.set_accels_for_action('win.show-menu',
                                   ['F10'] if s['menu_accel_enabled'] else [])

    # ---------------------------------------------------------------- خط فرمان
    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        opts = {'cwd': cmdline.get_cwd(), 'command': None, 'mode': None, 'title': None,
                'profile': None, 'zoom': 1.0, 'geometry': None, 'maximize': False,
                'fullscreen': False, 'menubar': None}
        i = 0
        try:
            while i < len(args):
                a = args[i]
                key, eq, val = a.partition('=')

                def value():
                    nonlocal i
                    if eq:
                        return val
                    i += 1
                    if i >= len(args):
                        raise ValueError('option %s requires a value' % key)
                    return args[i]
                if a in ('-h', '--help'):
                    cmdline.print_literal(HELP)
                    return 0
                elif a == '--version':
                    cmdline.print_literal('%s %s\n' % (APP_NAME, VERSION))
                    return 0
                elif a in ('-x', '--execute', '--'):
                    opts['command'] = args[i + 1:] or None
                    break
                elif not a.startswith('-'):
                    # GApplication خودِ «--» را پیش از رسیدن به اینجا حذف می‌کند
                    opts['command'] = args[i:]
                    break
                elif key in ('-e', '--command'):
                    opts['command'] = shlex.split(value()) or None
                elif a == '--tab':
                    opts['mode'] = 'tab'
                elif a == '--window':
                    opts['mode'] = 'window'
                elif key in ('--working-directory', '-w'):
                    opts['cwd'] = os.path.join(cmdline.get_cwd() or '', value())
                elif key in ('-t', '--title'):
                    opts['title'] = value()
                elif key in ('-p', '--profile', '--window-with-profile', '--tab-with-profile'):
                    v = value()
                    pid = self.settings.find_profile(v)
                    if pid is None:
                        raise ValueError('profile “%s” not found' % v)
                    opts['profile'] = pid
                    if key == '--tab-with-profile':
                        opts['mode'] = 'tab'
                    elif key == '--window-with-profile':
                        opts['mode'] = 'window'
                elif key == '--zoom':
                    opts['zoom'] = float(value())
                elif key == '--geometry':
                    g = value().split('+')[0].split('-')[0]
                    cols, _, rows = g.lower().partition('x')
                    opts['geometry'] = (int(cols), int(rows))
                elif a == '--maximize':
                    opts['maximize'] = True
                elif a == '--full-screen':
                    opts['fullscreen'] = True
                elif a == '--show-menubar':
                    opts['menubar'] = True
                elif a == '--hide-menubar':
                    opts['menubar'] = False
                elif a in ('--wait', '--disable-factory', '-q', '--quiet'):
                    pass
                else:
                    raise ValueError('unknown option: %s' % a)
                i += 1
        except ValueError as e:
            cmdline.printerr_literal('farsiterm: %s\n' % e)
            return 1

        mode = opts['mode'] or self.settings['new_terminal_mode']
        win = self.get_active_window()
        if mode == 'tab' and isinstance(win, TermWindow):
            win.new_tab(opts['profile'], opts['cwd'], opts['command'], opts['zoom'],
                        opts['title'])
            win.present()
            return 0
        win = self.new_window(opts['profile'], opts['cwd'], opts['command'],
                              title=opts['title'], zoom=opts['zoom'],
                              geometry=opts['geometry'], present=False)
        if opts['menubar'] is not None:
            win.change_action_state('show-menubar', GLib.Variant('b', opts['menubar']))
        if opts['maximize']:
            win.maximize()
        if opts['fullscreen']:
            win.fullscreen()
        win.present()
        return 0

    # ---------------------------------------------------------------- پنجره‌ها
    def _windows(self):
        return [w for w in self.get_windows() if isinstance(w, TermWindow)]

    def _active_window(self):
        win = self.get_active_window()
        return win if isinstance(win, TermWindow) else None

    def _active_cwd(self):
        win = self._active_window()
        return win._new_cwd() if win else None

    def _default_profile_of_active(self):
        win = self._active_window()
        page = win.current_page if win else None
        return page.profile_id if page else None

    def new_window(self, profile_id=None, cwd=None, command=None, present=True, **kw):
        win = TermWindow(self, profile_id, cwd, command, **kw)
        if present:
            win.present()
        return win

    def _all_pages(self):
        for w in self._windows():
            yield from w.pages()

    def _present_page(self, page_id):
        for w in self._windows():
            for p in w.pages():
                if p.page_id == page_id:
                    w.notebook.set_current_page(w.notebook.page_num(p))
                    w.present()
                    return

    def notify(self, page, title, body):
        win = page.window
        if win and win.is_active() and win.current_page is page:
            return
        n = Gio.Notification.new(title or APP_NAME)
        if body:
            n.set_body(body)
        n.set_default_action_and_target('app.present-page', GLib.Variant('s', page.page_id))
        self.send_notification('farsiterm-' + page.page_id, n)

    # ---------------------------------------------------------------- ترجیحات
    def show_preferences(self, page=None):
        from prefs import PreferencesDialog
        dlg = getattr(self, '_prefs', None)
        if dlg is None:
            dlg = self._prefs = PreferencesDialog(self)
            dlg.connect('closed', lambda d: setattr(self, '_prefs', None))
            # بدون والد، دیالوگ در پنجرهٔ جداگانهٔ غیرمودال باز می‌شود و ترمینال را
            # نمی‌پوشاند تا اثر تغییرات دیده شود
            dlg.present(None)
        if page:
            dlg.set_visible_page_name(page)
        root = dlg.get_root()
        if root is not None:
            root.present()

    def change_global(self, key, value):
        self.settings[key] = value
        self.settings.save()
        if key == 'theme':
            self.apply_theme()
        elif key == 'direction':
            self.set_direction(value)
        elif key == 'always_show_tabs':
            for w in self._windows():
                w._update_tabs_visible()
        elif key in ('shortcuts', 'shortcuts_enabled', 'menu_accel_enabled'):
            self.apply_accels()

    def change_profile(self, pid, key, value):
        p = self.settings.profiles.get(pid)
        if p is None:
            return
        p[key] = value
        self.settings.save()
        self.profile_updated(pid, names=key == 'name')

    def profile_updated(self, pid=None, names=False):
        if names:
            self._fill_profile_menus()
        for page in list(self._all_pages()):
            if pid is None or page.profile_id == pid:
                if page.profile_id not in self.settings.profiles:
                    page.profile_id = self.settings['default_profile']
                page.view.set_profile(page.profile)
                page.apply_profile()
        for w in self._windows():
            w.sync_page_state()

    def profiles_changed(self):
        self.settings.save()
        self.profile_updated(None, names=True)

    def change_page_profile(self, page, pid):
        if pid in self.settings.profiles:
            page.set_profile(pid)
            if page.window:
                page.window.sync_page_state()

    # ---------------------------------------------------------------- تم و جهت
    def apply_theme(self):
        mode = self.settings.get('theme', 'system')
        dark = self.system_theme.dark if mode == 'system' else mode == 'dark'
        termview.apply_theme(dark)
        scheme = {'dark': Adw.ColorScheme.FORCE_DARK, 'light': Adw.ColorScheme.FORCE_LIGHT}
        Adw.StyleManager.get_default().set_color_scheme(scheme.get(mode, Adw.ColorScheme.DEFAULT))
        for v in self.views:
            v.refresh_theme()

    def set_direction(self, d):
        if d not in DIRECTIONS:
            return
        self.settings['direction'] = d
        self.settings.save()
        for w in self._windows():
            w._update_dir_button()
        for v in self.views:
            v.queue_draw()

    def cycle_direction(self):
        d = self.settings['direction']
        self.set_direction(DIRECTIONS[(DIRECTIONS.index(d) + 1) % len(DIRECTIONS)])


HELP = """Usage: farsiterm [OPTIONS…] [-- COMMAND ARGS…]

  --window                    open a new window
  --tab                       open a new tab in the last active window
  -p, --profile=PROFILE       use the given profile (name or id)
  --window-with-profile=PROFILE  new window with profile
  --tab-with-profile=PROFILE  new tab with profile
  -w, --working-directory=DIR working directory
  -t, --title=TITLE           terminal title
  -e, --command="COMMAND"     run a command (given as one string)
  -x, --execute, --           run the rest of the command line
  --geometry=COLSxROWS        window size
  --maximize                  maximize the window
  --full-screen               full screen
  --zoom=FACTOR               zoom factor (e.g. 1.2)
  --show-menubar / --hide-menubar
  --version                   show version
"""


def main():
    return FarsiTermApp().run(sys.argv)


if __name__ == '__main__':
    sys.exit(main())
