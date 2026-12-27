"""Start a checkout with the same Sci Manager and Sci/env precedence as native setup."""
from pathlib import Path
import os
import subprocess
import sys

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "XRD_Finder"))


def select_python(args):
    from xrd_finder.platform.core.app_paths import Profile, sci_runtime_root
    from xrd_finder.platform.runtime_candidates import finder_interpreters, project_config
    from xrd_finder.platform.settings import Settings

    profile = Profile.for_app("xrd-phase-finder")
    mode = os.environ.get("SCI_PLATFORM_FRONTEND") or Settings(profile, "en").read().frontend
    if args and "gui" not in args and not args[0].lower().endswith(".xpff"):
        mode = "cli"
    for i, arg in enumerate(args):
        if arg == "--frontend" and i + 1 < len(args):
            mode = args[i + 1]
        elif arg.startswith("--frontend="):
            mode = arg.partition("=")[2]
    mode = {"auto":"qt", "tkinter":"tk"}.get(mode, mode)
    config = project_config(ROOT)
    # A source checkout has no bundled native dependencies.
    check = """import sys, tomllib
from packaging.requirements import Requirement
from importlib.metadata import version
from pathlib import Path
project = tomllib.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))['project']
mode = sys.argv[2]
if not (3,11) <= sys.version_info[:2] <= (3,15):
    sys.exit(1)
deps = project['dependencies']
if mode == 'qt':
    import PySide6.QtWidgets, pyqtgraph
    deps += project['optional-dependencies']['qt']
elif mode == 'tk':
    import tkinter
for spec in deps:
    req = Requirement(spec)
    if (not req.marker or req.marker.evaluate()) and version(req.name) not in req.specifier:
        sys.exit(1)
import numpy, scipy, cristma
"""
    for python, _ in finder_interpreters(sci_runtime_root(), mode, config):
        if python == Path(sys.executable):
            return
        try:
            result = subprocess.run([str(python), "-IB", "-c", check, str(ROOT / "pyproject.toml"), mode],
                                    capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if not result.returncode:
            os.execv(python, [str(python), "-IB", str(ROOT / "launch.py"), "--selected-python", *args])


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selected-python"]:
        del sys.argv[1]
    elif (ROOT / "pyproject.toml").is_file():
        select_python(sys.argv[1:])
    from xrd_finder.application.launcher import main
    raise SystemExit(main())
