
import os
import hmac
from flask import Flask, request, render_template, jsonify, Response

app = Flask(__name__)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")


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
    return render_template(
        "index.html",
        app_name="System AutoPost",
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
        "version": "1.1",
        "server": "online",
        "protected": True,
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
