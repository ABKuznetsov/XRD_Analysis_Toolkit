"""Build a local plugin from its explicit source list."""
import hashlib
import json
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile


def pack(root, destination):
    root = Path(root)
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    payload = {}
    for name in manifest.pop("sources"):
        member = PurePosixPath(name)
        if not name.startswith("payload/") or str(member) != name or ".." in member.parts or "\\" in name:
            raise ValueError(f"Недопустимый путь {name}")
        parts = [root / Path(*member.parts[:i]) for i in range(1, len(member.parts) + 1)]
        if any(part.is_symlink() for part in parts) or name in payload:
            raise ValueError(f"Ссылка или повтор {name}")
        payload[name] = (root / name).read_bytes()
    manifest["files"] = {name: hashlib.sha256(body).hexdigest() for name, body in payload.items()}
    with ZipFile(destination, "x", ZIP_DEFLATED) as archive:
        archive.writestr("plugin.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        for name, body in payload.items():
            archive.writestr(name, body)

if __name__ == "__main__":
    import sys
    pack(*sys.argv[1:])
