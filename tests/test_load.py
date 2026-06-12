import requests
import concurrent.futures
import time
import sys

API_URL = "http://localhost:8081"
API_KEY = "ma-Ib1IwYqX4nTMKV_9YtQWMSv8f6pJszOcizA4A52RN08"
HEADERS = {
    "X-API-Key": API_KEY,
    "Content-Type": "application/json"
}

NUM_REQUESTS = 5

def submit_job(index):
    """Envoie une requête de TDD à l'API."""
    payload = {
        "task": f"Écrire une fonction Python qui calcule la suite de Fibonacci jusqu'à l'index {index * 10}, avec gestion des erreurs et des tests unitaires exhaustifs.",
        "language": "python"
    }
    
    print(f"🚀 [Thread {index}] Envoi de la requête...")
    start_time = time.time()
    
    try:
        response = requests.post(f"{API_URL}/jobs/tdd", json=payload, headers=HEADERS)
        elapsed = time.time() - start_time
        
        if response.status_code == 200:
            data = response.json()
            print(f"✅ [Thread {index}] ACCEPTÉE ({elapsed:.2f}s) -> Job ID: {data['job_id']} | Queue: {data['queue']}")
            return data['job_id']
        elif response.status_code == 429:
            print(f"🛑 [Thread {index}] REFUSÉE ({elapsed:.2f}s) -> Quota de concurrence ou Rate Limit atteint (429)")
            return None
        else:
            print(f"❌ [Thread {index}] ERREUR {response.status_code} : {response.text}")
            return None
            
    except requests.exceptions.RequestException as e:
        print(f"❌ [Thread {index}] Erreur de connexion : {e}")
        return None

def check_job_status(job_id):
    """Vérifie le statut d'un job jusqu'à ce qu'il soit terminé et affiche les tokens consommés."""
    print(f"🔍 Suivi du job {job_id[:8]}...")
    start_time = time.time()
    
    while True:
        response = requests.get(f"{API_URL}/jobs/{job_id}", headers=HEADERS)
        if response.status_code == 200:
            data = response.json()
            status = data["status"]
            
            if status in ["SUCCESS", "FAILURE"]:
                elapsed = time.time() - start_time
                result_data = data.get("result", {})
                
                # --- NOUVEAUTÉ : Récupération des tokens ---
                tokens_used = result_data.get("tokens_used", "Inconnu")
                tests_passed = result_data.get("success", False)
                
                print(f"\n🏁 Job {job_id[:8]} terminé en {elapsed:.1f}s !")
                print(f"   ↳ Statut final : {status}")
                print(f"   ↳ Tests passés : {'✅' if tests_passed else '❌'}")
                print(f"   ↳ Tokens réels utilisés : {tokens_used} tokens")
                return status
            
            time.sleep(3) # On attend 3 secondes entre chaque check pour ne pas spammer
        else:
            print(f"⚠️ Erreur lors de la vérification du job {job_id}: {response.status_code}")
            break

def run_load_test():
    print(f"=== DÉBUT DU TEST DE CHARGE ({NUM_REQUESTS} requêtes simultanées) ===\n")
    
    accepted_jobs = []
    
    # 1. Envoi massif et simultané via ThreadPoolExecutor
    with concurrent.futures.ThreadPoolExecutor(max_workers=NUM_REQUESTS) as executor:
        futures = [executor.submit(submit_job, i) for i in range(1, NUM_REQUESTS + 1)]
        for future in concurrent.futures.as_completed(futures):
            job_id = future.result()
            if job_id:
                accepted_jobs.append(job_id)
                
    print(f"\n📊 Bilan de l'envoi : {len(accepted_jobs)} requêtes acceptées sur {NUM_REQUESTS}.")
    
    if not accepted_jobs:
        print("Aucun job n'a été accepté. Vérifie tes quotas ou la disponibilité de l'API.")
        sys.exit(0)
        
    print("\n=== DÉBUT DU SUIVI DES JOBS ACCEPTÉS ===")
    
    # 2. Suivi en parallèle des jobs acceptés
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(accepted_jobs)) as executor:
        executor.map(check_job_status, accepted_jobs)
        
    print("\n=== TEST TERMINÉ AVEC SUCCÈS ===")
    print("💡 Pour vérifier le remboursement et la mise à jour de la DB, tu peux :")
    print("   1. Interroger ton outil MCP 'get_user_quota'")
    print("   2. Faire une requête SQL : SELECT id, status, tokens_used FROM jobs;")

if __name__ == "__main__":
    run_load_test()