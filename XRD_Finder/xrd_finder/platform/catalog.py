"""Describe the actual application, its commands and registered extensions without widget imports."""
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
import platform
import sys
from .core.scientific_core_runtime import CORE_VERSION
from .settings import Preferences


def diagnostics(host, *, local_details=False):
    packages = {}
    for name in ("PySide6-Essentials", "pyqtgraph", "numpy", "matplotlib", "PyNaCl", "certifi"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    # Progress and exception text may contain project names, file paths or URLs.
    tasks = [asdict(t) for t in host.tasks()] if local_details else [
        {"status": t.status.value, "completed": t.progress.completed, "total": t.progress.total}
        for t in host.tasks()]
    return dict(python=platform.python_version(), implementation=sys.implementation.name, os=platform.system(),
                machine=platform.machine(), packages=packages, core=CORE_VERSION,
                components=host.maintenance.inventory()["components"], issue_count=len(host.issues),
                issues=host.issues if local_details else [], tasks=tasks)


def sdk(host):
    from .workflow.artifacts import ARTIFACT_KINDS
    from .io.workflow_recipe import WORKFLOW_FORMAT, WORKFLOW_FORMAT_VERSION
    from .plugins.permissions import _CONTRIBUTION_SCOPES
    spec = host.describe_interface()
    from .io.result_file import FORMAT
    return dict(result_format=FORMAT, application=spec.app_id, title=spec.title, version=spec.version, core=CORE_VERSION,
                interface=asdict(spec), settings=asdict(Preferences()),
                workflow=dict(format=WORKFLOW_FORMAT, version=WORKFLOW_FORMAT_VERSION,
                              kinds=sorted(ARTIFACT_KINDS), methods=host.methods()),
                plugins=dict(api_version=1, slots=["action", "method", "source", "importer", "exporter", "panel"],
                             permissions=sorted(_CONTRIBUTION_SCOPES)))


def author_guide(data):
    lines = ["# " + data["title"], "", "Версия " + data["version"], "", "## Действия", ""]
    for action in data["interface"]["actions"]:
        lines += [f"### {action['label']} (`{action['id']}`)", "", action["description"], ""]
        for field in action["parameters"]:
            value = f" · {field['default']}" if field["default"] != "" else ""
            if "minimum" in field:
                value += f" · от {field['minimum']} до {field['maximum']} · шаг {field['step']}"
            elif "extensions" in field:
                value += " · " + ", ".join(field["extensions"])
            elif "choices" in field:
                value += " · " + ", ".join(field["choices"])
            lines.append(f"- `{field['id']}` · {field['label']} · {field['kind']}{value}")
        flags = {"selected": "выбранный набор", "point": "выбранная точка",
                 "preview": "предпросмотр", "batch": "пакетная обработка"}
        if options := [label for key, label in flags.items() if action[key]]:
            lines.extend(["", "Доступно · " + ", ".join(options)])
        lines.append("")
    lines += ["## Расширения", "", "Типы результатов — " + ", ".join(data["workflow"]["kinds"]),
              "", "Слоты — " + ", ".join(data["plugins"]["slots"]), ""]
    for method in data["workflow"]["methods"]:
        lines.extend([f"### `{method['identity']['contribution_id']}` · {method['identity']['version']}", ""])
        for key, title in (("inputs", "Входы"), ("outputs", "Результаты")):
            ports = ", ".join(f"{p['name']} ({p['artifact_kind']})" for p in method[key])
            lines.append(f"- {title} · {ports}")
        for key, unit in method["units"].items():
            lines.append(f"- Единица значений для `{key}` · {unit}")
        lines.extend(["- Кэширование · " + ("да" if method["cacheable"] else "нет"), ""])
    return "\n".join(lines) + "\n"
