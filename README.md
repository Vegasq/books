# Books

Digitize scanned Ukrainian books as reflowable EPUB, FB2, and fixed-layout EPUB. The pipeline prepares PDF and DjVu scans, recognizes text locally, crops illustrations, and lets you check historical spellings against the page. Its intermediate results are cached per book.

[Книги](https://books.mkla.dev/#books) · [Український посібник](https://books.mkla.dev/guide/) · [English guide](https://books.mkla.dev/guide/en.html) · [Detailed installation](SETUP.md) · [Pipeline reference](preservation/README.md)

## OPDS catalog

Add the [OPDS catalog](https://books.mkla.dev/opds.xml) to an ebook reader to browse the library and download EPUB and FB2 editions.

After editing the book list in `docs/index.html`, run `python scripts/build_opds.py` with the pipeline dependencies installed. Commit the regenerated `docs/opds.xml` alongside the updated book list.

The in-browser reader loads a small excerpt from `docs/previews/`. Run `python scripts/build_preview.py path/to/full.epub docs/previews/release-tag.epub` to generate it from the reflowable EPUB. Use the release tag as the filename and the `book` value in `read.html?book=release-tag`. Full ebooks are downloaded from their GitHub Releases.

## Quick start

Install Python 3.12, Tesseract and the Ukrainian language data. See [installation](SETUP.md) if the language model is missing or you need GPU OCR, DjVu support, or strict format checks.

~~~powershell
git clone https://github.com/vegasq/books.git
cd books
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r preservation/requirements.txt
tesseract --list-langs
& $python -m preservation init jobs/example 'C:/path/to/scan.pdf' --title 'Назва книги' --author 'Ім’я автора' --language uk --facsimile
& $python -m preservation run jobs/example
~~~

The language list should include `ukr`. On macOS or Linux use `python3.12 -m venv .venv` and run `./.venv/bin/python` in place of `$python`.

Find the books in `jobs/example/output/`. The default run automatically detects photo crops and re-reads surrounding text. Add `--review` to generate a proofreading report. Add `--llm` when you have a supported local model. Use `--strict` when EPUBCheck and the FictionBook schemas are installed.

The [UPA 1946 release](https://github.com/vegasq/bucket/releases/tag/upa-1946) shows the resulting formats. Small spelling and character errors can survive automatic OCR. Compare important passages and captions against the scan before describing an edition as proofread.
