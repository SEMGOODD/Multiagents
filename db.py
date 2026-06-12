import asyncpg
import os
import structlog

log = structlog.get_logger()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://Omniscient:qebVZuLhX78kuaOPHQP0y8mE3bwq@localhost:5432/multiagent")

_pool = None

async def get_db_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        log.info("db.pool.init", url=DATABASE_URL)
        _pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=50)
    return _pool

async def close_db_pool():
    global _pool
    if _pool:
        await _pool.close()
        _pool = None