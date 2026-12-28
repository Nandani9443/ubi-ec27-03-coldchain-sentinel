FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY src/ ./src/
COPY config/ ./config/


RUN python -m pip install --no-cache-dir . \
    && groupadd --system app \
    && useradd --system --gid app --create-home app

USER app

ENTRYPOINT ["python", "-m", "coldchain_sentinel.pipeline"]
