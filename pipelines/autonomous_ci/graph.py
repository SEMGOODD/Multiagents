import typing
import operator
import os
import subprocess
import tempfile
import re
import structlog

from langgraph.graph import StateGraph, END
from agents.llm_client import llm

log = structlog.get_logger()
MAX_FIX_ITERATIONS = 3

class CIState(typing.TypedDict):
    repo_url: str
    branch: str
    local_path: str
    test_output: str
    test_passed: bool
    fix_iterations: int
    history: typing.Annotated[list[str], operator.add]

# Helpers

def _run_pytest_in_sandbox(local_path: str) -> tuple[str, bool]:
    """Exécute les tests dans un conteneur Docker isolé."""
    cmd = [
        "docker", "run", "--rm", "--network", "none",
        "-v", f"{local_path}:/app:rw", "-w", "/app",
        "pytest-sandbox:latest",
        "python", "-m", "pytest", "-v", "--tb=short", "--no-header"
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return result.stdout + result.stderr, result.returncode == 0
    except Exception as e:
        return f"Erreur système : {str(e)}", False

def _get_project_code(directory: str) -> str:
    """Récupère tout le code Python du projet pour l'agent."""
    content = ""
    for root, _, files in os.walk(directory):
        if ".git" in root or "__pycache__" in root:
            continue
        for file in files:
            if file.endswith(".py"):
                path = os.path.join(root, file)
                rel_path = os.path.relpath(path, directory)
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    content += f"\n--- Fichier : {rel_path} ---\n{f.read()}\n"
    return content

# Nœuds du Graphe

async def pull_node(state: CIState) -> CIState:
    """Nœud 1 – Git Puller : Clone le dépôt Git de l'étudiant."""
    tmp_dir = tempfile.mkdtemp(dir=os.getenv("SHARED_TMP", "/tmp/multiagent"))
    cmd = ["git", "clone", "-b", state["branch"], state["repo_url"], tmp_dir]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0:
        return {**state, "local_path": tmp_dir, "history": ["[pull] Succès du clonage."]}
    return {**state, "local_path": "", "history": [f"[pull] Erreur: {res.stderr}"]}

async def test_node(state: CIState) -> CIState:
    """Nœud 2 – Test Executor : Lance la suite de tests dans le sandbox Docker."""
    if not state["local_path"]:
        return {**state, "test_passed": False, "test_output": "Pas de dépôt cloné."}

    output, passed = _run_pytest_in_sandbox(state["local_path"])
    status = "OK ✓" if passed else "KO ✗"
    return {
        **state,
        "test_output": output,
        "test_passed": passed,
        "history": [f"[test] Tests {status}"],
    }

async def repair_node(state: CIState) -> CIState:
    """Nœud 3 – CI Repairer : L'agent LLM analyse les logs et corrige le code source."""
    iteration = state.get("fix_iterations", 0) + 1
    code_source = _get_project_code(state["local_path"])

    prompt = (
        "Tu es un agent d'Intégration Continue. Les tests ont échoué.\n"
        "Corrige le code pour que les tests passent.\n"
        "RÉPOND UNIQUEMENT avec les fichiers corrigés dans ce format exact :\n\n"
        "📁 nom_du_fichier.py\n"
        "```python\n"
        "[code complet du fichier]\n"
        "```\n\n"
        f"Logs de la CI :\n{state['test_output']}\n\n"
        f"Fichiers du projet :\n{code_source}\n"
    )

    response = await llm.chat(
        task="code_fix",
        messages=[{"role": "user", "content": prompt}],
    )

    matches = re.findall(
        r"📁\s*([^\n]+)\n```python\n(.*?)```",
        response,
        re.DOTALL,
    )

    for filepath, code in matches:
        full_path = os.path.join(state["local_path"], filepath.strip())
        # Security: ensure the path stays within the project directory
        if os.path.abspath(full_path).startswith(os.path.abspath(state["local_path"])):
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(code.strip() + "\n")

    return {
        **state,
        "fix_iterations": iteration,
        "history": [f"[repair] Tentative #{iteration} appliquée."],
    }

async def push_node(state: CIState) -> CIState:
    """Nœud 4 – Git Pusher : Commit et push la correction sur une branche dédiée."""
    cwd = state["local_path"]
    subprocess.run(["git", "config", "user.name", "AI Bot"], cwd=cwd)
    subprocess.run(["git", "config", "user.email", "bot@cytech.fr"], cwd=cwd)
    subprocess.run(["git", "checkout", "-b", "ci-fix-bot"], cwd=cwd)
    subprocess.run(["git", "add", "."], cwd=cwd)

    res = subprocess.run(
        ["git", "commit", "-m", "fix: corrections automatiques par l'agent CI"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        subprocess.run(["git", "push", "-u", "origin", "ci-fix-bot"], cwd=cwd)
        return {**state, "history": ["[push] Correctif commité sur la branche 'ci-fix-bot'."]}

    return {**state, "history": ["[push] Aucun changement à commiter."]}

# Routage

def route_after_test(state: CIState) -> str:
    """
    Logique de routage après le Test Executor (Nœud 2) :

    Architecture :
        - Tests OK, aucune réparation effectuée  → END  (succès direct)
        - Tests OK, au moins une réparation       → push (soumettre la correction)
        - Tests KO, quota de tentatives atteint   → push (soumettre le meilleur effort)
        - Tests KO, tentatives restantes          → repair (nouvelle tentative)
    """
    if state["test_passed"]:
        return "push" if state["fix_iterations"] > 0 else "done"

    if state["fix_iterations"] >= MAX_FIX_ITERATIONS:
        return "push" if state["fix_iterations"] > 0 else "done"

    return "repair"

# Compilation du Graphe 

def build_ci_graph() -> StateGraph:
    """
    Graphe LangGraph reflétant l'architecture :

        [Git Push Event]
             │
        (1. Git Puller)
             │
        (2. Test Executor) ──── Si échec ──► (3. CI Repairer) ─┐
             │                                      ▲            │
             │ (max 3 boucles) ◄─────────────────────────────────┘
             │
        Si succès (après réparation) ou quota atteint
             │
        (4. Git Pusher)
             │
        [Repo mis à jour ✓]
    """
    g = StateGraph(CIState)

    g.add_node("pull",   pull_node)
    g.add_node("test",   test_node)
    g.add_node("repair", repair_node)
    g.add_node("push",   push_node)

    g.set_entry_point("pull")
    g.add_edge("pull",   "test")
    g.add_conditional_edges(
        "test",
        route_after_test,
        {
            "repair": "repair",
            "push":   "push",
            "done":   END, 
        },
    )
    g.add_edge("repair", "test")
    g.add_edge("push",   END)

    return g.compile()

ci_graph = build_ci_graph()

# Point d'entrée 

async def run_ci_pipeline(repo_url: str, branch: str = "main") -> dict:
    final = await ci_graph.ainvoke({
        "repo_url":       repo_url,
        "branch":         branch,
        "local_path":     "",
        "test_output":    "",
        "test_passed":    False,
        "fix_iterations": 0,
        "history":        [],
    })
    return {
        "test_passed": final["test_passed"],
        "iterations":  final["fix_iterations"],
        "history":     final["history"],
        "test_output": final["test_output"],
    }