"""Process newspaper PDFs from the command line (useful for testing without the web UI).

python scripts/process_cli.py --user admin --date 26-11-2026 Sakala_26-11-2026.pdf "Samay 26.11.26.pdf"
Writes the report, Excel and ZIP into ./output/.
"""
import argparse
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import db, pipeline  # noqa: E402
from core.storage import storage, user_key  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("files", nargs="+")
ap.add_argument("--user", default="admin")
ap.add_argument("--date", help="reporting date DD-MM-YYYY (default today)")
ap.add_argument("--out", default="output")
args = ap.parse_args()
db.init_db()
report_date = dt.datetime.strptime(args.date, "%d-%m-%Y").date() if args.date else dt.date.today()
with db.session_scope() as s:
    u = s.query(db.User).filter(db.User.username == args.user).first()
    if not u:
        sys.exit(f"user {args.user} not found; create it with scripts/create_user.py")
    job = db.Job(user_id=u.id, report_date=report_date)
    s.add(job)
    s.flush()
    for i, f in enumerate(args.files, start=1):
        paper, date = pipeline.guess_paper_and_date(os.path.basename(f))
        key = storage.put(user_key(u.id, f"job{job.id}", f"ed{i}", "source.pdf"), open(f, "rb").read())
        s.add(db.Edition(job_id=job.id, user_id=u.id, newspaper=paper, pub_date=date or report_date,
                         filename=os.path.basename(f), storage_key=key))
    jid = job.id
print("processing job", jid)
pipeline.run_job(jid)
os.makedirs(args.out, exist_ok=True)
with db.session_scope() as s:
    job = s.get(db.Job, jid)
    print(job.status, job.message[:800])
    for k in (job.pdf_key, job.excel_key, job.zip_key):
        if k:
            path = os.path.join(args.out, os.path.basename(k))
            open(path, "wb").write(storage.get(k))
            print("wrote", path)
