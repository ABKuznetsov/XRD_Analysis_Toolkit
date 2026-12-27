"""Optional per-application feeds. An update check never installs or executes code."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .component_store import BASE, LIMIT, ComponentStore, Pin
from .component_version import version_key
from .plugins.online_catalog import OnlineCatalog, _open_https, _require_online, _unique_pairs
from .plugins.store import PluginStore


@dataclass(frozen=True)
class Distribution:
    manifest_url: str = ""
    catalogs: tuple[tuple[str, str], ...] = ()
    repository: str = ""
    desktop: tuple[tuple[str,str], ...] = ()


class Maintenance:
    def __init__(self, app, profile):
        self.app_id = app.app_id
        self.default_language = app.default_language
        self.packs = {entry.plugin_id:entry for entry in app.plugins.contributions("ui.language")}
        self.profile = profile
        self.plugins = PluginStore(profile, app.version)
        self.components = ComponentStore(profile)
        self.config = app.distribution or Distribution()
        self.offers = {}
        self._catalogs = {}
        from .program_updates import APP_ID, ProgramUpdates
        self.program = ProgramUpdates(self.components) if app.app_id == APP_ID else None
        self.github = None
        if self.config.repository:
            from .plugins.github_catalog import GitHubCatalog
            self.github = GitHubCatalog(profile,self.config,app.version)

    def inventory(self):
        data = self.components.state()
        result = {}
        for part, base in BASE.items():
            entry = data.get(part, {})
            selected = (entry.get("selected") or {}).get("version", base)
            result[part] = dict(version=max(base, selected, key=version_key), rollback="previous" in entry)
        from .settings import Settings
        current = Settings(self.profile,self.default_language).read().language
        plugins = self.plugins.installed()
        for key,entry in self.packs.items():
            plugins[key] = dict(kind="ui.language", name=entry.contribution.label, bundled=True,
                                selected=dict(version=entry.plugin_version, language=entry.contribution.id),
                                enabled=current == entry.contribution.id)
        return dict(components=result, plugins=plugins)

    def set_language_plugin(self, key, enabled):
        from .settings import Settings
        if key not in self.packs:
            raise ValueError("Unknown language pack.")
        value = self.packs[key].contribution.id if enabled else self.default_language
        Settings(self.profile,self.default_language).update(language=value)

    def check(self):
        self.offers = {}
        offers = {}
        if self.config.manifest_url:
            _require_online()
            with _open_https(self.config.manifest_url) as response:
                raw = response.read(262145)
            if len(raw) > 262144:
                raise ValueError("Oversized component feed.")
            data = json.loads(raw, object_pairs_hook=_unique_pairs)
            if data["app_id"] != self.app_id or data["manifest_version"] != 1:
                raise ValueError("Wrong application or manifest version.")
            current = self.inventory()["components"]
            for row in data["releases"]:
                pin = Pin(row["part"], row["version"], row["sha256"])
                if version_key(pin.version) > version_key(current[pin.part]["version"]):
                    offers[pin.digest] = (pin, row["url"])
        for url, public_key in self.config.catalogs:
            if (url, public_key) not in self._catalogs:
                self._catalogs[url, public_key] = OnlineCatalog(url, public_key)
            catalog = self._catalogs[url, public_key]
            for row in catalog.check():
                offers[row.sha256] = (row, catalog)
        if self.github:
            installed = self.plugins.installed()
            for item in self.github.check(installed):
                if item.id in self.github.desktop:
                    current = self.github.active(item.id)[0]
                else:
                    current = installed.get(item.id,{}).get("selected",{}).get("version")
                if current and version_key(item.version)<=version_key(current.split("-")[0]):
                    continue
                offers.setdefault(item.sha256,(item,self.github))
        self.offers = offers
        return [asdict(item) for item, _ in offers.values()]

    def download(self, digest):
        item, source = self.offers[digest]
        if isinstance(item, Pin):
            _require_online()
            with _open_https(source) as response:
                payload = response.read(LIMIT[item.part] + 1)
            if len(payload) > LIMIT[item.part] or sha256(payload).hexdigest() != digest:
                raise ValueError("Invalid update checksum.")
            with TemporaryDirectory() as work:
                path = Path(work) / item.name
                path.write_bytes(payload)
                self.components.change(item.part, "install", version=item.version, digest=digest, source=path)
        else:
            with TemporaryDirectory() as work:
                path = source.download(item, Path(work) / "plugin.zip")
                if source is self.github and item.id in self.github.desktop:
                    self.github.change(item.id,item,path)
                else:
                    review = self.plugins.review(path,expected=digest)
                    if (review.release.plugin_id,review.release.version)!=(item.id,item.version):
                        raise ValueError("Downloaded ZIP differs from the selected release.")
                    if source is self.github:
                        old = self.plugins.installed().get(item.id)
                        if old and ((old.get("origin") or self.github.primary)!=item.source or
                                    version_key(old["selected"]["version"].split("-")[0])>=version_key(item.version)):
                            raise ValueError("Installed plugin changed. Check for updates again.")
                    self.plugins.install(path,expected_sha256=digest,origin=item.source or None)
