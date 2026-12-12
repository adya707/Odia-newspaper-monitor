"""End-to-end workflow:

upload -> validate -> (OCRmyPDF for scans) -> Tesseract Odia OCR -> Claude identifies & classifies
critical articles -> clip articles -> individual PDFs -> People's Problem PDF + Excel -> ZIP.
"""
from __future__ import annotations

import datetime as dt
import io
import logging
import re
import threading
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import anthropic
import pymupdf

from . import config
from .ai import analyze_page, resized_size
from .db import Article, Edition, Job, PageNote, session_scope
from .ocr import ocr_page, ocrmypdf_preprocess, is_scanned, validate_pdf
from .report_excel import build_excel
from .report_pdf import ArticleRef, build_report, build_single_article, clip_jpeg
from .storage import storage, user_key

log = logging.getLogger(__name__)
_running: dict[int, threading.Thread] = {}
# One job at a time: the free host has little memory, so further jobs wait in a queue.
_job_lock = threading.Lock()


# ----------------------------------------------------------------------------- helpers
def report_basename(report_date: dt.date) -> str:
    return f"{config.REPORT_TITLE}_{report_date.strftime('%d-%m-%Y')}"


def paper_order(name: str) -> int:
    low = [p.lower() for p in config.MONITORED_PAPERS]
    return low.index(name.lower()) if name.lower() in low else len(low)


def guess_paper_and_date(filename: str) -> tuple[str, dt.date | None]:
    """Guess newspaper name and date from names like 'Sakala_26-11-2026.pdf' or 'Samay 26.11.26.pdf'."""
    stem = re.sub(r"\.pdf$", "", filename, flags=re.I)
    paper = ""
    for p in config.MONITORED_PAPERS:
        if p.lower().replace(" ", "") in stem.lower().replace(" ", "").replace("_", ""):
            paper = p
            break
    if not paper:
        paper = re.split(r"[\s_\-\d]+", stem.strip())[0].title() if stem.strip() else ""
    date = None
    m = re.search(r"(\d{1,2})[.\-_/ ](\d{1,2})[.\-_/ ](\d{2,4})", stem)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        y = y + 2000 if y < 100 else y
        try:
            date = dt.date(y, mo, d)
        except ValueError:
            date = None
    return paper, date


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9 ._-]+", "", s).strip().replace(" ", "_") or "paper"


def _article_rect(page_rect: pymupdf.Rect, blocks: dict, ids: list[int], extra: list | None) -> pymupdf.Rect | None:
    text_rect = pymupdf.Rect()
    for i in ids:
        if i in blocks:
            text_rect |= pymupdf.Rect(blocks[i].bbox)
    extra_rect = pymupdf.Rect(extra) if extra else pymupdf.Rect()
    if extra_rect.is_empty or not extra_rect.is_valid:
        extra_rect = pymupdf.Rect()
    if text_rect.is_empty and extra_rect.is_empty:
        return None
    if text_rect.is_empty:
        rect = extra_rect
    elif extra_rect.is_empty:
        rect = text_rect
    else:
        # The model's box adds photos/headlines OCR missed; distrust it when far larger than the text.
        rect = text_rect | extra_rect if extra_rect.get_area() < 2.5 * text_rect.get_area() else text_rect
    rect = (rect + (-5, -5, 5, 5)) & page_rect
    return rect if rect.width > 20 and rect.height > 20 else None


# ----------------------------------------------------------------------------- processing
def _process_page(pdf_bytes: bytes, index: int, newspaper: str, pub_date: dt.date, status=None) -> dict:
    import time

    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    page = doc[index]
    n = doc.page_count
    if status:
        status(f"{newspaper}: reading text (OCR) on page {index + 1} of {n}")
    t0 = time.time()
    ocr = ocr_page(page)
    log.info("%s p%s OCR %.0fs, %d blocks", newspaper, index + 1, time.time() - t0, len(ocr.blocks))
    if status:
        status(f"{newspaper}: Claude is analysing page {index + 1} of {n}")
    t0 = time.time()
    w, h = resized_size(int(page.rect.width * 4), int(page.rect.height * 4))
    zoom = w / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    jpeg = pix.tobytes("jpeg", jpg_quality=82)
    result = analyze_page(jpeg, (pix.width, pix.height), ocr, newspaper, pub_date.strftime("%d.%m.%Y"), index + 1)
    log.info("%s p%s AI %.0fs, %d articles", newspaper, index + 1, time.time() - t0, len(result.get("articles", [])))
    blocks = {b.id: b for b in ocr.blocks}
    arts = []
    for a in result.get("articles", []):
        rect = _article_rect(page.rect, blocks, a.get("block_ids", []), a.get("extra_box_pt"))
        if rect is None:  # never drop a detected article; fall back to the whole page
            rect = page.rect
        a["rect"] = [rect.x0, rect.y0, rect.x1, rect.y1]
        arts.append(a)
    del pix, jpeg, ocr
    doc.close()
    _free_memory()
    printed = re.sub(r"\D", "", _odia_digits_to_ascii(result.get("printed_page", "")))
    return {"index": index, "printed_page": printed, "articles": arts,
            "excluded": result.get("excluded", []), "error": result.get("error", "")}


def _free_memory() -> None:
    """Drop MuPDF's resource cache and collect garbage (the free host has ~1 GB RAM)."""
    import gc

    try:
        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()


def _odia_digits_to_ascii(s: str) -> str:
    return s.translate(str.maketrans("୦୧୨୩୪୫୬୭୮୯", "0123456789"))


def process_edition(edition_id: int, progress_cb=None, status_cb=None) -> None:
    with session_scope() as s:
        ed = s.get(Edition, edition_id)
        ed.status = "running"
        key, user_id, job_id = ed.storage_key, ed.user_id, ed.job_id
        newspaper, pub_date = ed.newspaper, ed.pub_date
    data = storage.get(key)
    doc = validate_pdf(data)
    scanned = is_scanned(doc)
    if scanned:
        data = ocrmypdf_preprocess(data)
        storage.put(key.replace("/source.pdf", "/processed.pdf"), data)
        doc = pymupdf.open(stream=data, filetype="pdf")
    n = doc.page_count
    doc.close()
    with session_scope() as s:
        ed = s.get(Edition, edition_id)
        ed.page_count, ed.is_scanned = n, scanned

    # Resume support: skip pages that already finished successfully in an earlier attempt.
    with session_scope() as s:
        done_pages = {pn.pdf_page for pn in s.query(PageNote).filter(
            PageNote.edition_id == edition_id, PageNote.error == "").all()}
        seen = {re.sub(r"\s+", "", a.headline_or)[:60]
                for a in s.query(Article).filter(Article.edition_id == edition_id).all()}
        ed = s.get(Edition, edition_id)
        ed.pages_done = len(done_pages)
    todo = [i for i in range(n) if i + 1 not in done_pages]
    stop = threading.Event()  # set on errors that will repeat on every page (no credit, bad key)

    def work(i: int) -> dict:
        if stop.is_set():
            return {"index": i, "fatal": True, "error": "skipped after an earlier error"}
        try:
            return _process_page(data, i, newspaper, pub_date, status_cb)
        except Exception as e:  # record the page as failed; Resume will retry it
            log.exception("%s page %s failed", newspaper, i + 1)
            msg = str(e)
            fatal = isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)) or \
                "credit balance" in msg.lower()
            if fatal:
                stop.set()
            return {"index": i, "fatal": fatal, "error": msg[:500]}

    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, config.OCR_WORKERS)) as pool:
        futures = [pool.submit(work, i) for i in todo]
        for fut in as_completed(futures):
            res = fut.result()
            with session_scope() as s:
                s.query(PageNote).filter(PageNote.edition_id == edition_id,
                                         PageNote.pdf_page == res["index"] + 1).delete()
                if "articles" not in res:
                    errors.append(f"p.{res['index'] + 1}: {res['error']}")
                    s.add(PageNote(job_id=job_id, edition_id=edition_id, user_id=user_id,
                                   pdf_page=res["index"] + 1, included=0, excluded=[], error=res["error"]))
                    continue
                for a in res["articles"]:
                    sig = re.sub(r"\s+", "", a["headline_or"])[:60]
                    if sig and sig in seen:
                        continue
                    seen.add(sig)
                    s.add(Article(
                        job_id=job_id, edition_id=edition_id, user_id=user_id, newspaper=newspaper,
                        pub_date=pub_date, pdf_page=res["index"] + 1, printed_page=res["printed_page"],
                        headline_or=a["headline_or"], headline_en=a["headline_en"], summary_or=a["summary_or"],
                        summary_en=a["summary_en"], department=a["department"], category=a["category"],
                        location=a["location"], nature=a["nature"], criticism_type=a["criticism_type"],
                        strength=a["strength"], bbox=a["rect"],
                    ))
                s.add(PageNote(job_id=job_id, edition_id=edition_id, user_id=user_id, pdf_page=res["index"] + 1,
                               included=len(res["articles"]), excluded=res["excluded"], error=res["error"]))
                if not res["error"]:
                    s.get(Edition, edition_id).pages_done += 1
                else:
                    errors.append(f"p.{res['index'] + 1}: {res['error']}")
            if progress_cb:
                progress_cb()
    with session_scope() as s:
        ed = s.get(Edition, edition_id)
        if errors:
            ed.status = "failed"
            ed.error = f"{len(errors)} page(s) not processed - press Resume to retry them. First error: {errors[0]}"
        else:
            ed.status, ed.error = "done", ""


def edition_pdf_bytes(ed: Edition) -> bytes:
    processed = ed.storage_key.replace("/source.pdf", "/processed.pdf")
    return storage.get(processed) if ed.is_scanned and storage.exists(processed) else storage.get(ed.storage_key)


def build_job_reports(job_id: int) -> None:
    """(Re)build the People's Problem PDF, Excel, individual article PDFs and ZIP for a job."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        user_id, report_date = job.user_id, job.report_date
        editions = {e.id: e for e in job.editions}
        arts = [a for a in job.articles if not a.excluded]
        arts.sort(key=lambda a: (paper_order(a.newspaper), a.newspaper, a.pub_date, a.pdf_page,
                                 (a.bbox or [0, 0])[1], (a.bbox or [0, 0])[0]))
        src = {eid: edition_pdf_bytes(e) for eid, e in editions.items()}
        base = report_basename(report_date)
        refs, rows, singles = [], [], []
        for n, a in enumerate(arts, start=1):
            ref = ArticleRef(a.newspaper, a.pub_date, a.page_label, a.summary_or, src[a.edition_id],
                             a.pdf_page - 1, tuple(a.bbox))
            refs.append(ref)
            pdf_name = f"{n:02d}_{_safe(a.newspaper)}_{a.pub_date.strftime('%d-%m-%Y')}_p{_safe(a.page_label)}.pdf"
            single = build_single_article(ref)
            a.pdf_key = storage.put(user_key(user_id, f"job{job_id}", "articles", pdf_name), single)
            src_doc = pymupdf.open(stream=src[a.edition_id], filetype="pdf")
            a.clip_key = storage.put(
                user_key(user_id, f"job{job_id}", "clips", f"{a.id}.jpg"),
                clip_jpeg(src_doc[a.pdf_page - 1], pymupdf.Rect(a.bbox), dpi=110),
            )
            src_doc.close()
            _free_memory()
            singles.append((pdf_name, single))
            rows.append(dict(
                newspaper=a.newspaper, pub_date=a.pub_date, page=a.page_label, headline_or=a.headline_or,
                headline_en=a.headline_en, summary_or=a.summary_or, summary_en=a.summary_en,
                department=a.department, category=a.category, location=a.location, nature=a.nature,
                criticism_type=a.criticism_type, pdf_name=pdf_name,
            ))
        eds_sorted = sorted(editions.values(), key=lambda e: (paper_order(e.newspaper), e.newspaper, e.pub_date))
        papers = list(dict.fromkeys(f"{e.newspaper} ({e.pub_date:%d.%m.%Y})" for e in eds_sorted))
        pdf = build_report(report_date, papers, refs)
        quality = 1.0
        while len(pdf) > 45e6 and quality > 0.4:  # stay under the storage per-file limit (50 MB on free tiers)
            quality -= 0.2
            log.info("report PDF %.0f MB, re-rendering clippings at %.0f%%", len(pdf) / 1e6, quality * 100)
            pdf = build_report(report_date, papers, refs, quality)
        xlsx = build_excel(report_date, rows)
        log.info("report %s: PDF %.1f MB, Excel %.1f MB, %d article PDFs", base, len(pdf) / 1e6,
                 len(xlsx) / 1e6, len(singles))
        job.pdf_key = storage.put(user_key(user_id, f"job{job_id}", f"{base}.pdf"), pdf)
        job.excel_key = storage.put(user_key(user_id, f"job{job_id}", f"{base}.xlsx"), xlsx)
        job.zip_key = None  # the ZIP is assembled on demand (storage tiers limit object size)


def build_zip(job_id: int, user_id: int) -> tuple[str, bytes] | None:
    """Assemble Excel + report PDF + all article PDFs into one ZIP, on demand."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        if not job or job.user_id != user_id or not job.pdf_key:
            return None
        base = report_basename(job.report_date)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            if job.excel_key:
                z.writestr(f"{base}.xlsx", storage.get(job.excel_key))
            z.writestr(f"{base}.pdf", storage.get(job.pdf_key))
            for a in job.articles:
                if a.pdf_key and not a.excluded:
                    z.writestr(f"articles/{a.pdf_key.rsplit('/', 1)[-1]}", storage.get(a.pdf_key))
        return f"{base}.zip", buf.getvalue()


def run_job(job_id: int) -> None:
    if not _job_lock.acquire(blocking=False):
        with session_scope() as s:
            job = s.get(Job, job_id)
            job.status, job.message = "queued", "Waiting for the previous report to finish"
        _job_lock.acquire()
    try:
        _run_job(job_id)
    finally:
        _job_lock.release()


def _run_job(job_id: int) -> None:
    try:
        with session_scope() as s:
            job = s.get(Job, job_id)
            job.status, job.message, job.progress = "running", "Starting", 0.0
            edition_ids = [e.id for e in job.editions]
        if not config.AI_ENABLED:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured on the server.")

        def update(msg: str | None = None):
            with session_scope() as s:
                job = s.get(Job, job_id)
                total = sum(max(e.page_count, 1) for e in job.editions)
                done = sum(e.pages_done for e in job.editions)
                job.progress = min(0.95, 0.95 * done / total) if total else 0.0
                if msg:
                    job.message = msg

        for eid in edition_ids:
            with session_scope() as s:
                ed = s.get(Edition, eid)
                if ed.status == "done":  # already complete (Resume)
                    continue
                label = f"{ed.newspaper} {ed.pub_date:%d.%m.%Y}"
            update(f"Reading {label}")
            try:
                process_edition(eid, progress_cb=lambda: update(None), status_cb=update)
            except Exception as e:  # keep going with the other newspapers
                log.exception("edition %s failed", eid)
                with session_scope() as s:
                    ed = s.get(Edition, eid)
                    ed.status, ed.error = "failed", str(e)[:2000]
        update("Generating reports")
        build_job_reports(job_id)
        with session_scope() as s:
            job = s.get(Job, job_id)
            failed = [e for e in job.editions if e.status == "failed"]
            job.status = "done"
            job.progress = 1.0
            job.message = f"{len(job.articles)} articles found" + (
                f"; {len(failed)} newspaper(s) incomplete - press Resume" if failed else "")
            job.finished_at = dt.datetime.utcnow()
    except Exception as e:
        log.exception("job %s failed", job_id)
        with session_scope() as s:
            job = s.get(Job, job_id)
            job.status, job.message = "failed", f"{e}\n{traceback.format_exc()[-1500:]}"
    finally:
        _running.pop(job_id, None)


def start_job(job_id: int) -> None:
    """Run a job in a background thread inside the web process."""
    if job_id in _running and _running[job_id].is_alive():
        return
    t = threading.Thread(target=run_job, args=(job_id,), daemon=True, name=f"job-{job_id}")
    _running[job_id] = t
    t.start()


def recover_interrupted_jobs() -> None:
    """Mark jobs left 'running' by a restart so the user can re-run them."""
    with session_scope() as s:
        for job in s.query(Job).filter(Job.status.in_(["running", "queued"])).all():
            if job.id not in _running:
                job.status = "failed"
                job.message = "Interrupted by a server restart. Press 'Re-run' to process again."


def reset_job(job_id: int) -> None:
    """Clear previous results so a job can be processed again from its stored PDFs."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        for a in list(job.articles):
            s.delete(a)
        s.query(PageNote).filter(PageNote.job_id == job_id).delete()
        for e in job.editions:
            e.pages_done, e.status, e.error = 0, "queued", ""
        job.status, job.progress, job.message = "queued", 0.0, "Queued"
        job.pdf_key = job.excel_key = job.zip_key = None


def delete_job(job_id: int, user_id: int) -> bool:
    """Permanently delete a report run: database rows and all its stored files. Owner only."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        if not job or job.user_id != user_id or job_id in _running:
            return False
        s.query(PageNote).filter(PageNote.job_id == job_id).delete()
        s.query(Article).filter(Article.job_id == job_id).delete()
        s.query(Edition).filter(Edition.job_id == job_id).delete()
        s.delete(job)
    try:
        storage.delete_prefix(user_key(user_id, f"job{job_id}") + "/")
    except Exception:
        log.exception("could not delete files of job %s", job_id)
    return True


def resume_job(job_id: int) -> None:
    """Continue a run: keep finished pages, redo failed or missing pages, rebuild the report."""
    with session_scope() as s:
        job = s.get(Job, job_id)
        for e in job.editions:
            if e.status != "done":
                e.status = "queued"
        job.status, job.message = "queued", "Resuming"
