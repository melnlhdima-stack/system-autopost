import hashlib
import os
import re
from decimal import Decimal, InvalidOperation

from psycopg2.extras import Json, RealDictCursor

DAILY_LIMIT_DEFAULT = '20'
# Published Standard token rates in USD per million at implementation.
DEFAULT_RATES = {
    'gpt-4o-mini': ('0.15', '0.60'),
    'gpt-4o': ('2.50', '10.00'),
    'gpt-4.1-mini': ('0.40', '1.60'),
    'gpt-4.1-mini-2025-04-14': ('0.40', '1.60'),
    'gpt-6-luna': ('0.10', '0.50'),
}
DAY = "date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"


def daily_limit():
    raw = os.getenv('AI_DAILY_LIMIT', DAILY_LIMIT_DEFAULT)
    if not re.fullmatch(r'[0-9]{1,4}', raw):
        raise ValueError('Укажіть AI_DAILY_LIMIT від 0 до 9999.')
    return int(raw)


def configured_rates(model):
    defaults = DEFAULT_RATES.get(model, ('', ''))
    try:
        rates = tuple(
            Decimal(os.getenv(key, default))
            for key, default in zip(('AI_INPUT_USD_PER_MILLION', 'AI_OUTPUT_USD_PER_MILLION'), defaults)
        )
        if all(rate.is_finite() and 0 <= rate <= 10000 for rate in rates):
            return rates
    except InvalidOperation:
        pass
    raise ValueError('Налаштуйте ціни вхідних і вихідних токенів AI для вибраної моделі.')


def screenshot_batch(images):
    # Ignore ordering and repeated copies of normalized images.
    unique = {hashlib.sha256(image).digest(): image for image in images}
    sorted_hashes = sorted(unique)
    digest = hashlib.sha256(b''.join(sorted_hashes)).hexdigest()
    return digest, [unique[item] for item in sorted_hashes]


def reserve(conn, fingerprint, model, limit, repeat_from, provider_ready):
    """Persist a single reservation before any call to the paid API."""
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SET LOCAL statement_timeout = '8s'")
        cur.execute("SELECT pg_advisory_xact_lock(1808, 2)")
        cur.execute("""
            SELECT id, state, started_at > now() - interval '10 minutes' AS active
            FROM autopost_ai.analysis_attempts
            WHERE fingerprint = %s ORDER BY id DESC LIMIT 1
        """, (fingerprint,))
        latest = cur.fetchone()
        if latest and latest['state'] == 'pending' and latest['active']:
            return {'state': 'pending'}
        latest_id = str(latest['id']) if latest else None
        if latest and repeat_from != latest_id:
            cur.execute("""
                SELECT draft FROM autopost_ai.analysis_attempts
                WHERE fingerprint = %s AND draft IS NOT NULL
                  AND finished_at >= now() - interval '7 days'
                ORDER BY id DESC LIMIT 1
            """, (fingerprint,))
            cached = cur.fetchone()
            if cached:
                return {'state': 'cached', 'draft': cached['draft'], 'repeat_from': latest_id}
            return {'state': 'repeat_required', 'repeat_from': latest_id}
        if repeat_from is not None and repeat_from != latest_id:
            return {'state': 'stale'}
        if not provider_ready:
            return {'state': 'unconfigured'}
        cur.execute('SELECT clock_timestamp() AS at')
        started_at = cur.fetchone()['at']
        cur.execute("""
            SELECT COUNT(*) AS total FROM autopost_ai.analysis_attempts
            WHERE started_at >= (date_trunc('day', %s::timestamptz AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
        """, (started_at,))
        if cur.fetchone()['total'] >= limit:
            return {'state': 'quota', 'limit': limit}
        cur.execute("""
            UPDATE autopost_ai.analysis_attempts SET draft = NULL
            WHERE draft IS NOT NULL AND finished_at < now() - interval '7 days'
        """)
        cur.execute("""
            INSERT INTO autopost_ai.analysis_attempts (fingerprint, model, started_at)
            VALUES (%s, %s, %s) RETURNING id
        """, (fingerprint, model, started_at))
        return {'state': 'reserved', 'id': cur.fetchone()['id']}


def finish(conn, attempt_id, draft, usage, rates):
    tokens = (None, None)
    estimate = None
    if isinstance(usage, dict):
        candidates = (usage.get('input_tokens'), usage.get('output_tokens'))
        if all(type(n) is int and 0 <= n <= 2**31 - 1 for n in candidates):
            tokens = candidates
            estimate = sum(n * rate for n, rate in zip(tokens, rates)) / Decimal(1_000_000)
    with conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '8s'")
        cur.execute("""
            UPDATE autopost_ai.analysis_attempts
            SET state = %s, draft = %s, finished_at = clock_timestamp(),
                input_tokens = %s, output_tokens = %s, estimated_usd = %s
            WHERE id = %s AND state = 'pending'
        """, ('complete' if draft is not None else 'unconfirmed',
              Json(draft) if draft is not None else None, *tokens, estimate, attempt_id))


def daily_summary(conn):
    with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL statement_timeout = '5s'")
        cur.execute(f"""
            SELECT COUNT(*) AS attempts, COUNT(*) FILTER (WHERE state = 'complete') AS completed,
                   COUNT(*) FILTER (WHERE estimated_usd IS NULL) AS without_estimate,
                   COALESCE(SUM(input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(estimated_usd), 0) AS estimated_usd
            FROM autopost_ai.analysis_attempts WHERE started_at >= ({DAY})
        """)
        return dict(cur.fetchone())
