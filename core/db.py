"""Database models (SQLAlchemy). Works with PostgreSQL and SQLite."""
from __future__ import annotations

import datetime as dt
from contextlib import contextmanager

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from . import config


class Base(DeclarativeBase):
    pass


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(200))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)


class Job(Base):
    """One processing run: a batch of uploaded newspaper PDFs."""

    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    report_date: Mapped[dt.date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|failed
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(Text, default="")
    excel_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pdf_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    zip_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    editions: Mapped[list["Edition"]] = relationship(back_populates="job", cascade="all, delete-orphan")
    articles: Mapped[list["Article"]] = relationship(back_populates="job", cascade="all, delete-orphan")


class Edition(Base):
    """One uploaded newspaper PDF."""

    __tablename__ = "editions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    newspaper: Mapped[str] = mapped_column(String(120))
    pub_date: Mapped[dt.date] = mapped_column(Date)
    filename: Mapped[str] = mapped_column(String(300))
    storage_key: Mapped[str] = mapped_column(String(500))
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    pages_done: Mapped[int] = mapped_column(Integer, default=0)
    is_scanned: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    error: Mapped[str] = mapped_column(Text, default="")

    job: Mapped[Job] = relationship(back_populates="editions")


class Article(Base):
    __tablename__ = "articles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    edition_id: Mapped[int] = mapped_column(ForeignKey("editions.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    newspaper: Mapped[str] = mapped_column(String(120), index=True)
    pub_date: Mapped[dt.date] = mapped_column(Date, index=True)
    pdf_page: Mapped[int] = mapped_column(Integer)  # 1-based position in the PDF
    printed_page: Mapped[str] = mapped_column(String(20), default="")  # folio printed on the page
    headline_or: Mapped[str] = mapped_column(Text, default="")
    headline_en: Mapped[str] = mapped_column(Text, default="")
    summary_or: Mapped[str] = mapped_column(Text, default="")
    summary_en: Mapped[str] = mapped_column(Text, default="")
    department: Mapped[str] = mapped_column(String(300), default="")
    category: Mapped[str] = mapped_column(String(120), default="", index=True)
    location: Mapped[str] = mapped_column(String(300), default="")
    nature: Mapped[str] = mapped_column(Text, default="")
    criticism_type: Mapped[str] = mapped_column(String(20), default="")  # Direct | Indirect
    strength: Mapped[str] = mapped_column(String(20), default="")  # Strong | Moderate | Mild
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [x0,y0,x1,y1] in PDF points
    clip_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pdf_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)  # user can hide false positives
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)

    job: Mapped[Job] = relationship(back_populates="articles")

    @property
    def page_label(self) -> str:
        return self.printed_page or str(self.pdf_page)


class PageNote(Base):
    """What the AI saw on each page: excluded items and errors, so misses can be reviewed."""

    __tablename__ = "page_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    edition_id: Mapped[int] = mapped_column(ForeignKey("editions.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    pdf_page: Mapped[int] = mapped_column(Integer)
    included: Mapped[int] = mapped_column(Integer, default=0)
    excluded: Mapped[list | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")


_engine_kwargs = {"pool_pre_ping": True}
if config.DATABASE_URL.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
elif "+psycopg" in config.DATABASE_URL:
    # Supabase/pgbouncer transaction pooling does not support server-side prepared statements.
    _engine_kwargs["connect_args"] = {"prepare_threshold": None}
engine = create_engine(config.DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)


@contextmanager
def session_scope():
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
