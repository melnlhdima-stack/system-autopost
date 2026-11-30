"""One-shot publication worker. Disabled unless explicitly enabled."""
import json
from app import get_db
from publish_queue import run_due

if __name__ == '__main__':
    print(json.dumps(run_due(get_db), ensure_ascii=False))
