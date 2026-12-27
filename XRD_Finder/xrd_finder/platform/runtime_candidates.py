"""Discover Sci runtimes and read trusted constraints without importing plugins."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from .runtime_compat import intersection, plugin_constraints
from .core.app_paths import validate_id


def project_config(root: Path) -> dict:
    with (root / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


@dataclass(frozen=True)
class RuntimePolicy:
    python: str
    packages: list[str]
    verified: list[dict]
    plugins: tuple[str, ...]
    plugin_requirements: frozenset[str] = frozenset()

    def is_verified(self, info: dict) -> bool:
        return any(row and all(info.get(k) == v for k, v in row.items()) for row in self.verified)


def policy(config: dict, frontend: str, requirements: list[str], *, trusted_plugins=()) -> RuntimePolicy:
    settings = config.get("tool", {}).get("sci-platform", {}).get("runtime", {})
    python = config["project"]["requires-python"]
    packages = list(requirements)
    names = {re.split(r"[<=>!~ ]", req)[0].lower().replace("_", "-"): i
             for i, req in enumerate(packages)}
    plugins = []
    plugin_requirements = set()
    for manifest in trusted_plugins:
        ident, limits = manifest["id"], plugin_constraints(manifest)
        if not limits:
            continue
        plugins.append(ident)
        plugin_requirements.update(limits)
        for key, spec in limits.items():
            if key == "python":
                python = intersection(f"Python ({ident})", python, spec)
            elif key in names:
                idx = names[key]
                req = packages[idx]
                name = re.split(r"[<=>!~ ]", req)[0]
                packages[idx] = name + intersection(f"{name} ({ident})", req[len(name):], spec)
            else:
                names[key] = len(packages)
                packages.append(key + spec)
    return RuntimePolicy(python, packages, settings.get("verified-" + frontend, []), tuple(plugins),
                         frozenset(plugin_requirements))


def shared_python(sci: Path) -> Path | None:
    """Only Sci Manager may select a non-canonical environment."""
    root = sci / "env"
    if root.is_symlink() or (root / ".installing").exists():
        return None
    python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if os.name == "nt" and not python.exists() and (root / "python.exe").is_file():
        return root / "python.exe"
    if (root / "pyvenv.cfg").is_file() and python.is_file():
        return python
    return None


def finder_interpreters(sci: Path, frontend: str, config: dict):
    from xrd_finder import __version__
    project = config["project"]
    deps = list(project["dependencies"])
    if frontend == "qt":
        deps.extend(project["optional-dependencies"]["qt"])
    profile = runtime_profile(frontend, policy(config, frontend, deps))
    bound = managed_runtime(sci, "xrd-phase-finder", __version__, profile)
    if bound:
        yield bound, "Sci Manager"
    default = shared_python(sci)
    if default and default != bound:
        yield default, "Sci/env"


def _manager_executable(sci: Path) -> Path | None:
    configured = os.environ.get("SCI_MANAGER_EXE")
    if configured:
        path = Path(configured)
        return path if path.is_absolute() and path.is_file() else None
    if os.name == "nt":
        candidates = [sci / "bin" / "SciManager.exe"]
        for key, directory in (("LOCALAPPDATA", "Programs/Sci Manager"), ("ProgramFiles", "Sci Manager")):
            if value := os.environ.get(key):
                candidates.append(Path(value) / directory / "SciManager.exe")
    elif sys.platform == "darwin":
        candidates = [prefix / "Sci Manager.app/Contents/MacOS/SciManager"
                      for prefix in (Path("/Applications"), Path.home() / "Applications")]
    else:
        return None
    return next((path for path in candidates if path.is_file()), None)


def runtime_profile(frontend: str, rules: RuntimePolicy) -> str:
    name = "tk" if frontend == "tkinter" else frontend
    if name == "tk" and not rules.packages and not rules.plugin_requirements:
        return name
    request = json.dumps([rules.python, sorted(rules.packages)], separators=(",", ":"))
    return f"{name}-{sha256(request.encode()).hexdigest()[:16]}"


def _manager_request(sci: Path, args: list[str], *, timeout: int):
    manager = _manager_executable(sci)
    if manager is None:
        return None
    return subprocess.run([str(manager), *args], stdin=subprocess.DEVNULL, capture_output=True,
                          env={**os.environ, "SCI_MANAGER_ROOT": str(sci.resolve())}, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)


def _sci_interpreter(sci: Path, value) -> Path | None:
    if isinstance(value, str):
        path = Path(value)
        if os.name == "nt" and (path.name.lower() != "python.exe" or path.is_symlink()):
            return None
        if path.is_absolute() and path.is_file() and path.parent.resolve().is_relative_to(sci.resolve()):
            return path
    return None


def _runtime_interpreter(sci: Path, output: bytes, profile: str, app_id: str, release: str) -> Path | None:
    response = json.loads(output)
    if not isinstance(response, dict) or response.get("schema") != 1:
        return None
    if sys.platform != "darwin" and (response.get("application"), response.get("release"), response.get("profile")) != (
        app_id, release, profile,
    ):
        return None
    if sys.platform == "darwin":
        if (response.get("schema"), response.get("application"), response.get("release")) != (1, app_id, release):
            return None
        environment = response.get("environment")
        if (not isinstance(environment, str) or not isinstance(response.get("pythonConstraint"), str)
                or not isinstance(response.get("requirements"), list)
                or not all(isinstance(item, str) for item in response["requirements"])
                or not isinstance(response.get("requiresTk", False), bool)):
            return None
        root = Path(environment)
        python = root / "bin/python"
        if (response.get("interpreter") != str(python) or root.is_symlink()
                or not root.resolve().is_relative_to(sci.resolve()) or (root / ".installing").exists()
                or not (root / "pyvenv.cfg").is_file() or not os.access(python, os.X_OK)):
            return None
    return _sci_interpreter(sci, response.get("interpreter"))


def managed_runtime(sci: Path, app_id: str, release: str, profile: str) -> Path | None:
    """Resolve an already bound interpreter. Never install packages or alter a binding."""
    validate_id(app_id)
    args = ["--resolve-runtime", app_id, "--release", release]
    if sys.platform != "darwin":
        args += ["--profile", profile]
    try:
        result = _manager_request(sci, args, timeout=8)
        if result is not None and result.returncode == 0:
            return _runtime_interpreter(sci, result.stdout, profile, app_id, release)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None
