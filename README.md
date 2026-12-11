# People's Problem: Odia Newspaper Monitoring System

A web application that reads Odia newspaper PDFs, finds articles that criticise the Government or raise
public grievances, and produces the daily **People's Problem** report:

- `People's Problem_DD-MM-YYYY.pdf`: cover page and one page per article, in the same layout as the
  sample report (paper/date/page table, article clipping, Odia "ସଂକ୍ଷେପରେ-" summary)
- `People's Problem_DD-MM-YYYY.xlsx`: consolidated list with Odia and English headline and summary,
  department, category, location and nature of criticism, plus a Summary sheet
- one PDF for every article, and a ZIP containing everything
- a dashboard showing articles by newspaper, date, category, department and location

## Workflow

```
Upload PDFs -> validate -> OCRmyPDF (scanned files: deskew/rotate)
  -> Tesseract Odia OCR (layout blocks) -> Claude reads page image + OCR text
  -> identify & classify critical articles -> clip each article
  -> individual PDFs -> People's Problem PDF + Excel -> dashboard & downloads
```

The app OCRs every page, even when the PDF has a text layer. Odia newspapers use legacy fonts, so their
embedded text is usually garbled. Claude groups the OCR blocks into articles. Each clipping is cut from
the original page using the OCR block coordinates, plus a box drawn by the model that adds headlines and
photos.

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | Streamlit web app: login, upload, reports, article review, dashboard, user admin |
| `core/ocr.py` | PDF validation, scanned-PDF detection, OCRmyPDF, Tesseract OCR with block coordinates |
| `core/ai.py` | Claude prompt, JSON schema and page analysis |
| `core/pipeline.py` | Background job runner, article clipping, report generation |
| `core/report_pdf.py` | People's Problem PDF layout (reproduces the sample) |
| `core/report_excel.py` | Excel report |
| `core/db.py` | Database models (PostgreSQL or SQLite) |
| `core/storage.py` | File storage (persistent disk or S3/R2), with a separate folder for each user |
| `core/auth.py` | bcrypt passwords, user management |
| `scripts/create_user.py` | Create users from the command line |
| `scripts/process_cli.py` | Process PDFs without the web UI |
| `tests/smoke_mock.py` | Offline pipeline test with the AI step mocked |
| `Dockerfile`, `render.yaml` | Container and Render Blueprint |

## Users and privacy

- Users sign in with a username and password (stored as bcrypt hashes).
- The first administrator is created from `ADMIN_USERNAME` / `ADMIN_PASSWORD` on first start.
  Administrators add further users under **Users**.
- Every job, newspaper, article and file is tied to its owner. Each user sees only their own uploads and
  reports. Stored files sit under a separate folder for each user (`u<id>/...`), and the app checks the
  owner before serving any download.

## Run locally

```bash
# macOS: brew install tesseract tesseract-lang ocrmypdf
# Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-ori ocrmypdf fonts-noto-core
pip install -r requirements.txt
cp .env.example .env        # set ANTHROPIC_API_KEY and ADMIN_PASSWORD; leave DATABASE_URL unset for SQLite
streamlit run app.py
```

Or with Docker:

```bash
docker build -t peoples-problem .
docker run -p 8501:8501 --env-file .env -v $PWD/data:/var/data peoples-problem
```

Open http://localhost:8501 and sign in as the admin.

## Deploy on Render

1. Push this repository to GitHub (private).
2. In Render, go to **New > Blueprint**, pick the repository, and Render reads `render.yaml`. This
   creates:
   - a Docker web service (Standard plan, 2 GB RAM) with a 10 GB persistent disk at `/var/data` for
     uploads and reports
   - a PostgreSQL database, with `DATABASE_URL` wired in automatically
3. When prompted, enter `ANTHROPIC_API_KEY` and `ADMIN_PASSWORD`.
4. After the deploy, open the `https://<name>.onrender.com` URL, sign in as `admin`, and create users.

Everything runs in the cloud. Your computer is only needed for the browser.

**Optional S3/R2 storage:** set `STORAGE_BACKEND=s3`, `S3_BUCKET`, `S3_ENDPOINT_URL`, `AWS_ACCESS_KEY_ID`
and `AWS_SECRET_ACCESS_KEY`. You can then remove the disk from `render.yaml`.

## Free deployment (Streamlit Community Cloud + Supabase, or Neon + Cloudflare R2)

**Supabase** gives both the database and the file storage from one free account. Use its connection
string (Session pooler) as `DATABASE_URL`. Create a private Storage bucket and S3 access keys
(Project Settings > Storage > S3 Connection). Then set `S3_ENDPOINT_URL=https://<ref>.supabase.co/storage/v1/s3`
and set `S3_REGION` to the project's region.


This option has no hosting cost. The free tiers have small memory limits, the app sleeps when idle,
and the disk is wiped on restart. That's why the database and files live on free external services.

1. **Database:** create a free Postgres project at neon.tech and copy its connection string.
2. **File storage:** create a free Cloudflare R2 bucket and an R2 API token (Access Key ID and Secret).
3. **App:** sign in at share.streamlit.io with GitHub, choose **Create app**, pick this repository, branch
   `main`, file `app.py`. Under **Advanced settings > Secrets**, paste:

```toml
ANTHROPIC_API_KEY = "sk-ant-..."
ANTHROPIC_MODEL = "claude-opus-5-5"
DATABASE_URL = "postgresql://...neon.tech/neondb?sslmode=require"
STORAGE_BACKEND = "s3"
S3_BUCKET = "peoples-problem"
S3_ENDPOINT_URL = "https://<account-id>.r2.cloudflarestorage.com"
AWS_ACCESS_KEY_ID = "..."
AWS_SECRET_ACCESS_KEY = "..."
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "choose-a-strong-password"
OCR_DPI = "250"
OCR_WORKERS = "1"
```

   `packages.txt` installs Tesseract (Odia), OCRmyPDF and the Noto Oriya font automatically.
   Streamlit exposes these top-level secrets to the app as environment variables.
4. Deploy. You get a `https://<name>.streamlit.app` URL. Users sign in with the app's own login. You can
   also make the app private in its sharing settings and invite viewers by email.

Large broadsheets are processed one page at a time (`OCR_WORKERS=1`) to stay within the free memory
limit. If the app restarts mid-run, press **Re-run** on the report.

## Configuration

See `.env.example` for every setting. The important ones:

| Variable | Default | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Required for processing |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | `claude-sonnet-5-5` costs about half as much |
| `ANTHROPIC_EFFORT` | `medium` | `high` is more thorough, but slower and costlier |
| `OCR_DPI` | 300 | OCR resolution |
| `OCR_WORKERS` | 2 | Number of pages processed in parallel |
| `REPORT_TITLE` | People's Problem | Report title and file name prefix |
| `MONITORED_PAPERS` | Sakala, Prameya, ... | Report order, and used to recognise paper names in file names |

## Processing time and cost (estimates)

- OCR takes about 20 seconds per broadsheet page per worker, so a 20-page paper takes about 4 to 7
  minutes.
- Claude reads one page image plus about 10 to 15 thousand tokens of Odia OCR text per page. On Opus
  that comes to roughly US$0.08 to 0.12 per page, and about half that on Sonnet.

## Reviewing results

Under **Articles** you can untick wrongly detected items, correct any field, and press **Save changes
and rebuild affected reports**. This regenerates the PDF, the Excel and the article PDFs.

## Notes

- Summaries are written as allegations ("ଅଭିଯୋଗ ହୋଇଛି" / "alleged"), never as proven facts.
- Translations and summaries are machine-generated. Spot-check them before circulating the report.
- A file name such as `Sakala_26-11-2026.pdf` or `Samay 26.11.26.pdf` fills in the paper and date
  automatically. You can edit both before processing.
