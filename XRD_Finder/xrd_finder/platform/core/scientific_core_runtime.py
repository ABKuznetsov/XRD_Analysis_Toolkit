"""Load the verified, application-local Scientific Core wheel on demand."""

from functools import lru_cache
from hashlib import file_digest
from importlib import import_module
from pathlib import Path
import sys
import os
import json


CORE_VERSION = "0.2.1b8"
_WHEEL_NAME = f"scientific_core-{CORE_VERSION}-py3-none-any.whl"
_WHEEL_SHA256 = "cbba89743752507c2a0fc8daf61086008e21e5b9a1ad3844355c511ca0cb1474"


_WHEEL = Path(__file__).resolve().parents[1] / "resources" / _WHEEL_NAME


BUNDLED_VERSION = CORE_VERSION
BUNDLED_SHA256 = _WHEEL_SHA256
if os.environ.get("SCI_PLATFORM_CORE_PIN") and "--bundled" not in sys.argv:
    name, CORE_VERSION, _WHEEL_SHA256 = json.loads(os.environ["SCI_PLATFORM_CORE_PIN"])
    _WHEEL = Path(name).resolve()


def repair_path():
    from .app_paths import Profile
    return Profile.for_app("xrd-phase-finder").directory("components") / BUNDLED_SHA256 / _WHEEL_NAME


@lru_cache(maxsize=1)
def require_scientific_core() -> None:
    """Load SDK v1 from Platform's own pin, never from an ambient install."""
    wheel = _WHEEL
    try:
        with wheel.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
    except OSError:
        digest = None
    if digest != _WHEEL_SHA256 and _WHEEL_SHA256 == BUNDLED_SHA256:
        restored = repair_path()
        if restored.is_file():
            with restored.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            wheel = restored
    if digest != _WHEEL_SHA256:
        raise ValueError(f"Scientific Core {CORE_VERSION} is missing or failed its SHA-256 integrity check. "
                         "Run Finder with --repair-core to restore the bundled version.")

    def check_origin(module) -> None:
        origin = getattr(module, "__file__", None)
        if origin is None or not Path(origin).resolve().is_relative_to(wheel):
            raise ValueError("A different Scientific Core is already loaded in this interpreter.")

    current = sys.modules.get("scientific_core")
    if current is None:
        wheel_path = str(wheel)
        sys.path.insert(0, wheel_path)
        try:
            current = import_module("scientific_core")
        finally:
            sys.path.remove(wheel_path)
    check_origin(current)
    sdk = import_module("scientific_core.sdk")
    check_origin(sdk)
    if sdk.API_VERSION != 1:
        raise ValueError("The platform requires the bundled Scientific Core SDK v1.")
