FROM python:3.13-slim

# Tesseract with Odia + English, OCRmyPDF (with Ghostscript/unpaper), Poppler (repairs damaged PDFs), fonts for Odia
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-ori tesseract-ocr-eng \
        ocrmypdf ghostscript unpaper pngquant poppler-utils \
        fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_THREAD_LIMIT=1 \
    DATA_DIR=/var/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m appuser && mkdir -p /var/data && chown -R appuser /var/data /app
USER appuser

EXPOSE 8501
CMD streamlit run app.py --server.port=${PORT:-8501} --server.address=0.0.0.0
