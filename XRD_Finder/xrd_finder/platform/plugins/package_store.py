"""Review an offline package without extracting or importing Python code."""
from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import BadZipFile, ZipFile

from . import API_VERSION
from ..core.release_identity import ReleaseIdentity
from ..runtime_compat import plugin_constraints


@dataclass(frozen=True)
class PackagePreview:
    release: ReleaseIdentity
    manifest: dict


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate manifest or state key: {key}")
        result[key] = value
    return result


def inspect_package(path: Path, *, expected_sha256=None) -> PackagePreview:
    """Check integrity and structure. The caller separately determines publisher trust."""
    with Path(path).open("rb") as handle:
        before = os.fstat(handle.fileno())
        if before.st_size > 256 << 20:
            raise ValueError("Oversized plugin archive.")
        digest = file_digest(handle, "sha256").hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError("The plugin file changed after it was reviewed.")
        handle.seek(0)
        try:
            with ZipFile(handle) as archive:
                infos = archive.infolist()
                names = [entry.filename for entry in infos]
                if (len(infos) > 1025 or sum(i.file_size for i in infos) > 256 << 20
                        or len({name.casefold() for name in names}) != len(names)
                        or "plugin.json" not in names or archive.getinfo("plugin.json").file_size > 1 << 20
                        or any(entry.orig_filename != entry.filename or entry.flag_bits & 1
                               or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) for entry in infos)):
                    raise ValueError("Invalid plugin archive members.")
                raw = json.loads(archive.read("plugin.json"), object_pairs_hook=_unique_pairs)
                if (not isinstance(raw, dict) or type(raw.get("api_version")) is not int
                        or raw["api_version"] != API_VERSION):
                    raise ValueError("Unsupported plugin API.")
                release = ReleaseIdentity(raw.get("id"), raw.get("version"), digest)
                plugin_constraints(raw)
                files = raw.get("files")
                if not isinstance(files, dict) or not files or set(names) != {"plugin.json", *files}:
                    raise ValueError("Plugin archive does not match its manifest.")
                for name, expected in files.items():
                    member = PurePosixPath(name)
                    if (not name.startswith("payload/") or str(member) != name or ".." in member.parts
                            or chr(92) in name or ":" in name or not name.isprintable()
                            or not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected)):
                        raise ValueError("Invalid plugin file declaration.")
                    with archive.open(name) as source:
                        if file_digest(source, "sha256").hexdigest() != expected:
                            raise ValueError(f"Plugin checksum failed: {name}")
        except (BadZipFile, NotImplementedError, RuntimeError) as exc:
            raise ValueError("Could not read the plugin archive.") from exc
        after = os.fstat(handle.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("The plugin file changed during verification.")
        return PackagePreview(release, raw)


from tempfile import TemporaryDirectory


def stage_verified_stream(source, target: Path, *, size: int, digest: str) -> None:
    """Stream into a private staging tree. Core verifies the exact bytes before publication."""
    from xrd_finder.platform.core.scientific_core_runtime import require_scientific_core

    require_scientific_core()
    from scientific_core import ContentFingerprint
    from scientific_core.transport import DataRef, FileResolver

    expected = DataRef(ContentFingerprint("raw-bytes-v1", digest), size)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Use a private, disposable resolver per transfer. Move the verified blob
    # on the same filesystem instead of reading it back into a bytes object.
    with TemporaryDirectory(dir=target.parent, prefix=".transfer-") as directory:
        resolver = FileResolver(directory)
        ref = resolver.put(source, expected)
        (resolver.directory / ref.fingerprint.sha256).replace(target)


