import os
import hmac
import socket
import psycopg2
from contextlib import closing
from flask import Flask, request, render_template, jsonify, Response

app = Flask(__name__)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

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
            "version": "1.4"
        }), 503

    try:
        socket.getaddrinfo(
            DB_HOST,
            int(DB_PORT),
            type=socket.SOCK_STREAM
        )

    except socket.gaierror:
        return jsonify({
            "status": "error",
            "reason": "DNS resolution failed",
            "host": DB_HOST,
            "version": "1.4"
        }), 503

    except ValueError:
        return jsonify({
            "status": "error",
            "reason": "Invalid database port",
            "version": "1.4"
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
            "version": "1.4"
        })

    except Exception as error:
        message = str(error).lower()

        if "password authentication failed" in message:
            reason = "Incorrect database password"

        elif "tenant or user not found" in message:
            reason = "Incorrect database username or pooler"

        elif "timeout" in message or "timed out" in message:
            reason = "Database connection timeout"

        elif "connection refused" in message:
            reason = "Database connection refused"

        elif "network is unreachable" in message:
            reason = "Database network unreachable"

        elif "ssl" in message:
            reason = "SSL connection error"

        else:
            reason = "Database connection failed"

        app.logger.error(
            "Database connection failed: %s",
            reason
        )

        return jsonify({
            "status": "error",
            "database": "not connected",
            "dns": "ok",
            "reason": reason,
            "version": "1.4"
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
        "version": "1.4",
        "server": "online",
        "protected": True,
        "database_configured": bool(
            DB_HOST and DB_USER and DB_PASSWORD
        ),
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
