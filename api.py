import os
import re
import json
import uuid
from datetime import datetime, timezone
from db import get_db_pool
from job_manager import create_and_dispatch_job
from agents.llm_client import llm

import redis.asyncio as aioredis
from typing import List
import asyncpg
from celery.result import AsyncResult
from fastapi import FastAPI, Header, HTTPException, Depends, WebSocket, WebSocketDisconnect, Request
from pydantic import BaseModel, Field
from config import TIER_LIMITS
from registry import REGISTRY

app = FastAPI(
    title= "Multi-Agent Platform API",
    description="Plateforme multi-agents avec plugins dynamiques",
    version = "1.0.0",
)

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://Omniscient:qebVZuLhX78kuaOPHQP0y8mE3bwq@localhost:5432/multiagent")

#---Redis---#
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
_redis_pool = None

async def get_redis() -> aioredis.Redis:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis_pool
 
#---Auth---#
async def require_api_key(x_api_key: str = Header(...)) -> dict:
    """Vérifie la clé API dans PostgreSQL, retourne les infos user."""
    pool = await get_db_pool()
    
    query = """
        SELECT u.id, u.username, u.tier 
        FROM users u
        JOIN api_keys ak ON u.id = ak.user_id
        WHERE ak.api_key = $1 AND ak.is_active = TRUE
    """
    
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, x_api_key)
        
    if not row:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    return dict(row)

#---Modèles Communs---#
class JobResponse(BaseModel):
    job_id: str
    status: str
    submitted_at: str
    queue: str
 
class JobStatus(BaseModel):
    job_id: str
    status: str
    result: dict | None = None
    error: str | None = None
 
class RouteRequest(BaseModel):
    prompt: str

class MessageCreate(BaseModel):
    role: str
    content: str

class ConversationUpdate(BaseModel):
    title: str

#---Génération Dynamique des Endpoints de Pipelines---# 
for p_id, p_info in REGISTRY.items():
    
    def create_endpoint(pipeline_id=p_id):
        async def endpoint(req: Request, user: dict = Depends(require_api_key)):
            try:
                payload = await req.json()
            except Exception:
                payload = {}

            r = await get_redis()
            
            job_id = await create_and_dispatch_job(
                user=user,
                payload=payload,
                pipeline_id=pipeline_id,
                redis_conn=r
            )
            
            tier = user["tier"]
            return JobResponse(
                job_id=job_id,
                status="queued",
                submitted_at=datetime.now().isoformat(),
                queue=TIER_LIMITS[tier]["queue"],
            )
        return endpoint

    # Ajout de la route sur FastAPI
    app.add_api_route(
        path=f"/jobs/{p_id}",
        endpoint=create_endpoint(),
        methods=["POST"],
        response_model=JobResponse,
        tags=["Dynamic Pipelines"],
        summary=p_info.get("name", p_id),
        description=p_info.get("description", "")
    )


#---Endpoints Fixes (Santé, Historique, Websockets)---# 
@app.get("/health", tags=["System"])
async def health():
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}
 
@app.get("/jobs/{job_id}", response_model=JobStatus, tags=["Jobs"])
async def get_job(job_id: str, user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    r = await get_redis()
    
    async with pool.acquire() as conn:
        job_record = await conn.fetchrow("SELECT user_id FROM jobs WHERE id = $1::uuid", job_id)
        if not job_record:
            raise HTTPException(status_code=404, detail="Job not found")
        if job_record["user_id"] != user["id"] and user["tier"] != "admin":
            raise HTTPException(status_code=403, detail="Access denied to this job")
 
    result = AsyncResult(job_id)
    status = result.status
 
    if status in ("SUCCESS", "FAILURE"):
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE jobs SET status = $1, completed_at = CURRENT_TIMESTAMP WHERE id = $2::uuid AND status != $1",
                status, job_id
            )
        await r.srem(f"active:{user['username']}", job_id)

        if status == "SUCCESS":
            return JobStatus(job_id=job_id, status=status, result=result.result)
        else:
            return JobStatus(job_id=job_id, status=status, error=str(result.result))
 
    return JobStatus(job_id=job_id, status=status)

@app.get("/my-jobs", tags=["Jobs"])
async def get_my_jobs(user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    query = "SELECT id, task_type, status, submitted_at, completed_at FROM jobs WHERE user_id = $1 ORDER BY submitted_at DESC"
    async with pool.acquire() as conn:
        rows = await conn.fetch(query, user["id"])
    jobs_history = [dict(row) for row in rows]
    return {"username": user["username"], "tier": user["tier"], "total_jobs": len(jobs_history), "jobs": jobs_history}
 
@app.get("/queue/stats", tags=["System"])
async def queue_stats(user: dict = Depends(require_api_key)):
    if user["tier"] not in ("admin", "researcher"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    r = await get_redis()
    stats = {q: {"pending": await r.llen(q)} for q in ("high", "default", "low")}
    
    active = await r.keys("active:*")
    total_active = sum([await r.scard(key) for key in active])
 
    return {"queues": stats, "total_active": total_active, "timestamp": datetime.now(timezone.utc).isoformat()}

@app.websocket("/ws/jobs/{job_id}")
async def websocket_job_status(websocket: WebSocket, job_id: str):
    await websocket.accept()
    pool = await get_db_pool()
    try:
        async with pool.acquire() as conn:
            job_record = await conn.fetchrow("SELECT user_id FROM jobs WHERE id = $1::uuid", job_id)
            if not job_record:
                await websocket.send_json({"error": "Job not found"})
                await websocket.close()
                return
        while True:
            result = AsyncResult(job_id)
            status = result.status
            if status in ("SUCCESS", "FAILURE"):
                async with pool.acquire() as conn:
                    await conn.execute("UPDATE jobs SET status = $1, completed_at = CURRENT_TIMESTAMP WHERE id = $2::uuid AND status != $1", status, job_id)
                
                payload = {"status": status, "result": result.result} if status == "SUCCESS" else {"status": status, "error": str(result.result)}
                await websocket.send_json(payload)
                break
            else:
                await websocket.send_json({"status": status})
            import asyncio
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        pass
    finally:
        try:
            await websocket.close()
        except:
            pass

@app.post("/route", tags=["System"])
async def route_intent(req: RouteRequest, user: dict = Depends(require_api_key)):
    """Analyse la requête de l'utilisateur avec vLLM pour déterminer le bon pipeline et le langage."""
    
    pipelines_info = ""
    for p_id, p_data in REGISTRY.items():
        desc = p_data.get('description', 'Traitement de code')
        pipelines_info += f"- \"{p_id}\" : {desc}\n"

    prompt = f"""Tu es un routeur système pour une plateforme multi-agents éducative.
            Analyse la requête ci-dessous et retourne UNIQUEMENT un objet JSON valide, sans balises markdown ni texte supplémentaire.

            Règles :
            - "pipeline_id" doit correspondre EXACTEMENT à l'ID qui correspond le mieux à l'intention, parmi cette liste :
            {pipelines_info}
            - "language" doit être le nom du langage de programmation déduit de la requête (ex: via la syntaxe, les mots-clés, ou une demande explicite). S'il n'y a absolument aucun indice pour le déduire, retourne "auto".

            Format JSON strict attendu :
            {{"pipeline_id": "choix", "language": "choix"}}

            Requête de l'utilisateur :
            {req.prompt}
            """
    
    response = await llm.chat(
        task="summarization",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=300,
        temperature=0.0 
    )
    
    default_pipeline = "general_chat" if "general_chat" in REGISTRY else (list(REGISTRY.keys())[0] if REGISTRY else "tdd_generation")
    
    match = re.search(r'\{.*?\}', response, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if data.get("pipeline_id") not in REGISTRY:
                data["pipeline_id"] = default_pipeline
                
            return data
        except json.JSONDecodeError:
            pass
            
    return {"pipeline_id": default_pipeline, "language": "auto"}


@app.get("/chats", tags=["Chats"])
async def get_my_chats(user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    
    # 1. Purge automatique des conversations de plus de 1 mois (30 jours)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM conversations WHERE last_updated < NOW() - INTERVAL '30 days'")
        
        # 2. Récupération des conversations de l'utilisateur
        convs = await conn.fetch(
            "SELECT id, title, last_updated FROM conversations WHERE user_id = $1 ORDER BY last_updated DESC", 
            user["id"]
        )
        
        result = []
        for c in convs:
            msgs = await conn.fetch(
                "SELECT role, content FROM messages WHERE conversation_id = $1 ORDER BY created_at ASC", 
                c["id"]
            )
            result.append({
                "id": str(c["id"]),
                "title": c["title"],
                "messages": [{"role": m["role"], "content": m["content"]} for m in msgs]
            })
            
    return {"conversations": result}

@app.post("/chats", tags=["Chats"])
async def create_chat(user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    new_id = str(uuid.uuid4())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, user_id) VALUES ($1::uuid, $2)", 
            new_id, user["id"]
        )
    return {"id": new_id, "title": "Nouvelle discussion", "messages": []}

@app.put("/chats/{chat_id}", tags=["Chats"])
async def update_chat_title(chat_id: str, payload: ConversationUpdate, user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE conversations SET title = $1, last_updated = CURRENT_TIMESTAMP WHERE id = $2::uuid AND user_id = $3", 
            payload.title, chat_id, user["id"]
        )
    return {"status": "updated"}

@app.post("/chats/{chat_id}/messages", tags=["Chats"])
async def add_message(chat_id: str, msg: MessageCreate, user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO messages (conversation_id, role, content) VALUES ($1::uuid, $2, $3)", 
            chat_id, msg.role, msg.content
        )
        await conn.execute(
            "UPDATE conversations SET last_updated = CURRENT_TIMESTAMP WHERE id = $1::uuid", 
            chat_id
        )
    return {"status": "added"}

@app.delete("/chats/{chat_id}", tags=["Chats"])
async def delete_chat(chat_id: str, user: dict = Depends(require_api_key)):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM conversations WHERE id = $1::uuid AND user_id = $2", chat_id, user["id"])
    return {"status": "deleted"}

@app.get("/admin/chats", tags=["Admin"])
async def get_all_chats_admin(user: dict = Depends(require_api_key)):
    if user["tier"] != "admin":
        raise HTTPException(status_code=403, detail="Accès réservé aux administrateurs.")
    
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT c.id, c.title, c.last_updated, u.username 
            FROM conversations c 
            JOIN users u ON c.user_id = u.id 
            ORDER BY c.last_updated DESC LIMIT 50
        """)
        
        result = []
        for r in rows:
            msgs = await conn.fetch("SELECT role, content FROM messages WHERE conversation_id = $1 ORDER BY created_at ASC", r["id"])
            result.append({
                "id": str(r["id"]),
                "username": r["username"],
                "title": r["title"],
                "last_updated": r["last_updated"].isoformat(),
                "messages": [{"role": m["role"], "content": m["content"]} for m in msgs]
            })
    return {"all_conversations": result}

@app.get("/quota", tags=["System"])
async def get_user_quota(user: dict = Depends(require_api_key)):
    r = await get_redis()
    limit = TIER_LIMITS[user["tier"]]["max_tokens_per_hour"]
    hour_key = f"ratelimit:{user['username']}:{datetime.now().strftime('%Y%m%d%H')}"
    
    used = await r.get(hour_key)
    used = int(used) if used else 0
    remaining = max(0, limit - used)
    
    return {
        "used": used,
        "limit": limit,
        "remaining": remaining
    }