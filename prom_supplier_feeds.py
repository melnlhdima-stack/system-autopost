"""Scheduled Prom.ua enrichment and read-only supplier feeds."""
import asyncio
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import re
import os

from openai import AsyncOpenAI, RateLimitError
from psycopg2.extras import RealDictCursor

import marketplace_pricing
from prom_export import build_feed
from prom_store_feed_copy import build_store_copy
from prom_photo_frames import cover_source, revision
from prom_import_builder import CONTENT_VERSION, PromContentError, enrich_product_with_ai

CATEGORY = "COALESCE(NULLIF(btrim(p.category), ''), 'Товари')"
SELECTED_CATEGORY = f"(f.import_categories IS NULL OR {CATEGORY} = ANY(f.import_categories))"
PENDING = "c.payload->>'content_version' IS DISTINCT FROM %s AND price.sale_price>0"

PRODUCTS = """
    SELECT p.id,p.sku,p.title,p.description,p.brand,p.category,price.sale_price,p.currency,
           p.quantity,p.available,p.images,p.attributes,p.external_id,
           f.supplier_id,f.default_brand,s.name AS supplier_name,c.payload AS prom_ai,
           p.purchase_price,p.sale_price AS catalog_price,o.price AS manual_price,
           (p.external_id LIKE 'ai-%%') AS screenshot
    FROM autopost_ai.prom_supplier_feeds f
    JOIN public.suppliers s ON s.id=f.supplier_id
    JOIN LATERAL (
      SELECT p.* FROM public.products p WHERE p.supplier_id=f.supplier_id AND COALESCE(p.external_id,'') NOT LIKE 'ai-%%'
      UNION ALL
      SELECT p.* FROM autopost_ai.prom_feed_products attached JOIN public.products p ON p.id=attached.product_id
      WHERE attached.supplier_id=f.supplier_id AND p.external_id LIKE 'ai-%%'
    ) p ON true
    LEFT JOIN autopost_ai.prom_feed_products o ON o.supplier_id=f.supplier_id AND o.product_id=p.id
    CROSS JOIN LATERAL (SELECT COALESCE(o.price,
        CASE WHEN f.markup_percent IS NOT NULL AND p.purchase_price > 0 AND COALESCE(p.external_id,'') NOT LIKE 'ai-%%'
             THEN round(p.purchase_price * (1 + f.markup_percent / 100) + f.markup_fixed, 2)
             ELSE p.sale_price END) AS sale_price) price
    LEFT JOIN autopost_ai.ai_enriched_products c
      ON c.store_id='prom-feed:' || f.supplier_id::text
     AND c.sku=COALESCE(NULLIF(btrim(p.sku),''),'catalog:' || p.id::text)
    WHERE s.active IS TRUE AND p.currency='UAH'
"""


SIZE_VARIANT = re.compile(r'(?:X{0,3}[SLM]|[2-7]XL|[2-5][0-9](?:[.,][05])?)', re.I)


def group_size_variants(products):
    groups = defaultdict(list)
    for product in products:
        if (product['external_id'] or '').startswith('ai-'):
            continue
        attributes = product['attributes'] or {}
        if not isinstance(attributes, dict):
            continue
        size = str(attributes.get('Розмір') or '').strip()
        photo = cover_source(product['images'])
        if not photo or not SIZE_VARIANT.fullmatch(size):
            continue
        other_attributes = {key: value for key, value in attributes.items() if key != 'Розмір'}
        signature = json.dumps([
            product['supplier_id'], product['category'],
            ' '.join(product['title'].casefold().split()), photo,
            product['description'], other_attributes,
        ], ensure_ascii=False, sort_keys=True)
        groups[signature].append((product, size))

    for signature, variants in groups.items():
        normalized_sizes = {size.upper().replace(',', '.') for _, size in variants}
        if len(variants) < 2 or len(variants) != len(normalized_sizes):
            continue
        group_id = str(int.from_bytes(sha256(signature.encode()).digest()[:7], 'big') + 1)
        main, size = variants[0]
        common = main['prom_ai']
        size_suffix = re.compile(r'[, ]+(?:розмір|размер)\s+' + re.escape(size) + r'(?![\w.,])', re.I)
        names = {key: size_suffix.sub('', value).strip(' ,')
                 for key, value in common.items() if key in ('seo_title', 'seo_title_ru')}
        for product, variant_size in variants:
            product['prom_group_id'] = group_id
            product['size'] = variant_size.upper().replace(',', '.')
            product['prom_ai'] = {**product['prom_ai'], **names,
                                  'brand': common['brand'],
                                  'characteristics': common['characteristics']}


def read_feed(get_db, token, cover_url=None):
    with closing(get_db()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT f.supplier_id,f.photo_frame,f.photo_badges,f.import_categories,
                              profile.style,profile.intro_ua,profile.intro_ru
            FROM autopost_ai.prom_supplier_feeds f
            LEFT JOIN autopost_ai.prom_store_feed_links profile
              ON profile.supplier_id=f.supplier_id AND profile.token=%s
            WHERE f.token=%s OR profile.token IS NOT NULL""", (token, token))
        config = cur.fetchone()
        if not config:
            return None
        cur.execute(PRODUCTS + f""" AND f.supplier_id=%s AND c.payload IS NOT NULL AND price.sale_price>0
            AND (f.import_categories IS NULL OR {CATEGORY} = ANY(f.import_categories))
            ORDER BY p.id""", (config['supplier_id'],))
        products = marketplace_pricing.apply(cur, 'prom', config['supplier_id'], cur.fetchall())
    group_size_variants(products)
    if config['style']:
        for product in products:
            product['prom_ai'] = build_store_copy(product['prom_ai'], config)
    if cover_url and config['photo_frame'] != 'off':
        for product in products:
            source = cover_source(product['images'])
            if source and source.startswith('https://'):
                version = revision(source, config['photo_frame'], config['photo_badges'])
                product['images'] = [cover_url(product['id'], version), *product['images']]
    # An unfinished first import must not look like an empty supplier snapshot.
    return build_feed(products) if products else b''


async def enrich_pending(get_db, products, client):
    concurrency = 2
    semaphore = asyncio.Semaphore(concurrency)

    async def process(product):
        return await enrich_product_with_ai(product, {
            'store_id': f"prom-feed:{product['supplier_id']}",
            'default_brand': product['default_brand'],
            'get_db': get_db,
            'client': client,
            'semaphore': semaphore,
        })

    def reason(result):
        if isinstance(result, RateLimitError):
            if result.code in ('insufficient_quota', 'billing_hard_limit_reached'):
                return result.code
            return 'openai_rate_limit'
        if isinstance(result, PromContentError):
            return str(result)
        return type(result).__name__

    errors = Counter()
    enriched = 0
    attempted = 0
    waited = False
    for start in range(0, len(products), concurrency):
        batch = products[start:start + concurrency]
        results = await asyncio.gather(*(process(product) for product in batch), return_exceptions=True)
        failures = Counter(reason(result) for result in results if isinstance(result, BaseException))
        errors.update(failures)
        attempted += len(batch)
        enriched += len(batch) - sum(failures.values())
        if failures['insufficient_quota'] or failures['billing_hard_limit_reached']:
            break
        if failures['openai_rate_limit']:
            if waited:
                break
            if attempted < len(products):
                waited = True
                await asyncio.sleep(60)

    return [dict(status='error' if errors else 'success', enriched=enriched,
                 failed=sum(errors.values()), deferred=len(products)-attempted,
                 failure_reasons=dict(errors))]


def run_pending(get_db, limit=20):
    if os.getenv('PROM_FEED_AI_ENABLED') != '1':
        return []
    with closing(get_db()) as conn, conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"""UPDATE autopost_ai.prom_supplier_feeds AS prioritized
            SET priority_requested_at=NULL
            WHERE prioritized.priority_requested_at IS NOT NULL
              AND NOT EXISTS (
                {PRODUCTS} AND f.supplier_id=prioritized.supplier_id
                AND {SELECTED_CATEGORY} AND {PENDING}
              )""", (str(CONTENT_VERSION),))
        cur.execute(PRODUCTS + f""" AND {PENDING}
                    ORDER BY CASE WHEN {SELECTED_CATEGORY} THEN f.priority_requested_at END
                                 DESC NULLS LAST,
                             {SELECTED_CATEGORY} DESC,
                             (c.payload IS NULL) DESC, p.id LIMIT %s""",
                    (str(CONTENT_VERSION), limit))
        products = cur.fetchall()
    if not products:
        return []

    async def run():
        async with AsyncOpenAI(timeout=30) as client:
            return await enrich_pending(get_db, products, client)

    return asyncio.run(run())
