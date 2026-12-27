"""Startup notifications shared by the packaged launcher and desktop shells."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import time
from collections.abc import Callable


@dataclass(frozen=True, slots=True)
class StartupHandshake:
    prepared_file: Path | None
    show_signal_file: Path | None
    ready_file: Path | None
    timeout_seconds: float = 180.0

    @classmethod
    def from_environment(cls) -> StartupHandshake:
        def path(name: str) -> Path | None:
            value = os.environ.get(name, "").strip()
            return Path(value) if value else None

        return cls(
            path("SCI_PLATFORM_PREPARED_FILE"),
            path("SCI_PLATFORM_SHOW_SIGNAL_FILE"),
            path("SCI_PLATFORM_READY_FILE"),
        )

    @staticmethod
    def _write(path: Path | None, value: str) -> None:
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as signal:
                signal.write(value)
        except OSError:
            pass

    def mark_prepared(self) -> None:
        self._write(self.prepared_file, "prepared")

    def wait_until_show(self, pump: Callable[[], None] | None = None) -> None:
        if self.show_signal_file is None:
            return
        deadline = time.monotonic() + self.timeout_seconds
        while not self.show_signal_file.exists() and time.monotonic() < deadline:
            if pump is not None:
                pump()
            time.sleep(.05)

    def mark_ready(self) -> None:
        self._write(self.ready_file, "ready")
