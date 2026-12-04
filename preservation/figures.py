"""Detect illustration crops and recover OCR below figures."""

from html import escape
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .common import BookError, atomic_file, fingerprint, read_json, write_json
from .ocr import horizontal_overlap, tess, tesseract_settings
from .scans import crop, scan_manifest


def components(mask):
    cells = set(zip(*np.nonzero(mask)))
    while cells:
        start = cells.pop()
        pending = [start]
        group = [start]
        while pending:
            y, x = pending.pop()
            for neighbor in ((y-1, x), (y+1, x), (y, x-1), (y, x+1)):
                if neighbor in cells:
                    cells.remove(neighbor)
                    pending.append(neighbor)
                    group.append(neighbor)
        yield group


def snap_edge(profile, position, cell, direction, radius_cells=2.6):
    # Look for the paper-to-print transition near the coarse tile boundary.
    span = max(2, cell // 2)
    radius = round(radius_cells * cell)
    candidates = range(max(span, position-radius), min(len(profile)-span, position+radius)+1)
    if not candidates:
        return position
    def strength(i):
        left = profile[i-span:i].mean()
        right = profile[i:i+span].mean()
        return (left-right)*direction - 0.12*abs(i-position)
    best = max(candidates, key=strength)
    return best if strength(best) > 9 else position


def detect(image):
    gray = image.convert("L")
    gray.thumbnail((720, 1280))
    width, height = gray.size
    data = np.asarray(gray)
    cell = max(6, round(width/60))
    cols, rows = width//cell, height//cell
    if min(rows, cols) < 16:
        return []
    interior = data[height//8:-height//8, width//8:-width//8:3]
    cutoff = np.percentile(interior, 75)-32
    dark = (data[:rows*cell, :cols*cell] < cutoff).reshape(rows, cell, cols, cell)
    core = dark.mean(axis=(1, 3)) >= .48
    core[:round(rows*.07)] = core[-round(rows*.08):] = False
    core[:, :round(cols*.065)] = core[:, -round(cols*.065):] = False
    closed = Image.fromarray(core.astype("uint8")*255).filter(ImageFilter.MaxFilter(3))
    closed = closed.filter(ImageFilter.MinFilter(3))
    boxes = []
    for component in components(np.asarray(closed)):
        yy, xx = zip(*component)
        l, t, r, b = min(xx), min(yy), max(xx)+1, max(yy)+1
        if r-l < cols*.14 or b-t < rows*.06 or core[t:b, l:r].mean() < .36:
            continue
        l, t, r, b = (int(v*cell) for v in (l, t, r, b))
        inset_x, inset_y = round((r-l)*.18), round((b-t)*.18)
        across = data[t+inset_y:b-inset_y, :].mean(axis=0)
        down = data[:, l+inset_x:r-inset_x].mean(axis=1)
        bounds = (snap_edge(across, l, cell, 1)-1, snap_edge(down, t, cell, 1)-1,
                  snap_edge(across, r, cell, -1)+1, snap_edge(down, b, cell, -1, radius_cells=4)+1)
        x0, y0, x1, y1 = bounds
        if x1-x0 >= width*.10 and y1-y0 >= height*.05:
            boxes.append([round(min(1, max(0, v/s)), 4)
                          for v, s in zip(bounds, (width, height, width, height))])
    return sorted(boxes, key=lambda box: (box[1], box[0]))


def page_exclusions(job):
    return ({int(job.layout.get("cover", 1))} | job.page_set("omit") |
            job.page_set("plates") | job.page_set("documents"))


def text_inside(box, readings):
    for lines in readings:
        rows = []
        for line in lines:
            if not in_box(line, box) or line["confidence"] < 60:
                continue
            if sum(c.isalpha() for c in line["text"]) < 12:
                continue
            y = (line["box"][1]+line["box"][3])/2
            if all(abs(y-other) > .009 for other in rows):
                rows.append(y)
                if len(rows) >= 2:
                    return True
    return False


def caption_below(box, lines, limit):
    l, _, r, bottom = box
    nearby = sorted((line for line in lines if line["confidence"] >= 55 and
                     bottom < (line["box"][1]+line["box"][3])/2 < limit and
                     horizontal_overlap(box, line["box"]) >= .55 and
                     sum(c.isalpha() for c in line["text"]) >= 5),
                    key=lambda line: line["box"][1])
    if not nearby or nearby[0]["box"][1] > bottom+.045:
        return None
    first = nearby[0]["box"]
    row = [line for line in nearby if min(first[3], line["box"][3])-max(first[1], line["box"][1])
           >= .5*min(first[3]-first[1], line["box"][3]-line["box"][1])]
    tail = max(line["box"][3] for line in row)
    following = next((line["box"][1] for line in nearby if line not in row), limit)
    # A photo credit or a short, centered line set apart from the following prose.
    credit = any(re.search(r"\b(?:фот(?:о)?|photo|foto)[. :]", line["text"], re.IGNORECASE)
                 for line in row)
    centered = abs((first[0]+first[2]-l-r)/2) <= .04
    isolated = following-tail >= .021 and first[2]-first[0] <= .75*(r-l)
    if not (credit or (centered and isolated)):
        return None
    top = max(bottom+.002, first[1]-.004)
    end = min(following, tail+.004)
    if end-top < .01:
        return None
    return [round(v, 4) for v in (max(.02, l-.05), top, min(.98, r+.05), end)]


def illustrations_for(job, scans, folder, ocr, ocr_folder):
    manual = job.layout.get("illustrations", {})
    if not job.layout.get("auto_figures", True):
        return manual
    excluded = page_exclusions(job) | {int(page) for page in manual}
    key = fingerprint({"scans": scans["key"], "ocr": ocr["key"],
                       "exclude": sorted(excluded), "algorithm": 2})
    cache = job.work/"figures.json"
    saved = read_json(cache) if cache.is_file() else {}
    if saved.get("key") == key:
        return {**saved["pages"], **manual}
    auto = {}
    for page in scans["pages"]:
        number = page["page"]
        if number in excluded:
            continue
        with Image.open(folder/page["file"]) as source:
            boxes = detect(source)
        if not boxes:
            continue
        data = read_json(ocr_folder/f"{number:04}.json")
        readings = [data["lines"], *data["sources"].values()]
        boxes = [box for box in boxes if not text_inside(box, readings)]
        figures = []
        for index, box in enumerate(boxes):
            limit = boxes[index+1][1] if index+1 < len(boxes) else .93
            figure = {"box": box, "ocr_below": True}
            caption = caption_below(box, data["lines"], limit)
            if caption:
                figure["caption_box"] = caption
            figures.append(figure)
        if figures:
            auto[str(number)] = figures
    write_json(cache, {"key": key, "ocr": ocr["key"], "pages": auto})
    print(f"Detected {sum(map(len, auto.values()))} illustrations on {len(auto)} pages automatically.",
          flush=True)
    return {**auto, **manual}


def review(job, accept):
    scans, folder = scan_manifest(job)
    excluded = page_exclusions(job)
    directory = job.work / "figure-review"
    if accept:
        saved = directory/"crops.json"
        if not saved.is_file():
            raise BookError("Run figures to preview the proposed crops before accepting them.")
        preview = read_json(saved)
        if preview["scans"] != scans["key"]:
            raise BookError("The prepared scans changed. Run figures to preview the new crops.")
        candidates = preview["pages"]
        missing = sorted(set(accept) - {int(n) for n in candidates})
        if missing:
            raise BookError("No crop proposals for logical pages " + ", ".join(map(str, missing)))
        settings = job.settings.setdefault("layout", {}).setdefault("illustrations", {})
        settings.update((str(n), candidates[str(n)]) for n in accept)
        write_json(job.settings_file, job.settings)
        print(f"Saved proposed crops for {len(set(accept))} pages to {job.settings_file}", flush=True)
        return
    candidates = {}
    entries = []
    for page in scans["pages"]:
        number = page["page"]
        if number in excluded:
            continue
        with Image.open(folder/page["file"]) as source:
            boxes = detect(source)
            if not boxes:
                continue
            candidates[str(number)] = [{"box": box, "ocr_below": True} for box in boxes]
            thumbnail = source.convert("RGB")
            thumbnail.thumbnail((520, 680))
        draw = ImageDraw.Draw(thumbnail)
        width, height = thumbnail.size
        for i, (l, t, r, b) in enumerate(boxes, 1):
            xy = round(l*width), round(t*height), round(r*width), round(b*height)
            draw.rectangle(xy, outline="#c5221f", width=3)
            draw.text((xy[0]+5, xy[1]+5), str(i), fill="white", stroke_width=2, stroke_fill="#721c15")
        name = f"{number:04}.jpg"
        with atomic_file(directory/name) as staging:
            thumbnail.save(staging, quality=90)
        label = escape(job.page_label(number))
        entries.append(f'<section><h2>Page {number} ({label})</h2><img src="{name}" '
                       f'alt="Page {number} with proposed crop boxes"><p>{len(boxes)} proposed crops</p></section>')
    report = directory/"index.html"
    write_json(directory/"crops.json", {"scans": scans["key"], "pages": candidates})
    with atomic_file(report) as staging:
        staging.write_text(
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>Illustration review</title>'
            '<style>body{font:1rem system-ui;margin:2rem} main{display:flex;flex-wrap:wrap;gap:1.4em}'
            'section{width:min(25rem,100%)} img{width:100%;height:auto}</style>'
            '<h1>Illustration review</h1><p>Check the outlined crops against the scan and confirm their page '
            'numbers with the figures command. Boxes may identify ornamental type or document reproductions.</p>'
            '<main>'+("\n".join(entries) or "<p>No illustration crops were proposed.</p>")+"</main></html>",
            encoding="utf-8")
    count = sum(map(len, candidates.values()))
    print(f"{count} proposed crops on {len(candidates)} pages. Review {report}", flush=True)


def in_box(line, box):
    a, b, c, d = line["box"]
    l, t, r, bottom = box
    return l <= (a+c)/2 <= r and t <= (b+d)/2 <= bottom


def read_region(source, bounds, executable, tessdata, language, dpi, mode):
    scan = crop(source, bounds)
    l, t, r, b = bounds
    lines = tess(executable, tessdata, scan, language, dpi, mode, True, trim_folios=False)
    for line in lines:
        x, y, x2, y2 = line["box"]
        line["box"] = [l+x*(r-l), t+y*(b-t), l+x2*(r-l), t+y2*(b-t)]
    return lines


def recover_text(job, scans, folder, ocr_key, settings):
    pages = {int(n): sorted(regions, key=lambda r: r["box"][1]) for n, regions in settings.items()
             if any(r.get("ocr_below") or (r.get("caption_box") and not r.get("caption")) for r in regions)}
    if not pages:
        return {}
    lookup = {page["page"]: page for page in scans["pages"]}
    if not pages.keys() <= lookup.keys():
        raise BookError("Illustrations must use logical page numbers from the contact sheets.")
    executable, tessdata, lang = tesseract_settings(job)
    dpi = int(job.layout.get("dpi", 300))
    key = fingerprint({"ocr": ocr_key, "regions": pages, "version": 3})
    cache = job.work/"figure-ocr"/f"{key}.json"
    if cache.is_file():
        return read_json(cache)
    result = {}
    for page, regions in pages.items():
        proposed = []
        captions = {}
        language = job.ocr.get("page_languages", {}).get(str(page), lang)
        with Image.open(folder/lookup[page]["file"]) as scan:
            for i, region in enumerate(regions):
                cap = region.get("caption_box")
                if cap and not region.get("caption"):
                    text = read_region(scan, cap, executable, tessdata, language, dpi, 6)
                    captions[str(i)] = " ".join(line["text"] for line in text if line["confidence"] >= 45)
                if region.get("ocr_below"):
                    caption_done = region.get("caption") or captions.get(str(i))
                    top = max(region["box"][3], cap[3] if cap and caption_done else 0)
                    bottom = min(.94, regions[i+1]["box"][1]) if i+1 < len(regions) else .94
                    if bottom-top >= .025:
                        text = read_region(scan, (.04, top, .96, bottom), executable, tessdata,
                                           language, dpi, 3)
                        if not text:
                            text = read_region(scan, (.04, top, .96, bottom), executable, tessdata,
                                               language, dpi, 6)
                        proposed.extend({**line, "paragraph": f'figure-{i}.{line["paragraph"]}'}
                                        for line in text if line["confidence"] >= 70
                                        and re.search(r"[^\W\d_]{2,}", line["text"]))
        result[str(page)] = {"lines": proposed, "captions": captions}
    write_json(cache, result)
    print(f"Ran OCR under illustrations or on captions for {len(result)} pages.", flush=True)
    return result


def add_missing_lines(lines, supplements):
    result = list(lines)
    for line in supplements:
        box = line["box"]
        y = (box[1]+box[3])/2
        if any(other["box"][1]-.004 <= y <= other["box"][3]+.004
               and horizontal_overlap(box, other["box"]) >= .4 for other in result):
            continue
        # Insert next to the matching row without rearranging established columns.
        next_line = next((i for i, old in enumerate(result)
                          if old["box"][1] > y and horizontal_overlap(box, old["box"]) >= .2),
                         len(result))
        result.insert(next_line, line)
    return result
