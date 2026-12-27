"""Per-application settings, parameter presets and localization shared by clients."""
from dataclasses import asdict, dataclass, field, replace
import json
import re

from .component_store import atomic, file_lock
from .interface_model import shortcuts
from .interface_model.parameters import normalize_parameters
from .plot_export.options import PlotExportOptions


@dataclass(frozen=True)
class Preferences:
    language: str = "ru"
    text_scale: int = 100
    button_scale: int = 100
    table_scale: int = 100
    frontend: str = "auto"
    defaults: dict = field(default_factory=dict)
    legend: bool = True
    markers: bool = True
    line_width: float = 1.45
    accent: str = "#202124"
    grid: bool = True
    export_width: float = 160.0
    export_dpi: int = 300
    theme: str = "system"
    check_updates: bool = True
    subscript: str = "Alt"
    superscript: str = "Alt+Shift"
    graph: dict = field(default_factory=dict)

    def __post_init__(self):
        from .interface_model.graph_settings import validate_graph
        validate_graph(self.graph)
        if not all(k in ("Alt", "Alt+Shift", "") for k in (self.subscript, self.superscript)):
            raise ValueError("Invalid formula shortcut.")
        if self.subscript and self.subscript == self.superscript:
            raise ValueError("Use different shortcuts for subscripts and superscripts.")
        if type(self.check_updates) is not bool or self.theme not in ("system", "light", "dark"):
            raise ValueError("Invalid theme.")
        if self.frontend not in ("auto", "qt", "tk") or not isinstance(self.defaults, dict):
            raise ValueError("Invalid frontend or defaults.")
        if not all(isinstance(k, str) and type(v) in (int, float, str) for k, v in self.defaults.items()):
            raise ValueError("Invalid parameter default.")
        if type(self.legend) is not bool or type(self.markers) is not bool:
            raise ValueError("Invalid plot options.")
        if not all(type(v) is int and 75 <= v <= 150 for v in (self.text_scale, self.button_scale, self.table_scale)):
            raise ValueError("Масштаб от 75 до 150 процентов.")
        if not re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", self.language) or type(self.grid) is not bool:
            raise ValueError("Проверьте код языка и видимость сетки.")
        if (type(self.line_width) not in (int, float) or type(self.export_width) not in (int, float)
                or type(self.export_dpi) is not int):
            raise ValueError("Проверьте параметры рисунка.")
        if not re.fullmatch("#[0-9a-fA-F]{6}", self.accent) or not 0.1 <= self.line_width <= 12:
            raise ValueError("Проверьте цвет и толщину линий.")
        if not 1 <= self.export_width <= 2000:
            raise ValueError("Проверьте ширину рисунка.")
        PlotExportOptions("svg", self.export_width, 100, dpi=self.export_dpi)


def configure_actions(actions, fields, defaults):
    """Bind once per session. Keep action identity stable throughout a scheduled job."""
    configured = {}
    for _, key, names in fields:
        action = actions[key]
        params = []
        for p in action.parameters:
            name = key + "." + p.id
            if p.id in names and name in defaults:
                try:
                    p = replace(p, default=p.normalize(defaults[name]))
                except (ValueError, TypeError):
                    pass  # Obsolete values from older installations use the application default.
            params.append(p)
        configured[key] = (action, tuple(params))
    return configured


class Settings:
    """Keep the portable subset together so an import is one atomic replacement."""
    limit = 2 << 20

    def __init__(self, profile, default_language="ru"):
        self.default_language = default_language
        from .interface_model.standard import COMMANDS
        self.commands = COMMANDS
        self.app_id = profile.app_id
        self.root = profile.directory("settings")
        self.path = self.root / "profile.json"

    def _state(self):
        def read(path):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError, RecursionError):
                pass
            return {}
        if self.path.is_file():
            return read(self.path)
        return dict(preferences=read(self.root / "preferences.json"),
                    shortcuts=read(self.root / "shortcuts.json"),
                    presets={p.stem: read(p) for p in (self.root / "presets").glob("*.json")
                             if not p.is_symlink()})

    def _write(self, data):
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if len(raw) > self.limit:
            raise ValueError("Слишком большой профиль.")
        atomic(self.path, raw)

    def read(self):
        try:
            return Preferences(**dict({"language":self.default_language}, **self._state().get("preferences", {})))
        except (ValueError, TypeError):
            return Preferences(language=self.default_language)

    def update(self, **fields):
        with file_lock(self.root / "settings.lock"):
            value = replace(self.read(), **fields)
            self._write(dict(self._state(), preferences=asdict(value)))
            return value

    def save_program(self, prefs, commands, values):
        items = tuple(shortcuts.Shortcut(c.id, c.label, c.shortcut) for c in commands)
        shortcuts.validate(items, values)
        with file_lock(self.root / "settings.lock"):
            self._write(dict(self._state(), preferences=asdict(prefs), shortcuts=values))

    def shortcuts(self, commands, changes=None):
        items = tuple(shortcuts.Shortcut(c.id, c.label, c.shortcut) for c in commands)
        defaults = {item.command: item.default for item in items}
        if changes is None:
            try:
                stored = self._state().get("shortcuts", {})
                values = {k: stored.get(k, v) for k, v in defaults.items()}
                shortcuts.validate(items, values)
                return values
            except (AttributeError, ValueError):
                return defaults
        with file_lock(self.root / "settings.lock"):
            values = self.shortcuts(commands) | changes
            shortcuts.validate(items, values)
            self._write(dict(self._state(), shortcuts=values))
            return values

    def presets(self, action):
        try:
            data = self._state().get("presets", {}).get(action.id, {})
            return {k: normalize_parameters(action.parameters, v) for k, v in data.items()}
        except (ValueError, AttributeError, TypeError):
            return {}

    @staticmethod
    def _preset(action, name, params):
        if (not isinstance(name, str) or not name.strip() or len(name) > 80 or not isinstance(params, dict)
                or any(p.kind not in ("integer", "number", "choice") for p in action.parameters)):
            raise ValueError("Пресеты сохраняют только числовые параметры и варианты выбора.")
        return normalize_parameters(action.parameters, params)

    def save_preset(self, action, name, params):
        value = self._preset(action, name, params)
        with file_lock(self.root / "settings.lock"):
            data = self._state()
            data.setdefault("presets", {}).setdefault(action.id, {})[name] = value
            self._write(data)

    def pins(self):
        try:
            data = json.loads((self.root / "pins.json").read_text(encoding="utf-8"))
            if isinstance(data, list):
                return tuple(dict.fromkeys(k for k in data if isinstance(k, str)))[:40]
        except (ValueError, OSError, RecursionError):
            pass
        return ()

    def pin(self, key, enabled):
        with file_lock(self.root / "settings.lock"):
            pins = [p for p in self.pins() if p != key]
            if enabled:
                if len(pins) >= 40:
                    raise ValueError("Можно закрепить до 40 команд.")
                pins.append(key)
            atomic(self.root / "pins.json", json.dumps(pins).encode())

    def layout(self):
        value = self._state().get("layout", {})
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _layout(values):
        from .interface_model.layout import normalized_proportions
        if not isinstance(values, dict):
            raise ValueError("Неверная компоновка.")
        result = {}
        for key, sizes in values.items():
            if key == "pinned" and type(sizes) is bool:
                result[key] = sizes
                continue
            if not isinstance(sizes, (tuple, list)) or not 1 <= len(sizes) <= 64:
                raise ValueError("Неверные размеры панелей.")
            fractions = normalized_proportions(sizes, len(sizes))
            if not fractions:
                raise ValueError("Проверьте пропорции панелей.")
            result[key] = fractions
        return result

    def save_layout(self, values):
        with file_lock(self.root / "settings.lock"):
            self._write(dict(self._state(), layout=self._layout(values)))

    def export_bundle(self, path, spec):
        from pathlib import Path
        with file_lock(self.root / "settings.lock"):
            data = dict(schema=1, application=self.app_id, version=spec.version,
                        preferences=asdict(self.read()), shortcuts=self.shortcuts(self.commands),
                        layout=self._layout(self.layout()),
                        presets={a.id: items for a in spec.actions if (items := self.presets(a))
                                 and all(p.kind in ("integer", "number", "choice") for p in a.parameters)})
            raw = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False).encode()
            if len(raw) > self.limit:
                raise ValueError("Слишком большой файл настроек.")
            with Path(path).open("xb") as stream:
                stream.write(raw)

    def import_bundle(self, path, spec):
        """Check the whole file before changing any preferences or key bindings."""
        from pathlib import Path
        from .interface_model.standard import COMMANDS
        with Path(path).open("rb") as stream:
            raw = stream.read(self.limit + 1)
        if len(raw) > self.limit:
            raise ValueError("Слишком большой файл настроек.")
        try:
            def unique(items):
                data = dict(items)
                if len(data) != len(items):
                    raise ValueError("Повторяющийся параметр.")
                return data
            data = json.loads(raw, object_pairs_hook=unique)
            if (not isinstance(data, dict) or set(data) != {"schema", "application", "version", "preferences",
                    "shortcuts", "layout", "presets"} or type(data["schema"]) is not int or data["schema"] != 1
                    or data["application"] != self.app_id or spec.app_id != self.app_id):
                raise ValueError("Проверьте формат настроек и идентификатор приложения.")
            prefs = Preferences(**data["preferences"])
            items = tuple(shortcuts.Shortcut(c.id, c.label, c.shortcut) for c in self.commands)
            if not isinstance(data["shortcuts"], dict):
                raise ValueError("Проверьте сочетания клавиш.")
            if set(data["shortcuts"]) == {c.id for c in COMMANDS}:
                data["shortcuts"] = {c.id: c.shortcut for c in self.commands} | data["shortcuts"]
            shortcuts.validate(items, data["shortcuts"])
            actions = {a.id: a for a in spec.actions}
            presets = {key: {name: self._preset(actions[key], name, v) for name, v in values.items()}
                       for key, values in data["presets"].items()}
            layout = self._layout(data["layout"])
        except (TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
            raise ValueError("Некорректные настройки или неизвестное действие.") from exc
        with file_lock(self.root / "settings.lock"):
            self._write(dict(preferences=asdict(prefs), shortcuts=data["shortcuts"], layout=layout, presets=presets))



def localize(spec, prefs, languages, bindings):
    """Translations use stable command, action and parameter IDs provided by the application."""
    from pathlib import Path
    bundled = Path(__file__).parent / "resources" / (prefs.language + ".json")
    labels = json.loads(bundled.read_text(encoding="utf-8")) if bundled.is_file() else {}
    labels.update(languages.get(prefs.language, {}))
    commands = tuple(replace(c, shortcut=shortcuts.platform_stroke(c.id, bindings.get(c.id, c.shortcut)), label=labels.get(c.id, c.label)) for c in spec.commands)
    assigned = {c.shortcut for c in commands if c.shortcut}
    actions = tuple(replace(a, shortcut=bindings.get(a.id, "" if a.shortcut in assigned else a.shortcut), label=labels.get(a.id, a.label),
                            description=labels.get(a.id + ".help", a.description),
                            parameters=tuple(replace(p, label=labels.get(f"{a.id}.{p.id}", p.label))
                                             for p in a.parameters)) for a in spec.actions)
    menus = tuple(replace(m, label=labels.get(m.id, m.label)) for m in spec.menus)
    panels = tuple(replace(p, label=labels.get("panel." + p.id, p.label)) for p in spec.panels)
    return replace(spec, commands=commands, actions=actions, menus=menus, panels=panels,
                   title=labels.get("title", spec.title))
