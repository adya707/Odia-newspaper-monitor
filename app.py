"""Odia Newspaper Monitoring System - People's Problem (Streamlit web app)."""
from __future__ import annotations

import datetime as dt
import logging

import pandas as pd
import plotly.express as px
import streamlit as st

from core import config
from core.auth import authenticate, create_user, ensure_admin, set_password
from core.db import Article, Edition, Job, PageNote, User, init_db, session_scope
from core.ocr import PDFValidationError, validate_pdf
from core.pipeline import (
    build_job_reports, build_zip, delete_job, guess_paper_and_date, resume_job, paper_order, recover_interrupted_jobs, report_basename, reset_job,
    start_job,
)
from core.storage import storage, user_key

logging.basicConfig(level=logging.INFO)
from core import applog  # noqa: E402

applog.install()
st.set_page_config(page_title="People's Problem - Odia Newspaper Monitor", page_icon="📰", layout="wide")
BAR = "#257de0"


@st.cache_resource
def _startup() -> bool:
    init_db()
    ensure_admin()
    recover_interrupted_jobs()
    return True


_startup()


# ----------------------------------------------------------------------------- auth
def login_view() -> None:
    st.title("📰 People's Problem")
    st.caption("Odia Newspaper Monitoring System")
    with st.form("login"):
        u = st.text_input("Username")
        p = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            user = authenticate(u, p)
            if user:
                st.session_state.user = user
                st.rerun()
            st.error("Wrong username or password.")


if "user" not in st.session_state:
    login_view()
    st.stop()

USER = st.session_state.user
UID = USER["id"]


def owned_job(job_id: int, s) -> Job | None:
    job = s.get(Job, job_id)
    return job if job and job.user_id == UID else None


def download(label: str, key: str | None, filename: str, mime: str, k: str) -> None:
    if key and key.startswith(f"u{UID}/") and storage.exists(key):
        st.download_button(label, storage.get(key), file_name=filename, mime=mime, key=k)


# ----------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.markdown(f"**{USER['full_name'] or USER['username']}**")
    pages = ["Upload & Process", "Reports", "Articles", "Dashboard"]
    if USER["is_admin"]:
        pages += ["Users", "Activity log"]
    pages.append("My account")
    view = st.radio("Menu", pages, label_visibility="collapsed")
    if st.button("Sign out"):
        st.session_state.clear()
        st.rerun()
    if not config.AI_ENABLED:
        st.warning("ANTHROPIC_API_KEY is not set on the server; processing is disabled.")
    if USER["is_admin"]:
        db_kind = "PostgreSQL" if config.DATABASE_URL.startswith("postgres") else "SQLite (temporary)"
        st.caption(f"Database: {db_kind} · Files: {config.STORAGE_BACKEND}")
        if not config.DATABASE_URL.startswith("postgres") or config.STORAGE_BACKEND != "s3":
            st.warning("Data is stored on the app's temporary disk and is lost on restart. "
                       "Set DATABASE_URL and STORAGE_BACKEND=s3 in Secrets.")


# ----------------------------------------------------------------------------- upload
def upload_view() -> None:
    st.header("Upload newspapers")
    st.write("Upload one or more Odia newspaper PDFs (scanned or text). Check the newspaper name and date, "
             "then press **Process**.")
    files = st.file_uploader("Newspaper PDFs", type=["pdf"], accept_multiple_files=True)
    report_date = st.date_input("Reporting date (used in the report title and file name)", value=dt.date.today(),
                                format="DD/MM/YYYY")
    if not files:
        _active_jobs()
        return
    rows = []
    for f in files:
        paper, date = guess_paper_and_date(f.name)
        rows.append({"File": f.name, "Newspaper": paper, "Publication date": date or report_date})
    edited = st.data_editor(
        pd.DataFrame(rows),
        column_config={
            "File": st.column_config.TextColumn(disabled=True),
            "Newspaper": st.column_config.SelectboxColumn(
                options=sorted(set(config.MONITORED_PAPERS) | {r["Newspaper"] for r in rows if r["Newspaper"]}),
                required=True),
            "Publication date": st.column_config.DateColumn(format="DD.MM.YYYY", required=True),
        },
        hide_index=True, width="stretch", key="editor",
    )
    if st.button("Process", type="primary", disabled=not config.AI_ENABLED):
        problems, valid = [], []
        for f, (_, r) in zip(files, edited.iterrows()):
            data = f.getvalue()
            try:
                validate_pdf(data).close()
            except PDFValidationError as e:
                problems.append(f"{f.name}: {e}")
                continue
            if not r["Newspaper"]:
                problems.append(f"{f.name}: newspaper name missing")
                continue
            pub = r["Publication date"]
            pub = pub.date() if hasattr(pub, "date") else pub
            valid.append((f.name, data, r["Newspaper"], pub))
        for p in problems:
            st.error(p)
        if valid:
            with session_scope() as s:
                job = Job(user_id=UID, report_date=report_date, status="queued", message="Queued")
                s.add(job)
                s.flush()
                for i, (name, data, paper, pub) in enumerate(valid, start=1):
                    key = storage.put(user_key(UID, f"job{job.id}", f"ed{i}", "source.pdf"), data)
                    s.add(Edition(job_id=job.id, user_id=UID, newspaper=paper, pub_date=pub, filename=name,
                                  storage_key=key))
                jid = job.id
            start_job(jid)
            st.success(f"Processing {len(valid)} newspaper(s). You can leave this page; results appear under Reports.")
    _active_jobs()


@st.fragment(run_every=5)
def _active_jobs() -> None:
    with session_scope() as s:
        jobs = s.query(Job).filter(Job.user_id == UID, Job.status.in_(["queued", "running"])).all()
        if not jobs:
            return
        st.subheader("In progress")
        for j in jobs:
            eds = ", ".join(f"{e.newspaper} ({e.pages_done}/{e.page_count or '?'} pages)" for e in j.editions)
            st.progress(j.progress, text=f"Report {j.report_date:%d.%m.%Y}: {j.message}. {eds}")


# ----------------------------------------------------------------------------- reports
def _running_ids() -> set[int]:
    from core.pipeline import _running

    return {k for k, t in _running.items() if t.is_alive()}


def reports_view() -> None:
    st.header("Reports")
    _active_jobs()
    with session_scope() as s:
        jobs = s.query(Job).filter(Job.user_id == UID).order_by(Job.created_at.desc()).limit(100).all()
        if not jobs:
            st.info("No reports yet. Upload newspapers to create one.")
            return
        for j in jobs:
            base = report_basename(j.report_date)
            n = sum(1 for a in j.articles if not a.excluded)
            papers = ", ".join(sorted({e.newspaper for e in j.editions}, key=paper_order))
            with st.expander(f"{base}  ·  {papers}  ·  {n} articles  ·  {j.status}", expanded=(j == jobs[0])):
                st.caption(f"Created {j.created_at:%d.%m.%Y %H:%M} UTC. {j.message}")
                for e in j.editions:
                    if e.status == "failed":
                        st.error(f"{e.filename}: {e.error[:300]}")
                c1, c2, c3, c4, c5, c6 = st.columns(6)
                with c1:
                    download("⬇ Excel report", j.excel_key, f"{base}.xlsx",
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"x{j.id}")
                with c2:
                    download("⬇ People's Problem PDF", j.pdf_key, f"{base}.pdf", "application/pdf", f"p{j.id}")
                with c3:
                    if j.pdf_key:
                        zk = f"zip{j.id}"
                        if zk in st.session_state:
                            name, data = st.session_state[zk]
                            st.download_button("⬇ Save ZIP", data, file_name=name, mime="application/zip",
                                               key=f"z{j.id}")
                        elif st.button("📦 Prepare ZIP", key=f"pz{j.id}", help="Excel + PDF + all article PDFs"):
                            with st.spinner("Preparing ZIP..."):
                                res = build_zip(j.id, UID)
                            if res:
                                st.session_state[zk] = res
                                st.rerun()
                with c6:
                    incomplete = any(e.status != "done" for e in j.editions)
                    if j.status == "failed" and not incomplete and j.id not in _running_ids() and \
                            st.button("🔄 Rebuild report", key=f"rb{j.id}",
                                      help="Make the Excel/PDF again from the articles already found"):
                        with st.spinner("Rebuilding report..."):
                            build_job_reports(j.id)
                        with session_scope() as s2:
                            jj = s2.get(Job, j.id)
                            jj.status, jj.progress = "done", 1.0
                            jj.message = f"{sum(1 for a in jj.articles if not a.excluded)} articles found"
                        st.rerun()
                    if j.status in ("done", "failed") and incomplete and j.id not in _running_ids() and \
                            st.button("▶ Resume", key=f"res{j.id}", help="Redo only the pages that failed"):
                        resume_job(j.id)
                        start_job(j.id)
                        st.rerun()
                with c4:
                    if j.status in ("done", "failed") and st.button("Re-run", key=f"r{j.id}",
                                                                     help="Start again from the first page"):
                        reset_job(j.id)
                        start_job(j.id)
                        st.rerun()
                with c5:
                    if j.status in ("done", "failed", "queued") and j.id not in _running_ids():
                        with st.popover("🗑 Delete"):
                            st.write("Delete this run, its uploaded newspapers, report files and articles? "
                                     "This cannot be undone.")
                            if st.button("Yes, delete permanently", key=f"d{j.id}", type="primary"):
                                if delete_job(j.id, UID):
                                    st.success("Deleted.")
                                    st.rerun()
                                else:
                                    st.error("Could not delete (it may still be running).")
                notes = s.query(PageNote).filter(PageNote.job_id == j.id, PageNote.user_id == UID).all()
                if notes:
                    eds = {e.id: e.newspaper for e in j.editions}
                    errs = [n for n in notes if n.error]
                    if errs:
                        st.warning("Pages with problems: " + "; ".join(
                            f"{eds.get(n.edition_id)} p.{n.pdf_page}: {n.error}" for n in errs))
                    with st.popover("Items the AI left out (check for misses)"):
                        rows = [dict(Newspaper=eds.get(n.edition_id), Page=n.pdf_page, Headline=x.get("headline_en", ""),
                                     Reason=x.get("reason", ""))
                                for n in sorted(notes, key=lambda n: (n.edition_id, n.pdf_page))
                                for x in (n.excluded or [])]
                        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
                arts = sorted([a for a in j.articles if not a.excluded and a.pdf_key],
                              key=lambda a: (paper_order(a.newspaper), a.pdf_page))
                if arts:
                    st.markdown("**Individual article PDFs**")
                    for a in arts:
                        name = a.pdf_key.rsplit("/", 1)[-1]
                        cc1, cc2 = st.columns([5, 1])
                        cc1.write(f"{a.newspaper}, p.{a.page_label}: {a.headline_en}")
                        with cc2:
                            download("PDF", a.pdf_key, name, "application/pdf", f"a{a.id}")


# ----------------------------------------------------------------------------- articles
def _articles_df(s, start: dt.date | None = None, end: dt.date | None = None) -> pd.DataFrame:
    q = s.query(Article).filter(Article.user_id == UID)
    if start:
        q = q.filter(Article.pub_date >= start)
    if end:
        q = q.filter(Article.pub_date <= end)
    rows = [dict(id=a.id, job_id=a.job_id, Include=not a.excluded, Newspaper=a.newspaper, Date=a.pub_date,
                 Page=a.page_label, Headline_Odia=a.headline_or, Headline_English=a.headline_en,
                 Summary_English=a.summary_en, Summary_Odia=a.summary_or, Department=a.department,
                 Category=a.category, Location=a.location, Nature=a.nature, Type=a.criticism_type,
                 Strength=a.strength, clip_key=a.clip_key) for a in q.all()]
    return pd.DataFrame(rows)


def articles_view() -> None:
    st.header("Government-critical articles")
    c1, c2 = st.columns(2)
    start = c1.date_input("From", value=dt.date.today() - dt.timedelta(days=30), format="DD/MM/YYYY")
    end = c2.date_input("To", value=dt.date.today(), format="DD/MM/YYYY")
    with session_scope() as s:
        df = _articles_df(s, start, end)
    if df.empty:
        st.info("No articles in this period.")
        return
    f1, f2, f3 = st.columns(3)
    papers = f1.multiselect("Newspaper", sorted(df.Newspaper.unique(), key=paper_order))
    cats = f2.multiselect("Category", sorted(df.Category.unique()))
    text = f3.text_input("Search")
    view_df = df
    if papers:
        view_df = view_df[view_df.Newspaper.isin(papers)]
    if cats:
        view_df = view_df[view_df.Category.isin(cats)]
    if text:
        mask = view_df.apply(lambda r: text.lower() in " ".join(map(str, r.values)).lower(), axis=1)
        view_df = view_df[mask]
    st.caption("Untick **Include** to drop a wrongly detected article, then rebuild that report. "
               "You can also correct any text.")
    edited = st.data_editor(
        view_df.drop(columns=["clip_key"]), hide_index=True, width="stretch",
        disabled=["id", "job_id", "Newspaper", "Date"],
        column_config={"id": None, "job_id": None,
                       "Category": st.column_config.SelectboxColumn(options=config.CATEGORIES)},
        key="arts",
    )
    if st.button("Save changes and rebuild affected reports", type="primary"):
        changed_jobs = set()
        with session_scope() as s:
            for _, r in edited.iterrows():
                a = s.get(Article, int(r["id"]))
                if not a or a.user_id != UID:
                    continue
                new = dict(excluded=not bool(r["Include"]), headline_or=r["Headline_Odia"],
                           headline_en=r["Headline_English"], summary_en=r["Summary_English"],
                           summary_or=r["Summary_Odia"], department=r["Department"], category=r["Category"],
                           location=r["Location"], nature=r["Nature"], criticism_type=r["Type"],
                           printed_page=str(r["Page"]))
                if any(getattr(a, k) != v for k, v in new.items()):
                    for k, v in new.items():
                        setattr(a, k, v)
                    changed_jobs.add(a.job_id)
        for jid in changed_jobs:
            build_job_reports(jid)
        st.success(f"Saved. Rebuilt {len(changed_jobs)} report(s).")
    with st.expander("Preview clippings"):
        for _, r in view_df.head(40).iterrows():
            if r.clip_key and str(r.clip_key).startswith(f"u{UID}/") and storage.exists(r.clip_key):
                st.markdown(f"**{r.Newspaper}, {r.Date:%d.%m.%Y}, p.{r.Page}** · {r.Headline_English}")
                st.image(storage.get(r.clip_key), width=500)
                st.caption(r.Summary_English)


# ----------------------------------------------------------------------------- dashboard
def _bar(series: pd.Series, title: str, horizontal: bool = True):
    d = series.reset_index()
    d.columns = ["label", "Articles"]
    if horizontal:
        fig = px.bar(d.sort_values("Articles"), x="Articles", y="label", orientation="h", title=title,
                     color_discrete_sequence=[BAR], text="Articles")
        fig.update_layout(yaxis_title=None, height=max(260, 34 * len(d) + 90))
    else:
        fig = px.bar(d, x="label", y="Articles", title=title, color_discrete_sequence=[BAR])
        fig.update_layout(xaxis_title=None, height=320)
    fig.update_traces(marker_line_width=0, hovertemplate="%{y}: %{x}<extra></extra>" if horizontal
                      else "%{x}: %{y}<extra></extra>")
    fig.update_layout(margin=dict(l=10, r=10, t=50, b=10), plot_bgcolor="rgba(0,0,0,0)",
                      xaxis=dict(gridcolor="#e6e6e6"), yaxis=dict(gridcolor="#e6e6e6"))
    st.plotly_chart(fig, width="stretch")


def dashboard_view() -> None:
    st.header("Dashboard")
    c1, c2 = st.columns(2)
    start = c1.date_input("From", value=dt.date.today() - dt.timedelta(days=30), format="DD/MM/YYYY", key="ds")
    end = c2.date_input("To", value=dt.date.today(), format="DD/MM/YYYY", key="de")
    with session_scope() as s:
        df = _articles_df(s, start, end)
        n_papers = s.query(Edition).filter(Edition.user_id == UID, Edition.pub_date >= start,
                                           Edition.pub_date <= end).count()
    if df.empty:
        st.info("No articles in this period.")
        return
    df = df[df.Include]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Articles", len(df))
    k2.metric("Newspaper editions", n_papers)
    k3.metric("Strong criticism", int((df.Strength == "Strong").sum()))
    k4.metric("Departments", df.Department.nunique())
    a, b = st.columns(2)
    with a:
        _bar(df.Newspaper.value_counts(), "Articles by newspaper")
    with b:
        _bar(df.Category.value_counts(), "Articles by issue category")
    daily = df.groupby("Date").size()
    daily.index = pd.to_datetime(daily.index).strftime("%d.%m.%Y")
    _bar(daily, "Articles by date", horizontal=False)
    a, b = st.columns(2)
    with a:
        _bar(df.Department.value_counts().head(15), "Top departments")
    with b:
        _bar(df.Location.value_counts().head(15), "Top locations")
    with st.expander("Table view"):
        st.dataframe(pd.crosstab(df.Category, df.Newspaper, margins=True, margins_name="Total"),
                     width="stretch")


# ----------------------------------------------------------------------------- users
def users_view() -> None:
    st.header("Users")
    with st.form("newuser", clear_on_submit=True):
        st.subheader("Add a user")
        c1, c2 = st.columns(2)
        u = c1.text_input("Username")
        n = c2.text_input("Full name")
        p = c1.text_input("Temporary password (8+ characters)", type="password")
        adm = c2.checkbox("Administrator")
        if st.form_submit_button("Create user"):
            try:
                create_user(u, p, n, adm)
                st.success(f"User {u} created.")
            except ValueError as e:
                st.error(str(e))
    with session_scope() as s:
        users = s.query(User).order_by(User.username).all()
        st.dataframe(pd.DataFrame([dict(Username=x.username, Name=x.full_name, Admin=x.is_admin,
                                        Active=x.is_active, Created=x.created_at) for x in users]),
                     hide_index=True, width="stretch")
        names = {x.username: x.id for x in users}
    st.subheader("Reset password / deactivate")
    target = st.selectbox("User", list(names))
    c1, c2 = st.columns(2)
    newp = c1.text_input("New password", type="password", key="rp")
    if c1.button("Set password") and target:
        try:
            set_password(names[target], newp)
            st.success("Password updated.")
        except ValueError as e:
            st.error(str(e))
    if c2.button("Activate / deactivate") and target and names[target] != UID:
        with session_scope() as s:
            x = s.get(User, names[target])
            x.is_active = not x.is_active
        st.rerun()


def log_view() -> None:
    st.header("Activity log")
    st.caption("Recent processing messages since the app last started (newest at the bottom). "
               "Keys and passwords are hidden.")
    with session_scope() as s:
        for j in s.query(Job).filter(Job.status.in_(["queued", "running"])).all():
            st.info(f"Report {j.report_date:%d.%m.%Y} ({j.status}): {j.message}")
    only_err = st.checkbox("Show only warnings and errors")
    rows = applog.lines()
    if only_err:
        rows = [r for r in rows if " WARNING " in r or " ERROR " in r]
    st.code("\n".join(rows[-300:]) or "(no log lines yet)", language=None)
    if st.button("Refresh"):
        st.rerun()


def account_view() -> None:
    st.header("My account")
    with st.form("pw"):
        p1 = st.text_input("New password", type="password")
        p2 = st.text_input("Repeat new password", type="password")
        if st.form_submit_button("Change password"):
            if p1 != p2:
                st.error("Passwords do not match.")
            else:
                try:
                    set_password(UID, p1)
                    st.success("Password changed.")
                except ValueError as e:
                    st.error(str(e))


{
    "Upload & Process": upload_view,
    "Reports": reports_view,
    "Articles": articles_view,
    "Dashboard": dashboard_view,
    "Users": users_view,
    "Activity log": log_view,
    "My account": account_view,
}[view]()
