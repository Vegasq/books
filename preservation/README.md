# Book preservation pipeline

The pipeline takes a local PDF or DjVu and makes a reflowable EPUB, an FB2, and an optional fixed-layout EPUB. Each book has a job directory with its metadata, prepared scans, OCR readings, review decisions, and validated output files.

## Run another book

Run these commands from the project root. Change the job name, scan path, and book metadata for the next edition.

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$job = 'library\preservation\example-1913'
& $py -m preservation init $job 'path\to\book.pdf' --title 'Book title' --author 'Author' --year 1913 --facsimile --paddle
& $py -m preservation prepare $job
~~~

Open the contact sheets listed by **prepare**. Edit the job's **book.json** to identify the cover, chapter openings, and any marked pages. Then run:

~~~powershell
& $py -m preservation run $job --llm --strict
~~~

This prepares the scans, resumes OCR, generates a proofing report, and exports and validates a baseline edition. Open **review/index.html** in the job directory to compare short suggested edits with cropped images of the printed line. The GPU model ranks the alternatives. Approval records the reading checked against the printed scan.

~~~powershell
& $py -m preservation approve $job '<correction-id>' '<another-id>'
& $py -m preservation approve $job '<correction-id>' --replacement 'Exact printed wording'
& $py -m preservation build $job
& $py -m preservation validate $job --strict
~~~

The checked files appear in **output/**. Validation records filenames, sizes, checksums, and validators in **work/validation.json**. For an OCR pass without GPU recognition, omit **--paddle** at initialization. Use **--review** to generate a report based on OCR alternatives alone. Run **python -m preservation --help** for the individual stages.

For an error missing from the report, provide its logical page and a unique phrase from one OCR line. Copy the printed reading from the scan. The pipeline records the edit against that OCR pass.

~~~powershell
& $py -m preservation correct $job 7 'НА ДНІ ОЗЕРА.' 'НА ДНЇ ОЗЕРА.'
~~~

## Automatic illustrations and captions

**run** and **build** detect illustration regions by default. The pipeline checks candidates against page OCR to protect recognized prose, crops the pictures from the prepared scans, and re-reads the area below each picture for missing lines. It OCRs likely captions as selectable text. The reflowable EPUB and FB2 place the picture and text in reading order. The fixed-layout EPUB preserves the scan.

Detected regions are recorded in **work/figures.json**. The detector handles dense artwork and photographs. Faint line art may need explicit coordinates, and dense notices can resemble artwork. **layout.illustrations** overrides detections for a page. Set its list to **[]** to skip that page, or set **layout.auto_figures** to **false** to disable detection across the job. Use **caption_box** to specify a caption region and **caption** to supply an exact checked reading.

For a visual crop review, **figures** writes **work/figure-review/index.html**. The optional **figures --accept** command saves proposals for specified logical pages in **book.json**.

## Page layout

Source pages use the numbering of the PDF or DjVu beginning at 1. Logical pages use the order shown in the contact sheets after rotation and splitting. A crop is **[left, top, right, bottom]**, expressed as fractions between 0 and 1.

| Setting in **layout** | Meaning |
| --- | --- |
| **cover** | Logical page used for the cover. Defaults to 1. |
| **facsimile** | Include a fixed-layout EPUB with every prepared page image and its OCR layer. |
| **dpi**, **jpeg_quality**, **image_pixels**, **facsimile_pixels** | PDF rasterization and export image settings. |
| **rotations**, **crops** | Map source-page numbers to counterclockwise degrees or a crop rectangle. |
| **split_spreads** | A list of source-page numbers to split left then right, or **true** to split all landscape source pages. |
| **source_pages** | Replace individual source pages with pages from a sharper PDF or DjVu. Each entry gives a **source** path and its **page** number. |
| **sections** | Map each logical chapter-start page to its title. |
| **labels** | Map logical pages to printed folio labels. |
| **plates**, **documents**, **omit** | Full-page illustrations, full-page facsimiles alongside OCR, and pages kept only in the fixed-layout edition. |
| **verse** | Logical pages that keep OCR line breaks and use gaps between lines to group stanzas. |
| **illustrations** | Figure entries per logical page. Set **box** for the picture, **ocr_below** to reread text below it, and optional **caption_box** or **caption** for selectable captions. **rotate** turns the exported picture counterclockwise in 90-degree steps. |
| **auto_figures** | Detect illustration regions automatically. Defaults to **true**. |
| **auto_images** | Retain a full scan in the reflowable edition when very little text was detected. Defaults to **true**. |

Relative paths in **book.json** are resolved from the job directory. **ocr.input_max_pixels** optionally limits the long edge of the image sent to OCR. The original scan is still used for the facsimile. Use **ocr.page_languages** or **ocr.page_modes** to override Tesseract language codes or segmentation modes for individual logical pages. The default language models on this machine include Ukrainian, Russian, Polish, German, and English. The bundled PaddleOCR model recognizes East Slavic text and English.

For pre-reform Russian print, we used Iskra’s `orus` model for the 1860 Markevych edition. Place the trained data in your Tesseract data directory and set **ocr.tesseract_language** to `orus`. [Iskra historical Russian model](https://github.com/AButon-8/iskra_ocr/tree/02f34dc42af9f78d022848e83e103b182c9af134)

Preparing scans and recognizing pages write checkpoints incrementally. A changed source or changed OCR settings create a new cache. Review decisions identify the specific OCR pass they were made against. If an OCR pass changes, recheck those decisions against the refreshed review before using them. This protects the accepted text from being applied at old offsets.

## Local tools

Use Python 3.12 and install **preservation/requirements.txt** in a virtual environment. The [quick start](../README.md) covers the CPU build and links to setup for GPU OCR, DjVu and strict validators.

Tesseract and DjVuLibre can be on **PATH** or set in the job's **tools** object. For Ukrainian OCR, install **ukr.traineddata**. Set **ocr.tessdata** if the language files are outside Tesseract's default directory. Use job-relative paths or absolute paths in settings.

For the local model, use **tools.llama-server** and **proof.model** to point at llama.cpp and a GGUF model. An existing local HTTP server can be set in **proof.url**, with **proof.model_name** if the endpoint requires it. The pipeline starts and stops its own server when given a model file.

## Add the digitization guide after the cover

Use **init --guide-url** when creating a job, or set **guide_url** in an existing **book.json**. Optionally set **guide_repository** to give readers a separate source-code link. Both values use HTTPS.

In EPUB, the note is a separate spine item after the cover. In FB2, it is the first section of the book body. The original scans and page labels are kept in the fixed-layout edition.

## Working example

**На дні озера** by Петро Шекерик-Доників (1913) was used to test the workflow. Its reflowable EPUB and FB2 include cropped photographs and their captions. The fixed-layout EPUB preserves all 28 scanned pages. The automated reading included historical-spelling errors and received sample corrections checked against the print.
