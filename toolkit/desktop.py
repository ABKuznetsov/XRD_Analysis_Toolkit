"""Native entry point. Keep the setup Tk loop out of the selected GUI process."""
from pathlib import Path
import json
import os
import platform
import subprocess
import sys
import shutil
import tempfile


def shared_paths(root, meta):
    """Reuse shared dependencies, with an ABI-matched private CrIStMa if needed."""
    tag = sys.implementation.cache_tag
    sys.path.insert(0, str(root / "app"))
    sys.path.append(str(root / "support/pure"))
    native = root / "support" / tag
    if (native / "cristma").is_dir():
        from importlib.metadata import PackageNotFoundError, version
        pinned = next((s.partition("==")[2] for s in meta["requirements"] if s.startswith("cristma==")), "")
        try:
            installed = version("cristma")
        except PackageNotFoundError:
            installed = None
        if installed != pinned:
            sys.path.insert(1, str(native))
    elif tag != meta["tag"]:
        sys.path.append(str(native))
    if tag == meta["tag"]:
        sys.path.append(str(root / "lib"))


def probe_shared(root, meta, mode="qt"):
    if (sys.implementation.name != "cpython" or not (3, 11) <= sys.version_info[:2] <= (3, 15)
            or platform.machine().lower() != meta["architecture"].lower()
            or getattr(sys, "abiflags", "")):
        return 1
    shared_paths(root, meta)
    from importlib.metadata import version
    from packaging.requirements import Requirement
    specs = meta["requirements"] + (meta["qt"] if mode == "qt" else [])
    for spec in specs:
        requirement = Requirement(spec)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        if requirement.name == "matplotlib":
            continue  # Optional export renderer.
        if version(requirement.name) not in requirement.specifier:
            return 1
    from importlib.util import find_spec
    if any(find_spec(name) is None for name in ("pybaselines", "cristma")):
        return 1
    import numpy, scipy
    ui = ""
    if mode == "qt":
        import PySide6.QtWidgets
        if find_spec("pyqtgraph") is None:
            return 1
        ui = "Qt " + PySide6.__version__
    elif mode == "tk":
        import tkinter
        ui = "Tk " + str(tkinter.TkVersion)
    print(json.dumps([platform.python_version(), ui]))
    return 0


def probe(python, launcher, mode):
    flag = "--probe-sci" if mode == "qt" else "--probe-sci-" + mode
    try:
        result = subprocess.run([str(python), "-IB", str(launcher), flag],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode == 0:
            version, ui = json.loads(result.stdout)
            return "Python " + version + ("  ·  " + ui if ui else "")
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return ""


def shared_runtime(sci, launcher, mode):
    from xrd_finder.platform.runtime_candidates import finder_interpreters
    meta = json.loads((launcher.parent.parent / "runtime.json").read_bytes())
    config = {"project": {"requires-python":meta.get("python", ">=3.11,<3.16"),
                          "dependencies":meta["requirements"], "optional-dependencies":{"qt":meta["qt"]}}}
    for python, origin in finder_interpreters(sci, mode, config):
        info = probe(python, launcher, mode)
        if info:
            return python, origin + "  ·  " + info
    return None, ""


def shared_qt(sci, launcher):
    return shared_runtime(sci, launcher, "qt")


def frontend(args, saved):
    for i, value in enumerate(args):
        if value == "--frontend" and i + 1 < len(args):
            return args[i+1]
        if value.startswith("--frontend="):
            return value.partition("=")[2]
    return os.environ.get("SCI_PLATFORM_FRONTEND") or saved


def install_qt(python, meta):
    """Install only missing distributions into the canonical environment."""
    from xrd_finder.services.network import ensure_online_allowed
    from xrd_finder.platform.plugins.online_catalog import _require_online
    _require_online()
    ensure_online_allowed("Qt")
    pip = [sys.executable, "-IB", "-m", "pip", "--isolated", "--python", str(python)]
    install = [*pip, "install", "--no-cache-dir", "--only-binary=:all:", *meta["qt"]]
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "plan.json"
        subprocess.run([*install, "--dry-run", "--report", str(report)], check=True)
        from packaging.utils import canonicalize_name
        present = json.loads(subprocess.check_output([*pip, "list", "--format=json", "--disable-pip-version-check"]))
        current = {canonicalize_name(r["name"]) for r in present}
        planned = json.loads(report.read_bytes())["install"]
        if any(canonicalize_name(r["metadata"]["name"]) in current for r in planned):
            raise RuntimeError("Qt would replace existing Sci/env packages. Check Sci Manager.")
        # Install exactly the reviewed additions. Never upgrade shared packages.
        additions = [r["metadata"]["name"] + "==" + r["metadata"]["version"] for r in planned]
        if additions:
            subprocess.run([*pip, "install", "--only-binary=:all:", "--no-cache-dir",
                            "--no-deps", *additions], check=True)


def ensure_runtime(sci, launcher, mode, meta, *, download=False):
    """Recheck the manager binding after setup, then own only a new Sci/env."""
    from xrd_finder.platform.runtime_candidates import shared_python
    ready, _ = shared_runtime(sci, launcher, mode)
    if ready:
        return ready
    env = sci / "env"
    if env.is_symlink() or env.exists():
        python = shared_python(sci)
        if download and mode == "qt" and python and probe(python, launcher, "cli"):
            install_qt(python, meta)
            if probe(python, launcher, mode):
                return python
        raise RuntimeError(f"Sci/env is incomplete or incompatible with {mode}. Check Sci Manager.")
    sci.mkdir(parents=True, exist_ok=True)
    env.mkdir()  # Exclusive. Never populate or remove an existing environment.
    marker = env / ".installing"
    marker.touch()
    try:
        subprocess.run([sys.executable, "-IB", "-m", "venv", str(env)], check=True)
        python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        site = subprocess.check_output([str(python), "-IB", "-c",
            "import sysconfig;print(sysconfig.get_path('purelib'))"], text=True).strip()
        if not Path(site).resolve().is_relative_to(env.resolve()):
            raise RuntimeError("Unexpected Sci/env installation path")
        shutil.copytree(launcher.parent.parent / "lib", site, dirs_exist_ok=True, symlinks=True)
        if download and mode == "qt" and not probe(python, launcher, mode):
            install_qt(python, meta)
        if not probe(python, launcher, mode):
            raise RuntimeError("New Sci/env failed its compatibility check.")
        marker.unlink()
        return python
    except BaseException:
        if marker.is_file() and not env.is_symlink():
            shutil.rmtree(env)
        raise


def interactive(args):
    if os.environ.get("SCI_PLATFORM_FRONTEND") or any(a.split("=")[0] == "--frontend" for a in args):
        return False
    options = [a for a in args if a != "--bundled"]
    return not options or options[0].lower().endswith(".xpff") or "gui" in options


def main():
    launcher = Path(__file__).resolve()
    root = launcher.parent.parent
    meta = json.loads((root / "runtime.json").read_bytes())
    os.environ["XRD_FINDER_INSTALL_FLAVOR"] = meta["flavor"]
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    if sys.argv[1:] in (["--probe-sci"], ["--probe-sci-tk"], ["--probe-sci-cli"]):
        return probe_shared(root, meta, sys.argv[1].removeprefix("--probe-sci-") if sys.argv[1] != "--probe-sci" else "qt")
    if sys.argv[1:2] == ["--start-sci"]:
        del sys.argv[1]
        shared_paths(root, meta)
        from xrd_finder.application.launcher import main as start
        return start()
    sys.path[:0] = [str(root / "app"), str(root / "lib")]
    from xrd_finder.platform.core.app_paths import adopt_finder_profile
    profile = adopt_finder_profile()
    cache = profile.directory("cache")
    os.environ.setdefault("MPLCONFIGDIR", str(cache / "matplotlib"))
    os.environ.setdefault("NUMBA_CACHE_DIR", str(cache / "numba"))
    sci = profile.root.parent.parent
    sys.argv[1:] = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    args = sys.argv[1:]
    if args[:1] == ["--setup-worker"] and len(args) == 3:
        from xrd_finder.desktop_setup import show
        return show(profile, meta, args[1] == "1", launcher, shared=args[2])
    from xrd_finder.platform.settings import Settings
    settings = Settings(profile, "en")
    force = args == ["--setup"]
    guided = force or interactive(args)
    gui = guided or "gui" in args or any(a.split("=")[0] == "--frontend" for a in args)
    gui = gui or not args or args[0].lower().endswith(".xpff")
    if frontend(args, "") == "cli":
        gui = False
    from xrd_finder.desktop_setup import requested_step
    want_qt = gui and frontend(args, settings.read().frontend) in ("qt", "auto")
    shared, description = None, ""
    if (want_qt or args == ["--install-qt"] or force
            or (guided and requested_step(profile, meta, True))):
        shared, description = shared_qt(sci, launcher)
    ready = bool(shared) or meta["flavor"] == "Full"
    if args == ["--install-qt"]:
        if not shared:
            ensure_runtime(sci, launcher, "qt", meta, download=meta["flavor"] == "Light")
        return 0
    if guided:
        step = "shell" if force else requested_step(profile, meta, ready)
        if step:
            result = subprocess.run([sys.executable, "-IB", str(launcher), "--setup-worker",
                                     str(int(ready)), description])
            if result.returncode:
                return 0 if result.returncode == 10 else result.returncode
        if force:
            sys.argv[1:] = []
    from xrd_finder.desktop_setup import worker_limit
    if limit := worker_limit(profile):
        os.environ.setdefault("SCI_PLATFORM_MAX_WORKERS", str(limit))
    mode = frontend(sys.argv[1:], settings.read().frontend) if gui else "cli"
    if mode == "auto":
        mode = "qt"
    elif mode == "tkinter":
        mode = "tk"
    if mode != "qt" or not shared:
        try:
            shared = ensure_runtime(sci, launcher, mode, meta)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if guided:
                from tkinter import messagebox
                messagebox.showerror("XRD Phase Finder", str(exc))
            else:
                print(exc, file=sys.stderr)
            return 1
    command = [str(shared), "-IB", str(launcher), "--start-sci", *sys.argv[1:]]
    if os.name == "nt":
        return subprocess.call(command, creationflags=subprocess.CREATE_NO_WINDOW)
    os.execv(shared, command)


if __name__ == "__main__":
    raise SystemExit(main())
