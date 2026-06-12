import json
import uuid
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as aioredis
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse

from tasks import run_tdd_task, run_review_task
from db import get_db_pool
from celery.result import AsyncResult
import os

# ─── Config ──────────────────────────────────────────────────────────────────

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
AGENT_CARD_PATH = os.path.join(os.path.dirname(__file__), "a2a_agent_card.json")

# Load agent card once at startup
with open(AGENT_CARD_PATH) as f:
    AGENT_CARD = json.load(f)

# ─── Redis pool (reuse from api.py if in same process, else create) ─────────

_redis_pool = None

async def get_redis() -> aioredis.Redis:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis_pool


# ─── A2A Protocol Helpers ────────────────────────────────────────────────────

def make_jsonrpc_response(id: Any, result: Any) -> dict:
    """Build a JSON-RPC 2.0 success response."""
    return {"jsonrpc": "2.0", "id": id, "result": result}


def make_jsonrpc_error(id: Any, code: int, message: str, data: Any = None) -> dict:
    """Build a JSON-RPC 2.0 error response."""
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": id, "error": error}


def make_task_object(task_id: str, context_id: str, state: str,
                     artifacts: list = None, message: dict = None) -> dict:
    """Build an A2A Task object."""
    task = {
        "id": task_id,
        "contextId": context_id,
        "status": {
            "state": state,
        },
    }
    if message:
        task["status"]["message"] = message
    if artifacts:
        task["artifacts"] = artifacts
    return task


def make_text_message(role: str, text: str) -> dict:
    """Build an A2A Message with a text Part."""
    return {
        "role": role,
        "parts": [{"text": text}],
        "messageId": str(uuid.uuid4()),
    }


def make_artifact(name: str, data: Any) -> dict:
    """Build an A2A Artifact from structured data."""
    return {
        "artifactId": str(uuid.uuid4()),
        "name": name,
        "parts": [
            {
                "data": data,
                "metadata": {"mediaType": "application/json"},
            }
        ],
    }


# ─── Skill Router ────────────────────────────────────────────────────────────

def detect_skill(message_text: str) -> str | None:
    """
    Simple keyword-based skill detection from the user's message.
    In production, you'd use an LLM or more sophisticated NLU.
    """
    text_lower = message_text.lower()

    # Code review keywords
    review_keywords = ["review", "analyze", "analyse", "improve", "quality", "check my code"]
    if any(kw in text_lower for kw in review_keywords):
        return "code_review"

    # TDD keywords (default for code-related requests)
    tdd_keywords = ["write", "create", "implement", "generate", "function", "class",
                     "tdd", "test-driven", "code"]
    if any(kw in text_lower for kw in tdd_keywords):
        return "tdd_pipeline"

    return None


# ─── Auth Helper ─────────────────────────────────────────────────────────────

async def authenticate_a2a(request: Request) -> dict:
    """
    Authenticate A2A request using the same API key system as the REST API.
    Returns user dict or raises HTTPException.
    """
    api_key = request.headers.get("X-API-Key")
    if not api_key:
        raise HTTPException(status_code=401, detail="Missing X-API-Key header")

    r = await get_redis()
    raw = await r.get(f"apikey:{api_key}")
    if not raw:
        raise HTTPException(status_code=401, detail="Invalid API key")

    return json.loads(raw)


# ─── Map Celery states to A2A TaskStates ─────────────────────────────────────

CELERY_TO_A2A_STATE = {
    "PENDING":  "submitted",
    "STARTED":  "working",
    "RETRY":    "working",
    "SUCCESS":  "completed",
    "FAILURE":  "failed",
    "REVOKED":  "canceled",
}


# ─── JSON-RPC Method Handlers ────────────────────────────────────────────────

async def handle_message_send(params: dict, user: dict) -> dict:
    """
    Handle A2A 'message/send'.
    
    Extracts the task description from the message, detects which skill to use,
    dispatches to the appropriate Celery task, and returns an A2A Task object.
    """
    message = params.get("message", {})
    parts = message.get("parts", [])

    # Extract text from parts
    text_parts = [p.get("text", "") for p in parts if "text" in p]
    user_text = " ".join(text_parts).strip()

    if not user_text:
        return make_task_object(
            task_id=str(uuid.uuid4()),
            context_id=params.get("contextId", str(uuid.uuid4())),
            state="failed",
            message=make_text_message("agent", "No text content found in message."),
        )

    # Detect skill
    skill = detect_skill(user_text)
    context_id = params.get("contextId", str(uuid.uuid4()))

    if skill == "tdd_pipeline":
        # Dispatch to TDD Celery task
        celery_task = run_tdd_task.apply_async(
            kwargs={
                "task_description": user_text,
                "language": "python",
                "username": user["username"],
                "tier": user["tier"],
            },
            queue="default",
        )
        task_id = celery_task.id

        # Store A2A metadata
        r = await get_redis()
        await r.setex(
            f"a2a_task:{task_id}",
            86400,
            json.dumps({
                "context_id": context_id,
                "skill": "tdd_pipeline",
                "username": user["username"],
                "submitted_at": datetime.now(timezone.utc).isoformat(),
            }),
        )

        return make_task_object(
            task_id=task_id,
            context_id=context_id,
            state="submitted",
            message=make_text_message(
                "agent",
                f"TDD pipeline started for: {user_text[:100]}..."
            ),
        )

    elif skill == "code_review":
        # For code review, check if JSON data with code is provided
        code_data = None
        for part in parts:
            if "data" in part:
                code_data = part["data"]
                break

        if code_data and isinstance(code_data, dict):
            code = code_data.get("code", "")
            filename = code_data.get("filename", "submission.py")
        else:
            # Treat the text as code to review
            code = user_text
            filename = "submission.py"

        # Write code to shared tmp
        import tempfile
        tmp_dir = os.getenv("SHARED_TMP", "/tmp/multiagent")
        os.makedirs(tmp_dir, exist_ok=True)
        job_id = str(uuid.uuid4())
        tmp_path = os.path.join(tmp_dir, f"{job_id}_{filename}")
        with open(tmp_path, "w") as f:
            f.write(code)

        celery_task = run_review_task.apply_async(
            kwargs={
                "file_path": tmp_path,
                "student_name": user["username"],
                "username": user["username"],
                "tier": user["tier"],
            },
            queue="default",
            task_id=job_id,
        )

        r = await get_redis()
        await r.setex(
            f"a2a_task:{celery_task.id}",
            86400,
            json.dumps({
                "context_id": context_id,
                "skill": "code_review",
                "username": user["username"],
                "submitted_at": datetime.now(timezone.utc).isoformat(),
            }),
        )

        return make_task_object(
            task_id=celery_task.id,
            context_id=context_id,
            state="submitted",
            message=make_text_message("agent", f"Code review started for: {filename}"),
        )

    else:
        # Unknown skill
        return make_task_object(
            task_id=str(uuid.uuid4()),
            context_id=context_id,
            state="failed",
            message=make_text_message(
                "agent",
                "I couldn't determine which skill to use. "
                "Try asking me to 'write a function...' (TDD) or 'review this code...' (Code Review)."
            ),
        )


async def handle_tasks_get(params: dict, user: dict) -> dict:
    """
    Handle A2A 'tasks/get'.
    
    Retrieves task status from Celery and maps it to A2A format.
    """
    task_id = params.get("id")
    if not task_id:
        raise ValueError("Missing 'id' in params")

    r = await get_redis()

    # Check ownership
    meta_raw = await r.get(f"a2a_task:{task_id}")
    if meta_raw:
        meta = json.loads(meta_raw)
        if meta["username"] != user["username"] and user["tier"] != "admin":
            raise PermissionError("Access denied to this task")
        context_id = meta["context_id"]
    else:
        context_id = params.get("contextId", "unknown")

    # Get Celery result
    result = AsyncResult(task_id)
    a2a_state = CELERY_TO_A2A_STATE.get(result.status, "unknown")

    task = make_task_object(
        task_id=task_id,
        context_id=context_id,
        state=a2a_state,
    )

    if result.status == "SUCCESS" and result.result:
        task["artifacts"] = [make_artifact("result", result.result)]
    elif result.status == "FAILURE":
        task["status"]["message"] = make_text_message("agent", str(result.result))

    return task


async def handle_tasks_cancel(params: dict, user: dict) -> dict:
    """
    Handle A2A 'tasks/cancel'.
    Revokes the Celery task and updates the database.
    """
    task_id = params.get("id")
    if not task_id:
        raise ValueError("Missing 'id' in params")

    r = await get_redis()

    # Check ownership
    meta_raw = await r.get(f"a2a_task:{task_id}")
    if meta_raw:
        meta = json.loads(meta_raw)
        if meta["username"] != user["username"] and user["tier"] != "admin":
            raise PermissionError("Access denied to this task")
        context_id = meta["context_id"]
    else:
        context_id = "unknown"

    # Revoke in Celery
    result = AsyncResult(task_id)
    result.revoke(terminate=True)

    # Clean up active jobs
    await r.srem(f"active:{user['username']}", task_id)

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE jobs 
            SET status = 'REVOKED', completed_at = CURRENT_TIMESTAMP 
            WHERE id = $1::uuid
            """,
            task_id
        )

    return make_task_object(
        task_id=task_id,
        context_id=context_id,
        state="canceled",
        message=make_text_message("agent", "Task canceled by client."),
    )

# ─── JSON-RPC Dispatcher ─────────────────────────────────────────────────────

# Map A2A methods to handlers
METHOD_HANDLERS = {
    "message/send":   handle_message_send,
    "tasks/get":      handle_tasks_get,
    "tasks/cancel":   handle_tasks_cancel,
}


# ─── Register A2A routes on any FastAPI app ──────────────────────────────────

def register_a2a_routes(app: FastAPI):
    """
    Register A2A endpoints on an existing FastAPI app.
    
    Call this from your api.py:
        from a2a_server import register_a2a_routes
        register_a2a_routes(app)
    """

    @app.get("/.well-known/agent.json", tags=["A2A"])
    async def agent_card():
        """A2A Agent Card — discovery endpoint."""
        return JSONResponse(content=AGENT_CARD, media_type="application/json")

    @app.post("/a2a", tags=["A2A"])
    async def a2a_jsonrpc(request: Request):
        """
        A2A JSON-RPC 2.0 endpoint.
        
        Supported methods:
          - message/send: Submit a new task via natural language
          - tasks/get:    Get status/result of a task
          - tasks/cancel: Cancel a running task
        """
        # Authenticate
        user = await authenticate_a2a(request)

        # Parse JSON-RPC request
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                content=make_jsonrpc_error(None, -32700, "Parse error"),
                status_code=400,
            )

        jsonrpc_version = body.get("jsonrpc")
        if jsonrpc_version != "2.0":
            return JSONResponse(
                content=make_jsonrpc_error(body.get("id"), -32600, "Invalid JSON-RPC version"),
                status_code=400,
            )

        method = body.get("method")
        params = body.get("params", {})
        request_id = body.get("id", 1)

        handler = METHOD_HANDLERS.get(method)
        if not handler:
            return JSONResponse(
                content=make_jsonrpc_error(
                    request_id, -32601,
                    f"Method not found: {method}",
                    {"supported": list(METHOD_HANDLERS.keys())},
                ),
                status_code=400,
            )

        try:
            result = await handler(params, user)
            return JSONResponse(content=make_jsonrpc_response(request_id, result))
        except PermissionError as e:
            return JSONResponse(
                content=make_jsonrpc_error(request_id, -32003, str(e)),
                status_code=403,
            )
        except ValueError as e:
            return JSONResponse(
                content=make_jsonrpc_error(request_id, -32602, str(e)),
                status_code=400,
            )
        except Exception as e:
            return JSONResponse(
                content=make_jsonrpc_error(request_id, -32000, f"Internal error: {str(e)}"),
                status_code=500,
            )