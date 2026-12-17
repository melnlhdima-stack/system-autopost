"""Gunicorn settings for production requests."""

# Large supplier feeds fetch upstream catalogs and build an XML snapshot in one request.
timeout = 120

# Keep the worker responsive while large XML responses are sent incrementally.
threads = 2


def post_worker_init(worker):
    """Capture aggregate marketplace status on a requested deployment."""
    import os

    if os.getenv('KASTA_R3X91_AUDIT_ON_START') != '1':
        return

    from collections import Counter
    import csv
    import json
    from threading import Thread

    def audit():
        try:
            from app import app
            with app.test_request_context('/kasta/stock-reconciliation', method='POST'):
                response = app.view_functions['kasta.stock_reconciliation']()
            if response.status_code != 200:
                worker.log.warning('Kasta R3X91 audit did not complete')
                return
            rows = csv.DictReader(response.get_data(as_text=True).lstrip('\ufeff').splitlines(), delimiter=';')
            summary = Counter(row['Статус Kasta'] or row['Результат'] for row in rows)
            worker.log.info('Kasta R3X91 audit %s', json.dumps(summary, ensure_ascii=False, sort_keys=True))
        except Exception as error:
            worker.log.warning('Kasta R3X91 audit failed: %s', type(error).__name__)

    Thread(target=audit, daemon=True).start()
