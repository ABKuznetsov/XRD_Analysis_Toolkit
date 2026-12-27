"""One settings session for CLI, Tk and Qt. No renderer owns application defaults."""
from dataclasses import dataclass, replace
from platform import python_version, system
from ..core import storage
from ..core.scientific_core_runtime import CORE_VERSION
from .graph_settings import OPTIONS, LEGACY, graph_values

MENU = ("Settings", "Program settings…", "Ctrl+,")
SCALES = {"text_scale": "Font size", "button_scale": "Buttons and icons", "table_scale": "Table font"}


@dataclass(frozen=True)
class Page:
    id: str
    title: str
    symbol: str
    color: str
    hint: str = ""


PAGES = (
    Page("interface", "Interface", "▥", "#256cc3", "Language and appearance update immediately. The selected shell starts on the next launch."),
    Page("plot", "Graphs", "∿", "#147d67",
         "Preview changes on the current graph. Save to use them as defaults."),
    Page("instruments", "Instruments", "⚙", "#32788d", "Defaults for future pattern imports only."),
    Page("processing", "Processing", "⌗", "#ad621d", "Defaults for the next launch. Existing results are preserved."),
    Page("export", "Export", "↑", "#117994", "Initial settings for publication figures. Height follows the plot aspect ratio."),
    Page("shortcuts", "Keyboard shortcuts", "⌨", "#6750ac",
         "Select a field and press a shortcut. Backspace or Delete clears it. Changes take effect on the next launch."),
    Page("permissions", "Permissions", "✓", "#505ab3"),
    Page("updates", "Updates", "↓", "#2866b1"),
    Page("storage", "Storage", "▤", "#267178",
         "Projects, personal databases, installed plugins and the shared environment are protected."),
    Page("about", "About", "?", "#536575"),
)


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    value: object
    choices: tuple = ()
    kind: str = ""
    group: str = ""


class ProgramSettings:
    pages = PAGES

    def __init__(self, host):
        self.host = host
        self.tr = tr = host.text
        self.store = host.settings
        self.spec = host.describe_interface()
        self.service = host.maintenance
        self.title = tr("Program settings") + " · " + self.spec.title
        self.prefs = prefs = self.store.read()
        self._initial = None
        self.fields = {page.id: [] for page in self.pages}
        self.params = {}
        self.aliases = {}
        self.notes = {}
        self.actions = {
            "interface": [("layout", "Reset layout")],
            "processing": [("processing", "Save and open processing")],
            "instruments": [("instrument", "Save and open instrument settings")],
            "permissions": [("plugins", "Save and open plugin center")],
            "storage": [("export", "Export settings…"), ("import", "Import settings…")],
        }
        languages = {"en": "English"}
        for entry in self.service.packs.values():
            code = entry.contribution.id
            languages[code] = "Русский" if code == "ru" else entry.contribution.label
        self.fields["interface"] = [
            Field("language", "Language", prefs.language if prefs.language in languages else "en", tuple(languages.items())),
            Field("theme", "Theme", prefs.theme, (("system", tr("System")), ("light", tr("Light")), ("dark", tr("Dark")))),
            Field("frontend", "Shell", prefs.frontend, (("auto", tr("Auto")), ("qt", self.spec.title + " · Qt"), ("tk", self.spec.title + " · Tk"))),
            *(Field(key, label, getattr(prefs, key), kind="scale") for key, label in SCALES.items()),
        ]
        graph = graph_values(prefs)
        self.fields["plot"] = [Field(k, option.label, type(option.default)(graph[k]),
                                    tuple((v, tr(label)) for v, label in option.choices),
                                    "color" if option.color else "", option.group)
                               for k, option in OPTIONS.items()]
        self.fields["export"] = [Field("export_width", "Width (mm)", prefs.export_width),
                                 Field("export_dpi", "Resolution (dpi)", prefs.export_dpi)]
        actions = {a.id: a for a in self.spec.actions}
        for page, action, names in host.preference_fields:
            for p in actions[action].parameters:
                if p.id not in names:
                    continue
                key = action + "." + p.id
                if page == "instruments" and any(k.endswith("." + p.id) for k in self.params):
                    self.aliases[key] = next(k for k in self.params if k.endswith("." + p.id))
                    continue
                self.params[key] = p
                try:
                    value = p.normalize(prefs.defaults.get(key, p.default))
                except (ValueError, TypeError):
                    value = p.default
                choices = tuple((s, tr(s)) for s in getattr(p, "choices", ()))
                self.fields[page].append(Field(key, p.label, value, choices))
        keys = self.store.shortcuts(self.store.commands)
        self.fields["shortcuts"] = [Field("key." + c.id, c.label, keys[c.id], kind="shortcut")
                                    for c in self.store.commands]
        from .formula_keys import modifier_name
        modifiers = tuple((k, modifier_name(k) + " + 0…9 / − / +") for k in ("Alt", "Alt+Shift")) + (("", tr("Off")),)
        self.fields["shortcuts"][:0] = [
            Field("subscript", "Subscript · H₂O", prefs.subscript, modifiers),
            Field("superscript", "Superscript · Fe³⁺", prefs.superscript, modifiers),
        ]
        state = self.service.inventory()
        self.notes["permissions"] = [
            row.get("name", key) + "   ·   " + tr("enabled" if row["enabled"] else "disabled") +
            ("\n" + tr("Bundled component. No additional permissions required.") if row.get("bundled") else "")
            for key, row in state["plugins"].items()] or [tr("No installed plugins.")]
        versions = [self.spec.title + "    " + self.spec.version, "Scientific Core    " + CORE_VERSION]
        self.notes["about"] = [*versions, "Python    " + python_version(), system(), str(self.service.profile.root)]
        self.notes["updates"] = list(versions)
        if self.service.program:
            self.fields["updates"] = [Field("check_updates", "Check for Finder updates at startup", prefs.check_updates)]
            self.actions["updates"] = [("program", "Check for Finder updates…")]
            shell = state["components"]["shell"]
            if shell["version"] != self.spec.version:
                self.notes["updates"].append(tr("After restart") + "    " + shell["version"])
            if shell["rollback"]:
                self.actions["updates"].append(("rollback", "Restore previous Finder version…"))
            self.actions["updates"].append(("updates", "Check for plugin updates…"))
        elif self.service.config.manifest_url or self.service.config.catalogs:
            self.actions["updates"] = [("updates", "Save and check for updates")]
        else:
            self.notes["updates"].append(tr("No update source configured."))
        self.report = None
        self.values = {f.key: f.value for fields in self.fields.values() for f in fields}

    def filter_pages(self, query, current="interface"):
        q = query.strip().casefold()
        def matches(page):
            words = [page.title, page.hint, *(f.label for f in self.fields[page.id]),
                     *(f.group for f in self.fields[page.id] if f.group),
                     *(label for _, label in self.actions.get(page.id, ())), *self.notes.get(page.id, ())]
            text = " ".join(s + " " + self.tr(s) for s in words).casefold()
            return all(part in text for part in q.split())
        pages = [p for p in self.pages if matches(p)]
        titles = [p for p in pages if q in self.tr(p.title).casefold()] or pages
        selected = next((p for p in titles if p.id == current), titles[0] if titles else None)
        return pages, selected

    def scan(self):
        self.report = storage.inventory(self.service.profile)
        from ..plugins.shared_packages import installation, shared_root
        from xrd_finder import HOST_ROOT
        root = installation() or HOST_ROOT
        rows = [self.tr("Program folder") + "  ·  " + str(root)]
        if shared_root():
            rows.append(self.tr("Shared plugins") + "  ·  " + str(shared_root()))
        rows.append(self.tr("User data") + "  ·  " + str(self.report.profile))
        rows.extend(f"{self.tr(key)}    {storage.size_text(n)}" for key, n in sorted(self.report.totals.items()))
        return rows

    def cleanup_title(self, key, size):
        return self.tr("Free up space") + "  ·  " + self.tr(storage.LABELS[key]) + "  ·  " + storage.size_text(size)

    def confirmation(self, key, title):
        plan = self.report.plan({key})
        examples = [item.path.name for item in plan[:4]]
        if len(plan) > 4:
            examples.append("…")
        return "\n".join([title + "?", self.tr("Files") + f"  ·  {len(plan)}", *examples,
                          self.tr("The current version, rollback, projects and databases will be kept.")])

    def clean(self, key):
        storage.clean(self.service.profile, self.report, {key})

    @staticmethod
    def graph_defaults():
        return {k: option.default for k, option in OPTIONS.items()}

    def _parse(self, values, preview=False):
        prefs, keys, defaults, graph = {}, {}, {}, {}
        for page, fields in self.fields.items():
            if preview and page not in ("interface", "plot"):
                continue
            for f in fields:
                raw = values.get(f.key, f.value) if preview else values[f.key]
                try:
                    if f.choices and raw not in dict(f.choices):
                        raise ValueError()
                    if type(f.value) is bool and type(raw) is not bool:
                        raise ValueError()
                    value = type(f.value)(raw)
                    if f.kind == "shortcut":
                        keys[f.key[4:]] = value
                    elif f.key in OPTIONS:
                        option = OPTIONS[f.key]
                        option.validate(value)
                        if f.key in LEGACY:
                            prefs[f.key] = value
                        elif value != option.default:
                            graph[f.key] = value
                    elif f.key in self.params:
                        defaults[f.key] = self.params[f.key].normalize(value)
                    else:
                        prefs[f.key] = value
                except (ValueError, TypeError, OverflowError) as exc:
                    raise ValueError(self.tr("Invalid value for {field}.").format(field=self.tr(f.label))) from exc
        if not preview:
            defaults.update({key: defaults[source] for key, source in self.aliases.items()})
            prefs["defaults"] = defaults
        return replace(self.prefs, graph=graph, **prefs), keys

    def save(self, values):
        prefs, keys = self._parse(values)
        self.store.save_program(prefs, self.store.commands, keys)
        return prefs

    def preview(self, window, values):
        try:
            prefs, _ = self._parse(values, preview=True)
        except (ValueError, TypeError):
            return None  # The user may still be typing a number or a colour.
        self._apply(window, prefs)
        return prefs

    def cancel(self, window):
        if self._initial is not None:
            self._apply(window, self._initial[0])
            self._initial = None

    @classmethod
    def refresh(cls, window):
        model = cls(window.controller.host)
        model._apply(window, model.prefs)

    def _apply(self, window, prefs):
        controller = window.controller
        previous = self.host.preferences
        if previous == prefs:
            return
        opts = controller.plot_options
        if self._initial is None:
            self._initial = previous, replace(opts), controller.current.grid, dict(controller.labels.positions)
        initial, original, grid, positions = self._initial
        before, now = graph_values(previous), graph_values(prefs)
        changes = {k for k in now if before[k] != now[k]}
        language = prefs.language != previous.language
        self.host.preferences = prefs
        if language:
            self.host.refresh_language()
            controller.spec = controller.client.spec = self.host.describe_interface()
            controller.workbench = controller.spec.catalog.workbench if controller.spec.catalog else None
            controller._display_cache.clear()
            if getattr(window, "catalog", None):
                window.catalog.model.retranslate()
        if changes or language:
            # Always start from the live project options. Toggling a preview
            # back to its initial value must restore any context-menu override.
            base = graph_values(initial)
            changed = {k for k in now if now[k] != base[k]}
            vars(opts).update(vars(original))
            if controller.workbench:
                if ":" not in opts.aspect:
                    opts.aspect = controller.workbench.aspects[0]
                opts.configure(now, controller.workbench, changed)
            controller.labels.positions = {} if "alignment" in changed else dict(positions)
            self.host.set_graph_grid(prefs.grid if "grid" in changed else grid)
            controller.client.sync()
        if language or any(getattr(prefs, k) != getattr(previous, k)
                           for k in (*SCALES, "theme", "subscript", "superscript")):
            window.apply_interface_settings(previous, prefs)
        if language:
            controller.refresh(retranslate=True)
        if changes or language:
            window.apply_graph_settings(prefs)

    def commit(self, window, values, action=""):
        """Apply changed graph defaults only. Preserve project-level overrides on other pages."""
        prefs = self.save(values)
        self._apply(window, prefs)
        self._initial = None
        controller = window.controller
        if action == "processing":
            window.catalog.open_group(self.tr("Processing"))
        elif action == "instrument":
            window.catalog.trigger(controller.workbench.instrument)
        elif action == "layout":
            window.reset_layout()
        elif action in ("program", "rollback"):
            from .update_dialog import run
            window.later(lambda: run(window, action))
        elif action in ("plugins", "updates"):
            window.plugin_center(check=action == "updates")
        elif action == "export":
            window.transfer_settings(False)


def offer_cleanup(window):
    """Offer one cleanup per installed release. Do not scan projects or reference data."""
    import os
    from xrd_finder import __version__
    from ..component_store import atomic
    if not os.environ.get("XRD_FINDER_INSTALL_FLAVOR"):
        return
    host = window.controller.host
    profile = host.maintenance.profile
    marker = profile.directory("settings") / "cleanup-offer.txt"
    tr = window.txt
    try:
        if marker.is_file() and marker.read_text(encoding="utf-8") == __version__:
            return
        report = storage.inventory(profile, upgrades_only=True)
        choices = [(key, size) for key, size in report.options() if key in storage.UPGRADE_CATEGORIES]
        if choices:
            text = [tr("Remove old installation files?")]
            text.extend(f"{tr(storage.LABELS[key])}  ·  {storage.size_text(size)}" for key, size in choices)
            text.append(tr("The current version, rollback, projects and databases will be kept."))
            if window.update_message("\n\n".join(text), question=True):
                result = storage.clean(profile, report, {key for key, _ in choices})
                window.status(tr("Space freed") + "  ·  " + storage.size_text(result["bytes"]))
        atomic(marker, __version__.encode())
    except (OSError, ValueError) as exc:
        window.status(str(exc))
