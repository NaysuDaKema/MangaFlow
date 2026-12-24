# MangaFlow backend image.
#
# Работает и с SQLite (по умолчанию), и с PostgreSQL — достаточно передать
# MANGAFLOW_DATABASE_URL. Образ используется тремя способами:
#   * Render / любой PaaS: платформа сама задаёт $PORT, образ его слушает;
#   * Oracle Always Free: поднимается через docker-compose.prod.yml за nginx;
#   * локально: docker run -p 8000:8000 --env-file .env mangaflow-backend
#
#   docker build -t mangaflow-backend ./backend
#   docker run --rm -p 8000:8000 --env-file backend/.env mangaflow-backend
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MANGAFLOW_HOST=0.0.0.0 \
    MANGAFLOW_PORT=8000 \
    MANGAFLOW_CACHE_DIR=/app/data/cache

WORKDIR /app

# curl нужен для HEALTHCHECK; больше ничего в runtime не требуется.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# `alembic/` и `alembic.ini` обязательны в образе: приложение выполняет
# `alembic upgrade head` при старте (MANGAFLOW_ALEMBIC_AUTOUPGRADE=true),
# и без этих файлов миграции в контейнере молча не применялись бы.
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini run.py .env.example pyproject.toml ./

RUN useradd --create-home --uid 10001 mangaflow \
    && mkdir -p /app/data/cache \
    && chown -R mangaflow:mangaflow /app

USER mangaflow

EXPOSE 8000

# PaaS (Render, Railway, Fly) задаёт $PORT и ожидает, что процесс его слушает.
# Локально и в compose переменной нет — берём 8000.
ENV PORT=8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/api/v1/health" || exit 1

# exec — чтобы uvicorn получил PID 1 и корректно принимал SIGTERM от платформы.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
