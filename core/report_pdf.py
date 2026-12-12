"""People's Problem PDF, reproducing the sample layout exactly.

Sample layout (A4 portrait, 595 x 842 pt):
- Running header "People's Problem" (Calibri 12) top-left, page number bottom-left (bold 16).
- Cover: "People's Problem" and the report date ("09 Dec 2026") large and bold, centred,
  followed by the list of newspapers in small serif type.
- One page per article: a 2-column bordered table (Name of the Paper / Date / Page),
  the article clipping centred below it, then "ସଂକ୍ଷେପରେ-" (bold, 14) above a rule and the
  Odia summary in bold 12, justified.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pymupdf

from . import config

A4 = pymupdf.paper_rect("a4")  # 595 x 842
LEFT, RIGHT = 36.0, 560.3
COL_SPLIT = 298.1
TABLE_TOP, ROW_H = 52.9, 27.35
FONT_DIR = config.FONTS_DIR
CARLITO = str(FONT_DIR / "Carlito-Regular.ttf")
CARLITO_B = str(FONT_DIR / "Carlito-Bold.ttf")
_carlito_b = pymupdf.Font(fontfile=CARLITO_B)
_tiro = pymupdf.Font("tiro")

ODIA_CSS = f"""
@font-face {{font-family: odia; src: url(NotoSansOriya-Bold.ttf);}}
* {{font-family: odia; font-weight: bold; font-size: 12px; line-height: 1.25; text-align: justify; margin: 0;}}
"""
_archive = pymupdf.Archive(str(FONT_DIR))


@dataclass
class ArticleRef:
    """What one report page needs."""

    newspaper: str
    pub_date: dt.date
    page_label: str
    summary_or: str
    src_pdf: bytes
    pdf_page_index: int  # 0-based page in src_pdf
    rect: tuple[float, float, float, float]  # clip in PDF points


def _header_footer(page: pymupdf.Page, page_no: int) -> None:
    page.insert_font(fontname="carlito", fontfile=CARLITO)
    page.insert_text((36, 34.5), config.REPORT_TITLE + " ", fontname="carlito", fontsize=12)
    page.insert_text((36, 828), str(page_no), fontname="tibo", fontsize=16)


def _centered(page: pymupdf.Page, y: float, text: str, font: pymupdf.Font, fontname: str, size: float):
    w = font.text_length(text, fontsize=size)
    page.insert_text(((A4.width - w) / 2, y), text, fontname=fontname, fontsize=size)


def add_cover(doc: pymupdf.Document, report_date: dt.date, papers: list[str]) -> None:
    page = doc.new_page(width=A4.width, height=A4.height)
    _header_footer(page, doc.page_count)
    page.insert_font(fontname="carlitob", fontfile=CARLITO_B)
    _centered(page, 151, config.REPORT_TITLE, _carlito_b, "carlitob", 36)
    _centered(page, 421, report_date.strftime("%d %b %Y"), _carlito_b, "carlitob", 36)
    # "Newspapers read" block just below the date
    _centered(page, 458, "Newspapers read", _carlito_b, "carlitob", 13)
    size, width = 11.0, RIGHT - LEFT
    lines, cur = [], ""
    for p in papers:
        cand = f"{cur}, {p}" if cur else p
        if _tiro.text_length(cand, fontsize=size) > width and cur:
            lines.append(cur + ",")
            cur = p
        else:
            cur = cand
    if cur:
        lines.append(cur)
    for i, ln in enumerate(lines):
        _centered(page, 476 + i * 15, ln, _tiro, "tiro", size)


def _draw_table(page: pymupdf.Page, rows: list[tuple[str, str]]) -> float:
    y = TABLE_TOP
    shape = page.new_shape()
    for label, value in rows:
        shape.draw_rect(pymupdf.Rect(LEFT, y, COL_SPLIT, y + ROW_H))
        shape.draw_rect(pymupdf.Rect(COL_SPLIT, y, RIGHT, y + ROW_H))
        page.insert_text((LEFT + 4, y + 17.5), label, fontname="tiro", fontsize=12)
        page.insert_text((COL_SPLIT + 4, y + 17.5), value, fontname="tiro", fontsize=12)
        y += ROW_H
    shape.finish(color=(0, 0, 0), width=1)
    shape.commit()
    return y


def add_article_page(doc: pymupdf.Document, art: ArticleRef, src: pymupdf.Document | None = None,
                     quality: float = 1.0) -> None:
    page = doc.new_page(width=A4.width, height=A4.height)
    _header_footer(page, doc.page_count)
    table_bottom = _draw_table(
        page,
        [
            ("Name of the Paper", art.newspaper),
            ("Date", art.pub_date.strftime("%d.%m.%Y")),
            ("Page", art.page_label),
        ],
    )

    # Summary block at the bottom, as in the sample.
    summary = (art.summary_or or "").strip()
    heading_y = 680.0
    text_rect = pymupdf.Rect(LEFT - 0.6, 704, RIGHT - 1.5, 806)
    if summary:
        # Grow upwards if the summary is long.
        probe = pymupdf.open()
        pp = probe.new_page(width=A4.width, height=2000)
        spare, _ = pp.insert_htmlbox(pymupdf.Rect(text_rect.x0, 0, text_rect.x1, 2000), _html(summary),
                                     css=ODIA_CSS, archive=_archive)
        needed = 2000 - spare + 4
        if needed > text_rect.height:
            shift = min(needed - text_rect.height, 150)
            heading_y -= shift
            text_rect.y0 -= shift
    page.insert_htmlbox(pymupdf.Rect(37, heading_y - 6, 300, heading_y + 24),
                        '<p style="font-size:14px;text-align:left">ସଂକ୍ଷେପରେ-</p>', css=ODIA_CSS, archive=_archive)
    rule_y = heading_y + 22
    page.draw_line((35.4, rule_y), (558.7, rule_y), color=(0, 0, 0), width=1.417)
    if summary:
        page.insert_htmlbox(text_rect, _html(summary), css=ODIA_CSS, archive=_archive, scale_low=0.6)

    # Clipping centred between table and summary heading.
    own = src is None
    src = src or pymupdf.open(stream=art.src_pdf, filetype="pdf")
    clip = pymupdf.Rect(art.rect) & src[art.pdf_page_index].rect
    avail = pymupdf.Rect(LEFT, table_bottom + 14, RIGHT - 1, heading_y - 10)
    scale = min(avail.width / clip.width, avail.height / clip.height)
    w, h = clip.width * scale, clip.height * scale
    x0 = avail.x0 + (avail.width - w) / 2
    y0 = avail.y0 + (avail.height - h) / 2
    # Render just sharp enough for the space it fills (about 170 dpi as printed) to keep files small.
    dpi = max(60, min(config.CLIP_DPI, int(170 * scale * quality)))
    page.insert_image(pymupdf.Rect(x0, y0, x0 + w, y0 + h), stream=clip_jpeg(src[art.pdf_page_index], clip, dpi))
    if own:
        src.close()


def clip_jpeg(page: pymupdf.Page, clip: pymupdf.Rect, dpi: int | None = None) -> bytes:
    """Rasterise one article region of a newspaper page as a JPEG (the sample uses image clippings)."""
    pix = page.get_pixmap(dpi=dpi or config.CLIP_DPI, clip=clip, alpha=False)
    return pix.tobytes("jpeg", jpg_quality=78)


def _html(text: str) -> str:
    import html

    return "<p>" + html.escape(text).replace("\n", "<br>") + "</p>"


def build_report(report_date: dt.date, papers: list[str], articles: list[ArticleRef], quality: float = 1.0) -> bytes:
    doc = pymupdf.open()
    add_cover(doc, report_date, papers)
    cache: dict[int, pymupdf.Document] = {}
    for a in articles:
        key = id(a.src_pdf)
        if key not in cache:
            cache[key] = pymupdf.open(stream=a.src_pdf, filetype="pdf")
        add_article_page(doc, a, cache[key], quality)
        pymupdf.TOOLS.store_shrink(100)
    for d in cache.values():
        d.close()
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


def build_single_article(art: ArticleRef) -> bytes:
    doc = pymupdf.open()
    add_article_page(doc, art)
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out
