FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system careeros \
    && useradd --system --gid careeros --create-home careeros

COPY pyproject.toml README.md alembic.ini ./
COPY alembic ./alembic
COPY src ./src

RUN pip install --no-cache-dir . \
    && chown -R careeros:careeros /app

USER careeros

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["sh", "-c", "python -c \"import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)\""]

CMD ["sh", "-c", "alembic upgrade head && careeros seed-skills && uvicorn careeros.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
