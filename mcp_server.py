from __future__ import annotations
import asyncio
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone

import redis
from celery.result import AsyncResult
from mcp.server import FastMCP

from db import get_db_pool
from config import TIER_LIMITS
from calendar_rules import (
    CALENDAR_RULES,
    get_calendar_multiplier,
    get_effective_priority,
)

from registry import REGISTRY
from tasks import (
    app as celery_app,
    run_dynamic_pipeline,
    check_rate_limit,
    check_concurrent_limit,
)

# Server init 

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
MCP_HOST = os.getenv("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.getenv("MCP_PORT", "8090"))

mcp = FastMCP(
    name="multiagent-education",
    instructions=(
        "Multi-Agent Educational Platform MCP Server. "
        "Provides tools for executing AI pipelines (like TDD, code review, etc.), "
        "job management, and resources for monitoring queues. "
        "All tools require a username and tier (student/researcher/admin)."
    ),
    host=MCP_HOST,
    port=MCP_PORT,
)

_redis = redis.from_url(REDIS_URL, decode_responses=True)


# OUTILS DYNAMIQUES (Générés depuis le REGISTRY)

for p_id, p_info in REGISTRY.items():
    
    def create_mcp_tool(pipeline_id=p_id, manifest=p_info):
        # On injecte les inputs attendus dans la description pour que le LLM sache quoi envoyer
        expected_inputs = manifest.get("inputs", {})
        desc = (
            f"{manifest.get('description', '')}\n"
            f"IMPORTANT: The 'payload' dictionary MUST contain these keys: {json.dumps(expected_inputs)}"
        )

        @mcp.tool(name=f"run_{pipeline_id}", description=desc)
        def dynamic_tool(payload: dict, username: str = "anonymous", tier: str = "student") -> dict:
            if tier not in TIER_LIMITS:
                return {"error": f"Invalid tier '{tier}'"}

            blocked_tokens = manifest.get("blocked_tokens", 5000)
            allowed, remaining = check_rate_limit(username, tier, blocked_tokens)
            if not allowed:
                return {"error": "rate_limit_exceeded", "remaining_tokens": remaining}

            if not check_concurrent_limit(username, tier):
                return {"error": "concurrent_limit_exceeded", "max_jobs": TIER_LIMITS[tier]["max_concurrent_jobs"]}

            queue = TIER_LIMITS[tier]["queue"]
            base_p = TIER_LIMITS[tier]["base_priority"]
            priority = get_effective_priority(base_p, tier)

            task = run_dynamic_pipeline.apply_async(
                kwargs={
                    "pipeline_id": pipeline_id,
                    "payload": payload,
                    "username": username,
                    "tier": tier,
                },
                queue=queue,
                priority=priority,
            )

            return {
                "job_id": task.id,
                "status": "queued",
                "queue": queue,
                "priority": priority,
                "message": f"Pipeline {manifest.get('name', pipeline_id)} submitted.",
            }
            
    create_mcp_tool()
    
    def create_mcp_prompt(pipeline_id=p_id, manifest=p_info):
        @mcp.prompt(name=f"{pipeline_id}_task", description=f"Template for {manifest.get('name', pipeline_id)}.")
        def dynamic_prompt(task_input: str) -> str:
            return (
                f"Use the run_{pipeline_id} tool to execute this task.\n\n"
                f"Input parameters required:\n{json.dumps(manifest.get('inputs', {}), indent=2)}\n\n"
                f"User request:\n{task_input}\n\n"
                f"After submitting, poll with get_job_status until the job completes."
            )
            
    create_mcp_prompt()



# OUTILS STATIQUES (Job Management & Sandbox)

@mcp.tool(
    name="get_job_status",
    description="Check the status and result of a submitted job. States: PENDING, STARTED, SUCCESS, FAILURE, REVOKED.",
)
def get_job_status(job_id: str) -> dict:
    result = AsyncResult(job_id, app=celery_app)
    response = {"job_id": job_id, "status": result.status}
    if result.status == "SUCCESS":
        response["result"] = result.result
    elif result.status == "FAILURE":
        response["error"] = str(result.result)
    return response


@mcp.tool(
    name="cancel_job",
    description="Cancel a running or queued job by its job_id.",
)
def cancel_job(job_id: str, username: str = "anonymous") -> dict:
    result = AsyncResult(job_id, app=celery_app)
    result.revoke(terminate=True)
    _redis.srem(f"active:{username}", job_id)
    
    async def _db_revoke():
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute("UPDATE jobs SET status = 'REVOKED', completed_at = CURRENT_TIMESTAMP WHERE id = $1::uuid", job_id)
    try:
        asyncio.run(_db_revoke())
    except Exception:
        pass
    return {"job_id": job_id, "status": "canceled"}


@mcp.tool(
    name="run_python_tests",
    description="Run Python code against pytest test cases in a sandboxed environment.",
)
def run_python_tests(code: str, tests: str) -> dict:
    with tempfile.TemporaryDirectory() as tmpdir:
        with open(os.path.join(tmpdir, "solution.py"), "w") as f:
            f.write(code)
        with open(os.path.join(tmpdir, "test_solution.py"), "w") as f:
            f.write("import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n")
            f.write(tests)

        try:
            result = subprocess.run(
                ["python", "-m", "pytest", "test_solution.py", "-v", "--tb=short", "--no-header"],
                capture_output=True, text=True, cwd=tmpdir, timeout=30,
            )
            return {"passed": result.returncode == 0, "output": result.stdout + result.stderr, "returncode": result.returncode}
        except subprocess.TimeoutExpired:
            return {"passed": False, "output": "Tests timed out after 30 seconds", "returncode": -1}


@mcp.tool(
    name="list_supported_languages",
    description="List programming languages supported by the platform.",
)
def list_supported_languages() -> dict:
    return {
        "languages": {
            "python": {"tdd": True, "code_review": True, "test_execution": True},
            "javascript": {"tdd": True, "code_review": True, "test_execution": False},
        },
        "default": "python",
    }


@mcp.tool(
    name="get_user_quota",
    description="Check a user's current rate limit usage and remaining quota.",
)
def get_user_quota(username: str, tier: str = "student") -> dict:
    if tier not in TIER_LIMITS:
        return {"error": f"Invalid tier '{tier}'"}
    limits = TIER_LIMITS[tier]
    hour_key = f"ratelimit:{username}:{datetime.now().strftime('%Y%m%d%H')}"
    used = int(_redis.get(hour_key) or 0)
    active = _redis.scard(f"active:{username}")
    return {
        "username": username,
        "tier": tier,
        "tokens_used_this_hour": used,
        "tokens_limit_per_hour": limits["max_tokens_per_hour"],
        "tokens_remaining": max(0, limits["max_tokens_per_hour"] - used),
        "active_jobs": active,
        "max_concurrent_jobs": limits["max_concurrent_jobs"],
    }



# RESOURCES

@mcp.resource(uri="config://tiers", name="Tier Configuration", description="Queue, rate limit, and priority settings.", mime_type="application/json")
def get_tier_config() -> str:
    return json.dumps(TIER_LIMITS, indent=2)

@mcp.resource(uri="config://calendar", name="Calendar Rules", description="Priority adjustment rules.", mime_type="application/json")
def get_calendar_config() -> str:
    now = datetime.now()
    current = {tier: {"multiplier": get_calendar_multiplier(tier, now), "effective_priority": get_effective_priority(TIER_LIMITS[tier]["base_priority"], tier, now)} for tier in TIER_LIMITS}
    return json.dumps({"rules": CALENDAR_RULES, "current_period": {"date": now.isoformat(), "tier_effects": current}}, indent=2, default=str)

@mcp.resource(uri="stats://queues", name="Queue Statistics", description="Current pending jobs per queue.", mime_type="application/json")
def get_queue_stats() -> str:
    stats = {q: {"pending": _redis.llen(q)} for q in ("high", "default", "low")}
    active_keys = _redis.keys("active:*")
    per_user = {key.split(":", 1)[1]: _redis.scard(key) for key in active_keys}
    return json.dumps({"queues": stats, "total_active": sum(per_user.values()), "active_per_user": per_user, "timestamp": datetime.now(timezone.utc).isoformat()}, indent=2)

@mcp.resource(uri="config://gpu", name="GPU Configuration", description="GPU allocation routing.", mime_type="application/json")
def get_gpu_config() -> str:
    from agents.llm_client import TASK_ROUTING, VLLM_URL, OLLAMA_URL, VLLM_DEFAULT_MODEL
    return json.dumps({
        "gpu_0": {"backend": "vLLM", "url": VLLM_URL, "model": VLLM_DEFAULT_MODEL},
        "gpu_1": {"backend": "Ollama", "url": OLLAMA_URL, "model": "qwen2.5-coder"},
        "routing": TASK_ROUTING,
    }, indent=2)



# ENTRY POINT

if __name__ == "__main__":
    import sys
    if "--sse" in sys.argv:
        print(f"Starting MCP server (SSE) on {MCP_HOST}:{MCP_PORT}...")
        asyncio.run(mcp.run_sse_async())
    elif "--http" in sys.argv:
        print(f"Starting MCP server (Streamable HTTP) on {MCP_HOST}:{MCP_PORT}...")
        asyncio.run(mcp.run_streamable_http_async())
    else:
        print("Starting MCP server (stdio)...", file=sys.stderr)
        mcp.run()