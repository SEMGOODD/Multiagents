import asyncio
from agents.llm_client import llm

async def main():
    print("=== Health check ===")
    health = await llm.health()
    print(health)

    print("\n=== Test appel vLLM ===")
    response = await llm.chat(
        task="code_generation",
        messages=[{
            "role": "user",
            "content": "Écris une fonction Python qui retourne True si un nombre est premier. Retourne UNIQUEMENT le code, sans explication."
        }],
        max_tokens=200,
    )
    print(response)

asyncio.run(main())