import asyncio
import secrets
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import get_db_pool

async def create_100_students():
    pool = await get_db_pool()
    keys = []
    async with pool.acquire() as conn:
        for i in range(1, 101):
            username = f"test_student_{i}"
            api_key = f"ma-test-{secrets.token_urlsafe(16)}"
            try:
                user_id = await conn.fetchval(
                    "INSERT INTO users (username, tier) VALUES ($1, 'student') RETURNING id", 
                    username
                )
                await conn.execute(
                    "INSERT INTO api_keys (user_id, api_key) VALUES ($1, $2)", 
                    user_id, api_key
                )
                keys.append(api_key)
            except Exception:
                pass 
    
    with open("test_keys.txt", "w") as f:
        f.write("\n".join(keys))
    print(f"{len(keys)} étudiants générés. Clés sauvegardées dans test_keys.txt")

if __name__ == "__main__":
    asyncio.run(create_100_students())