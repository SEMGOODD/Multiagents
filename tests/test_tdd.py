import asyncio
from scenarios.tdd_pipeline import run_tdd

async def main():
    print("=== Lancement pipeline TDD ===\n")
    result = await run_tdd(
        task="Écris une fonction is_prime(n) qui retourne True si n est premier, False sinon.",
        language="python",
    )
    print("--- Historique ---")
    for step in result["history"]:
        print(" ", step)

    print(f"\n--- Résultat ---")
    print(f"Tests passés : {result['test_passed']}")
    print(f"Itérations   : {result['iterations']}")
    print(f"\n--- Code final ---")
    print(result["code"])

asyncio.run(main())