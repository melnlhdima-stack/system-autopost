"""One-shot publication worker. Disabled unless explicitly enabled."""
import json
from app import get_db
from publish_queue import run_due, reconcile_due

if __name__ == '__main__':
    print(json.dumps(dict(published=run_due(get_db),status=reconcile_due(get_db)), ensure_ascii=False))
