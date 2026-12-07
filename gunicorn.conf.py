"""Gunicorn settings for production requests."""

# Large supplier feeds fetch upstream catalogs and build an XML snapshot in one request.
timeout = 120
