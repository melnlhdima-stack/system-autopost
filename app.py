import os
from flask import Flask, request, render_template, jsonify

app = Flask(__name__)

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
        "version": "1.0",
        "server": "online",
        "olx_configured": bool(
            os.getenv("OLX_CLIENT_ID")
            and os.getenv("OLX_CLIENT_SECRET")
        ),
        "publishing_enabled": False
    })


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000)),
        debug=False
    )
