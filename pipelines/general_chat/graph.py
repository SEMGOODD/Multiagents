import structlog
from agents.llm_client import llm

log = structlog.get_logger()

async def run_chat(task: str, language: str = "auto") -> dict:
    """Un pipeline minimaliste pour la discussion générale."""
    log.info("general_chat.run", task=task[:50])
    
    prompt = f"""Tu es un assistant IA pédagogique et bienveillant. 
    Réponds de manière naturelle à l'utilisateur.
    
    Message : {task}
    """
    
    # On utilise vLLM (rag_reasoning) pour une réponse rapide
    response = await llm.chat(
        task="rag_reasoning",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=800,
        temperature=0.6,
    )
    
    return {
        "report": response,
        "code": "",
        "test_passed": True,
        "test_output": "N/A",
        "history": ["[chat] Réponse générée directement."]
    }