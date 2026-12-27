"""GitHub desktop_plugins feeds. Sources are explicit and updates stay with their publisher."""
from concurrent.futures import ThreadPoolExecutor
from . import shared_packages
from dataclasses import replace, asdict
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from zipfile import ZipFile, BadZipFile
from ..component_store import atomic, file_lock
from ..component_version import version_key
from .online_catalog import _open_https, _require_online, _release, _unique_pairs
from .package_store import stage_verified_stream

LIMIT = 32 << 20


def catalog_url(value):
    match = re.fullmatch(r"https://(?:github\.com/([\w-]+/[\w.-]+)(?:/tree/main(?:/desktop_plugins)?)?"
                         r"|raw\.githubusercontent\.com/([\w-]+/[\w.-]+)/main/desktop_plugins/catalog\.json)",
                         value.strip().rstrip("/"),re.ASCII)
    if not match:
        raise ValueError("Expected https://github.com/owner/repository")
    repo = (match[1] or match[2]).removesuffix(".git")
    if repo.split("/")[1] in ("",".",".."):
        raise ValueError("Invalid repository.")
    return "https://raw.githubusercontent.com/"+repo+"/main/desktop_plugins/catalog.json"


def repository(url):
    return "https://github.com/"+"/".join(url.split("/")[3:5])


def online():
    _require_online()
    if os.environ.get("XRD_FINDER_OFFLINE","").lower() in ("1","true","yes","on"):
        raise OSError("Offline mode.")


def fetch(url, limit):
    online()
    with _open_https(url) as stream:
        if stream.geturl() != url:
            raise ValueError("Unexpected repository redirect.")
        data = stream.read(limit+1)
    if len(data)>limit:
        raise ValueError("Repository response too large.")
    return data


class GitHubCatalog:
    def __init__(self, profile, config, version):
        self.root = profile.directory("components")/"github"
        self.path = self.root/"repositories.json"
        self.primary = catalog_url(config.repository)
        self.version = version
        self.desktop = dict(config.desktop)
        self.base = dict(self.desktop)
        self.errors = []
        self.bundled = {}
        self.checked = ()

    def normalize(self, lines):
        sources = {}
        for line in lines:
            if line.strip():
                url = catalog_url(line)
                if url.lower()!=self.primary.lower():
                    sources[url.lower()] = url
        if len(sources)>8:
            raise ValueError("Maximum 8 repositories.")
        return list(sources.values())

    def sources(self):
        return [self.primary]+(self.normalize(json.loads(self.path.read_bytes())) if self.path.exists() else [])

    def save(self, lines):
        urls = self.normalize(lines.splitlines())
        atomic(self.path,json.dumps(urls).encode())
        self.checked = ()
        self.errors = []
        self.bundled = {}

    def parse(self, raw, source):
        data = json.loads(raw,object_pairs_hook=_unique_pairs)
        if not isinstance(data,dict) or data.get("schema")!=1 or data.get("catalog")!=source:
            raise ValueError("Invalid plugin catalog.")
        rows = data.get("releases")
        if not isinstance(rows,list) or len(rows)>256:
            raise ValueError("Invalid release list.")
        entries, bundled, seen = [], {}, set()
        for row in rows:
            if not isinstance(row,dict) or row.get("catalog")!=source:
                raise ValueError("Incorrect release origin.")
            key = row["id"]
            if not isinstance(key,str) or key in seen or key in ("core","shell","xrd"):
                raise ValueError("Reserved or duplicate plugin ID.")
            seen.add(key)
            folder = key
            if key in self.desktop:
                if source!=self.primary:
                    raise ValueError("Reserved desktop plugin ID.")
                folder = key.split(".")[-1]
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",folder):
                raise ValueError("Invalid plugin ID or version.")
            if key in self.desktop and row.get("bundled") is True:
                version_key(row["version"])
            elif not re.fullmatch(r"\d{1,6}\.\d{1,6}\.\d{1,6}",row["version"],re.ASCII):
                raise ValueError("Invalid plugin ID or version.")
            if row.get("host")!=self.version and ("host" in row or key in self.desktop):
                continue
            if key in self.desktop and row.get("bundled") is True:
                bundled[key] = row["version"]
                continue
            expected = source.rsplit("/",1)[0]+"/"+folder+"/plugin.zip"
            if row["url"] != expected or row["size"]>LIMIT:
                raise ValueError("Invalid plugin source or size.")
            item = _release(dict(id=folder,**{k:row[k] for k in ("name","version","url","size","sha256")}))
            entries.append(replace(item,id=key,source=source))
        return entries,bundled

    def check(self, installed):
        self.checked = ()
        self.bundled = {}
        self.errors = []
        online()
        found = {}
        with ThreadPoolExecutor(max_workers=9) as pool:
            jobs = {url:pool.submit(fetch,url,512*1024) for url in self.sources()}
            for source, job in jobs.items():
                try:
                    items, bundled = self.parse(job.result(),source)
                except (ValueError,OSError,KeyError,TypeError,RecursionError) as exc:
                    cause = getattr(exc,"__cause__",None)
                    note = "No catalog published yet." if getattr(cause,"code",None)==404 else str(exc)
                    self.errors.append(repository(source)+" · "+note)
                    continue
                self.bundled.update(bundled)
                for item in items:
                    row = installed.get(item.id)
                    if row and (row.get("origin") or self.primary)!=source:
                        continue
                    found.setdefault(item.id,item)
        self.checked = tuple(found.values())
        return self.checked

    def download(self, item, path):
        if item not in self.checked or item.source not in self.sources():
            raise ValueError("Check repositories again.")
        data = fetch(item.url,item.size)
        if len(data)!=item.size or sha256(data).hexdigest()!=item.sha256:
            raise ValueError("Unexpected plugin size or checksum.")
        stage_verified_stream(BytesIO(data),path,size=item.size,digest=item.sha256)
        return path

    def folder(self, key):
        if key not in self.desktop:
            raise ValueError("Unknown desktop component.")
        return self.root/self.version/key

    def pins(self, key):
        path = self.folder(key)/"active.json"
        return json.loads(path.read_bytes()) if path.is_file() else {}

    def validate(self, key, pin):
        if not re.fullmatch("[0-9a-f]{64}",pin["sha256"]) or pin["source"]!=self.primary:
            raise ValueError("Invalid desktop release.")
        local = self.folder(key)/(pin["sha256"]+".zip")
        path = shared_packages.archive(local, pin["sha256"])
        data = path.read_bytes()
        if len(data)!=pin["size"] or len(data)>LIMIT or sha256(data).hexdigest()!=pin["sha256"]:
            raise ValueError("Damaged desktop release.")
        with ZipFile(BytesIO(data)) as archive:
            names = set(archive.namelist())
            if (len(names)!=len(archive.infolist()) or len(names)>1024 or
                    sum(m.file_size for m in archive.infolist())>64<<20):
                raise ValueError("Invalid desktop package.")
            manifest = json.loads(archive.read("plugin.json"),object_pairs_hook=_unique_pairs)
            slot = "ui.language" if key.endswith(".ru") else "ui.frontend"
            if manifest!=dict(id=key,host=self.version,slot=slot,api=1):
                raise ValueError("Incompatible desktop package.")
            meta = json.loads(archive.read("update.json"),object_pairs_hook=_unique_pairs)
            if (meta["id"],meta["version"],meta["catalog"])!=(key,pin["version"],self.primary):
                raise ValueError("Incorrect desktop release.")
            files = names-{"plugin.json","update.json"}
            if slot=="ui.language":
                if files!={"messages.json"}:
                    raise ValueError("Unexpected language package.")
                messages = json.loads(archive.read("messages.json"),object_pairs_hook=_unique_pairs)
                if not isinstance(messages,dict) or not messages or not all(isinstance(s,str) for s in messages.values()):
                    raise ValueError("Invalid translations.")
                return messages
            if "ui/qt.py" not in files:
                raise ValueError("Missing Qt client.")
            for name in files:
                if not re.fullmatch(r"ui/(?:qt_export/)?[a-zA-Z0-9_]+\.py",name) or name.startswith("ui/tk"):
                    raise ValueError("Unexpected Qt module.")
                compile(archive.read(name),name,"exec")
            return str(path)+"/ui"

    def active(self,key):
        try:
            pin = self.pins(key).get("current")
            if pin and version_key(pin["version"])>version_key(self.base[key]):
                return pin["version"],self.validate(key,pin)
        except (OSError,ValueError,TypeError,KeyError,BadZipFile,SyntaxError,RuntimeError,AttributeError) as exc:
            self.errors.append(f"{key} · {exc}")
        return self.base[key],None

    def change(self,key,item=None,path=None):
        folder = self.folder(key)
        folder.mkdir(parents=True,exist_ok=True)
        with file_lock(folder/"change.lock"):
            pins = self.pins(key)
            if item:
                if item.id!=key or item.source!=self.primary or version_key(item.version)<=version_key(self.active(key)[0]):
                    raise ValueError("Not a newer official release.")
                local = folder/(item.sha256+".zip")
                if shared_packages.archive(local, item.sha256, source=path) == local:
                    atomic(local, Path(path).read_bytes())
                current = asdict(item)
                self.validate(key,current)
                data = dict(current=current,previous=pins.get("current"))
            else:
                previous = pins.get("previous")
                if previous:
                    self.validate(key,previous)
                data = dict(current=previous)
            atomic(folder/"active.json",json.dumps(data).encode())
