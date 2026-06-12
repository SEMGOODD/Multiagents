import asyncio
import os
import time
import sys
from datetime import datetime

import redis
from celery import Celery
from celery.utils.log import get_task_logger
from db import get_db_pool
from agents.llm_client import current_job_id
from config import TIER_LIMITS
from registry import REGISTRY

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
logger = get_task_logger(__name__)

REDIS_URL   = os.getenv("REDIS_URL", "redis://localhost:6379/0")
RATE_WINDOW = 3600  # 1 heure

# Celery app 

app = Celery(
    "multiagent",
    broker=REDIS_URL,
    backend=REDIS_URL,
)

app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    result_expires=86400,
    broker_transport_options={
        "priority_steps": list(range(10)),
        "queue_order_strategy": "priority",
    },
    task_queues={
        "high":    {"exchange": "high",    "routing_key": "high"},
        "default": {"exchange": "default", "routing_key": "default"},
        "low":     {"exchange": "low",     "routing_key": "low"},
    },
    task_default_queue="default",
)

# Redis client + rate limiting

_redis = redis.from_url(REDIS_URL, decode_responses=True)

_RATE_LIMIT_SCRIPT = _redis.register_script("""
    local key       = KEYS[1]
    local requested = tonumber(ARGV[1])
    local limit     = tonumber(ARGV[2])
    local window    = tonumber(ARGV[3])

    local used = tonumber(redis.call('GET', key) or 0)
    if used + requested > limit then
        return {0, math.max(0, limit - used)}
    end
    redis.call('INCRBY', key, requested)
    redis.call('EXPIRE', key, window)
    return {1, limit - used - requested}
""")


def check_rate_limit(user_id: str, tier: str, requested_tokens: int) -> tuple[bool, int]:
    limit    = TIER_LIMITS[tier]["max_tokens_per_hour"]
    hour_key = f"ratelimit:{user_id}:{datetime.now().strftime('%Y%m%d%H')}"
    result   = _RATE_LIMIT_SCRIPT(keys=[hour_key], args=[requested_tokens, limit, RATE_WINDOW])
    return bool(result[0]), int(result[1])


def check_concurrent_limit(user_id: str, tier: str) -> bool:
    max_jobs = TIER_LIMITS[tier]["max_concurrent_jobs"]
    active   = _redis.scard(f"active:{user_id}")
    return active < max_jobs


def register_job(user_id: str, task_id: str):
    _redis.sadd(f"active:{user_id}", task_id)
    _redis.expire(f"active:{user_id}", 7200)


def unregister_job(user_id: str, task_id: str):
    _redis.srem(f"active:{user_id}", task_id)


# Helper async

def _run(coro):
    """Exécute une coroutine depuis un contexte synchrone (Celery worker)."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError
        return loop.run_until_complete(coro)
    except RuntimeError:
        return asyncio.run(coro)

async def _update_job_db(job_id: str, tokens: int, status: str):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE jobs 
            SET tokens_used = $1, status = $2, completed_at = CURRENT_TIMESTAMP 
            WHERE id = $3::uuid
            """,
            tokens, status, job_id
        )

# TÂCHE UNIQUE DYNAMIQUE

@app.task(bind=True, name="tasks.run_dynamic_pipeline", max_retries=1)
def run_dynamic_pipeline(self, pipeline_id: str, payload: dict,
                         username: str = "anonymous", tier: str = "student"):
    """
    Tâche Celery universelle : route la demande vers le graphe défini dans
    pipelines/<pipeline_id>/graph.py en lui passant le payload comme arguments.
    """
    
    if pipeline_id not in REGISTRY:
        return {"error": f"Pipeline inconnu ou non chargé: {pipeline_id}"}
        
    pipeline = REGISTRY[pipeline_id]
    entry_func = pipeline["entry_func"]
    
    BLOCKED_TOKENS = pipeline.get("blocked_tokens", 5000)
    job_id = self.request.id
    
    # 1. Vérifications Rate Limit
    allowed, remaining = check_rate_limit(username, tier, BLOCKED_TOKENS)
    if not allowed:
        return {"error": "rate_limit_exceeded", "remaining_tokens": remaining}

    register_job(username, job_id)
    
    # 2. Contexte pour le Tracker de LLM
    current_job_id.set(job_id)
    _redis.set(f"tokens_counter:{job_id}", 0)

    try:
        logger.info(f"[{pipeline_id}] user={username} payload={payload}")

        expected_inputs = pipeline.get("inputs", {})
        if expected_inputs:
            missing = [k for k in expected_inputs if k not in payload]
            extra   = [k for k in payload if k not in expected_inputs]
            if missing or extra:
                return {
                    "error": "invalid_payload",
                    "missing_keys": missing,
                    "unexpected_keys": extra,
                    "expected": list(expected_inputs.keys()),
                }
        
        # 3. EXÉCUTION DYNAMIQUE DU GRAPHE LANGGRAPH
        result = _run(entry_func(**payload))
        
        # 4. Comptabilité des tokens
        actual_used = int(_redis.get(f"tokens_counter:{job_id}") or 0)
        
        if actual_used < BLOCKED_TOKENS:
            refund = BLOCKED_TOKENS - actual_used
            hour_key = f"ratelimit:{username}:{datetime.now().strftime('%Y%m%d%H')}"
            _redis.decrby(hour_key, refund)
        
        # 5. Détermination du statut final
        final_status = "SUCCESS"
        if isinstance(result, dict) and result.get("test_passed") is False:
             final_status = "FAILURE"
             
        _run(_update_job_db(job_id, actual_used, final_status))
        _redis.delete(f"tokens_counter:{job_id}")

        return {
            "username": username,
            "pipeline": pipeline_id,
            "tokens_used": actual_used,
            **result 
        }

    except Exception as exc:
        actual_used = int(_redis.get(f"tokens_counter:{job_id}") or 0)
        _run(_update_job_db(job_id, actual_used, "FAILURE"))
        _redis.delete(f"tokens_counter:{job_id}")
        
        raise self.retry(exc=exc, countdown=10)

    finally:
        # 6. Nettoyage global garanti
        unregister_job(username, job_id)
        if "file_path" in payload:
            try:
                if os.path.exists(payload["file_path"]):
                    os.remove(payload["file_path"])
            except OSError:
                pass