# گزینهٔ «Open in FarsiTerm» در منوی راست‌کلیک Nautilus (نیازمند nautilus-python)
import os

from gi.repository import GObject, Gio, Nautilus

# بیش از این تعداد پوشه پنجره باز نمی‌کنیم تا میز کار پر از پنجره نشود
MAX_PATHS = 10


class OpenInFarsiTerm(GObject.GObject, Nautilus.MenuProvider):
    def _paths(self, files):
        paths = []
        for f in files:
            loc = f.get_location() if f.is_directory() else f.get_parent_location()
            path = loc.get_path() if loc else None
            # پوشه‌های دوردست (sftp و …) مسیر محلی ندارند
            if path and os.path.isdir(path) and path not in paths:
                paths.append(path)
        return paths if len(paths) <= MAX_PATHS else []

    def _open(self, _item, paths):
        for path in paths:
            Gio.Subprocess.new(['farsiterm', '--window', '--working-directory', path],
                               Gio.SubprocessFlags.NONE)

    def _item(self, name, paths):
        item = Nautilus.MenuItem(name='FarsiTerm::' + name, label='Open in FarsiTerm',
                                 icon='utilities-terminal')
        item.connect('activate', self._open, paths)
        return item

    # API نسخهٔ ۴: (files)؛ نسخهٔ ۳: (window, files)
    def get_file_items(self, *args):
        paths = self._paths(args[-1])
        return [self._item('open_selection', paths)] if paths else []

    def get_background_items(self, *args):
        paths = self._paths([args[-1]])
        return [self._item('open_folder', paths)] if paths else []
