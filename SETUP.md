# Installation and reproduction

The CPU path works with a scanned PDF, Python 3.12, Tesseract and the Ukrainian language data. GPU recognition, a local model for proofreading, and full format validation are independent options. Use the same scan and record the tool versions and job settings when comparing editions.

## OCR and scan tools

- **Windows**. Install the Tesseract build linked from the [Tesseract installation guide](https://tesseract-ocr.github.io/tessdoc/Installation.html). Add its directory to PATH or set `tools.tesseract` to the absolute path to `tesseract.exe`.
- **macOS or Linux**. Install Tesseract and Ukrainian language data from your package manager. On Debian and Ubuntu the packages are `tesseract-ocr` and `tesseract-ocr-ukr`. On macOS, Homebrew provides `tesseract` and `tesseract-lang`.
- **Ukrainian data**. Verify `tesseract --list-langs` includes `ukr`. You can fetch [ukr.traineddata](https://github.com/tesseract-ocr/tessdata_best/blob/main/ukr.traineddata) and point `ocr.tessdata` at the containing directory. Use the same directory for other languages specified by the book.
- **DjVu**. Install [DjVuLibre](https://djvu.sourceforge.net/). Put `ddjvu` and `djvused` on PATH or set the two paths under `tools`. PDF jobs use PyMuPDF from the Python requirements.

Job-specific paths are absolute or relative to the directory containing `book.json`. This Windows excerpt specifies a custom Tesseract installation.

~~~json
{
  "tools": {
    "tesseract": "C:/Program Files/Tesseract-OCR/tesseract.exe"
  },
  "ocr": {
    "tessdata": "C:/Program Files/Tesseract-OCR/tessdata",
    "tesseract_language": "ukr"
  }
}
~~~

## Strict format checks

1. Install a Java runtime and unpack [EPUBCheck 5.4.0](https://github.com/w3c/epubcheck/releases/tag/v5.4.0). Keep the JAR together with its companion files. Set `tools.epubcheck` to the JAR.
2. Download [the FictionBook 2.0 schemas](https://github.com/gribuser/fb2). Keep `FictionBook.xsd`, `FictionBookGenres.xsd`, `FictionBookLang.xsd`, and `FictionBookLinks.xsd` in one directory. Set `tools.fb2_schema` to `FictionBook.xsd`. Set `tools.java` if Java is outside PATH.
3. Use `python -m preservation validate jobs/example --strict` after a build, or add `--strict` to `run`.

## Optional PaddleOCR on an NVIDIA GPU

Install from `preservation/requirements-gpu.txt` in the same virtual environment. Use a current NVIDIA driver compatible with the ONNX Runtime CUDA package. The pipeline verifies that the CUDA provider is active when GPU OCR is requested. See [ONNX Runtime CUDA requirements](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html) if runtime libraries are missing.

Download the two RapidOCR models and set `ocr.paddle_models.detect` and `ocr.paddle_models.recognize` to their paths. The project also recognizes `.preservation-tools/models/det.onnx` and `.preservation-tools/models/rec.onnx` in the repository directory.

| Role | Model | SHA-256 |
| --- | --- | --- |
| Detection | [ch_PP-OCRv5_det_server.onnx](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/det/ch_PP-OCRv5_det_server.onnx) | `0f8846b1d4bba223a2a2f9d9b44022fbc22cc019051a602b41a7fda9667e4cad` |
| East Slavic recognition | [eslav_PP-OCRv5_rec_mobile.onnx](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/eslav_PP-OCRv5_rec_mobile.onnx) | `08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab` |

Use `init --paddle` for a new job or set `ocr.paddle` and `ocr.cuda` to `true` in an existing job. The plain CPU quick start needs neither ONNX model.

## Optional local model for proofreading

Download [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) and a GGUF model. The Windows test used the Vulkan build and [Qwen3-8B Q4_K_M](https://huggingface.co/Qwen/Qwen3-8B-GGUF). Configure `tools.llama-server` and `proof.model` in `book.json`, then run `python -m preservation suggest jobs/example --llm`. Use `--review` with `run` when you want OCR comparisons alone.

Open `review/index.html` to see the scan crops and proposed edits. Approve checked readings with `approve` or record an edit by its exact original OCR phrase with `correct`. Rebuild and validate after proofreading. To diagnose incomplete downloads, missing inputs or stale approvals, read the error message and check the job’s original scan and OCR configuration before reproducing the build.

## A reproducible book job

1. Save the source title, author, printing year, publisher, scan source, and a scan checksum. Keep the input on disk. `work/scans.json` records the hashes.
2. Use `prepare` to inspect the contact sheets and set the cover, page order, any rotation or splitting, and chapter starts in `book.json`.
3. Run OCR and inspect text and image placement. Automatic figure boxes appear in `work/figures.json`. For a difficult page, specify its layout in `book.json`.
4. Verify a sample from each chapter against the scan. Check Ukrainian names, dates, `Ї/І`, mixed alphabets, captions, and footnotes. Maintain the original historical spelling.
5. Build and validate. Keep the job settings, correction ledger and validation record alongside the digital source so the output can be regenerated.

For details on individual stages and settings, see the [pipeline reference](preservation/README.md).
