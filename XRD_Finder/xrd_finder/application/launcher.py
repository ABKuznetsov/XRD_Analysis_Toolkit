import os
from pathlib import Path
import sys


def main(*, selected=False):
    args = sys.argv[1:]
    if args == ["--repair-core"]:
        from xrd_finder.platform.core.core_download import repair
        print("Scientific Core restored from", repair())
        return 0
    if "--bundled" in args:
        args.remove("--bundled")
        os.environ.pop("SCI_PLATFORM_CORE_PIN", None)
    elif not selected:
        from xrd_finder.platform.bootstrap import select_release
        select_release(args)
    if args == ["--update"]:
        args = ["program-update", "--install"]
    elif args == ["--check-updates"]:
        args = ["program-update"]
    if not args and os.environ.get("SCI_PLATFORM_FRONTEND") == "cli":
        args = ["info"]
    if args[:2] == ["--frontend", "cli"] or args[:1] == ["--frontend=cli"]:
        args = args[2 if args[0] == "--frontend" else 1:] or ["info"]
    if args[:1] == ["cli"]:
        args = args[1:] or ["info"]
    if args == ["--version"]:
        from . import __version__
        print(f"XRD Phase Finder {__version__}")
        return 0
    if args and args[0] == "match":
        from xrd_finder.apps.finder_cli import main as match
        sys.argv[1:] = args[1:]
        return match()
    if args and args[0].lower().endswith(".xpff"):
        args[:1] = ["--project", str(Path(args[0]).resolve()), "gui"]
    if not args or args[0] == "--frontend" or args[0].startswith("--frontend="):
        args.insert(0, "gui")
    if "gui" in args and not any(a.split("=")[0] == "--frontend" for a in args):
        from xrd_finder.platform.core.app_paths import Profile
        from xrd_finder.platform.settings import Settings
        from . import APP_ID
        saved = Settings(Profile.for_app(APP_ID), "en").read().frontend
        args.extend(["--frontend", os.environ.get("SCI_PLATFORM_FRONTEND") or saved])
    sys.argv[1:] = ["--app", "xrd_finder.application", *args]
    from xrd_finder.platform.frontends import main as start
    return start()
