"""PDF validation, optional OCRmyPDF pre-processing and Tesseract Odia OCR with layout blocks."""
from __future__ import annotations

import io
import os
import subprocess
import tempfile
from dataclasses import dataclass, field

import pymupdf
import pytesseract
from PIL import Image

from . import config

os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # we parallelise across pages instead


@dataclass
class Block:
    id: int
    bbox: tuple[float, float, float, float]  # PDF points
    text: str


@dataclass
class PageOCR:
    index: int  # 0-based
    width: float  # PDF points
    height: float
    blocks: list[Block] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)


class PDFValidationError(Exception):
    pass


def validate_pdf(data: bytes) -> pymupdf.Document:
    if not data or not data.startswith(b"%PDF"):
        raise PDFValidationError("Not a PDF file.")
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise PDFValidationError(f"File is larger than {config.MAX_UPLOAD_MB} MB.")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # pragma: no cover
        raise PDFValidationError(f"PDF could not be opened: {e}") from e
    if doc.needs_pass:
        raise PDFValidationError("PDF is password protected.")
    if doc.page_count == 0:
        raise PDFValidationError("PDF has no pages.")
    return doc


def is_scanned(doc: pymupdf.Document, sample: int = 4) -> bool:
    """True when the pages carry (almost) no text layer, i.e. are scanned images."""
    n = min(sample, doc.page_count)
    chars = sum(len(doc[i].get_text("text").strip()) for i in range(n))
    return chars < 200 * n


def needs_repair(doc: pymupdf.Document) -> bool:
    """True when MuPDF reports content-stream errors while rendering, which means it silently drops
    headlines/photos (seen with Samay e-paper PDFs: 'unknown colorspace R23', broken inline images)."""
    pymupdf.TOOLS.mupdf_display_errors(False)
    for page in doc:
        pymupdf.TOOLS.mupdf_warnings(reset=True)
        page.get_pixmap(dpi=15, alpha=False)
        if pymupdf.TOOLS.mupdf_warnings(reset=True):
            return True
    return False


def repair_pdf(data: bytes) -> bytes:
    """Rewrite a PDF with Poppler (pdftocairo), which renders these damaged pages correctly.

    Returns the original bytes if pdftocairo is unavailable or fails.
    """
    with tempfile.TemporaryDirectory() as td:
        src, dst = os.path.join(td, "in.pdf"), os.path.join(td, "out.pdf")
        with open(src, "wb") as f:
            f.write(data)
        try:
            subprocess.run(["pdftocairo", "-pdf", src, dst], capture_output=True, timeout=900)
            with open(dst, "rb") as f:
                out = f.read()
            fixed = pymupdf.open(stream=out, filetype="pdf")
            ok = fixed.page_count == pymupdf.open(stream=data, filetype="pdf").page_count
            return out if ok else data
        except Exception:
            return data


def ocrmypdf_preprocess(data: bytes) -> bytes:
    """Deskew/rotate scanned PDFs and add a searchable Odia text layer with OCRmyPDF.

    Returns the original bytes if OCRmyPDF is unavailable or fails.
    """
    if not config.USE_OCRMYPDF:
        return data
    with tempfile.TemporaryDirectory() as td:
        src, dst = os.path.join(td, "in.pdf"), os.path.join(td, "out.pdf")
        with open(src, "wb") as f:
            f.write(data)
        cmd = [
            "ocrmypdf", "-l", config.OCR_LANG, "--rotate-pages", "--deskew", "--skip-text",
            "--optimize", "0", "--output-type", "pdf", "--jobs", str(max(1, config.OCR_WORKERS)), src, dst,
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
            with open(dst, "rb") as f:
                return f.read()
        except Exception:
            return data


def render_page(page: pymupdf.Page, dpi: int, gray: bool = True) -> Image.Image:
    cs = pymupdf.csGRAY if gray else pymupdf.csRGB
    pix = page.get_pixmap(dpi=dpi, colorspace=cs, alpha=False)
    mode = "L" if gray else "RGB"
    return Image.frombytes(mode, (pix.width, pix.height), pix.samples)


def ocr_page(page: pymupdf.Page, dpi: int | None = None) -> PageOCR:
    """OCR one page with Tesseract (Odia + English) and return text grouped in layout blocks."""
    dpi = dpi or config.OCR_DPI
    img = render_page(page, dpi)
    data = pytesseract.image_to_data(
        img, lang=config.OCR_LANG, config="--psm 3", output_type=pytesseract.Output.DICT
    )
    scale = 72.0 / dpi
    groups: dict[int, dict] = {}
    for i, word in enumerate(data["text"]):
        if not word or not word.strip() or float(data["conf"][i]) < 0:
            continue
        b = data["block_num"][i]
        x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
        g = groups.setdefault(b, {"bbox": [x, y, x + w, y + h], "lines": {}})
        bb = g["bbox"]
        bb[0], bb[1], bb[2], bb[3] = min(bb[0], x), min(bb[1], y), max(bb[2], x + w), max(bb[3], y + h)
        key = (data["par_num"][i], data["line_num"][i])
        g["lines"].setdefault(key, []).append(word)
    blocks: list[Block] = []
    for n, (_, g) in enumerate(sorted(groups.items()), start=1):
        text = "\n".join(" ".join(ws) for _, ws in sorted(g["lines"].items()))
        if len(text.strip()) < 2:
            continue
        x0, y0, x1, y1 = (v * scale for v in g["bbox"])
        blocks.append(Block(id=n, bbox=(x0, y0, x1, y1), text=text))
    return PageOCR(index=page.number, width=page.rect.width, height=page.rect.height, blocks=blocks)


def page_preview_jpeg(page: pymupdf.Page, max_side: int = 2000) -> bytes:
    """A colour JPEG of the page sized for a vision model."""
    zoom = max_side / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()
