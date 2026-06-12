import os
import re
from openai import AsyncOpenAI
import contextvars
import httpx
import structlog
import redis

log = structlog.get_logger()

VLLM_URL           = os.getenv("VLLM_URL",           "http://localhost:8000")
OLLAMA_URL         = os.getenv("OLLAMA_URL",          "http://localhost:11434")
VLLM_DEFAULT_MODEL = os.getenv("VLLM_DEFAULT_MODEL", "google/gemma-4-E4B-it")
REDIS_URL          = os.getenv("REDIS_URL",          "redis://localhost:6379/0")

current_job_id = contextvars.ContextVar("current_job_id", default="")
_token_redis = redis.from_url(REDIS_URL, decode_responses=True)

TASK_ROUTING = {
    # vLLM (GPU 0) — généraliste, haut débit, tous les utilisateurs en parallèle
    "code_generation": "vllm",
    "test_generation": "vllm",
    "summarization":   "vllm",
    "rag_reasoning":   "vllm",
    # Ollama (GPU 1) — spécialiste code, tâches complexes ponctuelles
    "code_review":     "ollama:qwen2.5-coder:32b-instruct-q4_K_M",
    "code_fix":        "ollama:qwen2.5-coder:32b-instruct-q4_K_M",
}


def _strip_thinking(text: str) -> str:
    """Supprime les blocs de raisonnement — Qwen3 et Gemma 4."""
    # Qwen3 style: <think>...</think>
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # Qwen3 fallback verbeux
    text = re.sub(r"Thinking Process:.*?(?=\n```|\ndef |\nclass |\n#)", "", text, flags=re.DOTALL)
    # Gemma 4 style: <|channel>thought\n...<channel|>
    text = re.sub(r"<\|channel>thought\n.*?<channel\|>", "", text, flags=re.DOTALL)
    return text.strip()


class LLMRouter:

    def __init__(self):
        self.vllm = AsyncOpenAI(
            base_url=f"{VLLM_URL}/v1",
            api_key="not-needed",
        )
        self.ollama = AsyncOpenAI(
            base_url=f"{OLLAMA_URL}/v1",
            api_key="ollama",
        )

    def _resolve(self, task: str) -> tuple[AsyncOpenAI, str]:
        """Retourne (client, modèle) pour un type de tâche."""
        route = TASK_ROUTING.get(task, "vllm")

        if route == "vllm":
            return self.vllm, VLLM_DEFAULT_MODEL

        if route.startswith("ollama:"):
            model = route.split(":", 1)[1]
            return self.ollama, model

        return self.vllm, VLLM_DEFAULT_MODEL

    async def chat(
        self,
        task: str,
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.2,
    ) -> str:
        client, model = self._resolve(task)
        log.info("llm.route", task=task, model=model)
        final_messages = messages
        if client is self.vllm:
            has_system = any(m["role"] == "system" for m in messages)
            if not has_system:
                final_messages = [
                    {"role": "system", "content": "You are a helpful assistant."}
                ] + messages

        resp = await client.chat.completions.create(
            model=model,
            messages=final_messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        
        if resp.usage:
            used = resp.usage.total_tokens
            job_id = current_job_id.get()
            
            if job_id:
                _token_redis.incrby(f"tokens_counter:{job_id}", used)
                _token_redis.expire(f"tokens_counter:{job_id}", 7200)
                log.info("llm.tokens.redis", task=task, job_id=job_id, used=used)
            else:
                log.warning("llm.tokens.missing_job_id", task=task, used=used)

        content = resp.choices[0].message.content
        content = _strip_thinking(content)
        return content

    async def health(self) -> dict:
        """Ping les deux backends, retourne leur statut."""
        results = {}
        for name, url in [("vllm", VLLM_URL), ("ollama", OLLAMA_URL)]:
            try:
                async with httpx.AsyncClient(timeout=5) as c:
                    r = await c.get(f"{url}/health")
                    results[name] = "ok" if r.status_code == 200 else f"http_{r.status_code}"
            except Exception as e:
                results[name] = f"down: {e}"
        return results

llm = LLMRouter()