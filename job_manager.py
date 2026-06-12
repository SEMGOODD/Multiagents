import logging
import uuid
from datetime import datetime
from fastapi import HTTPException
from db import get_db_pool
from config import TIER_LIMITS
from tasks import run_dynamic_pipeline

try:
    from calendar_rules import get_effective_priority
except ImportError:
    def get_effective_priority(base_priority, tier, now=None): 
        return base_priority

logger = logging.getLogger("job_manager")

async def create_and_dispatch_job(
    user: dict,
    payload: dict,
    pipeline_id: str,
    redis_conn
) -> str:
    """
    Gestionnaire centralisé :
    1. Vérifie la limite de concurrence
    2. Calcule la priorité
    3. Push la tâche Celery via le task universel
    4. Enregistre en BD
    """
    username = user["username"]
    tier = user["tier"]
    user_id = user["id"]

    # 1. Vérification de la concurrence (Quotas)
    active_jobs_count = await redis_conn.scard(f"active:{username}")
    max_concurrent_jobs = TIER_LIMITS[tier]["max_concurrent_jobs"]
    
    if active_jobs_count >= max_concurrent_jobs:
        logger.warning(f"Refusal: {username} ({tier}) reached concurrency limit.")

        rejected_id = str(uuid.uuid4())
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO jobs (id, user_id, task_type, status, completed_at) 
                VALUES ($1::uuid, $2, $3, 'REJECTED', CURRENT_TIMESTAMP)
                """,
                rejected_id, user_id, pipeline_id
            )
        raise HTTPException(
            status_code=429,
            detail=f"Limite de jobs simultanés atteinte ({max_concurrent_jobs}). Veuillez attendre qu'un job se termine."
        )

    # 2. Calcul des priorités et files
    queue = TIER_LIMITS[tier]["queue"]
    base_priority = TIER_LIMITS[tier]["base_priority"]
    final_priority = get_effective_priority(base_priority, tier)

    # 3. Envoi asynchrone à Celery (Utilisation de la tâche dynamique)
    task = run_dynamic_pipeline.apply_async(
        kwargs={
            "pipeline_id": pipeline_id,
            "payload": payload,
            "username": username,
            "tier": tier,
        },
        queue=queue,
        priority=final_priority,
    )
    
    logger.info(f"Job {task.id} pushed to Celery ({queue}, priority={final_priority})")

    # 4. Verrou de concurrence dans Redis
    await redis_conn.sadd(f"active:{username}", task.id)
    await redis_conn.expire(f"active:{username}", 7200)

    # 5. Sauvegarde et persistance dans PostgreSQL
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO jobs (id, user_id, task_type, status) 
            VALUES ($1::uuid, $2, $3, $4)
            """,
            task.id, user_id, pipeline_id, "PENDING"
        )

    return task.id