"""Job settings and small helpers shared by the processing stages."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile


ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".preservation-tools"


class BookError(Exception):
    """A processing error the user can fix in the job or tool configuration."""


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


@contextmanager
def atomic_file(destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=f".{destination.stem}-",
                                         suffix=destination.suffix)
    os.close(descriptor)
    staging = Path(name)
    try:
        yield staging
        staging.replace(destination)
    finally:
        staging.unlink(missing_ok=True)


def write_json(destination, value):
    with atomic_file(destination) as file:
        file.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def digest(file):
    sha = hashlib.sha256()
    with Path(file).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


class Job:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.settings_file = self.folder / "book.json"
        if not self.settings_file.is_file():
            raise BookError(f"Book settings are missing at {self.settings_file}. Start with init.")
        self.settings = read_json(self.settings_file)
        if not isinstance(self.settings.get("title"), str) or not self.settings["title"].strip():
            raise BookError("Set a title in book.json.")
        self.work = self.folder / "work"
        self.output = self.folder / "output"
        self.layout = self.settings.get("layout", {})
        self.ocr = self.settings.get("ocr", {})
        self.language = self.settings.get("language", "uk")

    def path(self, value):
        p = Path(value)
        return p if p.is_absolute() else (self.folder / p).resolve()

    def tool(self, name, packaged=None, required=True, search_path=True):
        configured = self.settings.get("tools", {}).get(name)
        if configured:
            value = self.path(configured)
            if not value.is_file():
                raise BookError(f"Configured {name} was not found at {value}")
            return value
        if packaged:
            candidate = TOOLS / packaged
            if candidate.is_file():
                return candidate
        if search_path:
            executable = shutil.which(name)
            if executable:
                return Path(executable)
        if required:
            raise BookError(f"Tool {name} was not found. Set tools.{name} in book.json.")
        return None

    def page_label(self, page):
        return str(self.layout.get("labels", {}).get(str(page), page))

    def page_set(self, name):
        return {int(page) for page in self.layout.get(name, [])}
