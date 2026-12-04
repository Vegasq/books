"""Two local OCR readings, with reading order and line coordinates retained."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
import os
import re
from statistics import mean
import subprocess

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from .common import BookError, TOOLS, digest, fingerprint, read_json, write_json
from .scans import scan_manifest


OCR_VERSION = 1
ALPHA = re.compile(r"[^\W\d_]", re.UNICODE)


def clean(text):
    text = re.sub(r"[\x00-\x1f\uFFFD]", "", text)
    text = re.sub(r"\s+([,.;:!?»])", r"\1", text)
    text = re.sub(r"([«(])\s+", r"\1", text)
    text = re.sub(r"(?<=[\u0400-\u04ff])['ʼ](?=[\u0400-\u04ff])", "’", text)
    return " ".join(text.split())


def content_score(line):
    return sum(c.isalpha() for c in line["text"]) * max(0, line["confidence"] - 35)


def tesseract_lines(tsv, width, height, *, trim_folios=True):
    grouped = defaultdict(list)
    for line in tsv.splitlines()[1:]:
        parts = line.split("\t", 11)
        if len(parts) != 12 or parts[0] != "5" or not parts[11].strip():
            continue
        x, y, w, h = map(int, parts[6:10])
        confidence = float(parts[10])
        grouped[tuple(parts[2:5])].append((x, y, x+w, y+h, confidence, parts[11].strip()))
    result = []
    for (block, paragraph, _), words in grouped.items():
        text = clean(" ".join(w[-1] for w in words))
        score = mean(w[4] for w in words)
        if not text or score < 26:
            continue
        x, y, r, b = min(w[0] for w in words), min(w[1] for w in words), max(w[2] for w in words), max(w[3] for w in words)
        coords = [x/width, y/height, r/width, b/height]
        if trim_folios and re.fullmatch(r"\d{1,4}", text) and (coords[1] < .07 or coords[3] > .9):
            continue
        if not ALPHA.search(text) and len(text) < 3:
            continue
        result.append({"box": coords, "text": text, "confidence": round(score, 2),
                       "paragraph": f"{block}.{paragraph}"})
    return result


def grayscale(image, flatten=False):
    gray = ImageOps.autocontrast(image.convert("L"), cutoff=.4)
    if not flatten:
        return gray
    source = np.asarray(gray,dtype=np.float32)
    background = np.asarray(gray.filter(ImageFilter.GaussianBlur(16)),dtype=np.float32)
    pixels = np.clip((source + 3) * 232 / (background + 3), 0, 255).astype("uint8")
    return ImageOps.autocontrast(Image.fromarray(pixels), cutoff=.6)


def tess(executable, tessdata, image, lang, dpi, mode, flatten, *, trim_folios=True):
    source = grayscale(image, flatten)
    stream = BytesIO()
    source.save(stream, format="PNG")
    command = [executable, "stdin", "stdout", "-l", lang, "--psm", str(mode),
               "--dpi", str(dpi)]
    if tessdata:
        command.extend(["--tessdata-dir", tessdata])
    command.append("tsv")
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    result = subprocess.run(command, input=stream.getvalue(), capture_output=True,
                            env=env, timeout=150)
    if result.returncode:
        raise BookError(f"Tesseract failed for {lang}. {result.stderr.decode('utf-8', 'replace').strip()}")
    return tesseract_lines(result.stdout.decode("utf-8", "replace"), *source.size, trim_folios=trim_folios)


def horizontal_overlap(a, b):
    width = min(a[2] - a[0], b[2] - b[0])
    return (min(a[2], b[2]) - max(a[0], b[0])) / max(.0001, width)


def same_row(a, b):
    a, b = a["box"], b["box"]
    y = abs((a[1] + a[3] - b[1] - b[3]) / 2)
    return y <= .010 and horizontal_overlap(a, b) >= .45


def choose(primary, alternate):
    # Keep Tesseract's reading order, which can represent separate columns.
    if sum(map(content_score, primary)) < .6 * sum(map(content_score, alternate)):
        primary, alternate = alternate, primary
    chosen = []
    for line in primary:
        rows = [other for other in alternate if same_row(line, other)]
        if len(rows) == 1:
            other = rows[0]
            if (len(other["text"]) >= .80 * len(line["text"]) and
                    other["confidence"] > line["confidence"] + 13):
                line = {**other, "paragraph": line["paragraph"]}
        chosen.append(line)
    return chosen


def load_paddle(job):
    try:
        import onnxruntime as ort
        from rapidocr import RapidOCR, OCRVersion, LangRec, ModelType
    except ImportError as exc:
        raise BookError("For PaddleOCR, install preservation/requirements-gpu.txt.") from exc
    paths = job.ocr.get("paddle_models", {})
    det = job.path(paths["detect"]) if "detect" in paths else TOOLS / "models/det.onnx"
    rec = job.path(paths["recognize"]) if "recognize" in paths else TOOLS / "models/rec.onnx"
    if not det.is_file() or not rec.is_file():
        raise BookError("Set ocr.paddle_models.detect and .recognize to local ONNX model files.")
    if hasattr(ort, "preload_dlls"):
        ort.preload_dlls(directory="")
    use_cuda = bool(job.ocr.get("cuda", True))
    if use_cuda and "CUDAExecutionProvider" not in ort.get_available_providers():
        raise BookError("PaddleOCR requested CUDA. Install onnxruntime-gpu or set ocr.cuda to false.")
    lang = job.ocr.get("paddle_language", "eslav")
    engine = RapidOCR(params={
        "Global.use_cls": False, "Global.log_level": "warning", "Global.max_side_len": 2600,
        "EngineConfig.onnxruntime.use_cuda": use_cuda, "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "Det.ocr_version": OCRVersion.PPOCRV5, "Det.model_type": ModelType.SERVER,
        "Det.model_path": str(det), "Det.limit_side_len": 1450,
        "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.lang_type": LangRec(lang),
        "Rec.model_type": ModelType.MOBILE, "Rec.model_path": str(rec),
    })
    return engine, [digest(det), digest(rec)]


def paddle_lines(engine, image, require_cuda):
    result = engine(np.array(image.convert("RGB")), use_cls=False)
    if require_cuda:
        for ocr in (engine.text_det, engine.text_rec):
            if "CUDAExecutionProvider" not in ocr.session.session.get_providers():
                raise BookError("PaddleOCR fell back to CPU. Check the CUDA runtime or set ocr.cuda to false.")
    if result.boxes is None:
        return []
    width, height = image.size
    entries = []
    for box, text, confidence in zip(result.boxes, result.txts, result.scores):
        x, y = zip(*box)
        confidence = float(confidence)
        if confidence < .45:
            continue
        entries.append({"text": clean(text), "confidence": round(confidence * 100, 2),
                        "box": [float(min(x)/width),float(min(y)/height),
                                float(max(x)/width),float(max(y)/height)]})
    # Align detection fragments into horizontal runs, leaving wide column gaps intact.
    rows = []
    for item in sorted(entries, key=lambda l: (l["box"][1]+l["box"][3], l["box"][0])):
        box = item["box"]
        y = (box[1]+box[3])/2
        line = min(rows, key=lambda row: abs(row[0]-y), default=None)
        if line is not None and abs(line[0]-y) <= .006:
            line[1].append(item)
        else:
            rows.append((y, [item]))
    assembled = []
    for _, pieces in rows:
        groups = []
        for item in sorted(pieces, key=lambda l:l["box"][0]):
            if not groups or item["box"][0]-groups[-1][-1]["box"][2] > .11:
                groups.append([])
            groups[-1].append(item)
        for group in groups:
            boxes = [v["box"] for v in group]
            assembled.append({"box": [boxes[0][0], min(v[1] for v in boxes),
                                       max(v[2] for v in boxes), max(v[3] for v in boxes)],
                              "text": clean(" ".join(v["text"] for v in group)),
                              "confidence": round(mean(v["confidence"] for v in group), 2)})
    return assembled


def recognized(job):
    scans, scan_folder = scan_manifest(job)
    file = job.work / "ocr.json"
    if not file.is_file():
        raise BookError("Run ocr before proofreading or packaging.")
    manifest = read_json(file)
    if manifest["scans"] != scans["key"]:
        raise BookError("The scan preparation changed. Run ocr again.")
    folder = job.work / "ocr" / manifest["key"]
    if any(not (folder / f'{p["page"]:04}.json').is_file() for p in scans["pages"]):
        raise BookError("OCR is incomplete. Run ocr again to resume.")
    return scans, scan_folder, manifest, folder


def tesseract_settings(job):
    executable = job.tool("tesseract", "tess/tesseract.exe")
    default_data = TOOLS / "tess" / "tessdata"
    tessdata = job.path(job.ocr["tessdata"]) if "tessdata" in job.ocr else (
        default_data if default_data.is_dir() else None)
    lang = job.ocr.get("tesseract_language", {"uk":"ukr", "ru":"rus", "pl":"pol", "de":"deu"}.get(job.language,"eng"))
    return executable, tessdata, lang


def recognize(job, workers):
    scans, scan_folder = scan_manifest(job)
    executable, tessdata, lang = tesseract_settings(job)
    language_hashes = {}
    languages = set(lang.split("+"))
    for item in job.ocr.get("page_languages", {}).values():
        languages.update(item.split("+"))
    if tessdata:
        for code in sorted(languages):
            file = tessdata / f"{code}.traineddata"
            if not file.is_file():
                raise BookError(f"Missing Tesseract language model: {file}")
            language_hashes[code] = digest(file)
    model_hashes = []
    engine = None
    if job.ocr.get("paddle"):
        engine, model_hashes = load_paddle(job)
    key = fingerprint({"version": OCR_VERSION,"scan":scans["key"], "settings":job.ocr,
                       "dpi":job.layout.get("dpi",300), "language":lang, "traineddata":language_hashes,
                       "executable":digest(executable), "models":model_hashes})
    folder = job.work / "ocr" / key
    dpi = int(job.layout.get("dpi", 300))
    pages = scans["pages"]
    input_pixels = int(job.ocr.get("input_max_pixels", 0))
    todo = [p for p in pages if not (folder / f'{p["page"]:04}.json').is_file()]

    def read_page(page):
        n = page["page"]
        mode = int(job.ocr.get("page_modes", {}).get(str(n), job.ocr.get("psm", 3)))
        language = job.ocr.get("page_languages", {}).get(str(n), lang)
        with Image.open(scan_folder / page["file"]) as image:
            if input_pixels:
                image.thumbnail((input_pixels, input_pixels), Image.Resampling.LANCZOS)
            first = tess(executable, tessdata, image, language, dpi, mode, False)
            second = tess(executable, tessdata, image, language, dpi, 6 if mode != 6 else 3, True)
        return page, first, second

    cached = len(pages) - len(todo)
    print(f"OCR on {len(todo)} pages, with {cached} cached", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(read_page,page) for page in todo]
        for i, future in enumerate(as_completed(futures), 1):
            page,first,second=future.result()
            sources = {"tesseract":first, "tesseract_alternate":second}
            if engine is not None:
                with Image.open(scan_folder / page["file"]) as image:
                    if input_pixels:
                        image.thumbnail((input_pixels, input_pixels), Image.Resampling.LANCZOS)
                    sources["paddle"]=paddle_lines(engine, image, bool(job.ocr.get("cuda", True)))
            write_json(folder / f'{page["page"]:04}.json',
                       {"page":page["page"],"lines":choose(first, second),"sources":sources})
            if i % 10 == 0 or i == len(todo):
                print(f"OCR {i}/{len(todo)}", flush=True)
    manifest = {"key":key, "scans":scans["key"], "engines": [
        "Tesseract", *(["PaddleOCR CUDA" if job.ocr.get("cuda", True) else "PaddleOCR CPU"] if engine is not None else [])],
        "pages":len(pages), "processed":len(todo)}
    write_json(job.work / "ocr.json", manifest)
    return manifest
