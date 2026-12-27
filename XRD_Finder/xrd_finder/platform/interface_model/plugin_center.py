"""Desktop plugin inventory, guarded operations and menu contributions."""
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
import json
from zipfile import ZipFile, ZIP_DEFLATED

MENU = ("Plugins", "Manage plugins…", "Plugin tools", "Plugin workspaces…")
COLUMNS = ("Plugin", "Enabled", "Permissions", "Installed version", "Available version")
WIDTHS = (350, 82, 142, 160, 168)
TOP = (("install","Install from file…"), ("update","Update from file…"), ("check","Check for updates…"),
       ("repositories","Repositories…"))
BOTTOM = (("permissions","Permissions…"), ("toggle","Enable"), ("rollback","Roll back"),
          ("uninstall","Remove…"), ("create","Create your own plugin"), ("close","Close"))


@dataclass(frozen=True)
class Row:
    kind: str
    key: str
    name: str
    enabled: bool
    grants: str
    version: str
    available: str = "—"
    details: str = ""
    digest: str = ""
    rollback: bool = False
    permissions: str = ""
    offer: str = ""


def plugin_tools(host, spec):
    """Expose only actions from installed packages already authorized by the host."""
    ids = host.plugin_action_ids
    return [a for a in spec.actions if a.id in ids]


class PluginCenter:
    def __init__(self, host, client, *, on_language=None):
        self.host = host
        self.service = host.maintenance
        self.spec = host.describe_interface()
        self.client = client
        self.on_language = on_language
        self.tr = host.text
        self.offers = []
        self.pending = False
        self.rows = []
        self.refresh()

    @property
    def online(self):
        return bool(self.service.github or self.service.config.manifest_url or self.service.config.catalogs)

    def refresh(self):
        state = self.service.inventory()
        tr = self.tr
        self.rows = []
        versions = state["components"]
        self.caption = f"{self.spec.title} {self.spec.version}    ·    Scientific Core {versions['core']['version']}"
        feeds = self.service.github
        self.status = tr("Language changes immediately. Restart Finder for other plugin changes.")
        if not self.online:
            self.status += "  " + tr("No update catalog configured.")
        self.status += "  " + "  ".join(self.host.issues)
        self.russian = self.host.settings.read().language == "ru"
        installed = state["plugins"]
        offers = {item.get("id") or item.get("part"):item for item in self.offers}
        def desktop(key,base):
            item = offers.pop(key,{})
            if not feeds or key not in feeds.desktop:
                return dict(version=base)
            current = feeds.active(key)[0]
            return dict(version=current,available=item.get("version",feeds.bundled.get(key,"—")),
                        offer=item.get("sha256",""),rollback=current!=base)
        for key,row in installed.items():
            release = row["selected"]
            if row.get("kind") == "ui.language":
                self.rows.append(Row("language",key,row["name"],row["enabled"],tr("Built in"),
                                     details=key+" · "+tr("Switch the interface language."),
                                     **desktop(key,release["version"])))
                continue
            permissions = ""
            try:
                info = self.service.plugins.details(key).manifest
                permissions = "\n".join(f"{r['id']}  ·  {', '.join(r['permissions'])}" for r in info["contributions"])
                detail = key+" · "+", ".join(dict.fromkeys(r["slot"] for r in info["contributions"]))
            except (OSError,ValueError,KeyError) as exc:
                detail = f"{key} · {exc}"
            offer = offers.pop(key,{})
            detail += " · "+(row.get("origin") or tr("Local file"))
            self.rows.append(Row("plugin",key,key,row["enabled"],tr("Granted" if row["enabled"] else "Not granted"),
                release["version"],offer.get("version","—"),detail,release["digest"],bool(row.get("previous")),
                permissions,offer.get("sha256","")))
        if feeds and "xrd.qt" in feeds.desktop:
            pref = self.host.settings.read().frontend
            qt = self.client == "qt" if pref == "auto" else pref == "qt"
            self.rows.append(Row("frontend","xrd.qt",self.spec.title+" · Qt",qt,tr("Built in"),
                details=tr("The desktop interface changes on the next launch."),**desktop("xrd.qt",self.spec.version)))
        for key,row in versions.items():
            offer = offers.pop(key,{})
            if key == "shell" and self.service.program:
                continue
            if row["rollback"] or offer:
                self.rows.append(Row("component",key,tr("Interface") if key=="shell" else "Scientific Core",
                    True,tr("Built in"),row["version"],offer.get("version","—"),rollback=row["rollback"],
                    offer=offer.get("digest","")))
        for key,item in offers.items():
            self.rows.append(Row("offer",key,item["name"],False,"—","—",item["version"],
                                 details=key+" · "+item.get("source",""),offer=item["sha256"]))
        if feeds and feeds.errors:
            self.status += "  "+" · ".join(feeds.errors)

    def enabled(self, action, row):
        if self.pending:
            return False
        if action in ("install","create","close"):
            return True
        if action == "repositories":
            return self.service.github is not None
        if action == "check":
            from ..plugins.github_catalog import online
            try:
                online()
            except OSError:
                return False
            return self.online
        if not row:
            return False
        return dict(update=row.kind=="plugin" or bool(row.offer), permissions=bool(row.permissions),
                    toggle=row.kind in ("language","frontend","plugin"),rollback=row.rollback,
                    uninstall=row.kind=="plugin")[action]

    def title(self, key, title, row):
        if key == "toggle" and row and row.enabled:
            title = "Disable"
        if key == "update" and row and row.offer:
            title = "Download"
        return self.tr(title)

    def language(self, russian):
        if russian != self.russian:
            self.service.set_language_plugin(next(k for k,v in self.service.packs.items() if v.contribution.id=="ru"),russian)
            if self.on_language:
                self.on_language()
            else:
                self.host.preferences = self.host.settings.read()
                self.host.refresh_language()
            self.spec = self.host.describe_interface()
            self.refresh()

    def install(self, path, confirm, row=None):
        store = self.service.plugins
        release = store.review(Path(path)).release
        if row and (row.kind!="plugin" or release.plugin_id!=row.key):
            raise ValueError(self.tr("Choose a package for the selected plugin."))
        if not row and release.plugin_id in store.installed():
            raise ValueError(self.tr("Select the installed plugin and use Update from file."))
        prompt = f"{release.plugin_id} {release.version}\nSHA-256  {release.digest}\n"+self.tr("Install this package disabled?")
        if confirm(prompt):
            store.install(Path(path),expected_sha256=release.digest)
            self.refresh()
            return release.plugin_id

    def change(self, row, action, confirm):
        if not self.enabled(action,row) or action not in ("toggle","rollback","uninstall"):
            raise ValueError("Unavailable plugin operation.")
        if action=="rollback" and row.kind in ("language","frontend"):
            if confirm(self.tr("Restore previous version")+" · "+row.key+"?"):
                self.service.github.change(row.key)
                self.refresh()
            return
        if row.kind=="language":
            self.language(not row.enabled)
            return
        if row.kind=="frontend":
            target = "tk" if row.enabled else "qt"
            modules = ("tkinter",) if target=="tk" else ("PySide6","pyqtgraph")
            if not all(find_spec(name) for name in modules):
                raise ValueError(self.tr("The selected interface is unavailable."))
            self.host.settings.update(frontend=target)
        else:
            if action=="toggle":
                action = "disable" if row.enabled else "approve"
            label = {"approve":"Approve execution","disable":"Disable","rollback":"Restore previous version",
                     "uninstall":"Uninstall plugin"}[action]
            message = f"{self.tr(label)} · {row.key} {row.version}?"
            if row.digest:
                message += "\nSHA-256  "+row.digest
            if action=="approve":
                message += self.tr("\nPython code runs with your account permissions. Only approve trusted code.")
                message += "\n"+row.permissions
            if confirm(message):
                if row.kind=="component":
                    self.service.components.change(row.key,action)
                else:
                    self.service.plugins.change(row.key,action,expected_sha256=row.digest)
        self.refresh()

    def finish_check(self, offers):
        self.offers = offers
        self.refresh()

    def template(self, path):
        """Export editable sources. Installing code still requires a reviewed package."""
        key = "sample-tool"
        source = '''from xrd_finder.platform import Action
from xrd_finder.platform.plugins import Plugin, Contribution
from xrd_finder.platform.plugins.project_storage import current_storage


def run(state, params):
    storage = current_storage()
    report = {"patterns": len(state.get("series", ()))}
    storage.put_json("counts", report, schema_version=1)
    state["sample-tool"] = report  # Public result panel


action = Action("sample-tool.count", "Count patterns", run, reveal="sample-tool")
PLUGIN = Plugin("sample-tool", "1.0.0", (Contribution("action", action.id, action.label, action),))
'''
        manifest = dict(id=key,version="1.0.0",api_version=1,application=self.spec.app_id,
                        runtime="trusted_python",sources=["payload/__init__.py"],
                        contributions=[dict(slot="action",id=key+".count",
                            permissions=["project.read","project.write","ui.action.invoke"])])
        with ZipFile(path,"x",ZIP_DEFLATED) as archive:
            archive.writestr("payload/__init__.py",source)
            archive.writestr("plugin.json",json.dumps(manifest,indent=2))
            archive.writestr("README.md",f"""# {self.spec.title} plugin example

Edit payload/__init__.py and plugin.json together. Use a unique plugin id and a matching action id.
From the unpacked directory run the following command using Finder's Python environment.

    python -m xrd_finder.platform.plugins.pack . ../sample-tool.zip

Review the code and permissions. Install the resulting ZIP through Plugins → Manage plugins.
Only enable trusted packages. Python code runs with your account permissions.
After restarting Finder, use Plugins → Plugin tools → Count patterns.
""")

    def run(self, action, row, view):
        if not self.enabled(action,row):
            return
        if action=="close":
            view.close()
        elif action=="check":
            view.background(self.service.check)
        elif action=="repositories":
            from ..plugins.github_catalog import repository
            feeds = self.service.github
            sources = feeds.sources()
            value = view.repositories(repository(sources[0]),"\n".join(map(repository,sources[1:])))
            if value is not None:
                feeds.save(value)
                self.service.offers.clear()
                self.finish_check([])
                view.render()
        elif action=="update" and row.offer:
            item = next(o for o in self.offers if row.offer in (o.get("sha256"),o.get("digest")))
            message = f"{self.tr('Download')} · {row.name} {row.available}?\n{item.get('source','')}\nSHA-256  {row.offer}"
            if row.kind=="frontend":
                message += self.tr("\nPython code runs with your account permissions. Only approve trusted code.")
            if view.confirm(message):
                view.background(lambda: self.service.download(row.offer) or [])
        elif action in ("install","update"):
            path = view.choose(False)
            if path:
                key = self.install(path,view.confirm,row if action=="update" else None)
                view.render(key)
        elif action=="permissions":
            view.info(row.key+"\n"+row.permissions+self.tr("\nPython code runs with your account permissions. Only approve trusted code."))
        elif action=="create":
            from .plugin_author import SDKSelection
            view.author(SDKSelection(self))
        else:
            self.change(row,action,view.confirm)
            view.render(row.key)
