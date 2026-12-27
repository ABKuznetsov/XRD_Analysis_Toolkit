"""Load explicitly trusted releases from a verified in-memory copy."""
from importlib.abc import Loader, MetaPathFinder
from importlib.util import spec_from_loader
from importlib import import_module
from itertools import count
from pathlib import Path
import sys
import weakref
from . import Plugin

_generation = count()


class _Source(Loader):
    def __init__(self, source: bytes, filename: str) -> None:
        self.source = source
        self.filename = filename

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        module.__file__ = self.filename
        exec(compile(self.source, self.filename, "exec", dont_inherit=True), module.__dict__)


class _InstalledModuleFinder(MetaPathFinder):
    """Resolve only this plugin's relative imports, with no bytecode cache."""

    def __init__(self, name, assets, root):
        self.name = name
        self.assets = assets
        self.source_root = root

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self.name:
            module = "payload"
        elif fullname.startswith(self.name + "."):
            module = "payload/" + fullname[len(self.name) + 1:].replace(".", "/")
        else:
            return None
        for name, is_package in ((module + "/__init__.py", True), (module + ".py", False)):
            if name in self.assets:
                loader = _Source(self.assets[name], str(self.source_root / name))
                return spec_from_loader(fullname, loader, is_package=is_package)
        return None


def _release(finder):
    if finder in sys.meta_path:
        sys.meta_path.remove(finder)
    for name in tuple(sys.modules):
        if name == finder.name or name.startswith(finder.name + "."):
            sys.modules.pop(name, None)


def register(registry, identity, manifest, assets, path):
    name = f"_sci_plugin_{next(_generation)}"
    finder = _InstalledModuleFinder(name, assets, Path(path))
    sys.meta_path.insert(0, finder)
    try:
        plugin = import_module(name).PLUGIN
        if not isinstance(plugin, Plugin) or (plugin.id, plugin.version, plugin.api_version) != (
            identity.plugin_id, identity.version, manifest["api_version"],
        ):
            raise ValueError("Plugin registration does not match its manifest.")
        access = {(row["slot"], row["id"]): tuple(row["permissions"]) for row in manifest["contributions"]}
        if {(item.slot, item.id) for item in plugin.contributions} != set(access):
            raise ValueError("Plugin contributions do not match its manifest.")
        registry.register(plugin, release=identity, requested_access=access)
    except BaseException:
        _release(finder)
        raise
    weakref.finalize(registry, _release, finder)
