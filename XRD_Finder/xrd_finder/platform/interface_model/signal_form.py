"""Signal controls share command parameter definitions and profile-local presets."""
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .parameters import normalize_parameters

if TYPE_CHECKING:
    from ..settings import Settings
    from .standard import ActionDescriptor


SIGNAL_ACTIONS = frozenset({"xrd.process", "xrd.measure", "xrd.align", "xrd.calibrate", "xrd.wavelength"})


@dataclass(frozen=True)
class SignalForm:
    action: "ActionDescriptor"
    settings: "Settings"

    @property
    def fields(self):
        return tuple(p for p in self.action.parameters if p.kind in {"choice", "integer", "number"})

    @property
    def supports_presets(self) -> bool:
        # Exclude paths and commands whose defaults depend on the current record.
        return bool(self.fields) and not self.action.editor and len(self.fields) == len(self.action.parameters)

    def normalize(self, values, *, preset=None, from_text=False) -> dict:
        if not isinstance(values, dict):
            raise ValueError("Expected a JSON object.")
        if preset is not None:
            saved = self.presets()
            if preset not in saved:
                raise ValueError(f"Unknown preset: {preset}")
            values = {**saved[preset], **values}
        else:
            values = dict(values)
        specs = list(self.fields)
        for spec in self.action.parameters:
            if spec.kind == "file" and spec.id in values:
                specs.append(spec)
            if from_text and spec.kind in {"integer", "number"} and spec.id in values:
                try:
                    values[spec.id] = (int if spec.kind == "integer" else float)(values[spec.id])
                except (TypeError, ValueError):
                    raise ValueError(f"{spec.label} — invalid number.") from None
        result = normalize_parameters(specs, values)
        if self.action.id == "xrd.process" and result["low"] >= result["high"]:
            raise ValueError("Start 2θ must be below end 2θ.")
        return result

    def presets(self) -> dict:
        if not self.supports_presets:
            raise ValueError("Presets require only numeric and choice fields.")
        return self.settings.presets(self.action)

    def save(self, name, values, *, from_text=False) -> None:
        if not self.supports_presets:
            raise ValueError("Presets require only numeric and choice fields.")
        self.settings.save_preset(self.action, name, self.normalize(values, from_text=from_text))


def signal_callback(controller, action, source, read_fields, *, from_text=False, **options):
    """Read the current draft only after the presenter checks action availability."""
    form = SignalForm(action, controller.host.settings)
    activate = controller.callback(source, "action:" + action.id,
                                   values=lambda: form.normalize(read_fields(), from_text=from_text), **options)

    def run(*events):
        try:
            activate(*events)
        except ValueError as exc:
            controller.view.error(controller.host.text(str(exc)))

    return run
