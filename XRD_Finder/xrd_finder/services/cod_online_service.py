from __future__ import annotations

from functools import cached_property
from concurrent.futures import CancelledError
from time import monotonic

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from xrd_finder.services.catalog_fields import formula_elements
from xrd_finder.services.cod_mirrors import (
    COD_BASE_URLS,
    cod_mirror_bases,
    normalize_cod_mirror,
    refresh_cod_mirrors,
)
from xrd_finder.platform.cancellation import checkpoint
from xrd_finder.services.network import ensure_online_allowed


COD_SEARCH_URL = f"{COD_BASE_URLS[0]}/result"
COD_ENTRY_URL = f"{COD_BASE_URLS[0]}/{{cod_id}}.cif"
COD_USER_AGENT = "XRD-Phase-Finder/1.5"


@dataclass(slots=True)
class CodEntry:
    cod_id: str
    formula: str = ""
    name: str = ""
    mineral: str = ""
    spacegroup: str = ""
    source: str = ""


class CodOnlineService:
    # A new command often downloads a card immediately after a search.
    # Skip a failing primary briefly, only for the same mirror settings.
    _recent_mirror = ((), "", 0.0)

    def __init__(
        self,
        status_callback: Callable[[str], None] | None = None,
        alert_callback: Callable[[str], None] | None = None,
    ) -> None:
        self._status_callback = status_callback
        self._alert_callback = alert_callback
        self._last_success: tuple[tuple[str, ...], str] = ((), "")

    def search_text(self, query: str, limit: int = 100, timeout: float = 15.0) -> list[CodEntry]:
        if not query.strip():
            return []

        params = {
            "text": query.strip(),
            "format": "json",
        }
        return self._search(params=params, limit=limit, timeout=timeout)

    def search_formula(self, formula: str, limit: int = 100, timeout: float = 15.0) -> list[CodEntry]:
        if not formula.strip():
            return []

        params = {
            "formula": formula.strip(),
            "format": "json",
        }
        return self._search(params=params, limit=limit, timeout=timeout)

    def search_elements(
        self,
        elements: list[str],
        excluded_elements: list[str] | None = None,
        limit: int = 100,
        timeout: float = 15.0,
    ) -> list[CodEntry]:
        selected = [element.strip() for element in elements if element.strip()]
        if not selected:
            return []

        params = {"format": "json"}
        for index, element in enumerate(selected[:8], start=1):
            params[f"el{index}"] = element
        entries = self._search(params=params, limit=limit * 3, timeout=timeout)
        excluded = {element.strip() for element in excluded_elements or [] if element.strip()}
        if excluded:
            entries = [entry for entry in entries if not (formula_elements(entry.formula) & excluded)]
        return entries[:limit]

    @property
    def active_base_url(self) -> str:
        return self._ordered_bases(cod_mirror_bases())[0]

    def cif_url(self, cod_id: str) -> str:
        return f"{self.active_base_url}/{cod_id}.cif"

    def _ordered_bases(self, configured: tuple[str, ...]) -> tuple[str, ...]:
        previous, working = self._last_success
        if configured != previous:
            previous, working, until = self._recent_mirror
            if monotonic() >= until:
                return configured
        if configured == previous:
            return (working, *(base for base in configured if base != working))
        return configured

    @cached_property
    def _http_session(self):
        from xrd_finder.services.database_http_session import shared_database_session
        return shared_database_session()

    def warm_up(self):
        try:
            refresh_cod_mirrors()
        except (OSError, ValueError, RuntimeError):
            pass
        self._request_bytes('/result?id=1000000&format=count', timeout=3., max_bytes=4096, quiet=True)

    def test_mirror(self, address: str) -> str:
        from xrd_finder.services.cod_bulk import _validate_cif

        base = normalize_cod_mirror(address)
        if not base:
            base = self.active_base_url
        identifier = "1000048"
        entries = self._request_bytes(
            f"/result?id={identifier}&format=json", timeout=5., max_bytes=64 * 1024,
            quiet=True, only_base=base, parse=self._decode_entries,
        )
        if all(entry.cod_id != identifier for entry in entries):
            raise ValueError("The mirror did not return COD card 1000048.")
        cif = self._request_bytes(
            f"/{identifier}.cif", timeout=5., max_bytes=1024 * 1024, quiet=True, only_base=base,
        )
        _validate_cif(cif, identifier)
        return base

    def download_cif(self, cod_id: str, target_dir: str | Path, timeout: float = 20.0) -> Path:
        from xrd_finder.services.cod_bulk import MAX_CIF_BYTES, _validate_cif
        from xrd_finder.services.cod_cif_store import atomic_save_cif, lock_cifs
        cod_id = str(cod_id).strip()
        if not re.fullmatch(r"[0-9]{7}", cod_id):
            raise ValueError("Invalid COD identifier")

        def validate(data):
            _validate_cif(data, cod_id)
            return data

        target = Path(target_dir)
        target.mkdir(parents=True, exist_ok=True)
        output_path = target / f"{cod_id}.cif"
        with lock_cifs([output_path], check_cancelled=checkpoint):
            if output_path.exists() and output_path.stat().st_size > 0:
                return output_path
            data = self._request_bytes(f"/{cod_id}.cif", timeout=timeout, max_bytes=MAX_CIF_BYTES, parse=validate)
            checkpoint()
            return atomic_save_cif(output_path, data)

    def download_cifs(self, entry_ids, target_dir: str | Path, *, progress=None,
                      cancelled=lambda: False, batch_size=100):
        from xrd_finder.services.cod_bulk import download_cod_cifs
        return download_cod_cifs(self, entry_ids, target_dir, progress=progress,
                                 cancelled=cancelled, batch_size=batch_size)

    def _search(self, params: dict[str, str], limit: int, timeout: float) -> list[CodEntry]:
        if limit <= 0:
            return []
        return self._request_bytes(
            f"/result?{urlencode(params)}", timeout=timeout, max_bytes=32 << 20,
            parse=lambda payload: self._decode_entries(payload, limit),
        )

    def _decode_entries(self, payload: bytes, limit: int | None = None) -> list[CodEntry]:
        raw_entries = json.loads(payload)
        if isinstance(raw_entries, dict):
            raw_entries = raw_entries.get("entries")
        if not isinstance(raw_entries, list) or not all(isinstance(item, dict) for item in raw_entries[:limit]):
            raise ValueError("The COD server did not return a list of cards.")
        return [self._to_entry(item) for item in raw_entries[:limit]]

    def _request_bytes(
        self, path: str, *, timeout: float, max_bytes=None, cancelled=None,
        quiet=False, only_base: str | None = None, parse=bytes,
    ):
        ensure_online_allowed("COD online")
        configured = cod_mirror_bases()
        bases = (only_base,) if only_base else self._ordered_bases(configured)
        last_error: Exception | None = None

        for index, base_url in enumerate(bases):
            checkpoint()
            if cancelled is not None and cancelled():
                raise CancelledError('COD download cancelled')
            request = Request(
                f"{base_url}{path}",
                headers={"User-Agent": COD_USER_AGENT, "Accept": "application/json, */*"},
            )
            try:
                # Move on quickly if a public mirror cannot establish TLS. Keep
                # the full connection budget for custom and last-resort hosts,
                # and the original read timeout for an established connection.
                fast = base_url in COD_BASE_URLS and index + 1 < len(bases)
                with self._http_session.open(request, timeout=timeout, connect_timeout=2. if fast else 4.) as response:
                    if max_bytes is None:
                        payload = response.read()
                    else:
                        payload = bytearray()
                        while True:
                            if cancelled is not None and cancelled():
                                raise CancelledError('COD download cancelled')
                            chunk = response.read(min(256 * 1024, max_bytes + 1 - len(payload)))
                            if not chunk:
                                break
                            payload.extend(chunk)
                            if len(payload) > max_bytes:
                                raise ValueError('COD response exceeds the download limit')
                        payload = bytes(payload)
                if payload.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
                    raise ValueError("The server returned a web page instead of COD data.")
                result = parse(payload)
            except (OSError, ValueError) as exc:
                last_error = exc
                if not quiet and index + 1 < len(bases):
                    host = urlsplit(base_url).hostname
                    next_host = urlsplit(bases[index + 1]).hostname
                    self._emit_status(f"COD: {host} unavailable. Trying {next_host}…")
                continue

            if not quiet and index:
                self._emit_status(f"COD: connected to {urlsplit(base_url).hostname}")
            if only_base is None:
                self._last_success = configured, base_url
                if index or base_url == configured[0]:
                    type(self)._recent_mirror = configured, base_url, monotonic() + 60.0
            return result

        if last_error is not None:
            if not quiet:
                self._emit_status(
                    "Online database connection is unavailable for COD. Local data is shown. "
                    "Check VPN or proxy settings if online databases should be reachable."
                )
            raise last_error
        raise RuntimeError("No COD servers are configured.")

    def _emit_status(self, message: str) -> None:
        if self._status_callback is None:
            return
        try:
            self._status_callback(message)
        except Exception:
            pass

    def _emit_alert(self, message: str) -> None:
        if self._alert_callback is None:
            return
        try:
            self._alert_callback(message)
        except Exception:
            pass

    def _to_entry(self, item: dict) -> CodEntry:
        cod_id = str(item.get("file") or item.get("cod_id") or item.get("id") or "")
        formula = str(item.get("formula") or item.get("formula_sum") or "")
        name = str(item.get("chemical_name_common") or item.get("name") or item.get("chemical_name_systematic") or "")
        mineral = str(item.get("mineral") or item.get("mineral_name") or "")
        spacegroup = str(item.get("sg") or item.get("spacegroup") or item.get("space_group_name_H-M_alt") or "")
        source = str(item.get("journal") or item.get("doi") or "")
        return CodEntry(
            cod_id=cod_id,
            formula=formula,
            name=name,
            mineral=mineral,
            spacegroup=spacegroup,
            source=source,
        )
