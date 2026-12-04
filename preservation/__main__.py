"""Command-line entry point for the preservation pipeline."""

import argparse
import os
from pathlib import Path
import re
import sys

from .common import BookError, Job, write_json


def initialize(args):
    location=Path(args.job).resolve()
    source=Path(args.source).resolve()
    config=location/"book.json"
    if config.exists():
        raise BookError(f"Book settings already exist at {config}. Edit that file to continue.")
    if not source.is_file() or source.suffix.lower() not in {".pdf",".djvu",".djv"}:
        raise BookError(f"Choose an existing PDF or DjVu as the book source: {source}")
    try:
        relative=os.path.relpath(source,location)
    except ValueError:
        relative=str(source)
    slug=args.slug or location.name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}",slug):
        raise BookError("Choose an ASCII job folder name or pass --slug with ASCII letters and digits.")
    settings={"slug":slug,"source":Path(relative).as_posix(),"title":args.title or source.stem,
              "language":args.language,"layout":{"cover":1,"facsimile":args.facsimile,"dpi":300}}
    if args.author:
        settings["author"]=args.author
    if args.year:
        settings["year"]=args.year
    if args.paddle:
        settings["ocr"]={"paddle":True,"cuda":True}
    if args.guide_url:
        settings["guide_url"]=args.guide_url
    write_json(config,settings)
    print(f"Created {config}")


def parser():
    ap=argparse.ArgumentParser(description="Preserve PDF or DjVu books using local OCR.")
    commands=ap.add_subparsers(dest="action",required=True)
    p=commands.add_parser("init",help="Create a job configuration for a scan")
    p.add_argument("job",type=Path)
    p.add_argument("source",type=Path)
    p.add_argument("--title")
    p.add_argument("--author")
    p.add_argument("--year",type=int)
    p.add_argument("--language",default="uk")
    p.add_argument("--slug")
    p.add_argument("--facsimile",action="store_true")
    p.add_argument("--guide-url",help="Add the digitization guide URL after the cover")
    p.add_argument("--paddle",action="store_true",help="Use local PaddleOCR as an additional reading")
    descriptions={"prepare":"Render or split the scans and build contact sheets",
                  "ocr":"Generate two Tesseract readings, optionally with PaddleOCR",
                  "figures":"Preview illustration crops and save the crops for checked pages",
                  "suggest":"Generate cropped scan-backed corrections for review",
                  "approve":"Record the IDs of corrections you checked against the scan",
                  "correct":"Record a printed reading for a unique OCR phrase on a page",
                  "build":"Create the ebooks using any approved corrections",
                  "validate":"Validate the most recent outputs and record checksums",
                  "run":"Prepare, OCR, optionally suggest corrections, then build and validate"}
    for action, description in descriptions.items():
        p=commands.add_parser(action,help=description)
        p.add_argument("job",type=Path)
        if action=="figures":
            p.add_argument("--accept",type=int,nargs="+",metavar="PAGE",
                           help="Save the proposed crops for these reviewed logical pages")
        if action in {"ocr","run"}:
            p.add_argument("--workers",type=int,default=min(6,os.cpu_count() or 1))
        if action in {"suggest","run"}:
            p.add_argument("--llm",action="store_true",help="Have a local model rank the alternatives")
            p.add_argument("--limit",type=int,default=300,help="Maximum OCR alternatives to show")
        if action=="run":
            p.add_argument("--review",action="store_true",help="Generate suggestions before building")
        if action=="approve":
            p.add_argument("ids",nargs="+")
            p.add_argument("--replacement",help="Supply the printed text for a single correction")
        if action=="correct":
            p.add_argument("page",type=int,help="Logical page number from the contact sheet")
            p.add_argument("old",help="Unique phrase copied from the OCR on that page")
            p.add_argument("new",help="Exact reading checked against the printed line")
        if action in {"run","validate"}:
            p.add_argument("--strict",action="store_true",help="Require EPUBCheck and the FB2 schema")
    return ap


def main():
    args=parser().parse_args()
    try:
        if args.action=="init":
            initialize(args)
            return 0
        job=Job(args.job)
        if args.action in {"prepare","run"}:
            from .scans import prepare
            prepare(job)
        if args.action=="figures":
            from .figures import review
            review(job,args.accept)
        if args.action in {"ocr","run"}:
            if args.workers<1:
                raise BookError("--workers must be at least 1.")
            from .ocr import recognize
            recognize(job,args.workers)
        if args.action=="suggest" or (args.action=="run" and (args.review or args.llm)):
            if args.limit<1:
                raise BookError("--limit must be at least 1.")
            from .proofing import suggest
            suggest(job,use_llm=args.llm,limit=args.limit)
        if args.action=="approve":
            if args.replacement is not None and len(args.ids)!=1:
                raise BookError("--replacement applies to one correction ID at a time.")
            from .proofing import approve
            approve(job,args.ids,args.replacement)
        if args.action=="correct":
            from .proofing import correct
            correct(job,args.page,args.old,args.new)
        if args.action in {"build","run"}:
            from .ebooks import build
            build(job)
        if args.action in {"validate","run"}:
            from .validation import validate
            validate(job,strict=args.strict)
    except (BookError,OSError,ValueError) as exc:
        print(f"Preservation failed: {exc}",file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    sys.exit(main())
