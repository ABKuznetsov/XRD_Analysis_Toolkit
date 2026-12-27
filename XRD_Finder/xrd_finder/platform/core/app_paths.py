"""One profile per stable application ID, independent of title and working directory."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys


def sci_runtime_root() -> Path:
    configured = os.environ.get("SCI_PLATFORM_ROOT") or os.environ.get("SCI_MANAGER_ROOT")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("Expected an absolute Sci root.")
        return path
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Sci"
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(local) / "Sci"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "Sci"


def validate_id(app_id: str) -> None:
    if (not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", app_id)
            or re.fullmatch(r"con|aux|prn|nul|com[1-9]|lpt[1-9]", app_id)):
        raise ValueError("Invalid application ID.")


@dataclass(frozen=True)
class Profile:
    app_id: str
    root: Path

    @classmethod
    def for_app(cls, app_id: str, sci: Path | None = None):
        validate_id(app_id)
        # Keep the release ID stable while sharing the published Finder 1.7.x profile.
        name = "xrd_phase_finder" if app_id == "xrd-phase-finder" else app_id
        return cls(app_id, (sci or sci_runtime_root()).resolve() / "apps" / name)

    def directory(self, kind: str, *, create=False) -> Path:
        if kind not in {"data", "cache", "logs", "tmp", "plugins", "settings", "components"}:
            raise ValueError("Unknown profile directory.")
        path = self.root / kind
        if path.resolve() != path:
            raise ValueError("Profile may not redirect into another directory.")
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path


def adopt_finder_profile():
    """Move non-conflicting 1.8 preview folders, never relocate a user's CIF files."""
    profile = Profile.for_app("xrd-phase-finder")
    old = profile.root.with_name(profile.app_id)
    if not old.is_dir() or old.resolve() != old or profile.root.resolve() != profile.root:
        return profile
    profile.root.mkdir(parents=True, exist_ok=True)
    for name in ("settings", "components", "plugins", "cache", "tmp", "logs"):
        source, target = old / name, profile.root / name
        if source.is_dir() and not source.is_symlink() and not target.exists() and not target.is_symlink():
            try:
                source.rename(target)
            except FileNotFoundError:
                pass  # Another launcher already moved it.
    try:
        old.rmdir()  # Only an empty preview directory. Keep any other data intact.
    except OSError:
        pass
    return profile
