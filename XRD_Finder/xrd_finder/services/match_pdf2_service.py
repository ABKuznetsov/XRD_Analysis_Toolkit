from __future__ import annotations

from dataclasses import dataclass
from concurrent.futures import CancelledError
from contextlib import closing
from hashlib import sha256
import mmap
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from xrd_finder.services.cache_paths import default_data_root
from xrd_finder.services.catalog_fields import formula_elements


DEFAULT_MATCH_PDF2_ROOT = Path(r"C:\Program Files\Match3\PDF2-2004")
MATCH_PDF2_ENV = "XRD_MANAGER_MATCH_PDF2_DIR"


def file_revision(stat: os.stat_result) -> int:
    # Fit the existing SQLite integer field. A replacement can retain size and mtime.
    stamp = (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns)
    return (int.from_bytes(sha256(str(stamp).encode("ascii")).digest()[:8], "big") >> 1) or 1


@dataclass(slots=True)
class MatchPdf2Status:
    configured: bool
    label: str
    root: Path
    count: int = 0


@dataclass(slots=True)
class MatchPdf2Entry:
    entry_id: str
    formula: str = ""
    name: str = ""
    chemical_name: str = ""
    quality: str = ""


@dataclass(slots=True)
class MatchPdf2Peak:
    d_spacing: float
    intensity: float
    h: str = ""
    k: str = ""
    l: str = ""


class MatchPdf2Service:
    def __init__(self, root: str | Path | None = None, *, initialize_index: bool = True, index_root: Path | None = None) -> None:
        env_root = os.environ.get(MATCH_PDF2_ENV)
        self.root = Path(root or env_root or DEFAULT_MATCH_PDF2_ROOT)
        self.summary_path = self.root / "summary.dat"
        self.pdf2_path = self.root / "pdf2.dat"
        self.index_root = index_root if index_root is not None else default_data_root() / "pdf2_cache"
        self.index_path = self.index_root / "index.sqlite"
        self._entries: list[MatchPdf2Entry] | None = None
        self._details_cache: dict[str, dict[str, object]] = {}
        self._card_offsets: dict[str, tuple[int, str]] | None = None
        self._lock = threading.RLock()
        if initialize_index:
            self._ensure_schema()

    def status(self) -> MatchPdf2Status:
        if not self.summary_path.exists():
            return MatchPdf2Status(False, "summary.dat not found", self.root, 0)
        count = len(self._entries) if self._entries is not None else self._indexed_count()
        label = f"{count} PDF-2 cards" if count else "summary.dat ready"
        return MatchPdf2Status(True, label, self.root, count)

    def is_configured(self) -> bool:
        return self.summary_path.exists()

    def set_root(self, root: str | Path) -> None:
        with self._lock:
            self.root = Path(root)
            self.summary_path = self.root / "summary.dat"
            self.pdf2_path = self.root / "pdf2.dat"
            self._entries = None
            self._details_cache.clear()
            self._card_offsets = None

    def refresh(self) -> int:
        with self._lock:
            self._entries = None
        return len(self._load_entries())

    def clear(self) -> None:
        with self._lock:
            self._entries = None
            self._details_cache.clear()
            self._card_offsets = None
        self._clear_index_for_current_summary()

    def search(
        self,
        text: str = "",
        elements: list[str] | None = None,
        excluded_elements: list[str] | None = None,
        limit: int = 100,
        *, cancelled=None, ids_only=False,
    ) -> list[MatchPdf2Entry] | list[str]:
        self._check_cancelled(cancelled)
        if not self.summary_path.exists():
            return []
        required = {element.strip() for element in elements or [] if element.strip()}
        excluded = {element.strip() for element in excluded_elements or [] if element.strip()}
        query = text.strip().lower()
        if not self._index_is_fresh():
            self._load_entries(cancelled=cancelled)
        return self._search_index(query, required, excluded, limit, cancelled=cancelled, ids_only=ids_only)

    def diffraction_peaks(self, entry_id: str, limit: int | None = 250) -> list[MatchPdf2Peak]:
        if not self.pdf2_path.exists():
            return []
        chunk, tag_base = self._card_chunk(entry_id)
        if not chunk or not tag_base:
            return []
        return self._parse_diffraction_peaks(chunk, tag_base, limit=limit)

    def card_details(self, entry_id: str) -> dict[str, object]:
        cache_key = entry_id.strip()
        with self._lock:
            cached = self._details_cache.get(cache_key)
            if cached is not None:
                return dict(cached)
        if not self.pdf2_path.exists():
            return {}
        chunk, tag_base = self._card_chunk(entry_id)
        if not chunk or not tag_base:
            with self._lock:
                self._details_cache[cache_key] = {}
            return {}
        parts = self._tag_parts(chunk, tag_base)
        details: dict[str, object] = {}
        space_group, space_group_number = self._parse_space_group(parts)
        if space_group:
            details["space_group"] = space_group
        if space_group_number:
            details["space_group_number"] = space_group_number
        cell = self._parse_cell(parts)
        if cell:
            details["cell"] = cell
        with self._lock:
            self._details_cache[cache_key] = dict(details)
        return details

    def has_structure_data(self, entry_id: str) -> bool:
        details = self.card_details(entry_id)
        return bool(details.get("cell") or details.get("space_group") or details.get("space_group_number"))

    @staticmethod
    def _check_cancelled(cancelled):
        if cancelled is not None and cancelled():
            raise CancelledError('PDF-2 search cancelled')

    def _load_entries(self, *, cancelled=None) -> list[MatchPdf2Entry]:
        while not self._lock.acquire(timeout=.05):
            self._check_cancelled(cancelled)
        try:
            self._check_cancelled(cancelled)
            if self._entries is None:
                entries=self._read_summary(cancelled=cancelled)
                self._replace_index(entries,cancelled=cancelled)
                self._entries=entries
            return self._entries
        finally:
            self._lock.release()

    def short_entry_id(self, entry_id: str) -> str:
        match = re.match(r"\d{2}-(\d{3})-(\d{4})$", entry_id or "")
        if not match:
            return entry_id
        return f"{int(match.group(1)):02d}-{int(match.group(2)):04d}"

    def _card_chunk(self, entry_id: str, window_size: int = 42000) -> tuple[str, str]:
        card_code = self._card_code(entry_id)
        if not card_code:
            return "", ""
        offset = self._card_offset(card_code)
        if offset is None:
            return "", ""
        start, tag_base = offset
        with self.pdf2_path.open("rb") as handle:
            handle.seek(start)
            chunk = handle.read(window_size).decode("latin1", errors="ignore")
        following = re.search(r"[A-Za-z]\d{6}[A-Za-z]G", chunk[len(tag_base)+1:])
        if following and following.group()[:-1] != tag_base:
            chunk = chunk[:len(tag_base) + 1 + following.start()]
        return chunk, tag_base

    def _card_offset(self, card_code: str) -> tuple[int, str] | None:
        with self._lock:
            if self._card_offsets is None:
                self._card_offsets = self._build_card_offsets()
            return self._card_offsets.get(card_code)

    def _build_card_offsets(self) -> dict[str, tuple[int, str]]:
        if not self.pdf2_path.exists():
            return {}
        offsets: dict[str, tuple[int, str]] = {}
        tag_pattern = re.compile(rb"([A-Za-z])(\d{6})([A-Za-z])G")
        with self.pdf2_path.open("rb") as handle:
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                for match in tag_pattern.finditer(mapped):
                    card_code = match.group(2).decode("ascii")
                    if card_code in offsets:
                        continue
                    tag_base = (
                        match.group(1) + match.group(2) + match.group(3)
                    ).decode("ascii")
                    offsets[card_code] = (match.start(), tag_base)
        return offsets

    def _card_code(self, entry_id: str) -> str:
        text = (entry_id or "").strip()
        match = re.match(r"\d{2}-(\d{3})-(\d{4})$", text)
        if match:
            return f"{int(match.group(1)):02d}{int(match.group(2)):04d}"
        match = re.match(r"(\d{1,2})-(\d{1,5})$", text)
        if match:
            return f"{int(match.group(1)):02d}{int(match.group(2)):04d}"
        return ""

    def _parse_diffraction_peaks(self, chunk: str, tag_base: str, limit: int | None) -> list[MatchPdf2Peak]:
        peaks = []
        peak_pattern = re.compile(
            r"(?P<d>(?:\d+\.\d{5}|\.\d{6}))\s*(?P<intensity>\d{1,3})"
            r"(?:\s+(?P<h>-?\d+)\s+(?P<k>-?\d+)\s+(?P<l>-?\d+))?"
        )
        for part in chunk.split(tag_base)[1:]:
            marker = part[:1]
            if marker not in {"G", "I"}:
                continue
            payload = part[1:].strip()
            if not payload or payload[0] not in ".0123456789":
                continue
            for match in peak_pattern.finditer(payload):
                try:
                    d_spacing = float(match.group("d"))
                    intensity = float(match.group("intensity"))
                except ValueError:
                    continue
                if d_spacing <= 0 or intensity <= 0:
                    continue
                peaks.append(
                    MatchPdf2Peak(
                        d_spacing=d_spacing,
                        intensity=min(intensity, 100.0),
                        h=match.group("h") or "",
                        k=match.group("k") or "",
                        l=match.group("l") or "",
                    )
                )
                if limit is not None and len(peaks) >= limit:
                    return peaks
        return peaks

    def _tag_parts(self, chunk: str, tag_base: str) -> list[tuple[str, str]]:
        parts = []
        for part in chunk.split(tag_base)[1:]:
            marker = part[:1]
            if not marker:
                continue
            parts.append((marker, part[1:]))
        return parts

    def _parse_space_group(self, parts: list[tuple[str, str]]) -> tuple[str, str]:
        for marker, payload in parts:
            if marker not in {"2", "3"}:
                continue
            tokens = payload.split()
            if len(tokens) < 2:
                continue
            if not re.match(r"^[A-Za-z0-9/\-]+$", tokens[0]):
                continue
            if not re.match(r"^\d{1,3}[A-Za-z]?$", tokens[1]):
                continue
            return tokens[0], tokens[1]
        return "", ""

    def _parse_cell(self, parts: list[tuple[str, str]]) -> dict[str, float] | None:
        for preferred_marker in ("D", "C"):
            for marker, payload in parts:
                if marker != preferred_marker:
                    continue
                values = [float(item) for item in re.findall(r"(?<![A-Za-z])[-+]?\d+\.\d+", payload)]
                if len(values) < 6:
                    continue
                cell = {
                    "a": values[0],
                    "b": values[1],
                    "c": values[2],
                    "alpha": values[3],
                    "beta": values[4],
                    "gamma": values[5],
                }
                if len(values) >= 7 and values[6] > 20:
                    cell["volume"] = values[6]
                return cell
        return None

    def _read_summary(self, *, cancelled=None) -> list[MatchPdf2Entry]:
        entries = []
        for raw in self.summary_path.read_bytes().split(b"\x00"):
            self._check_cancelled(cancelled)
            text = raw.decode("latin1", errors="ignore").strip()
            if not text:
                continue
            entry = self._parse_summary_record(text)
            if entry is not None:
                entries.append(entry)
        return entries

    def _summary_signature(self) -> tuple[str, int, int]:
        try:
            stat = self.summary_path.stat()
        except OSError:
            return str(self.summary_path), 0, 0
        return str(self.summary_path), file_revision(stat), int(stat.st_size)

    def _index_is_fresh(self) -> bool:
        summary_path, summary_mtime, summary_size = self._summary_signature()
        if summary_mtime <= 0:
            return False
        with closing(self._connect()) as connection, connection:
            parser=connection.execute('select version from pdf2_label_parser where summary_path=?',(summary_path,)).fetchone()
            if parser is None or parser[0]!=2:return False
            row = connection.execute(
                """
                select count(*) as count
                from pdf2_entries
                where summary_path = ? and summary_mtime = ? and summary_size = ?
                """,
                (summary_path, summary_mtime, summary_size),
            ).fetchone()
        return bool(row and int(row["count"]) > 0)

    def _indexed_count(self) -> int:
        summary_path, summary_mtime, summary_size = self._summary_signature()
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                select count(*) as count
                from pdf2_entries
                where summary_path = ? and summary_mtime = ? and summary_size = ?
                """,
                (summary_path, summary_mtime, summary_size),
            ).fetchone()
        return int(row["count"] if row else 0)

    def _replace_index(self, entries: list[MatchPdf2Entry], *, cancelled=None) -> None:
        summary_path, summary_mtime, summary_size = self._summary_signature()
        if summary_mtime <= 0:
            return
        def checked_entries():
            for entry in entries:
                self._check_cancelled(cancelled)
                yield entry

        rows = (
            (
                entry.entry_id,
                self.short_entry_id(entry.entry_id),
                entry.formula,
                entry.name,
                entry.chemical_name,
                entry.quality,
                " ".join(sorted(formula_elements(entry.formula))),
                summary_path,
                summary_mtime,
                summary_size,
                time.time(),
            )
            for entry in checked_entries()
        )
        with closing(self._connect()) as connection, connection:
            connection.execute("delete from pdf2_entries where summary_path = ?", (summary_path,))
            if entries:
                connection.executemany(
                    """
                    insert or replace into pdf2_entries(
                        entry_id, short_entry_id, formula, name, chemical_name, quality,
                        elements, summary_path, summary_mtime, summary_size, updated_at
                    ) values(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
            connection.execute('insert or replace into pdf2_label_parser values(?,2)',(summary_path,))

    def _clear_index_for_current_summary(self) -> None:
        summary_path, _summary_mtime, _summary_size = self._summary_signature()
        with closing(self._connect()) as connection, connection:
            connection.execute("delete from pdf2_entries where summary_path = ?", (summary_path,))

    def _search_index(
        self,
        query: str,
        required: set[str],
        excluded: set[str],
        limit: int,
        *, cancelled=None, ids_only=False,
    ) -> list[MatchPdf2Entry] | list[str]:
        summary_path, summary_mtime, summary_size = self._summary_signature()
        where = ["summary_path = ?", "summary_mtime = ?", "summary_size = ?"]
        params: list[object] = [summary_path, summary_mtime, summary_size]
        for element in sorted(required):
            where.append("instr(' ' || elements || ' ', ?) > 0")
            params.append(f" {element} ")
        for element in sorted(excluded):
            where.append("instr(' ' || elements || ' ', ?) = 0")
            params.append(f" {element} ")
        if query:
            like_text = f"%{query}%"
            where.append(
                "("
                "lower(entry_id) like ? or "
                "lower(short_entry_id) like ? or "
                "lower(formula) like ? or "
                "lower(name) like ? or "
                "lower(chemical_name) like ?"
                ")"
            )
            params.extend([like_text, like_text, like_text, like_text, like_text])
        self._check_cancelled(cancelled)
        with closing(self._connect()) as connection, connection:
            connection.set_progress_handler(lambda: int(cancelled is not None and cancelled()),5000)
            try:
                rows = connection.execute(
                    f"""
                    select {"entry_id" if ids_only else "entry_id, formula, name, chemical_name, quality"}
                    from pdf2_entries
                    where {" and ".join(where)}
                    order by updated_at desc
                    limit ?
                    """,
                    (*params, max(int(limit), 1)),
                ).fetchall()
            except sqlite3.OperationalError as error:
                if cancelled is not None and cancelled():
                    raise CancelledError('PDF-2 search cancelled') from error
                raise
            finally:
                connection.set_progress_handler(None,0)
        self._check_cancelled(cancelled)
        if ids_only:
            return [r[0] for r in rows]
        return [
            MatchPdf2Entry(
                entry_id=row["entry_id"],
                formula=row["formula"],
                name=row["name"],
                chemical_name=row["chemical_name"],
                quality=row["quality"],
            )
            for row in rows
        ]

    def _ensure_schema(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute('create table if not exists pdf2_label_parser (summary_path text primary key,version integer not null)')
            connection.execute(
                """
                create table if not exists pdf2_entries (
                    entry_id text not null,
                    short_entry_id text not null default '',
                    formula text not null default '',
                    name text not null default '',
                    chemical_name text not null default '',
                    quality text not null default '',
                    elements text not null default '',
                    summary_path text not null default '',
                    summary_mtime integer not null default 0,
                    summary_size integer not null default 0,
                    updated_at real not null,
                    primary key (summary_path, entry_id)
                )
                """
            )
            connection.execute("create index if not exists idx_pdf2_summary on pdf2_entries(summary_path, summary_mtime, summary_size)")
            connection.execute("create index if not exists idx_pdf2_elements on pdf2_entries(elements)")
            connection.execute("create index if not exists idx_pdf2_formula on pdf2_entries(formula)")
            connection.execute("create index if not exists idx_pdf2_name on pdf2_entries(name)")

    def _connect(self) -> sqlite3.Connection:
        self.index_root.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.index_path)
        connection.row_factory = sqlite3.Row
        return connection

    def reference_labels(self, entry_ids):
        ids=list(dict.fromkeys(str(value) for value in entry_ids));result={}
        if not ids or not self.index_path.is_file():return result
        summary_path,_,_=self._summary_signature()
        with closing(self._connect()) as connection:
            if not connection.execute("select 1 from sqlite_master where type='table' and name='pdf2_entries'").fetchone():return result
            for start in range(0,len(ids),500):
                batch=ids[start:start+500]
                rows=connection.execute('select entry_id,quality from pdf2_entries where summary_path=? and entry_id in ('+','.join('?' for _ in batch)+')',[summary_path,*batch])
                for row in rows:result[('PDF2',row['entry_id'])]={'kind':'pdf','quality':row['quality']}
        return result

    def _parse_summary_record(self, text: str) -> MatchPdf2Entry | None:
        match = re.search(r"\s+(\d{1,2})-\s*(\d{1,5})\s*([A-Za-z*+?]*)\s*$", text)
        if not match:
            return None
        prefix = text[: match.start()].rstrip()
        set_no = int(match.group(1))
        card_no = int(match.group(2))
        quality = match.group(3).strip()
        chemical_name = ""
        name_text = prefix
        if "/" in prefix:
            chemical_name, name_text = (part.strip() for part in prefix.split("/", 1))
        name, formula = self._split_name_formula(name_text)
        source_prefix = "01" if "C" in quality else "00"
        return MatchPdf2Entry(
            entry_id=f"{source_prefix}-{set_no:03d}-{card_no:04d}",
            formula=formula,
            name=name,
            chemical_name=chemical_name,
            quality=quality,
        )

    def _split_name_formula(self, text: str) -> tuple[str, str]:
        parts = re.split(r"\s{2,}", text.strip())
        if len(parts) > 1:
            formula = parts[-1].strip()
            if len(formula_elements(formula)) >= 1 and any(char.isdigit() for char in formula):
                return " ".join(part.strip() for part in parts[:-1] if part.strip()), formula
        formula_start = self._formula_start(text)
        if formula_start is None:
            return text.strip(), ""
        return text[:formula_start].strip(), text[formula_start:].strip()

    def _formula_start(self, text: str) -> int | None:
        matches = list(re.finditer(r"(?<![a-z])(?:[A-Z][a-z]?|\*)[0-9A-Za-z().,+\-!/\[\] ]*$", text.strip()))
        for match in reversed(matches):
            fragment = match.group(0).strip()
            if len(formula_elements(fragment)) >= 1 and any(char.isdigit() for char in fragment):
                return match.start()
        return None
