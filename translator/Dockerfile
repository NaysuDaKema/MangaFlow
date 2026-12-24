# syntax=docker/dockerfile:1
#
# MangaFlow translation worker (docs/API.md -> port 8100)
#
#   lite (default, ~120 MB image):   docker build -t mangaflow-translator .
#   full (torch + manga-ocr + paddle, several GB):
#                                    docker build --build-arg INSTALL_FULL=true -t mangaflow-translator .
#   run:                             docker run -p 8100:8100 --env-file .env mangaflow-translator
#
# The container ships DejaVu fonts (Cyrillic) and Tesseract, so it works even
# without a user font in fonts/ and without the heavy OCR models.

# ---------------------------------------------------------------------------
# stage 1: build the virtualenv
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS builder

ARG INSTALL_FULL=false
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-full.txt ./

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN pip install --upgrade pip \
 && pip install -r requirements.txt \
 && if [ "$INSTALL_FULL" = "true" ]; then pip install -r requirements-full.txt; fi

# ---------------------------------------------------------------------------
# stage 2: runtime (fonts + tesseract, no compilers)
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="MangaFlow translation worker" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.description="detect -> ocr -> translate -> typeset for manga/manhwa/manhua pages"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    MANGAFLOW_WORKER_HOST=0.0.0.0 \
    MANGAFLOW_WORKER_PORT=8100 \
    MANGAFLOW_CACHE_DIR=/data/cache \
    MANGAFLOW_FONT_PATH=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      fonts-dejavu-core \
      tesseract-ocr tesseract-ocr-jpn tesseract-ocr-chi-sim tesseract-ocr-kor \
      libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY worker ./worker
COPY tests ./tests
COPY golden ./golden
COPY fonts ./fonts
COPY models ./models
COPY run.py pyproject.toml requirements.txt requirements-full.txt ./

RUN mkdir -p /data/cache /app/fonts \
 && useradd --create-home --uid 10001 mangaflow \
 && chown -R mangaflow:mangaflow /app /data

USER mangaflow

EXPOSE 8100

# Платформы вроде Render задают $PORT и ждут, что процесс его слушает;
# python-код читает MANGAFLOW_WORKER_PORT, поэтому перекладываем одно в другое.
ENV PORT=8100

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import json,os,urllib.request;print(json.load(urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8100')+'/health'))['status'])" || exit 1

CMD ["sh", "-c", "export MANGAFLOW_WORKER_PORT=${PORT:-8100}; exec python run.py"]
