"""Read the first worksheet as ordered cells, keeping column gaps explicit."""
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

from ..cancellation import checkpoint


def _xlsx_shared_strings(zip_file: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zip_file.namelist():
        return []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    root = _xml(zip_file, "xl/sharedStrings.xml")
    values: list[str] = []
    for item in root.findall(".//m:si", ns):
        parts = [node.text or "" for node in item.findall(".//m:t", ns)]
        values.append("".join(parts))
    return values


def _xlsx_cell_text(cell, shared_strings: list[str]) -> str | None:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(cell.itertext()).strip()
    text = cell.findtext("m:v", namespaces=ns)
    if not text or kind in {"e", "b"}:
        return None
    if kind == "s":
        try:
            index = int(text)
            text = shared_strings[index] if index >= 0 else None
        except (IndexError, ValueError):
            return None
    return text


def _xlsx_column(address: str) -> int:
    match = re.fullmatch(r"([A-Z]{1,3})[0-9]+", address.upper())
    if not match:
        raise ValueError(f"Invalid XLSX cell address: {address}")
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - ord("A") + 1
    return column


def _first_sheet(archive: zipfile.ZipFile) -> str:
    if "xl/workbook.xml" not in archive.namelist():
        # Some instruments write a single worksheet without a workbook manifest.
        sheets = [name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)]
        if len(sheets) == 1:
            return sheets[0]
        raise ValueError("Cannot determine XLSX sheet order without workbook.xml.")
    book = _xml(archive, "xl/workbook.xml")
    sheet = book.find("{*}sheets/{*}sheet")
    if sheet is None:
        raise ValueError("No sheet in XLSX workbook.")
    rid = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
    if rid and "xl/_rels/workbook.xml.rels" in archive.namelist():
        links = _xml(archive, "xl/_rels/workbook.xml.rels")
        for link in links:
            if link.get("Id") != rid or link.get("TargetMode") == "External":
                continue
            target = link.get("Target", "")
            member = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
            if member.startswith("xl/worksheets/") and member in archive.namelist():
                return member
    raise ValueError("Cannot resolve the first XLSX worksheet.")


def _xml(archive, name):
    if archive.getinfo(name).file_size > 32 << 20:
        raise ValueError("Слишком большой раздел книги.")
    data = archive.read(name)
    if b"<!DOCTYPE" in data or b"\0" in data:
        raise ValueError("Ожидается XML в UTF-8 без DTD.")
    return ET.fromstring(data)


def worksheet_rows(path):
    """Yield (row number, cell texts). Formulas are never evaluated."""
    try:
        with zipfile.ZipFile(path) as archive:
            if len(archive.namelist()) != len(set(archive.namelist())):
                raise ValueError("Повторяющиеся разделы в XLSX.")
            sheet = _first_sheet(archive)
            shared = _xlsx_shared_strings(archive)
            worksheet = _xml(archive, sheet)
            for i, row in enumerate(worksheet.iterfind(".//{*}sheetData/{*}row"), 1):
                checkpoint()
                cells = {}
                col = 0
                for cell in row.iterfind("{*}c"):
                    col = _xlsx_column(cell.get("r")) if cell.get("r") else col + 1
                    if col > 16384 or col in cells:
                        raise ValueError("Неверная колонка в XLSX.")
                    text = _xlsx_cell_text(cell, shared)
                    if text is not None or cell.find("{*}v") is not None or cell.find("{*}f") is not None:
                        cells[col] = text or ""
                if cells:
                    yield int(row.get("r", i)), [cells.get(j, "") for j in range(1, max(cells) + 1)]
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError("Некорректная книга XLSX.") from exc
