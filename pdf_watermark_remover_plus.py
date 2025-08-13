"""
PDF Watermark Remover 
-----------------------------------------------------------

Fixes:
- Use TextWriter.write_text(page, color=...) instead of color= in append().
- Use page.get_image_rects(xref) with fallback to get_image_bbox for compatibility.

Features:
- Dry-run preview (red boxes + tiny labels)
- Rule-based scoring for TEXT / IMAGE / VECTOR watermark candidates
- Safer redaction-based removal
- Repeat-across-pages heuristics
- Configurable profiles and CLI flags
- Optional raster fallback (render / whiten / rebuild)
- Page-range processing and safety margins
- JSON summary

Requirements:
    pip install pymupdf pillow
"""

import argparse
import io
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# --- Dependency checks ---
missing = []
try:
    import fitz  # PyMuPDF
except Exception:
    missing.append("PyMuPDF")
try:
    from PIL import Image
except Exception:
    missing.append("Pillow")

if missing:
    print("Error: missing required packages:\n  " + "\n  ".join(missing))
    print("\nInstall with:\n  pip install " + " ".join(pkg.lower() for pkg in missing))
    sys.exit(1)


# ---------------- Config & Profiles ----------------

@dataclass
class DetectConfig:
    # Global
    min_score: int = 4
    safe_margin: float = 0.0  # in points
    repeat_min_pages: int = 3

    # Text detection
    text_keywords: List[str] = field(default_factory=lambda: [
        "confidential", "draft", "do not copy", "sample", "watermark"
    ])
    text_fuzzy: bool = True
    text_fuzzy_tol: int = 2
    min_font_size: float = 18.0
    angle_center_deg: float = 45.0
    angle_tol_deg: float = 15.0
    gray_thresh_low: int = 140
    gray_thresh_high: int = 230

    # Image detection
    consider_images: bool = True

    # Vector detection
    consider_vectors: bool = True

    # Scoring weights
    w_repeat: int = 3
    w_angle: int = 2
    w_gray: int = 2
    w_large: int = 1
    w_keyword: int = 2
    w_centerish: int = 1
    penalty_near_text: int = 2

    # Page geometry heuristic
    center_ratio: float = 0.25


PROFILES: Dict[str, DetectConfig] = {
    "diagonal-gray": DetectConfig(
        min_score=4,
        angle_center_deg=45,
        angle_tol_deg=18,
        gray_thresh_low=150,
        gray_thresh_high=240,
        min_font_size=20,
        repeat_min_pages=3,
        center_ratio=0.35
    ),
    "tiled-light": DetectConfig(
        min_score=3,
        angle_center_deg=0,
        angle_tol_deg=10,
        gray_thresh_low=180,
        gray_thresh_high=250,
        min_font_size=16,
        repeat_min_pages=2,
        center_ratio=0.4
    ),
    "strict-safe": DetectConfig(
        min_score=6,
        angle_center_deg=45,
        angle_tol_deg=15,
        gray_thresh_low=160,
        gray_thresh_high=230,
        min_font_size=22,
        repeat_min_pages=4,
        penalty_near_text=3,
        center_ratio=0.25
    ),
}


# ---------------- Utilities ----------------

def rect_area(r: fitz.Rect) -> float:
    return max(0.0, (r.x1 - r.x0)) * max(0.0, (r.y1 - r.y0))


def rect_center(r: fitz.Rect) -> Tuple[float, float]:
    return ((r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0)


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def approx_contains(haystack: str, needle: str, tol: int = 2) -> bool:
    """
    Simple fuzzy-ish containment: accept if all words are present or
    edit distance tolerance via length heuristics.
    """
    h = norm(haystack)
    n = norm(needle)
    if not n:
        return False
    if n in h:
        return True
    words = [w for w in re.split(r"[^a-z0-9]+", n) if w]
    return all(any(abs(len(w) - len(hw)) <= tol and w[: max(1, len(w)-tol)] in hw for hw in h.split()) for w in words)


def is_gray_like(rgb: Tuple[int, int, int], low: int, high: int) -> bool:
    r, g, b = rgb
    if r < low or g < low or b < low:
        return False
    if r > high or g > high or b > high:
        return False
    return max(abs(r - g), abs(r - b), abs(g - b)) <= 18


def within_angle(theta_deg: float, center: float, tol: float) -> bool:
    return abs(((theta_deg - center + 180) % 360) - 180) <= tol


def page_center_region(page_rect: fitz.Rect, ratio: float) -> fitz.Rect:
    w = page_rect.width
    h = page_rect.height
    cw = w * ratio
    ch = h * ratio
    cx = page_rect.x0 + (w - cw) / 2
    cy = page_rect.y0 + (h - ch) / 2
    return fitz.Rect(cx, cy, cx + cw, cy + ch)


# ---------------- Detection & Scoring ----------------

@dataclass
class Candidate:
    kind: str  # "text" | "image" | "vector"
    page_num: int
    rect: fitz.Rect
    score: int
    meta: Dict


def score_text_span(span: dict, page: fitz.Page, cfg: DetectConfig, keyword_seen: bool) -> Tuple[int, Dict]:
    score = 0
    meta = {
        "text": span.get("text", ""),
        "font": span.get("font", ""),
        "size": span.get("size", 0),
        "color": span.get("color", 0),
    }

    # Font size heuristic
    if span.get("size", 0) >= cfg.min_font_size:
        score += cfg.w_large

    # Keyword heuristic
    if keyword_seen:
        score += cfg.w_keyword

    # Color/gray heuristic (PyMuPDF encodes color as 0xRRGGBB int)
    col = span.get("color", 0)
    r = (col >> 16) & 255
    g = (col >> 8) & 255
    b = col & 255
    if is_gray_like((r, g, b), cfg.gray_thresh_low, cfg.gray_thresh_high):
        score += cfg.w_gray

    # Angle heuristic via bbox diagonal
    x0, y0, x1, y1 = span.get("bbox", (0, 0, 0, 0))
    dx = (x1 - x0)
    dy = (y1 - y0)
    theta = math.degrees(math.atan2(dy, dx)) if dx or dy else 0.0
    if within_angle(theta, cfg.angle_center_deg, cfg.angle_tol_deg):
        score += cfg.w_angle

    # Centerish placement
    if page_center_region(page.rect, cfg.center_ratio).intersects(fitz.Rect(span.get("bbox", page.rect))):
        score += cfg.w_centerish

    return score, meta


def score_image_bbox(page: fitz.Page, bbox: fitz.Rect, cfg: DetectConfig, repeated: bool) -> Tuple[int, Dict]:
    score = 0
    meta = {"repeated": repeated}

    if repeated:
        score += cfg.w_repeat

    if rect_area(bbox) >= (page.rect.width * page.rect.height) * 0.05:
        score += cfg.w_large
    if page_center_region(page.rect, cfg.center_ratio).intersects(bbox):
        score += cfg.w_centerish

    dx = bbox.x1 - bbox.x0
    dy = bbox.y1 - bbox.y0
    theta = math.degrees(math.atan2(dy, dx)) if (dx or dy) else 0.0
    if within_angle(theta, cfg.angle_center_deg, cfg.angle_tol_deg):
        score += cfg.w_angle

    return score, meta


def score_vector_drawing(page: fitz.Page, drawing: dict, cfg: DetectConfig) -> Tuple[int, Dict, fitz.Rect]:
    r = fitz.Rect(drawing.get("rect", page.rect))
    score = 0
    meta = {
        "fill": drawing.get("fill"),
        "color": drawing.get("color"),
        "width": drawing.get("width"),
    }

    if rect_area(r) >= (page.rect.width * page.rect.height) * 0.05:
        score += cfg.w_large
    if page_center_region(page.rect, cfg.center_ratio).intersects(r):
        score += cfg.w_centerish

    # Color gray-ish check if provided (as RGB float 0..1)
    rgb = drawing.get("color")
    if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
        pr = int(rgb[0] * 255)
        pg = int(rgb[1] * 255)
        pb = int(rgb[2] * 255)
        if is_gray_like((pr, pg, pb), cfg.gray_thresh_low, cfg.gray_thresh_high):
            score += cfg.w_gray

    dx = r.x1 - r.x0
    dy = r.y1 - r.y0
    theta = math.degrees(math.atan2(dy, dx)) if (dx or dy) else 0.0
    if within_angle(theta, cfg.angle_center_deg, cfg.angle_tol_deg):
        score += cfg.w_angle

    return score, meta, r


def collect_repeated_images(doc: fitz.Document) -> Dict[int, int]:
    counts: Dict[int, int] = {}
    for page in doc:
        for info in page.get_images(full=True):
            xref = info[0]
            counts[xref] = counts.get(xref, 0) + 1
    return counts


def collect_text_phrase_counts(doc: fitz.Document, cfg: DetectConfig) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for page in doc:
        raw = page.get_text("rawdict")
        for block in raw.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    t = norm(span.get("text", ""))
                    if not t:
                        continue
                    if any(approx_contains(t, kw, cfg.text_fuzzy_tol) for kw in cfg.text_keywords):
                        counts[t] = counts.get(t, 0) + 1
    return counts


def _get_image_rects(page: fitz.Page, xref: int) -> List[fitz.Rect]:
    """
    Compatibility helper: PyMuPDF 1.21.1 exposes page.get_image_rects(xref).
    Some newer versions also have get_image_bbox(xref). We try rects first.
    """
    rects: List[fitz.Rect] = []
    try:
        rects = page.get_image_rects(xref)
        if rects:
            return rects
    except Exception:
        pass
    try:
        # Fallback for environments exposing get_image_bbox
        rects = page.get_image_bbox(xref)  # type: ignore[attr-defined]
        if isinstance(rects, list):
            return rects
        if rects:  # single rect
            return [rects]
    except Exception:
        pass
    return []


# ---------------- Main Pipeline ----------------

@dataclass
class Candidate:
    kind: str  # "text" | "image" | "vector"
    page_num: int
    rect: fitz.Rect
    score: int
    meta: Dict


def detect_candidates(doc: fitz.Document, pages: List[int], cfg: DetectConfig) -> List[Candidate]:
    candidates: List[Candidate] = []

    img_counts = collect_repeated_images(doc)
    text_counts = collect_text_phrase_counts(doc, cfg)

    for pno in pages:
        page = doc.load_page(pno)
        page_rect = page.rect

        # TEXT spans
        raw = page.get_text("rawdict")
        for block in raw.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    t = norm(span.get("text", ""))
                    keyword_seen = any(
                        approx_contains(t, kw, cfg.text_fuzzy_tol) for kw in cfg.text_keywords
                    )
                    score, meta = score_text_span(span, page, cfg, keyword_seen)
                    if text_counts.get(t, 0) >= cfg.repeat_min_pages and keyword_seen:
                        score += cfg.w_repeat

                    rect = fitz.Rect(span.get("bbox", page_rect))
                    if score >= cfg.min_score:
                        candidates.append(Candidate("text", pno, rect, score, meta))

        # IMAGES
        if cfg.consider_images:
            for info in page.get_images(full=True):
                xref = info[0]
                bboxes = _get_image_rects(page, xref)
                repeated = img_counts.get(xref, 0) >= cfg.repeat_min_pages
                for bbox in bboxes:
                    score, meta = score_image_bbox(page, bbox, cfg, repeated)
                    if score >= cfg.min_score:
                        candidates.append(Candidate("image", pno, bbox, score, meta))

        # VECTORS (drawings)
        if cfg.consider_vectors:
            try:
                drawings = page.get_drawings()
            except Exception:
                drawings = []
            for d in drawings:
                score, meta, r = score_vector_drawing(page, d, cfg)
                if score >= cfg.min_score:
                    candidates.append(Candidate("vector", pno, r, score, meta))

    return candidates


def inflate_rect(r: fitz.Rect, margin: float) -> fitz.Rect:
    if margin <= 0:
        return r
    return fitz.Rect(r.x0 - margin, r.y0 - margin, r.x1 + margin, r.y1 + margin)


def remove_candidates(doc: fitz.Document, candidates: List[Candidate], safe_margin: float) -> None:
    by_page: Dict[int, List[Candidate]] = {}
    for c in candidates:
        by_page.setdefault(c.page_num, []).append(c)

    for pno, cands in by_page.items():
        page = doc.load_page(pno)
        for c in cands:
            r = inflate_rect(c.rect, safe_margin)
            page.add_redact_annot(r, fill=None, text=None)
        # Apply redactions; in 1.21.x, images arg may be ignored but safe to pass
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
        try:
            page.clean_contents()
        except Exception:
            pass


def dry_preview(doc: fitz.Document, candidates: List[Candidate]) -> None:
    """Draw red boxes and tiny labels; compatible with PyMuPDF 1.21.1."""
    by_page: Dict[int, List[Candidate]] = {}
    for c in candidates:
        by_page.setdefault(c.page_num, []).append(c)

    for pno, cands in by_page.items():
        page = doc.load_page(pno)
        tw = fitz.TextWriter(page.rect)  # one TextWriter per page
        for c in cands:
            page.draw_rect(c.rect, color=(1, 0, 0), width=0.6)
            label = f"{c.kind}:{c.score}"
            x, y = c.rect.x0, max(0, c.rect.y0 - 6)
            # No color argument here; color is set in write_text()
            tw.append((x, y), label, fontsize=6)
        # Set the color here (this is the compatible call)
        tw.write_text(page, color=(1, 0, 0))


def raster_fallback(in_path: str, out_path: str, pages: List[int], dpi: int,
                    gray_low: int, gray_high: int) -> None:
    src = fitz.open(in_path)
    out_images: List[Image.Image] = []
    for pno in pages:
        page = src.load_page(pno)
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        px = img.load()
        w, h = img.size
        for i in range(w):
            for j in range(h):
                r, g, b = px[i, j]
                if is_gray_like((r, g, b), gray_low, gray_high):
                    px[i, j] = (255, 255, 255)
        out_images.append(img.convert("RGB"))
    if not out_images:
        raise RuntimeError("Raster mode produced no pages.")
    pdf_bytes = io.BytesIO()
    out_images[0].save(pdf_bytes, format="PDF", save_all=True,
                       append_images=out_images[1:] if len(out_images) > 1 else [])
    with open(out_path, "wb") as f:
        f.write(pdf_bytes.getvalue())
    src.close()


def parse_pages_arg(pages_arg: Optional[str], page_count: int) -> List[int]:
    if not pages_arg:
        return list(range(page_count))
    parts = [p.strip() for p in pages_arg.split(",") if p.strip()]
    indices: List[int] = []
    for part in parts:
        if "-" in part:
            a, b = part.split("-", 1)
            a = max(1, int(a))
            b = min(page_count, int(b))
            indices.extend(list(range(a - 1, b)))
        else:
            i = max(1, int(part))
            indices.append(i - 1)
    return sorted(set([i for i in indices if 0 <= i < page_count]))


def main():
    ap = argparse.ArgumentParser(description="Remove PDF watermarks with preview, scoring, and safer redaction.")
    ap.add_argument("input", help="Input PDF path")
    ap.add_argument("-o", "--output", help="Output PDF path (default: <input>_no_watermark.pdf)")
    ap.add_argument("--mode", choices=["dry", "remove", "raster"], default="dry",
                    help="dry: draw boxes only; remove: apply redactions; raster: render/whiten/rebuild")
    ap.add_argument("--profile", choices=list(PROFILES.keys()), default="diagonal-gray",
                    help="Preset detection settings")
    ap.add_argument("--min-score", type=int, help="Minimum score to consider a candidate")
    ap.add_argument("--safe-margin", type=float, default=None, help="Inflate redaction rect by N points")
    ap.add_argument("--repeat-min-pages", type=int, help="Boost only if repeated in >= N pages")
    ap.add_argument("--pages", type=str, help="Pages to process, e.g. '1-3,7,9-12' (1-based)")
    ap.add_argument("--dpi", type=int, default=300, help="Raster DPI (when --mode raster)")
    ap.add_argument("--gray-low", type=int, default=None, help="Raster/gray low threshold (0..255)")
    ap.add_argument("--gray-high", type=int, default=None, help="Raster/gray high threshold (0..255)")
    ap.add_argument("--json-report", type=str, help="Write a JSON report with candidates and decisions")
    args = ap.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: file not found: {args.input}")
        sys.exit(1)

    cfg = PROFILES[args.profile]
    cfg = DetectConfig(**{**cfg.__dict__})  # copy

    if args.min_score is not None:
        cfg.min_score = args.min_score
    if args.safe_margin is not None:
        cfg.safe_margin = args.safe_margin
    if args.repeat_min_pages is not None:
        cfg.repeat_min_pages = args.repeat_min_pages
    if args.gray_low is not None:
        cfg.gray_thresh_low = args.gray_low
    if args.gray_high is not None:
        cfg.gray_thresh_high = args.gray_high

    doc = fitz.open(args.input)
    pages = parse_pages_arg(args.pages, doc.page_count)

    report = {
        "input": os.path.abspath(args.input),
        "pages": [p + 1 for p in pages],
        "mode": args.mode,
        "profile": args.profile,
        "min_score": cfg.min_score,
        "candidates": [],
        "removed": 0,
    }

    if args.output:
        out_path = args.output
    else:
        base, ext = os.path.splitext(args.input)
        suffix = "_preview" if args.mode == "dry" else "_no_watermark"
        out_path = f"{base}{suffix}.pdf"

    if args.mode == "raster":
        raster_fallback(
            in_path=args.input,
            out_path=out_path,
            pages=pages,
            dpi=args.dpi,
            gray_low=cfg.gray_thresh_low,
            gray_high=cfg.gray_thresh_high,
        )
        print(f"[raster] Saved: {out_path}")
        if args.json_report:
            with open(args.json_report, "w", encoding="utf-8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
        sys.exit(0)

    candidates = detect_candidates(doc, pages, cfg)
    for c in candidates:
        report["candidates"].append({
            "page": c.page_num + 1,
            "kind": c.kind,
            "score": c.score,
            "rect": [c.rect.x0, c.rect.y0, c.rect.x1, c.rect.y1],
            "meta": c.meta,
        })

    if args.mode == "dry":
        dry_preview(doc, candidates)
        doc.save(out_path)
        print(f"[dry-run] Drew {len(candidates)} candidate boxes. Preview saved to: {out_path}")
    elif args.mode == "remove":
        remove_candidates(doc, candidates, cfg.safe_margin)
        report["removed"] = len(candidates)
        doc.save(out_path)
        print(f"[remove] Removed {len(candidates)} candidates. Saved to: {out_path}")
    else:
        print("Unknown mode. Use --mode dry|remove|raster")
        sys.exit(2)

    if args.json_report:
        with open(args.json_report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()