# PDF Watermark Remover Plus

An advanced Python tool for detecting and removing text, image, and vector watermarks from PDF files.  
Supports **dry-run previews**, **rule-based scoring**, **safe redactions**, **repeat-aware detection**, and an optional **lossy raster fallback**.

---

## 📦 Requirements

- Python 3.8+
- [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/) (`pip install pymupdf`)
- [Pillow](https://pillow.readthedocs.io/en/stable/) (`pip install pillow`)

---

## 🚀 Installation

1. Clone or download this repository.
2. Install dependencies:

```bash
pip install pymupdf pillow
```

---

## 🎯 Usage

Run in Dry Mode (Preview) :

```bash
python pdf_watermark_remover_plus.py test_watermarks.pdf --mode dry --profile diagonal-gray
```

Actually Remove Watermarks :

```bash
python pdf_watermark_remover_plus.py test_watermarks.pdf --mode remove --profile diagonal-gray --min-score 3
```

---

## ⚙️ Arguments

| Argument | Description |
|----------|-------------|
| `input` | Path to the input PDF file. |
| `-o`, `--output FILE` | Output PDF path. Defaults to `<input>_no_watermark.pdf` or `_preview.pdf` in dry-run mode. |
| `--mode {dry,remove,raster}` | **dry**: Draw preview boxes only. **remove**: Apply safe redactions. **raster**: Render to images, whiten, rebuild (lossy). |
| `--profile PROFILE` | Detection preset: `diagonal-gray`, `tiled-light`, `strict-safe`. |
| `--min-score N` | Minimum score for a candidate to be removed (default depends on profile). |
| `--safe-margin POINTS` | Inflate redaction rectangle by N points for safety margin. |
| `--repeat-min-pages N` | Boost score if a watermark candidate is repeated in at least N pages. |
| `--pages RANGE` | Process only the specified pages. Example: `1-3,7,9-12` (1-based indexing). |
| `--dpi DPI` | Raster mode rendering DPI (default: 300). |
| `--gray-low N` | Lower gray threshold (0–255) for raster mode or detection. |
| `--gray-high N` | Upper gray threshold (0–255) for raster mode or detection. |
| `--json-report FILE` | Save a JSON report with detected candidates and actions taken. |

---

## 📋 Modes

### 1. Dry-run Mode (`--mode dry`)
- Highlights detected watermark candidates with thin red boxes and labels (kind:score).
- Produces a preview PDF without altering original content.
- **Recommended** as a first step to verify detection settings.

Example:
```bash
python pdf_watermark_remover_plus.py input.pdf --mode dry --profile diagonal-gray
```
Output:  
`input_preview.pdf` — contains original pages with red overlay boxes where watermarks are detected.

---

### 2. Remove Mode (`--mode remove`)
- Applies safe redactions to remove text, image, and vector watermarks.
- Cleans up unused content streams.
- Preserves remaining text and vector content.

Example:
```bash
python pdf_watermark_remover_plus.py input.pdf --mode remove --profile diagonal-gray --min-score 3
```
Output:  
`input_no_watermark.pdf` — watermarks removed based on your detection configuration.

---

### 3. Raster Mode (`--mode raster`)
- **Lossy fallback** for stubborn watermarks embedded in images.
- Renders each page to a bitmap image, replaces grayish pixels in the defined range with white, and rebuilds a new PDF.
- Removes selectable text and reduces quality — use only if vector/text detection fails.

Example:
```bash
python pdf_watermark_remover_plus.py input.pdf --mode raster --dpi 400 --gray-low 150 --gray-high 240
```

---

## 🔍 Detection & Scoring

Each watermark candidate receives a score based on:
- **Angle** (e.g., diagonal ≈ 45°)
- **Gray-like color** (light gray often used in watermarks)
- **Size** (large area)
- **Center placement**
- **Keyword similarity** (e.g., "CONFIDENTIAL", "DRAFT")
- **Repetition** across multiple pages

Only candidates with a score ≥ `--min-score` are removed.

---

## 🗂 Profiles

### `diagonal-gray`
- Best for large, diagonal, light gray watermarks.
- Angle center: 45°, tolerance ±18°.
- Gray thresholds: 150–240.

### `tiled-light`
- Best for repeating, horizontal light watermarks.
- Angle center: 0°, tolerance ±10°.
- Gray thresholds: 180–250.

### `strict-safe`
- Conservative removal, reduces risk to normal content.
- Higher min-score and more penalties for near-text regions.

---

## 📝 Examples

**Preview only:**
```bash
python pdf_watermark_remover_plus.py confidential.pdf --mode dry
```

**Remove aggressively using diagonal-gray profile:**
```bash
python pdf_watermark_remover_plus.py confidential.pdf --mode remove --profile diagonal-gray
```

**Raster fallback for image-based watermarks:**
```bash
python pdf_watermark_remover_plus.py confidential.pdf --mode raster --dpi 400
```

**Process only pages 1–5 and page 10:**
```bash
python pdf_watermark_remover_plus.py confidential.pdf --pages 1-5,10 --mode remove
```

**Generate JSON report:**
```bash
python pdf_watermark_remover_plus.py confidential.pdf --mode dry --json-report report.json
```

---

## ⚠️ Notes
- Always run **dry mode** first to verify detection accuracy.
- Back up original PDFs before removal.
- Raster mode is lossy — it’s best reserved for stubborn watermarks that text/vector methods can’t detect.

---

## 📜 License
MIT License — free to use, modify, and distribute.

---
