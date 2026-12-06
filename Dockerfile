FROM python:3.11.13-slim-bookworm AS worker

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /service
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /service/data /service/artefact \
    && chown app:app /service/data /service/artefact
COPY config ./config
COPY sql ./sql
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
