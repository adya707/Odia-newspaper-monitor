"""Offline smoke test: runs the full pipeline with the AI step mocked (no API key needed).

Usage: python tests/smoke_mock.py <newspaper.pdf> [pages]
"""
import datetime as dt
import os
import sys
import tempfile

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-mock-0000000000000000")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import config, db, pipeline  # noqa: E402
from core.storage import storage, user_key  # noqa: E402

SUMMARY = ("କଟକ- ପରୀକ୍ଷା ପାଇଁ ଏହି ସାରାଂଶ: ଗ୍ରାମକୁ ରାସ୍ତା ଓ ପୋଲ ନଥିବାରୁ ଲୋକେ ହଇରାଣ ହେଉଛନ୍ତି ବୋଲି "
           "ଅଭିଯୋଗ ହୋଇଛି। ତୁରନ୍ତ ପଦକ୍ଷେପ ଦାବି ହୋଇଛି।")


def fake_analyze(jpeg, size, ocr, newspaper, pub_date, pdf_page):
    big = sorted(ocr.blocks, key=lambda b: -(b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1]))[:1]
    return {"printed_page": str(pdf_page), "excluded": [{"headline_en": "Cricket news", "reason": "sports"}], "articles": [{
        "block_ids": [b.id for b in big], "extra_box_pt": None, "headline_or": big[0].text[:40] if big else "",
        "headline_en": "Test headline", "summary_or": SUMMARY, "summary_en": "Cuttack - test summary.",
        "department": "Works", "category": "Roads, Bridges & Infrastructure", "location": "Cuttack",
        "nature": "Test", "criticism_type": "Indirect", "strength": "Mild"}]}


pipeline.analyze_page = fake_analyze
db.init_db()
src = sys.argv[1]
pages = int(sys.argv[2]) if len(sys.argv) > 2 else 2
import pymupdf  # noqa: E402
d = pymupdf.open(src)
d.select(list(range(min(pages, d.page_count))))
data = d.tobytes()
with db.session_scope() as s:
    u = db.User(username="t", password_hash="x")
    s.add(u); s.flush()
    job = db.Job(user_id=u.id, report_date=dt.date.today())
    s.add(job); s.flush()
    paper, date = pipeline.guess_paper_and_date(os.path.basename(src))
    key = storage.put(user_key(u.id, f"job{job.id}", "ed1", "source.pdf"), data)
    s.add(db.Edition(job_id=job.id, user_id=u.id, newspaper=paper or "Test", pub_date=date or dt.date.today(),
                     filename=os.path.basename(src), storage_key=key))
    jid = job.id
pipeline.run_job(jid)
with db.session_scope() as s:
    job = s.get(db.Job, jid)
    print(job.status, job.message[:500])
    out = sys.argv[3] if len(sys.argv) > 3 else "/tmp/smoke"
    for k in (job.pdf_key, job.excel_key, job.zip_key):
        if k:
            open(os.path.join(out, os.path.basename(k)), "wb").write(storage.get(k)); print("wrote", k)
