import asyncio
import sys
import os
import httpx
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

API_URL = "http://localhost:8081"
PROMPT = "Peux-tu m'expliquer brièvement ce qu'est le polymorphisme en orienté objet ?"

async def simulate_student(student_id: int, api_key: str, client: httpx.AsyncClient):
    start_time = time.time()
    headers = {"X-API-Key": api_key.strip()}
    
    # 1. Soumission du job
    payload = {"task": PROMPT, "language": "auto"}
    
    try:
        submit_res = await client.post(f"{API_URL}/jobs/general_chat", json=payload, headers=headers)
        if submit_res.status_code != 200:
            return f"Étudiant {student_id:03d} | ❌ Échec soumission : {submit_res.status_code}"
            
        job_id = submit_res.json()["job_id"]
        
        # 2. Polling (On vérifie le statut toutes les 2 secondes)
        while True:
            status_res = await client.get(f"{API_URL}/jobs/{job_id}", headers=headers)
            if status_res.status_code == 200:
                data = status_res.json()
                if data["status"] in ["SUCCESS", "FAILURE"]:
                    end_time = time.time()
                    duration = end_time - start_time
                    status_icon = "✅" if data["status"] == "SUCCESS" else "⚠️"
                    tokens = data.get("result", {}).get("tokens_used", 0) if data["status"] == "SUCCESS" else 0
                    
                    return f"Étudiant {student_id:03d} | {status_icon} Terminé en {duration:05.1f} sec | Tokens: {tokens}"
            
            await asyncio.sleep(2)
            
    except Exception as e:
        return f"Étudiant {student_id:03d} | ❌ Erreur réseau : {e}"

async def main():
    # Charger les clés API
    with open("test_keys.txt", "r") as f:
        api_keys = f.readlines()
        
    print(f"🚀 Lancement de la simulation pour {len(api_keys)} étudiants simultanés...\n")
    
    global_start = time.time()
    
    # Créer un client HTTP asynchrone partagé
    timeout = httpx.Timeout(60.0) # Timeout large pour la connexion
    async with httpx.AsyncClient(timeout=timeout) as client:
        # Lancer toutes les tâches en parallèle
        tasks = [
            simulate_student(i+1, key, client) 
            for i, key in enumerate(api_keys)
        ]
        
        # Attendre que tous les étudiants aient reçu leur réponse
        results = await asyncio.gather(*tasks)
        
    # Affichage des résultats
    for res in results:
        print(res)
        
    global_duration = time.time() - global_start
    print(f"\n🏁 Simulation terminée en {global_duration:.1f} secondes au total.")

if __name__ == "__main__":
    asyncio.run(main())