FROM node:24-trixie-slim AS analyzer

WORKDIR /analyzer
COPY tools/typescript-metrics/package.json tools/typescript-metrics/package-lock.json ./
RUN npm ci --omit=dev

FROM python:3.11-slim-trixie AS worker

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=analyzer /usr/local/bin/node /usr/local/bin/node

WORKDIR /service
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /service/data /service/artefact \
    && chown app:app /service/data /service/artefact
COPY config ./config
COPY sql ./sql
COPY tools/typescript-metrics/analyze.mjs tools/typescript-metrics/package.json ./tools/typescript-metrics/
COPY --from=analyzer /analyzer/node_modules ./tools/typescript-metrics/node_modules
USER app
ENTRYPOINT ["python", "-m", "app.pipeline"]
CMD ["validate"]

FROM worker AS api
USER root
RUN pip install --no-cache-dir '.[api]'
USER app
ENTRYPOINT ["waitress-serve", "--listen=0.0.0.0:8000", "--call", "app.api.main:create_app"]
CMD []

FROM worker AS default
