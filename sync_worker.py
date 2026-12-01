"""One-shot supplier scheduler entry point. Safe default: disabled."""
import json
import os
from app import get_db, download_supplier_feed, parse_feed
from supplier_sync import run_due

if __name__ == '__main__':
    if os.getenv('SUPPLIER_AUTO_SYNC_ENABLED') != '1':
        print('Supplier auto-sync is disabled.')
    else:
        results = run_due(get_db, download_supplier_feed, parse_feed)
        print(json.dumps(results, ensure_ascii=False))
        raise SystemExit(1 if any(r['status'] == 'error' for r in results) else 0)
