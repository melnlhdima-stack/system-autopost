"""Bounded one-shot runner for OLX and supplier tasks. No infrastructure provisioning."""
import json
import os
from contextlib import closing
import logging
from app import get_db, download_supplier_feed, parse_feed, download_combined_stock_source
import supplier_sync
import publish_queue
import olx_maintenance
import prom_supplier_feeds
import prom_combined_stock
import prom_store_jobs
import prom_bulk_discounts
import store_removal
import prom_catalog_removal
import prom_sales_agent
import marketplace_sales_agent
import epicentr
import epicentr_pim
import kasta

logger = logging.getLogger(__name__)

def run_cycle(factory=get_db, download=download_supplier_feed, parse=parse_feed):
    if os.getenv('AUTOPOST_SCHEDULER_ENABLED') != '1':
        return {'status':'disabled'}
    # Session-level lock shared by cron invocations; connection close releases it.
    with closing(factory()) as lock:
        lock.autocommit = True
        with lock.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(hashtextextended('system-autopost:cycle',0))")
            if not cur.fetchone()[0]:
                return {'status':'busy'}
        results = {'status':'success'}
        tasks = (
            ('prom_combined_stock',lambda:prom_combined_stock.run_due(factory,download_combined_stock_source)),
            ('suppliers',lambda:supplier_sync.run_due(factory,download,parse)),
            ('publications',lambda:publish_queue.run_due(factory,limit=10)),
            ('maintenance',lambda:olx_maintenance.run_due(factory)),
            ('reconciliation',lambda:publish_queue.reconcile_due(factory)),
            ('prom_catalog_removal',lambda:prom_catalog_removal.run_due(factory)),
            ('store_removal',lambda:store_removal.run_due(factory)),
            ('prom_bulk_discounts',lambda:prom_bulk_discounts.run_pending(factory)),
            ('prom_stores',lambda:prom_store_jobs.run_pending(factory)),
            ('prom_sales',lambda:prom_sales_agent.run_due(factory)),
            ('olx_sales',lambda:marketplace_sales_agent.run_due(factory,'olx')),
            ('rozetka_sales',lambda:marketplace_sales_agent.run_due(factory,'rozetka')),
            ('prom_feeds',lambda:prom_supplier_feeds.run_pending(factory)),
            ('epicentr_categories',lambda:epicentr_pim.update_categories(factory)),
            ('epicentr_feeds',lambda:epicentr.run_pending(factory)),
            ('kasta_feeds',lambda:kasta.run_pending(factory)),
        )
        for name, task in tasks:
            try:
                results[name] = task()
                if any(r.get('status')=='error' or r.get('state') in ('review','lookup_error') for r in results[name]):
                    results['status']='partial'
            except Exception as exc:
                logger.warning('Cycle task %s failed: %s',name,type(exc).__name__)
                results[name]=[]
                results['status']='partial'
        return results

if __name__ == '__main__':
    result=run_cycle()
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(1 if result['status']=='partial' else 0)
