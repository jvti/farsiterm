"""پنجرهٔ ترجیحات به سبک ترمینال گنوم: عمومی، میان‌برها و نمایه‌ها.

هر تغییر بی‌درنگ روی همهٔ ترمینال‌ها اعمال و ذخیره می‌شود."""

import copy

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

import view as termview
from settings import ACTIONS, COLOR_SCHEMES, ENCODINGS, PALETTES, PROFILE_DEFAULTS

THEMES = [('system', 'Follow System'), ('dark', 'Dark'), ('light', 'Light')]
DIRECTIONS = [('auto', 'Automatic'), ('ltr', 'Left to Right'), ('rtl', 'Right to Left')]


def _rgba(hexcolor):
    c = Gdk.RGBA()
    c.parse(hexcolor)
    return c


def _hex(rgba):
    return '#%02x%02x%02x' % (round(rgba.red * 255), round(rgba.green * 255),
                              round(rgba.blue * 255))


def combo(title, options, value, on_change, subtitle=None):
    """ردیف کشویی؛ options = [(مقدار، برچسب)]"""
    row = Adw.ComboRow(title=title, model=Gtk.StringList.new([lbl for _v, lbl in options]))
    if subtitle:
        row.set_subtitle(subtitle)
    keys = [v for v, _l in options]
    if value in keys:
        row.set_selected(keys.index(value))
    row.connect('notify::selected', lambda r, p: on_change(keys[r.get_selected()]))
    return row


def switch(title, value, on_change, subtitle=None):
    row = Adw.SwitchRow(title=title, active=bool(value))
    if subtitle:
        row.set_subtitle(subtitle)
    if on_change:
        row.connect('notify::active', lambda r, p: on_change(r.get_active()))
    return row


def spin(title, lo, hi, step, value, on_change, digits=0, subtitle=None):
    row = Adw.SpinRow.new_with_range(lo, hi, step)
    row.set_title(title)
    row.set_digits(digits)
    row.set_value(value)
    if subtitle:
        row.set_subtitle(subtitle)
    row.connect('notify::value', lambda r, p: on_change(
        round(r.get_value(), digits) if digits else int(r.get_value())))
    return row


def color_button(value, on_change):
    b = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False),
                              valign=Gtk.Align.CENTER)
    b.set_rgba(_rgba(value))
    b.connect('notify::rgba', lambda w, p: on_change(_hex(w.get_rgba())))
    return b


def color_row(title, value, on_change):
    row = Adw.ActionRow(title=title)
    b = color_button(value, on_change)
    row.add_suffix(b)
    row.set_activatable_widget(b)
    row.button = b
    return row


def font_row(title, family, on_change):
    row = Adw.ActionRow(title=title)
    b = Gtk.FontDialogButton(dialog=Gtk.FontDialog(title='Choose Font'),
                             level=Gtk.FontLevel.FAMILY, valign=Gtk.Align.CENTER)
    b.set_font_desc(Pango.FontDescription.from_string(family))
    b.connect('notify::font-desc', lambda w, p: w.get_font_desc() and
              w.get_font_desc().get_family() and on_change(w.get_font_desc().get_family()))
    row.add_suffix(b)
    row.set_activatable_widget(b)
    return row


def entry(title, value, on_change):
    row = Adw.EntryRow(title=title, text=value or '', show_apply_button=True)
    row.connect('apply', lambda r: on_change(r.get_text()))
    return row


def group(page, title=None, description=None):
    g = Adw.PreferencesGroup()
    if title:
        g.set_title(title)
    if description:
        g.set_description(description)
    page.add(g)
    return g


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, app):
        super().__init__(title='Preferences', search_enabled=True)
        self.app = app
        self.set_content_width(600)
        self.set_content_height(580)
        self.add(self._general_page())
        self.add(self._shortcuts_page())
        self.profiles_page = Adw.PreferencesPage(title='Profiles', name='profiles',
                                                 icon_name='system-users-symbolic')
        self.add(self.profiles_page)
        self._profiles_group = None
        self._fill_profiles()

    # ---------------------------------------------------------------- عمومی
    def _general_page(self):
        s = self.app.settings
        G = self.app.change_global
        page = Adw.PreferencesPage(title='General', name='general',
                                   icon_name='preferences-system-symbolic')
        g = group(page, 'Appearance')
        g.add(combo('Theme', THEMES, s['theme'], lambda v: G('theme', v)))
        g.add(combo('Paragraph direction', DIRECTIONS, s['direction'], lambda v: G('direction', v),
                    'Line layout on the main screen'))
        g.add(switch('Show menubar by default in new windows', s['show_menubar'],
                     lambda v: G('show_menubar', v)))
        g.add(switch('Always show tabs', s['always_show_tabs'],
                     lambda v: G('always_show_tabs', v)))
        g = group(page, 'Behavior')
        g.add(combo('Open new terminals in', [('window', 'New window'),
                                                    ('tab', 'New tab')],
                    s['new_terminal_mode'], lambda v: G('new_terminal_mode', v),
                    'When farsiterm is launched externally'))
        g.add(combo('New tab position', [('last', 'Last'), ('next', 'Next to current tab')],
                    s['new_tab_position'], lambda v: G('new_tab_position', v)))
        g.add(switch('Ask before closing a terminal with a running process',
                     s['confirm_close'], lambda v: G('confirm_close', v)))
        return page

    # ---------------------------------------------------------------- میان‌برها
    def _shortcuts_page(self):
        s = self.app.settings
        page = Adw.PreferencesPage(title='Shortcuts', name='shortcuts',
                                   icon_name='preferences-desktop-keyboard-shortcuts-symbolic')
        g = group(page)
        g.add(switch('Enable shortcuts', s['shortcuts_enabled'],
                     lambda v: self.app.change_global('shortcuts_enabled', v)))
        g.add(switch('Enable the menu accelerator key (F10)', s['menu_accel_enabled'],
                     lambda v: self.app.change_global('menu_accel_enabled', v)))
        self._shortcut_rows = []
        for section, items in ACTIONS:
            g = group(page, section)
            for action, label, default in items:
                g.add(self._shortcut_row(action, label, default))
        g = group(page)
        reset = Adw.ButtonRow(title='Reset All Shortcuts to Defaults',
                              start_icon_name='edit-undo-symbolic')
        reset.connect('activated', lambda r: self._reset_shortcuts())
        g.add(reset)
        return page

    def _shortcut_row(self, action, label, default):
        row = Adw.ActionRow(title=label, activatable=True)
        lbl = Adw.ShortcutLabel(valign=Gtk.Align.CENTER, disabled_text='Disabled')
        row.add_suffix(lbl)

        def refresh():
            lbl.set_accelerator(self.app.settings['shortcuts'].get(action, default))
        refresh()
        row.connect('activated', lambda r: self._capture(label, action, default, refresh))
        self._shortcut_rows.append(refresh)
        return row

    def _capture(self, label, action, default, refresh):
        dlg = Adw.AlertDialog(heading=label,
                              body='Press the new shortcut.\n'
                                   'Esc to cancel, Backspace to disable.')
        dlg.add_response('cancel', 'Cancel')
        dlg.add_response('default', 'Default')
        dlg.set_close_response('cancel')

        def store(accel):
            sc = dict(self.app.settings['shortcuts'])
            if accel == default:
                sc.pop(action, None)
            else:
                sc[action] = accel
            self.app.change_global('shortcuts', sc)
            refresh()

        def on_key(ctrl, keyval, keycode, state):
            mods = state & Gtk.accelerator_get_default_mod_mask()
            if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R, Gdk.KEY_Control_L,
                          Gdk.KEY_Control_R, Gdk.KEY_Alt_L, Gdk.KEY_Alt_R,
                          Gdk.KEY_Super_L, Gdk.KEY_Super_R, Gdk.KEY_ISO_Level3_Shift):
                return True
            if not mods and keyval == Gdk.KEY_Escape:
                dlg.close()
                return True
            if not mods and keyval == Gdk.KEY_BackSpace:
                store('')
                dlg.close()
                return True
            # کلید فیزیکی در چیدمان لاتین، تا ضبط با چیدمان فارسی هم درست باشد
            kv = termview.latin_key(dlg.get_display(), keyval, keycode, state)[0]
            kv = Gdk.keyval_to_lower(kv)
            if Gtk.accelerator_valid(kv, mods):
                store(Gtk.accelerator_name(kv, mods))
                dlg.close()
            return True
        key = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        key.connect('key-pressed', on_key)
        dlg.add_controller(key)
        dlg.connect('response', lambda d, r: r == 'default' and store(default))
        dlg.present(self)

    def _reset_shortcuts(self):
        self.app.change_global('shortcuts', {})
        for refresh in self._shortcut_rows:
            refresh()

    # ---------------------------------------------------------------- فهرست نمایه‌ها
    def _fill_profiles(self):
        if self._profiles_group is not None:
            self.profiles_page.remove(self._profiles_group)
            self.profiles_page.remove(self._profiles_actions)
        s = self.app.settings
        g = Adw.PreferencesGroup(title='Profiles',
                                 description='Each tab opens with a profile; change the current '
                                             'tab’s profile from the “Profile” menu.')
        for pid, p in s.sorted_profiles():
            row = Adw.ActionRow(title=GLib.markup_escape_text(p['name']), activatable=True)
            if pid == s['default_profile']:
                row.set_subtitle('Default')
            row.add_suffix(self._profile_menu(pid))
            row.add_suffix(Gtk.Image(icon_name='go-next-symbolic'))
            row.connect('activated', lambda r, pid=pid: self._edit_profile(pid))
            g.add(row)
        self.profiles_page.add(g)
        a = Adw.PreferencesGroup()
        add = Adw.ButtonRow(title='New Profile', start_icon_name='list-add-symbolic')
        add.connect('activated', lambda r: self._new_profile())
        a.add(add)
        self.profiles_page.add(a)
        self._profiles_group, self._profiles_actions = g, a

    def _profile_menu(self, pid):
        s = self.app.settings
        box = Gtk.Box(spacing=0, valign=Gtk.Align.CENTER)
        box.add_css_class('linked')
        if pid != s['default_profile']:
            b = Gtk.Button(icon_name='starred-symbolic', tooltip_text='Set as Default')
            b.add_css_class('flat')
            b.connect('clicked', lambda w: self._set_default(pid))
            box.append(b)
        b = Gtk.Button(icon_name='edit-copy-symbolic', tooltip_text='Clone')
        b.add_css_class('flat')
        b.connect('clicked', lambda w: self._clone(pid))
        box.append(b)
        if len(s.profiles) > 1:
            b = Gtk.Button(icon_name='user-trash-symbolic', tooltip_text='Delete')
            b.add_css_class('flat')
            b.connect('clicked', lambda w: self._delete(pid))
            box.append(b)
        return box

    def _set_default(self, pid):
        self.app.change_global('default_profile', pid)
        self._fill_profiles()

    def _new_profile(self):
        pid = self.app.settings.new_profile('New Profile')
        self.app.profiles_changed()
        self._fill_profiles()
        self._edit_profile(pid)

    def _clone(self, pid):
        s = self.app.settings
        base = s.profiles[pid]
        s.new_profile('%s (Copy)' % base['name'], base)
        self.app.profiles_changed()
        self._fill_profiles()

    def _delete(self, pid):
        s = self.app.settings
        dlg = Adw.AlertDialog(heading='Delete profile “%s”?' % s.profiles[pid]['name'],
                              body='Tabs using this profile will switch to the default '
                                   'profile.')
        dlg.add_response('cancel', 'Cancel')
        dlg.add_response('delete', 'Delete')
        dlg.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_close_response('cancel')

        def on_response(d, r):
            if r == 'delete':
                s.delete_profile(pid)
                self.app.profiles_changed()
                self._fill_profiles()
        dlg.connect('response', on_response)
        dlg.present(self)

    def _edit_profile(self, pid):
        self.push_subpage(ProfileEditor(self, pid))


class ProfileEditor(Adw.NavigationPage):
    """ویرایش یک نمایه با زبانه‌های متن، رنگ‌ها، پیمایش، فرمان و سازگاری."""

    def __init__(self, dialog, pid):
        self.app = dialog.app
        self.dialog = dialog
        self.pid = pid
        self.p = self.app.settings.profiles[pid]
        super().__init__(title=self.p['name'])
        stack = Adw.ViewStack()
        for name, title, icon, build in (
                ('text', 'Text', 'format-text-plain-symbolic', self._text_page),
                ('colors', 'Colors', 'applications-graphics-symbolic', self._colors_page),
                ('scrolling', 'Scrolling', 'view-continuous-symbolic', self._scrolling_page),
                ('command', 'Command', 'utilities-terminal-symbolic', self._command_page),
                ('compat', 'Compatibility', 'preferences-other-symbolic', self._compat_page)):
            stack.add_titled_with_icon(build(), name, title, icon)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.ViewSwitcher(stack=stack,
                                                 policy=Adw.ViewSwitcherPolicy.WIDE))
        tv = Adw.ToolbarView()
        tv.add_top_bar(header)
        bar = Adw.ViewSwitcherBar(stack=stack)
        tv.add_bottom_bar(bar)
        tv.set_content(stack)
        self.set_child(tv)

    def set(self, key, value):
        if self.p.get(key) != value:
            self.app.change_profile(self.pid, key, value)
            if key == 'name':
                self.set_title(value)
                self.dialog._fill_profiles()

    # ---------------------------------------------------------------- متن
    def _text_page(self):
        p, S = self.p, self.set
        page = Adw.PreferencesPage()
        g = group(page)
        g.add(entry('Profile name', p['name'], lambda v: v.strip() and S('name', v.strip())))
        g = group(page, 'Initial terminal size')
        g.add(spin('Columns', 16, 500, 1, p['width'], lambda v: S('width', v)))
        g.add(spin('Rows', 4, 200, 1, p['height'], lambda v: S('height', v)))
        g = group(page, 'Font')
        g.add(font_row('Latin font (monospace)', p['latin_font'], lambda v: S('latin_font', v)))
        g.add(font_row('Persian font', p['persian_font'], lambda v: S('persian_font', v)))
        g.add(spin('Font size', 4, 96, 1, p['font_size'], lambda v: S('font_size', v)))
        g.add(spin('Cell spacing: width', 1.0, 2.0, 0.05, p['cell_width_scale'],
                   lambda v: S('cell_width_scale', v), digits=2))
        g.add(spin('Cell spacing: height', 1.0, 2.0, 0.05, p['cell_height_scale'],
                   lambda v: S('cell_height_scale', v), digits=2))
        g = group(page, 'Text')
        g.add(switch('Allow bold text', p['allow_bold'], lambda v: S('allow_bold', v)))
        g.add(combo('Text blinking', [('never', 'Never'), ('focused', 'When focused'),
                                     ('unfocused', 'When unfocused'), ('always', 'Always')],
                    p['text_blink'], lambda v: S('text_blink', v)))
        g = group(page, 'Cursor')
        g.add(combo('Shape', [('block', 'Block'), ('ibeam', 'I-Beam'),
                            ('underline', 'Underline')], p['cursor_shape'],
                    lambda v: S('cursor_shape', v)))
        g.add(combo('Blinking', [('system', 'Follow system setting'), ('on', 'On'),
                                 ('off', 'Off')], p['cursor_blink'],
                    lambda v: S('cursor_blink', v)))
        g = group(page, 'Bell')
        g.add(switch('Audible terminal bell', p['audible_bell'], lambda v: S('audible_bell', v)))
        g.add(switch('Visual bell (flash screen)', p['visual_bell'], lambda v: S('visual_bell', v)))
        return page

    # ---------------------------------------------------------------- رنگ‌ها
    def _colors_page(self):
        p, S = self.p, self.set
        page = Adw.PreferencesPage()
        g = group(page, 'Text and Background')
        use_theme = switch('Use colors from system theme', p['use_theme_colors'], None)
        g.add(use_theme)
        schemes = [(k, lbl) for k, lbl, _f, _b in COLOR_SCHEMES] + [('custom', 'Custom')]
        current = next((k for k, _l, f, b in COLOR_SCHEMES
                        if f == p['foreground'] and b == p['background']), 'custom')
        fg_row = color_row('Text color', p['foreground'], lambda v: S('foreground', v))
        bg_row = color_row('Background color', p['background'], lambda v: S('background', v))

        def pick_scheme(key):
            for k, _l, f, b in COLOR_SCHEMES:
                if k == key:
                    fg_row.button.set_rgba(_rgba(f))
                    bg_row.button.set_rgba(_rgba(b))
        scheme = combo('Built-in schemes', schemes, current, pick_scheme)
        g.add(scheme)
        g.add(fg_row)
        g.add(bg_row)

        def theme_changed(v):
            S('use_theme_colors', v)
            for w in (scheme, fg_row, bg_row):
                w.set_sensitive(not v)
        use_theme.connect('notify::active', lambda r, _p: theme_changed(r.get_active()))
        theme_changed(p['use_theme_colors'])

        g = group(page, 'Palette')
        palettes = [(k, lbl) for k, lbl, _c in PALETTES] + [('custom', 'Custom')]
        cur_pal = next((k for k, _l, c in PALETTES if c == p['palette']), 'custom')
        buttons = []

        def set_palette_color(i, v):
            pal = list(self.p['palette'])
            if pal[i] != v:
                pal[i] = v
                S('palette', pal)
        grid = Gtk.Grid(column_spacing=4, row_spacing=4, halign=Gtk.Align.CENTER,
                        margin_top=8, margin_bottom=8)
        for i in range(16):
            b = color_button(p['palette'][i], lambda v, i=i: set_palette_color(i, v))
            b.set_tooltip_text('Color %d' % i)
            grid.attach(b, i % 8, i // 8, 1, 1)
            buttons.append(b)

        def pick_palette(key):
            for k, _l, colors in PALETTES:
                if k == key:
                    S('palette', list(colors))
                    for b, c in zip(buttons, colors):
                        b.set_rgba(_rgba(c))
        g.add(combo('Built-in palettes', palettes, cur_pal, pick_palette))
        row = Adw.PreferencesRow(activatable=False)
        row.set_child(grid)
        g.add(row)
        g.add(switch('Show bold text in bright colors', p['bold_is_bright'],
                     lambda v: S('bold_is_bright', v)))

        g = group(page, 'Other Colors')
        self._optional_colors(g, 'Separate color for bold text', 'bold_color_same', True,
                              [('bold_color', 'Bold text color')])
        self._optional_colors(g, 'Custom cursor color', 'cursor_colors_set', False,
                              [('cursor_background', 'Cursor background'),
                               ('cursor_foreground', 'Cursor foreground')])
        self._optional_colors(g, 'Custom highlight color', 'highlight_colors_set', False,
                              [('highlight_background', 'Highlight background'),
                               ('highlight_foreground', 'Highlight foreground')])

        g = group(page, 'Transparency')
        tr = switch('Transparent background', p['use_transparent_background'], None)
        amount = spin('Transparency amount (%)', 0, 100, 5, p['background_transparency'],
                      lambda v: S('background_transparency', v))

        def tr_changed(v):
            S('use_transparent_background', v)
            amount.set_sensitive(v)
        tr.connect('notify::active', lambda r, _p: tr_changed(r.get_active()))
        amount.set_sensitive(p['use_transparent_background'])
        g.add(tr)
        g.add(amount)
        return page

    def _optional_colors(self, g, title, flag, inverted, colors):
        """کلید روشن/خاموش + ردیف‌های رنگ که فقط وقتی روشن است فعال‌اند."""
        p, S = self.p, self.set
        expander = Adw.ExpanderRow(title=title, show_enable_switch=True)
        on = (not p[flag]) if inverted else bool(p[flag])
        expander.set_enable_expansion(on)
        expander.set_expanded(False)
        expander.connect('notify::enable-expansion', lambda r, _p: S(
            flag, (not r.get_enable_expansion()) if inverted else r.get_enable_expansion()))
        for key, label in colors:
            expander.add_row(color_row(label, p[key], lambda v, key=key: S(key, v)))
        g.add(expander)

    # ---------------------------------------------------------------- پیمایش
    def _scrolling_page(self):
        p, S = self.p, self.set
        page = Adw.PreferencesPage()
        g = group(page)
        g.add(switch('Show scrollbar', p['show_scrollbar'], lambda v: S('show_scrollbar', v)))
        g.add(switch('Scroll on output', p['scroll_on_output'],
                     lambda v: S('scroll_on_output', v)))
        g.add(switch('Scroll on keystroke', p['scroll_on_keystroke'],
                     lambda v: S('scroll_on_keystroke', v)))
        g = group(page, 'Scrollback')
        lines = spin('Scrollback lines', 100, 10000000, 1000, p['scrollback'],
                     lambda v: S('scrollback', v))
        limit = switch('Limit scrollback', p['limit_scrollback'], None,
                       'Off: unlimited scrollback')

        def limit_changed(v):
            S('limit_scrollback', v)
            lines.set_sensitive(v)
        limit.connect('notify::active', lambda r, _p: limit_changed(r.get_active()))
        lines.set_sensitive(p['limit_scrollback'])
        g.add(limit)
        g.add(lines)
        return page

    # ---------------------------------------------------------------- فرمان
    def _command_page(self):
        p, S = self.p, self.set
        page = Adw.PreferencesPage()
        g = group(page)
        g.add(switch('Run command as a login shell', p['login_shell'],
                     lambda v: S('login_shell', v)))
        g.add(combo('Preserve working directory', [('never', 'Never'), ('safe', 'Shells only'),
                                        ('always', 'Always')], p['preserve_cwd'],
                    lambda v: S('preserve_cwd', v), 'For new tabs and windows'))
        g = group(page, 'Custom Command')
        g.add(switch('Run a custom command instead of my shell', p['use_custom_command'],
                     lambda v: S('use_custom_command', v)))
        g.add(entry('Custom Command', p['custom_command'], lambda v: S('custom_command', v)))
        g = group(page)
        g.add(combo('When command exits', [('close', 'Exit the terminal'),
                                          ('restart', 'Restart the command'),
                                          ('hold', 'Hold the terminal open')],
                    p['exit_action'], lambda v: S('exit_action', v)))
        return page

    # ---------------------------------------------------------------- سازگاری
    def _compat_page(self):
        p, S = self.p, self.set
        page = Adw.PreferencesPage()
        erase = [('auto', 'Automatic'), ('ascii-backspace', 'Control-H'),
                 ('ascii-delete', 'ASCII DEL'), ('delete-sequence', 'Escape sequence'),
                 ('tty', 'TTY Erase')]
        g = group(page, 'Keys')
        rows = [combo('Backspace key generates', erase, p['backspace_binding'],
                      lambda v: S('backspace_binding', v)),
                combo('Delete key generates', erase, p['delete_binding'],
                      lambda v: S('delete_binding', v))]
        for r in rows:
            g.add(r)
        g = group(page, 'Text')
        g.add(combo('Encoding', ENCODINGS, p['encoding'], lambda v: S('encoding', v)))
        g.add(combo('Ambiguous-width characters', [('narrow', 'Narrow'), ('wide', 'Wide')],
                    p['ambiguous_width'], lambda v: S('ambiguous_width', v)))
        g.add(entry('Word characters (for double-click selection)', p['word_chars'],
                    lambda v: S('word_chars', v)))
        g = group(page)
        reset = Adw.ButtonRow(title='Reset Compatibility Settings to Defaults',
                              start_icon_name='edit-undo-symbolic')

        def do_reset(r):
            for key in ('backspace_binding', 'delete_binding', 'encoding',
                        'ambiguous_width', 'word_chars'):
                S(key, copy.deepcopy(PROFILE_DEFAULTS[key]))
            self.dialog.pop_subpage()
            GLib.idle_add(lambda: self.dialog._edit_profile(self.pid) and False)
        reset.connect('activated', do_reset)
        g.add(reset)
        return page
