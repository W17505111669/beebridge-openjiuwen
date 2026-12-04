FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive

COPY pyproject.toml README.md ./
COPY packages ./packages
COPY apps ./apps
COPY benchmarks ./benchmarks
COPY scripts ./scripts
COPY docker ./docker

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -e ".[full]"

RUN apt-get update && \
    apt-get install -y --no-install-recommends libatomic1 && \
    playwright install --with-deps chromium && \
    rm -rf /var/lib/apt/lists/*

EXPOSE 8100 8101 8102 8103 8120
