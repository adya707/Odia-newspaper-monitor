"""Central configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from pathlib import Path

try:  # optional: load a local .env when running outside Docker/Render
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


DATA_DIR = Path(_env("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Database: PostgreSQL in production, SQLite for local development.
DATABASE_URL = _env("DATABASE_URL", f"sqlite:///{DATA_DIR / 'app.db'}")
if DATABASE_URL.startswith("postgres://"):  # Render/Heroku style URL
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)

# File storage: "local" (a persistent disk) or "s3" (AWS S3 / Cloudflare R2 / any S3 API)
STORAGE_BACKEND = _env("STORAGE_BACKEND", "local").lower()
S3_BUCKET = _env("S3_BUCKET")
S3_ENDPOINT_URL = _env("S3_ENDPOINT_URL") or None
S3_REGION = _env("S3_REGION", "auto")
S3_ADDRESSING_STYLE = _env("S3_ADDRESSING_STYLE", "path")  # path works for R2, Supabase, MinIO
S3_SSE = _env("S3_SSE", "0") == "1"  # request AES256 server-side encryption (AWS S3)

# AI model (Claude, via the Anthropic API). ANTHROPIC_API_KEY is read by the SDK itself.
ANTHROPIC_MODEL = _env("ANTHROPIC_MODEL", "claude-opus-5-5")
ANTHROPIC_EFFORT = _env("ANTHROPIC_EFFORT", "medium")  # low | medium | high
AI_ENABLED = bool(_env("ANTHROPIC_API_KEY"))

# OCR
OCR_LANG = _env("OCR_LANG", "ori+eng")
OCR_DPI = int(_env("OCR_DPI", "300"))
CLIP_DPI = int(_env("CLIP_DPI", "200"))
OCR_WORKERS = int(_env("OCR_WORKERS", "2"))
USE_OCRMYPDF = _env("USE_OCRMYPDF", "1") == "1"
MAX_UPLOAD_MB = int(_env("MAX_UPLOAD_MB", "200"))

# Report
REPORT_TITLE = _env("REPORT_TITLE", "People's Problem")
MONITORED_PAPERS = [
    p.strip()
    for p in _env(
        "MONITORED_PAPERS",
        "Sakala,Prameya,Samaj,Pragativadi,Pratidin,Loka Samachar,Samay,Dinalipi,Prajatantra,Nirbhay",
    ).split(",")
    if p.strip()
]

# First admin account, created automatically on first start if no users exist.
ADMIN_USERNAME = _env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = _env("ADMIN_PASSWORD")
ADMIN_RESET = _env("ADMIN_RESET", "0") == "1"  # reset the admin password to ADMIN_PASSWORD on start

# Issue categories used for classification and the dashboard.
CATEGORIES = [
    "Governance & Administration",
    "Government Policy & Decisions",
    "Scheme Implementation",
    "Corruption & Irregularities",
    "Project Delay / Failure",
    "Public Service Delivery",
    "Roads, Bridges & Infrastructure",
    "Health",
    "Education",
    "Drinking Water & Sanitation",
    "Electricity",
    "Agriculture & Farmers",
    "Housing",
    "Welfare & Pensions",
    "Law & Order / Police",
    "Environment & Pollution",
    "Urban Civic Issues",
    "Employment & Labour",
    "Other Public Grievance",
]
