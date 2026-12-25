#!/bin/sh
# ساخت بستهٔ RPM؛ خروجی در dist/
# با «--srpm DIR» فقط بستهٔ منبع (SRPM) را در DIR می‌سازد (برای COPR)
set -e
cd "$(dirname "$0")/.."
VER=$(sed -n 's/^Version: *//p' packaging/farsiterm.spec)
TOP=$(mktemp -d)
trap 'rm -rf "$TOP"' EXIT
mkdir -p "$TOP/SOURCES" "$TOP/farsiterm-$VER/packaging"
cp main.py prefs.py settings.py view.py vt.py LICENSE "$TOP/farsiterm-$VER/"
cp packaging/farsiterm.sh packaging/farsiterm-nautilus.py packaging/io.github.jvti.farsiterm.desktop \
   packaging/io.github.jvti.farsiterm.metainfo.xml "$TOP/farsiterm-$VER/packaging/"
tar -C "$TOP" -czf "$TOP/SOURCES/farsiterm-$VER.tar.gz" "farsiterm-$VER"
if [ "$1" = "--srpm" ]; then
    rpmbuild -bs --define "_topdir $TOP" packaging/farsiterm.spec
    mkdir -p "$2"
    cp "$TOP"/SRPMS/*.rpm "$2"/
    exit 0
fi
rpmbuild -ba --define "_topdir $TOP" packaging/farsiterm.spec
mkdir -p dist
cp "$TOP"/RPMS/noarch/*.rpm "$TOP"/SRPMS/*.rpm dist/
ls -l dist
