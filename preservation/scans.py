"""Render a book's sources and record page order and geometry."""

from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import shutil
import subprocess

from PIL import Image, ImageDraw

from .common import BookError, atomic_file, digest, fingerprint, read_json, write_json


SCAN_VERSION = 1


def crop(image, values):
    try:
        left, top, right, bottom = map(float, values)
    except (TypeError, ValueError) as exc:
        raise BookError("A crop must contain left, top, right, bottom as fractions.") from exc
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise BookError(f"Crop bounds must be ordered and between 0 and 1: {values}")
    width, height = image.size
    return image.crop(tuple(round(x * dim) for x, dim in
                            zip((left, top, right, bottom), (width, height, width, height))))


class Source:
    def __init__(self, path, checksum, work, job, stack):
        self.path = path
        self.document = None
        if path.suffix.lower() == ".pdf":
            import pymupdf
            self.document = stack.enter_context(pymupdf.open(path))
            if self.document.needs_pass:
                raise BookError(f"An unlocked copy of the PDF is required: {path}")
            if self.document.is_repaired and not job.layout.get("allow_repaired_pdf"):
                raise BookError(f"The PDF needed repair. Verify a complete copy before processing: {path}")
            self.count = len(self.document)
        elif path.suffix.lower() in {".djvu", ".djv"}:
            self.ddjvu = job.tool("ddjvu", "djvu/ddjvu.exe")
            djvused = job.tool("djvused", "djvu/djvused.exe")
            # Some Windows builds of DjVuLibre do not accept Cyrillic paths.
            self.cache = work / "sources"
            self.local = self.cache / (checksum + ".djvu")
            if not self.local.is_file():
                with atomic_file(self.local) as file:
                    shutil.copyfile(path, file)
            try:
                self.count = int(self.command([djvused, "-e", "n", self.local.name]).strip())
            except ValueError as exc:
                raise BookError(f"DjVu page count could not be read: {path}") from exc
        else:
            raise BookError(f"Expected PDF or DjVu: {path}")
        if self.count < 1:
            raise BookError(f"The source contains no readable pages: {path}")

    def command(self, args):
        result = subprocess.run(args, cwd=self.cache, capture_output=True, timeout=120)
        if result.returncode:
            raise BookError(result.stderr.decode("utf-8", "replace").strip() or
                            f"DjVuLibre returned exit code {result.returncode} for {self.path}")
        return result.stdout

    def render(self, number, dpi):
        if not 1 <= number <= self.count:
            raise BookError(f"Page {number} falls outside {self.path.name} ({self.count} pages).")
        if self.document is not None:
            import pymupdf
            pix = self.document[number - 1].get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        data = self.command([self.ddjvu, "-format=ppm", f"-page={number}", self.local.name, "-"])
        with Image.open(BytesIO(data)) as image:
            return image.convert("RGB")


def contacts(folder, pages):
    for i in range(0, len(pages), 42):
        batch = pages[i:i + 42]
        name = folder / f"contact-{i // 42 + 1:03}.jpg"
        if name.is_file():
            continue
        sheet = Image.new("RGB", (7 * 144, ((len(batch) + 6) // 7) * 224), "#e5e1d9")
        draw = ImageDraw.Draw(sheet)
        for j, page in enumerate(batch):
            with Image.open(folder / page["file"]) as image:
                image.thumbnail((138, 197))
                x, y = (j % 7) * 144, (j // 7) * 224
                sheet.paste(image, (x + (144 - image.width) // 2, y))
                draw.text((x + 5, y + 200), f'{page["page"]}  |  scan {page["scan"]}', fill="black")
        with atomic_file(name) as file:
            sheet.save(file, quality=88)


def scan_manifest(job):
    file = job.work / "scans.json"
    if not file.is_file():
        raise BookError("Run prepare before OCR or packaging.")
    data = read_json(file)
    directory = job.work / "scans" / data["key"]
    if any(not (directory / page["file"]).is_file() for page in data["pages"]):
        raise BookError("Some prepared page images are missing. Run prepare again.")
    return data, directory


def prepare(job):
    configured = job.settings.get("source")
    if not configured:
        raise BookError("Set source to a PDF or DjVu in book.json.")
    primary = job.path(configured)
    overrides = job.layout.get("source_pages", {})
    alternatives = {int(n): (job.path(entry["source"]), int(entry["page"]))
                    for n, entry in overrides.items()}
    hashes = {}
    original_state = {}
    for path in dict.fromkeys([primary, *(p for p, _ in alternatives.values())]):
        if not path.is_file():
            raise BookError(f"Source not found: {path}")
        stat = path.stat()
        original_state[path] = (stat.st_size,stat.st_mtime_ns)
        hashes[path] = digest(path)
    settings = {name: job.layout.get(name) for name in (
        "dpi", "rotations", "crops", "split_spreads", "source_pages", "allow_repaired_pdf"
    )}
    key = fingerprint({"version": SCAN_VERSION, "sources": {str(p): h for p, h in hashes.items()},
                       "settings": settings})
    manifest_file = job.work / "scans.json"
    folder = job.work / "scans" / key
    if manifest_file.is_file():
        manifest = read_json(manifest_file)
        if manifest["key"] == key and all((folder / p["file"]).is_file() for p in manifest["pages"]):
            contacts(folder, manifest["pages"])
            print(f"Prepared {len(manifest['pages'])} cached pages. Contact sheets in {folder}", flush=True)
            return manifest
    dpi = int(settings["dpi"] or 300)
    if not 100 <= dpi <= 600:
        raise BookError("layout.dpi must be between 100 and 600.")
    rotations = settings["rotations"] or {}
    crops = settings["crops"] or {}
    split = settings["split_spreads"] or []
    if not isinstance(split, (list, bool)):
        raise BookError("layout.split_spreads is true for all landscape pages, or a list of scan numbers.")
    entries = []
    with ExitStack() as stack:
        sources = {path: Source(path, checksum, job.work, job, stack)
                   for path, checksum in hashes.items()}
        count = sources[primary].count
        if any(not 1 <= n <= count for n in alternatives):
            raise BookError(f"layout.source_pages must refer to scan numbers from 1 to {count}.")
        for scan in range(1, count + 1):
            checkpoint=folder/"source-pages"/f"{scan:04}.json"
            if checkpoint.is_file():
                stored=read_json(checkpoint)
                if stored[0]["page"]==len(entries)+1 and all((folder / p["file"]).is_file() for p in stored):
                    entries.extend(stored)
                    continue
            scan_start=len(entries)
            path, number = alternatives.get(scan, (primary, scan))
            image = sources[path].render(number, dpi)
            turn = int(rotations.get(str(scan), 0))
            if turn % 90:
                raise BookError(f"Scan {scan} rotation must be a multiple of 90 degrees.")
            if turn:
                image = image.rotate(turn, expand=True)
            if str(scan) in crops:
                image = crop(image, crops[str(scan)])
            should_split = image.width > image.height if split is True else scan in split
            for side in ("left", "right") if should_split else ("whole",):
                current = image
                if side != "whole":
                    half = image.width // 2
                    current = image.crop((0 if side == "left" else half, 0,
                                          half if side == "left" else image.width, image.height))
                n = len(entries) + 1
                filename = f"{n:04}.png"
                with atomic_file(folder / filename) as file:
                    current.save(file, compress_level=2)
                entries.append({"page": n, "scan": scan, "source": str(path), "source_page": number,
                                "side": side, "width": current.width, "height": current.height,
                                "file": filename})
            write_json(checkpoint,entries[scan_start:])
    for path, old in original_state.items():
        stat=path.stat()
        if old!=(stat.st_size,stat.st_mtime_ns):
            raise BookError(f"The source changed during preparation: {path}")
    result = {"key": key, "pages": entries, "source_hashes": {str(p): h for p, h in hashes.items()}}
    write_json(manifest_file, result)
    contacts(folder, entries)
    print(f"Prepared {len(entries)} pages. Contact sheets in {folder}", flush=True)
    return result
