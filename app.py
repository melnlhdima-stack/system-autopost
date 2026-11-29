
import os
import hmac
import hashlib
from decimal import Decimal, InvalidOperation
from contextlib import closing
from urllib.parse import urlsplit

import psycopg2
from psycopg2.extras import RealDictCursor
from flask import (
    Flask, request, render_template,
    jsonify, Response, redirect,
    flash, abort
)

app = Flask(__name__)

VERSION = "1.5"

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

app.secret_key = os.getenv("SECRET_KEY") or hashlib.sha256(
    (ADMIN_USERNAME + ":" + ADMIN_PASSWORD).encode()
).hexdigest()

app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Strict",
    MAX_CONTENT_LENGTH=65536
)

DB_HOST = os.getenv("DB_HOST", "").strip()
DB_PORT = os.getenv("DB_PORT", "5432").strip()
DB_NAME = os.getenv("DB_NAME", "postgres").strip()
DB_USER = os.getenv("DB_USER", "").strip()
DB_PASSWORD = os.getenv("DB_PASSWORD", "")


def get_db():
    if not all([DB_HOST, DB_USER, DB_PASSWORD, DB_NAME]):
        raise RuntimeError("Database configuration is incomplete")

    return psycopg2.connect(
        host=DB_HOST,
        port=int(DB_PORT),
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        sslmode="require",
        connect_timeout=10
    )


def csrf_token():
    return hmac.new(
        app.secret_key.encode(),
        b"suppliers-form-v15",
        hashlib.sha256
    ).hexdigest()


def check_csrf():
    token = request.form.get("csrf", "")

    if not hmac.compare_digest(token, csrf_token()):
        abort(403)


def olx_configured():
    return bool(
        os.getenv("OLX_CLIENT_ID")
        and os.getenv("OLX_CLIENT_SECRET")
    )


def get_statistics():
    stats = {
        "products": None,
        "published": None,
        "suppliers": None,
        "olx_accounts": None,
        "database_connected": False
    }

    try:
        with closing(get_db()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM public.products")
                stats["products"] = cur.fetchone()[0]

                cur.execute("SELECT COUNT(*) FROM public.suppliers")
                stats["suppliers"] = cur.fetchone()[0]

                cur.execute("SELECT COUNT(*) FROM public.olx_accounts")
                stats["olx_accounts"] = cur.fetchone()[0]

                cur.execute("""
                    SELECT COUNT(*)
                    FROM public.publications
                    WHERE status = 'published'
                """)

                stats["published"] = cur.fetchone()[0]
                stats["database_connected"] = True

    except Exception as error:
        app.logger.error(
            "Statistics error: %s",
            type(error).__name__
        )

    return stats


@app.before_request
def protect_application():
    if request.path == "/health":
        return None

    if not ADMIN_USERNAME or not ADMIN_PASSWORD:
        return Response(
            "Admin credentials are not configured.",
            status=503
        )

    auth = request.authorization

    if auth and auth.type == "basic":
        username_ok = hmac.compare_digest(
            (auth.username or "").encode("utf-8"),
            ADMIN_USERNAME.encode("utf-8")
        )

        password_ok = hmac.compare_digest(
            (auth.password or "").encode("utf-8"),
            ADMIN_PASSWORD.encode("utf-8")
        )

        if username_ok and password_ok:
            return None

    return Response(
        "Authorization required",
        status=401,
        headers={
            "WWW-Authenticate": 'Basic realm="System AutoPost"'
        }
    )


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"

    return response


@app.route("/")
def index():
    stats = get_statistics()

    return render_template(
        "index.html",
        page="home",
        app_name="System AutoPost",
        version=VERSION,
        stats=stats,
        total_products=stats["products"],
        published_products=stats["published"],
        total_suppliers=stats["suppliers"],
        total_olx_accounts=stats["olx_accounts"],
        database_connected=stats["database_connected"],
        olx_configured=olx_configured()
    )


@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "service": "System AutoPost",
        "version": VERSION
    })


@app.route("/api/database")
def database_status():
    missing = [
        key for key in [
            "DB_HOST",
            "DB_PORT",
            "DB_NAME",
            "DB_USER",
            "DB_PASSWORD"
        ]
        if not os.getenv(key)
    ]

    if missing:
        return jsonify({
            "status": "error",
            "reason": "Missing environment variables",
            "missing": missing,
            "version": VERSION
        }), 503

    try:
        with closing(get_db()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()

        return jsonify({
            "status": "connected",
            "database": "Supabase PostgreSQL",
            "connection_method": "Session pooler",
            "dns": "ok",
            "version": VERSION
        })

    except Exception as error:
        app.logger.error(
            "Database connection error: %s",
            type(error).__name__
        )

        return jsonify({
            "status": "error",
            "database": "not connected",
            "reason": "Database connection failed",
            "version": VERSION
        }), 503


@app.route("/api/status")
def api_status():
    return jsonify({
        "application": "System AutoPost",
        "version": VERSION,
        "server": "online",
        "protected": True,
        "database_configured": bool(
            DB_HOST and DB_USER and DB_PASSWORD
        ),
        "statistics": get_statistics(),
        "olx_configured": olx_configured()
    })


def read_decimal(field, maximum):
    raw = request.form.get(field, "0").strip() or "0"

    try:
        value = Decimal(raw)

        if not value.is_finite():
            raise ValueError

        if value < 0 or value > Decimal(maximum):
            raise ValueError

        return value.quantize(Decimal("0.01"))

    except (InvalidOperation, ValueError):
        raise ValueError("Некоректне значення націнки.")


@app.route("/suppliers", methods=["GET", "POST"])
def suppliers_page():

    if request.method == "POST":
        check_csrf()

        try:
            supplier_id = request.form.get("id", "").strip()
            name = request.form.get("name", "").strip()
            feed_url = request.form.get("feed_url", "").strip()
            source_type = request.form.get("source_type", "xml")
            markup_type = request.form.get("markup_type", "percent")
            notes = request.form.get("notes", "").strip()

            active = request.form.get("active") == "on"
            auto_sync = request.form.get("auto_sync") == "on"

            if not name or len(name) > 200:
                raise ValueError("Вкажіть коректну назву постачальника.")

            if source_type not in ["xml", "yml", "api", "manual"]:
                raise ValueError("Некоректний тип джерела.")

            if markup_type not in ["percent", "fixed"]:
                raise ValueError("Некоректний тип націнки.")

            if source_type != "manual" and not feed_url:
                raise ValueError("Вкажіть посилання на джерело товарів.")

            if feed_url:
                parsed = urlsplit(feed_url)

                if (
                    parsed.scheme not in ["http", "https"]
                    or not parsed.hostname
                    or len(feed_url) > 4096
                ):
                    raise ValueError("Некоректне посилання.")

            try:
                sync_interval = int(
                    request.form.get("sync_interval", "240")
                )
            except ValueError:
                raise ValueError("Некоректний інтервал синхронізації.")

            if not 5 <= sync_interval <= 10080:
                raise ValueError(
                    "Інтервал має бути від 5 до 10080 хвилин."
                )

            markup_percent = read_decimal(
                "markup_percent", "100000"
            )

            markup_fixed = read_decimal(
                "markup_fixed", "1000000000"
            )

            if len(notes) > 10000:
                raise ValueError("Примітки надто довгі.")

            values = (
                name,
                feed_url or None,
                source_type,
                active,
                sync_interval,
                markup_percent,
                markup_fixed,
                markup_type,
                auto_sync,
                notes
            )

            with closing(get_db()) as conn:
                with conn:
                    with conn.cursor() as cur:

                        if supplier_id:
                            supplier_id = int(supplier_id)

                            cur.execute("""
                                UPDATE public.suppliers
                                SET
                                    name = %s,
                                    feed_url = %s,
                                    source_type = %s,
                                    active = %s,
                                    sync_interval = %s,
                                    markup_percent = %s,
                                    markup_fixed = %s,
                                    markup_type = %s,
                                    auto_sync = %s,
                                    notes = %s,
                                    updated_at = NOW()
                                WHERE id = %s
                            """, values + (supplier_id,))

                            if cur.rowcount != 1:
                                raise ValueError(
                                    "Постачальника не знайдено."
                                )

                        else:
                            cur.execute("""
                                INSERT INTO public.suppliers (
                                    name,
                                    feed_url,
                                    source_type,
                                    active,
                                    sync_interval,
                                    markup_percent,
                                    markup_fixed,
                                    markup_type,
                                    auto_sync,
                                    notes
                                )
                                VALUES (
                                    %s, %s, %s, %s, %s,
                                    %s, %s, %s, %s, %s
                                )
                            """, values)

            flash("Постачальника успішно збережено.", "ok")

        except ValueError as error:
            flash(str(error), "error")

        except Exception as error:
            app.logger.error(
                "Supplier save error: %s",
                type(error).__name__
            )

            flash(
                "Не вдалося зберегти постачальника.",
                "error"
            )

        return redirect("/suppliers")

    suppliers = []
    selected = None
    db_error = False

    try:
        with closing(get_db()) as conn:
            with conn.cursor(
                cursor_factory=RealDictCursor
            ) as cur:

                cur.execute("""
                    SELECT
                        id,
                        name,
                        feed_url,
                        source_type,
                        active,
                        sync_interval,
                        markup_percent,
                        markup_fixed,
                        markup_type,
                        auto_sync,
                        notes,
                        last_sync_at,
                        created_at,
                        updated_at
                    FROM public.suppliers
                    ORDER BY id DESC
                """)

                suppliers = cur.fetchall()

                edit_id = request.args.get("edit", type=int)

                if edit_id is not None:
                    selected = next(
                        (
                            supplier
                            for supplier in suppliers
                            if supplier["id"] == edit_id
                        ),
                        None
                    )

                    if selected is None:
                        flash(
                            "Постачальника не знайдено.",
                            "error"
                        )

    except Exception as error:
        db_error = True

        app.logger.error(
            "Supplier list error: %s",
            type(error).__name__
        )

    return render_template(
        "index.html",
        page="suppliers",
        suppliers=suppliers,
        selected=selected,
        db_error=db_error,
        csrf=csrf_token(),
        version=VERSION,
        olx_configured=olx_configured()
    )


@app.route("/auth/olx/callback")
def olx_callback():
    return (
        "System AutoPost: callback endpoint is ready. "
        "OLX authorization is not configured yet.",
        200
    )


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000)),
        debug=False
    )
