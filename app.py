
import os
import hmac
import psycopg2
from psycopg2.extensions import parse_dsn
from contextlib import closing
from flask import Flask, request, render_template, jsonify, Response

app = Flask(__name__)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()


def diagnose_database_error(error):
    message = str(error).lower()

    if not DATABASE_URL:
        return "DATABASE_URL is missing"

    if "password authentication failed" in message:
        return "Incorrect database password"

    if "tenant or user not found" in message:
        return "Incorrect Supabase project reference or username"

    if "could not translate host name" in message:
        return "Incorrect database hostname or DNS failure"

    if "timeout" in message or "timed out" in message:
        return "Database connection timeout"

    if "network is unreachable" in message:
        return "Database network unreachable"

    if "connection refused" in message:
        return "Database connection refused"

    if "invalid uri" in message or "invalid dsn" in message:
        return "Invalid DATABASE_URL format"

    if "ssl" in message or "certificate" in message:
        return "SSL connection error"

    if "does not exist" in message:
        return "Database or required table does not exist"

    if "permission denied" in message:
        return "Database permission denied"

    if "too many" in message or "max clients" in message:
        return "Database connection limit reached"

    return "Unclassified database error: " + type(error).__name__


def get_db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    parse_dsn(DATABASE_URL)

    return psycopg2.connect(
        DATABASE_URL,
        sslmode="require",
        connect_timeout=10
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

                cur.execute("SELECT COUNT(*) FROM products")
                stats["products"] = cur.fetchone()[0]

                cur.execute("SELECT COUNT(*) FROM suppliers")
                stats["suppliers"] = cur.fetchone()[0]

                cur.execute("SELECT COUNT(*) FROM olx_accounts")
                stats["olx_accounts"] = cur.fetchone()[0]

                cur.execute("""
                    SELECT COUNT(*)
                    FROM publications
                    WHERE status = 'published'
                """)
                stats["published"] = cur.fetchone()[0]

                stats["database_connected"] = True

    except Exception as error:
        app.logger.error(
            "Database query failed: %s",
            diagnose_database_error(error)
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
    return response


@app.route("/")
def index():
    stats = get_statistics()

    return render_template(
        "index.html",
        app_name="System AutoPost",
        stats=stats,
        total_products=stats["products"],
        published_products=stats["published"],
        total_suppliers=stats["suppliers"],
        total_olx_accounts=stats["olx_accounts"],
        database_connected=stats["database_connected"],
        olx_configured=bool(
            os.getenv("OLX_CLIENT_ID")
            and os.getenv("OLX_CLIENT_SECRET")
        )
    )


@app.route("/health")
def health():
    return jsonify({
        "status": "ok",
        "service": "System AutoPost"
    })


@app.route("/api/database")
def database_status():
    try:
        with closing(get_db()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()

        return jsonify({
            "status": "connected",
            "database": "Supabase PostgreSQL",
            "version": "1.3"
        })

    except Exception as error:
        reason = diagnose_database_error(error)

        app.logger.error(
            "Database connection failed: %s",
            reason
        )

        return jsonify({
            "status": "error",
            "database": "not connected",
            "database_url_configured": bool(DATABASE_URL),
            "reason": reason,
            "version": "1.3"
        }), 503


@app.route("/auth/olx/callback")
def olx_callback():
    return (
        "System AutoPost: callback endpoint is ready. "
        "OLX authorization is not configured yet.",
        200
    )


@app.route("/api/status")
def api_status():
    return jsonify({
        "application": "System AutoPost",
        "version": "1.3",
        "server": "online",
        "protected": True,
        "database_configured": bool(DATABASE_URL),
        "statistics": get_statistics(),
        "olx_configured": bool(
            os.getenv("OLX_CLIENT_ID")
            and os.getenv("OLX_CLIENT_SECRET")
        )
    })


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000)),
        debug=False
    )
