"""Offer unlocked Core journals after a crash. Never overwrite an original document."""
from contextlib import contextmanager, ExitStack
from datetime import datetime
import json
import re
from ..core.document_history import DocumentHistory
from uuid import uuid4

from ..component_store import atomic, file_lock


class Recovery:
    def __init__(self, profile):
        self.directory = profile.directory("cache", create=True)
        self.app_id = profile.app_id
        self.path = self.directory / f"draft-{uuid4().hex}.json"
        self._stack = ExitStack()
        self._stack.enter_context(file_lock(self.path.with_suffix(".lock")))
        self._last = None
        self._document = None

    def sync(self, session):
        doc = session.document
        self._document = doc
        if not session.dirty:
            self.path.unlink(missing_ok=True)
            doc.keep[0] = False
        elif self._last != (doc.directory, session._data) or not self.path.exists():
            header = {"app": self.app_id, "version": 2, "working": doc.directory.name,
                      "name": session.path.name if session.path else ""}
            atomic(self.path, json.dumps(header).encode())
            doc.keep[0] = True
            self._last = (doc.directory, session._data)

    def _directory(self, header):
        name = header["working"]
        if not re.fullmatch(r"working-[a-zA-Z0-9_-]+", name):
            raise ValueError("Invalid working copy.")
        directory = self.directory / name
        if directory.resolve() != directory or not directory.is_dir():
            raise ValueError("Missing or redirected working copy.")
        return directory

    @contextmanager
    def available(self):
        """Hold an abandoned draft's lease until the user accepts or declines it."""
        for path in self.directory.glob("draft-*.json"):
            lock = path.with_suffix(".lock")
            if path == self.path or path.is_symlink() or lock.is_symlink():
                continue
            with ExitStack() as stack:
                try:
                    stack.enter_context(file_lock(lock))
                    if not path.is_file():
                        continue
                    with path.open("rb") as file:
                        header = json.loads(file.readline(8192))
                    if header["app"] != self.app_id or header["version"] not in (1, 2):
                        continue
                    if header["version"] == 2:
                        self._directory(header)
                    stamp = datetime.fromtimestamp(path.stat().st_mtime)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                yield path, f"{header.get('name') or 'Новый проект'} · {stamp:%Y-%m-%d %H:%M}"
            if not path.exists():
                lock.unlink(missing_ok=True)
            return
        yield None, ""

    def restore(self, session, path):
        with path.open("rb") as file:
            header = json.loads(file.readline(8192))
            if header["version"] == 1:
                session._reset(json.load(file), historical=True)
            else:
                doc = DocumentHistory(session.profile, resume=self._directory(header))
                session._adopt(doc, historical=True)
        self.sync(session)
        path.unlink(missing_ok=True)

    def release(self):
        self._stack.close()
        if not self.path.exists():
            self.path.with_suffix(".lock").unlink(missing_ok=True)

    def close(self):
        if self._document:
            self._document.keep[0] = False
        try:
            self.path.unlink(missing_ok=True)
        finally:
            self.release()
