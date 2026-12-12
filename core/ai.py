"""Article identification and classification with Claude (Anthropic API).

For each newspaper page Claude receives the page image plus the Tesseract OCR text split into
numbered layout blocks. It groups blocks into articles, keeps only articles that criticise the
Government or raise public grievances, and fills every report field. Article positions come back
as block ids (precise, from OCR) plus an optional pixel box for photos/headlines OCR missed.
"""
from __future__ import annotations

import base64
import json
import logging
import math

import anthropic

from . import config
from .ocr import PageOCR

log = logging.getLogger(__name__)

# Claude 4.7+ processes images up to 2576 px on the long edge and 4784 visual tokens.
MAX_EDGE, MAX_TOKENS = 2576, 4784


def resized_size(width: int, height: int, max_edge: int = MAX_EDGE, max_tokens: int = MAX_TOKENS):
    """The size Claude would resize an image to; we send exactly this size so pixel coords map 1:1."""

    def fits(w, h):
        return (
            math.ceil(w / 28) * 28 <= max_edge
            and math.ceil(h / 28) * 28 <= max_edge
            and math.ceil(w / 28) * math.ceil(h / 28) <= max_tokens
        )

    if fits(width, height):
        return width, height
    if height > width:
        h, w = resized_size(height, width, max_edge, max_tokens)
        return w, h
    aspect = width / height
    lo, hi = 1, width
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)):
            lo = mid
        else:
            hi = mid
    return lo, max(round(lo / aspect), 1)


ARTICLE_SCHEMA = {
    "type": "object",
    "properties": {
        "printed_page": {
            "type": "string",
            "description": "Page number printed on the newspaper page (folio), as digits; empty if not visible.",
        },
        "excluded": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"headline_en": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["headline_en", "reason"],
                "additionalProperties": False,
            },
        },
        "articles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "block_ids": {"type": "array", "items": {"type": "integer"}},
                    "extra_box_px": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "[x0,y0,x1,y1] pixel box in the page image covering the whole article incl. headline and photo",
                    },
                    "headline_or": {"type": "string"},
                    "headline_en": {"type": "string"},
                    "summary_or": {"type": "string"},
                    "summary_en": {"type": "string"},
                    "department": {"type": "string"},
                    "category": {"type": "string", "enum": config.CATEGORIES},
                    "location": {"type": "string"},
                    "nature": {"type": "string"},
                    "criticism_type": {"type": "string", "enum": ["Direct", "Indirect"]},
                    "strength": {"type": "string", "enum": ["Strong", "Moderate", "Mild"]},
                },
                "required": [
                    "block_ids", "extra_box_px", "headline_or", "headline_en", "summary_or", "summary_en",
                    "department", "category", "location", "nature", "criticism_type", "strength",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["printed_page", "articles", "excluded"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are a media-monitoring analyst for the Government of Odisha. You read Odia newspapers and prepare the daily "People's Problem" report: a list of news items that criticise the Government or raise public grievances, so that the departments concerned can act.

Your task has two steps.

STEP 1 - Go through the WHOLE page systematically, column by column, top to bottom, and consider EVERY news item: lead stories, district/local news, single-column briefs, boxed items, photo-captions with text, letters to the editor, and editorials/opinion pieces. Do not stop after the first few.

STEP 2 - For each item decide: does it, directly or indirectly, criticise the Government or raise a public grievance or concern? It qualifies if it is against, critical of, or raises concerns about ANY of:
1. Government and government departments (State or Central government, ministers, collectors, BDOs, tahasildars, block/district administration, municipalities/NACs, panchayats, police, government hospitals, schools, offices, PSUs, boards and corporations).
2. Government policies and decisions.
3. Government schemes and their implementation (PMAY/Biju Pucca Ghar, MGNREGA, PDS/ration, pensions and allowances, Mission Shakti, BSKY/Ayushman, Jal Jeevan, scholarships, mid-day meal, etc.): wrong selection, denial, delay, irregularity, poor quality.
4. Public grievances and citizen problems: people suffering, complaining, protesting or demanding something that the administration is responsible for.
5. Corruption and administrative irregularities: bribery, misuse of funds, illegal mining/sand/liquor/encroachment continuing under official watch, negligence, inaction.
6. Government project delays and failures: unfinished or abandoned roads, bridges, buildings, hostels, irrigation, water projects; poor construction quality.
7. Public service delivery issues: absent doctors or teachers, staff shortage, closed offices, no ambulance, no electricity, no drinking water, paddy procurement problems, token problems.
8. Infrastructure, health, education and other civic issues: bad roads, waterlogging, garbage, pollution, stray animals, street lights, school buildings, hospital conditions, etc.

Direct criticism = the article blames or accuses the Government, a department or officials, or reports protests/demands against them.
Indirect criticism = the article describes a problem, hardship, shortage, delay or demand that implies failure of a government body, even if no official is named or blamed (e.g. "village has no road even after 75 years", "patients sleep on the floor at the CHC", "farmers forced into distress sale").
Both qualify. Opposition statements, memoranda, protests, road blockades, gheraos and demands to the administration qualify. When an item is borderline, INCLUDE it with strength "Mild" (the user can remove false positives; a missed article cannot be recovered).

Does NOT qualify (exclude): pure crime or accident reports with no administrative-failure angle; government announcements, achievements, inaugurations and speeches praising work; routine meetings with no problem raised; sports, entertainment, astrology, business/market news; national or international news with no grievance angle; obituaries; advertisements and notices.

Rules:
- Never present allegations as proven facts. Use "alleged", "reportedly", "according to residents", "it is alleged" (Odia: "ଅଭିଯୋଗ ହୋଇଛି", "ଦାବି ହୋଇଛି", "ବୋଲି କୁହାଯାଉଛି").
- Use only what the article says. Do not invent names, numbers or places. OCR text may contain errors; use the page image to confirm.
- One entry per article. If an article continues on another page ("ଶେଷାଂଶ ... ପୃଷ୍ଠାରେ"), include the part on this page.
- List every news item you looked at but did NOT include in "excluded", with its English headline and a reason of at most 10 words. Every item on the page must appear in either "articles" or "excluded".

Fields:
- block_ids: ids of ALL OCR blocks belonging to the article (headline, byline, body, photo caption).
- extra_box_px: pixel box [x0,y0,x1,y1] in the supplied page image enclosing the entire article including headline and photographs. Always fill it.
- headline_or: the headline exactly as printed in Odia (main headline; add the sub-headline after " - " if there is one).
- headline_en: English translation of the headline.
- summary_or: Odia summary in the exact house style of the report: start with the place-name dateline followed by "- ", then 2-3 factual sentences that say what the problem is, who is affected, since when, and what demand/allegation has been raised; end with "।". Examples of the house style:
  "ପଟ୍ଟାମୁଣ୍ଡାଇ- କେନ୍ଦ୍ରାପଡ଼ା ଜିଲ୍ଲା ପଟ୍ଟାମୁଣ୍ଡାଇ ବ୍ଲକର ୩୧ଟି ପଞ୍ଚାୟତରେ ପ୍ରଧାନମନ୍ତ୍ରୀ ଆବାସ ଯୋଜନା ଚୟନରେ ଅନିୟମିତତା ଅଭିଯୋଗ ହୋଇଛି; ୩ ମହଲା କୋଠା ଥିବା ଲୋକ ଘର ପାଉଥିବା ବେଳେ ସାନଜରିଆ, ସଂସାରଫଳ, ଶ୍ରୀରାମପୁର ଓ ଭୋଇପଡ଼ାର ଗରିବ ପରିବାର ବଞ୍ଚିତ ଅଛନ୍ତି। ବିଧାୟକ ଧ୍ରୁବ ସାହୁ ଓ ବ୍ଲକ ଅଧ୍ୟକ୍ଷ ପ୍ରଦ୍ୟୁମ୍ନ ସାମନ୍ତରାୟ ଉଚ୍ଚସ୍ତରୀୟ ତଦନ୍ତ ଦାବି କରିଛନ୍ତି।"
  "ବ୍ରହ୍ମପୁର- ଏମ୍‌କେସିଜି (MKCG) ମେଡିକାଲ କଲେଜ ଛାତ୍ରଙ୍କ ପାଇଁ ୨୨.୬୩ କୋଟି ଟଙ୍କାରେ ନିର୍ମିତ ୩୦୦ ଶଯ୍ୟା ବିଶିଷ୍ଟ ହଷ୍ଟେଲ୍ ୨୦୨୬ ଜୁନ୍‌ରେ ସରିଥିଲେ ମଧ୍ୟ ଅଗ୍ନି ସୁରକ୍ଷା ପ୍ରମାଣପତ୍ର ଅଭାବରୁ ୫ ମାସ ଧରି ହସ୍ତାନ୍ତର ହୋଇନାହିଁ; ଫଳରେ ଏମ୍‌ବିବିଏସ୍ ଛାତ୍ର ରୋଗୀଙ୍କ କ୍ୟାବିନ୍ ବ୍ଲକ୍‌ରେ ରହୁଛନ୍ତି।"
  "ପରଜଙ୍ଗ- ଢେଙ୍କାନାଳ ଜିଲ୍ଲା ପରଜଙ୍ଗ ବ୍ଲକର ୨୯ ପଞ୍ଚାୟତ ଓ କଙ୍କଡ଼ାହାଡ଼ର ୫ ପଞ୍ଚାୟତବାସୀ ନିର୍ଭର କରୁଥିବା ପରଜଙ୍ଗ ଗୋଷ୍ଠୀ ସ୍ୱାସ୍ଥ୍ୟ କେନ୍ଦ୍ରରେ ବିଶେଷଜ୍ଞ ଡାକ୍ତର ଅଭାବ, ଅଚଳ ମାତୃ-ଅସ୍ତ୍ରୋପଚାର କକ୍ଷ ଓ ଅପରିଷ୍କାର ଶୌଚାଳୟ ଯୋଗୁଁ ରୋଗୀ ହଇରାଣ ହେଉଛନ୍ତି। ତୁରନ୍ତ ସୁଧାର ଦାବି ହୋଇଛି।"
- summary_en: the same summary in clear English, same structure ("Pattamundai - ...").
- department: the Government department(s) concerned, e.g. "Panchayati Raj & Drinking Water", "Health & Family Welfare", "School & Mass Education", "Works", "Housing & Urban Development", "Agriculture & Farmers' Empowerment", "Food Supplies & Consumer Welfare", "Energy", "Home (Police)", "Revenue & Disaster Management", "Excise", "Women & Child Development", "SSEPD", "Forest & Environment", district administration, etc.
- category: one value from the allowed list.
- location: village/town, block, district as given (in English).
- nature: one short English phrase describing the criticism or grievance, e.g. "Alleged irregularities in PMAY beneficiary selection".
- criticism_type: Direct (Government/officials explicitly blamed) or Indirect (grievance implying failure).
- strength: Strong, Moderate or Mild.

If the page has no qualifying article, return an empty "articles" list (but still fill "excluded"). Return only the JSON."""


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(max_retries=4, timeout=600)


def analyze_page(
    page_jpeg: bytes,
    img_size: tuple[int, int],
    ocr: PageOCR,
    newspaper: str,
    pub_date: str,
    pdf_page: int,
) -> dict:
    """Return {"printed_page": str, "articles": [...]} for one newspaper page."""
    w_px, h_px = img_size
    sx, sy = w_px / ocr.width, h_px / ocr.height
    lines = []
    for b in ocr.blocks:
        x0, y0, x1, y1 = b.bbox
        box = f"{int(x0 * sx)},{int(y0 * sy)},{int(x1 * sx)},{int(y1 * sy)}"
        lines.append(f"[{b.id}] box_px=({box})\n{b.text}")
    blocks_text = "\n\n".join(lines) if lines else "(OCR found no text on this page)"

    user_text = (
        f"Newspaper: {newspaper}\nPublication date: {pub_date}\nPDF page: {pdf_page}\n"
        f"Page image size: {w_px}x{h_px} px.\n\n"
        f"OCR blocks (id, pixel box in the image, Odia text):\n\n{blocks_text}\n\n"
        "Identify the qualifying articles on this page and return the JSON."
    )
    with _client().beta.messages.stream(
        model=config.ANTHROPIC_MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM_PROMPT,
        output_config={
            "effort": config.ANTHROPIC_EFFORT,
            "format": {"type": "json_schema", "schema": ARTICLE_SCHEMA},
        },
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": base64.standard_b64encode(page_jpeg).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": user_text},
                ],
            }
        ],
    ) as stream:
        resp = stream.get_final_message()
    log.info("%s p%s tokens in=%s out=%s stop=%s", newspaper, pdf_page, resp.usage.input_tokens,
             resp.usage.output_tokens, resp.stop_reason)
    if resp.stop_reason == "refusal":
        log.warning("Model declined page %s of %s", pdf_page, newspaper)
        return {"printed_page": "", "articles": [], "excluded": [], "error": "model declined this page"}
    if resp.stop_reason == "max_tokens":
        log.warning("Output truncated on page %s of %s", pdf_page, newspaper)
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log.error("Invalid JSON for page %s of %s", pdf_page, newspaper)
        return {"printed_page": "", "articles": [], "excluded": [], "error": "unreadable AI response"}

    # Convert pixel boxes back to PDF points.
    for a in data.get("articles", []):
        box = a.get("extra_box_px") or []
        if len(box) == 4:
            x0, y0, x1, y1 = box
            a["extra_box_pt"] = [x0 / sx, y0 / sy, x1 / sx, y1 / sy]
        else:
            a["extra_box_pt"] = None
    return data
