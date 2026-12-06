from datetime import date
from uuid import UUID

import psycopg
from flask import Flask, abort, jsonify, render_template, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

from app.api.dashboard import bp as dashboard
from app.api.filters import series_filters, version_filters
from app.database.connection import connect
from app.database.datasets import dataset_reads

_DASHBOARD_PAGES = {"/dashboard", "/dashboard/dataset"}


class DatasetJSON(DefaultJSONProvider):
    @staticmethod
    def default(value):
        if isinstance(value, date):
            return value.isoformat()
        return DefaultJSONProvider.default(value)


def create_app() -> Flask:
    app = Flask(__name__)
    app.json = DatasetJSON(app)
    app.register_blueprint(dashboard)

    @app.after_request
    def dashboard_headers(response):
        if request.path.startswith("/dashboard"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; style-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'none'"
            )
        return response

    @app.get("/v1/datasets")
    def datasets():
        filters = version_filters(request.args)
        with connect() as db:
            db.read_only = True
            rows = dataset_reads.list_versions(db, **filters)
        return _page(rows, filters)

    @app.get("/v1/datasets/<uuid:version_id>")
    def dataset(version_id: UUID):
        with connect() as db:
            db.read_only = True
            return jsonify(_require_version(db, version_id))

    @app.get("/v1/datasets/<uuid:version_id>/months")
    def months(version_id: UUID):
        return _read_series(version_id, dataset_reads.read_months)

    @app.get("/v1/datasets/<uuid:version_id>/churn-bug-pairs")
    def pairs(version_id: UUID):
        return _read_series(version_id, dataset_reads.read_pairs)

    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException):
        response = error.get_response()
        if request.path in _DASHBOARD_PAGES:
            response.set_data(
                render_template("dashboard/error.html", message=error.description)
            )
        else:
            response.set_data(app.json.dumps({"error": error.description}))
            response.mimetype = "application/json"
        return response

    @app.errorhandler(psycopg.Error)
    def database_error(error: psycopg.Error):
        app.logger.error("Read query failed: %s", type(error).__name__)
        status = 503 if isinstance(error, psycopg.OperationalError) else 500
        if request.path in _DASHBOARD_PAGES:
            return render_template(
                "dashboard/error.html",
                message="Data tidak dapat dibaca. Coba muat ulang halaman.",
            ), status
        return jsonify(error="Dataset tidak dapat dibaca"), status

    return app


def _require_version(db, version_id: UUID) -> dict:
    version = dataset_reads.read_version(db, version_id)
    if version is None:
        abort(404, description="Versi dataset tidak ditemukan")
    return version


def _read_series(version_id: UUID, read):
    filters = series_filters(request.args)
    with connect() as db:
        db.read_only = True
        rows = read(db, version_id, **filters)
        if not rows:
            _require_version(db, version_id)
    return _page(rows, filters, dataset_version_id=version_id)


def _page(items: list[dict], filters: dict, **fields):
    return jsonify(
        items=items, limit=filters["limit"], offset=filters["offset"], **fields
    )
