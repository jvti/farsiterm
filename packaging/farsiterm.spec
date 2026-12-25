Name:           farsiterm
Version:        2.0
Release:        14%{?dist}
Summary:        Terminal emulator with full right-to-left (Persian) text support
License:        GPL-3.0-or-later
URL:            https://github.com/jvti/farsiterm
BuildArch:      noarch
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  python3-devel
BuildRequires:  desktop-file-utils
BuildRequires:  appstream
Requires:       python3
Requires:       python3-gobject
Requires:       python3-cairo
Requires:       gtk4
Requires:       libadwaita
Requires:       pango
# فونت‌های پیش‌فرض نمایه: پهنای خانه از فونت لاتین و پهنای فارسی از Vazirmatn می‌آید
Requires:       font(dejavusansmono)
Requires:       font(vazirmatn)
Recommends:     nautilus-python

%description
FarsiTerm is a GTK4/libadwaita terminal emulator with proper bidirectional
(RTL/LTR) rendering and Persian shaping: profiles, color schemes, find,
hyperlinks, tabs and editable shortcuts.

%prep
%autosetup

%build

%install
install -d %{buildroot}%{_datadir}/%{name}
install -pm 0644 main.py prefs.py settings.py view.py vt.py %{buildroot}%{_datadir}/%{name}/
install -Dpm 0755 packaging/farsiterm.sh %{buildroot}%{_bindir}/%{name}
install -Dpm 0644 packaging/farsiterm-nautilus.py %{buildroot}%{_datadir}/nautilus-python/extensions/farsiterm-nautilus.py
install -Dpm 0644 packaging/io.github.jvti.farsiterm.desktop %{buildroot}%{_datadir}/applications/io.github.jvti.farsiterm.desktop
install -Dpm 0644 packaging/io.github.jvti.farsiterm.metainfo.xml %{buildroot}%{_metainfodir}/io.github.jvti.farsiterm.metainfo.xml
%py_byte_compile %{python3} %{buildroot}%{_datadir}/%{name}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.jvti.farsiterm.desktop
appstreamcli validate --no-net %{buildroot}%{_metainfodir}/io.github.jvti.farsiterm.metainfo.xml

%files
%license LICENSE
%{_bindir}/%{name}
%{_datadir}/%{name}/
%{_datadir}/applications/io.github.jvti.farsiterm.desktop
%{_metainfodir}/io.github.jvti.farsiterm.metainfo.xml
%dir %{_datadir}/nautilus-python
%dir %{_datadir}/nautilus-python/extensions
%{_datadir}/nautilus-python/extensions/farsiterm-nautilus.py

%changelog
* Fri Dec 25 2026 javad <jtaati96@gmail.com> - 2.0-14
- Add license file and AppStream metainfo; build on Fedora COPR

* Fri Dec 25 2026 javad <jtaati96@gmail.com> - 2.0-13
- Rename app ID to io.github.jvti.farsiterm

* Tue Nov 03 2026 javad <jtaati96@gmail.com> - 2.0-12
- Leading digits and English punctuation of typed Persian text move right with it; only prompts and vim line numbers stay put

* Mon Oct 19 2026 javad <jtaati96@gmail.com> - 2.0-11
- Size cells by the real ink of Persian letters so the dots under پ are not clipped

* Mon Oct 19 2026 javad <jtaati96@gmail.com> - 2.0-10
- Draw right-to-left text one letter per cell like GNOME Terminal, joined with kashida

* Mon Oct 19 2026 javad <jtaati96@gmail.com> - 2.0-9
- Give the shell LC_CTYPE=C.UTF-8 when its locale is missing or not UTF-8

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-8
- Cache word layouts between frames: drawing Persian text is about 3x faster

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-7
- Require the default fonts (DejaVu Sans Mono, Vazirmatn); default Latin font is DejaVu Sans Mono

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-6
- Stretch right-to-left words so a row fills exactly its cells; drop the pixel reflow

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-5
- Re-break wrapped right-to-left paragraphs by the real window width instead of justifying

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-4
- Justify wrapped right-to-left rows to the full width

* Sun Oct 18 2026 javad <jtaati96@gmail.com> - 2.0-3
- Send Shift/Ctrl+Enter as CSI 27;m;13~ while modifyOtherKeys is on

* Wed Oct 14 2026 javad <jtaati96@gmail.com> - 2.0-2
- Add "Open in FarsiTerm" to the Nautilus context menu

* Wed Oct 14 2026 javad <jtaati96@gmail.com> - 2.0-1
- First RPM release
