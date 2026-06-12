import subprocess
import tempfile
import os
from typing import TypedDict, Annotated
import operator
from langgraph.graph import StateGraph, END
import structlog
from agents.llm_client import llm

log = structlog.get_logger()

MAX_FIX_ITERATIONS = 3

class TDDState(TypedDict):
    task_description: str
    language:         str
    code:             str
    tests:            str
    test_output:      str
    fix_iterations:   int
    test_passed:      bool
    history:          Annotated[list[str], operator.add]


# ── Nœud 1 : Coder ───────────────────────────────────────────

async def coder_node(state: TDDState) -> TDDState:
    """Génère le code d'implémentation à partir de la description."""
    log.info("tdd.coder", task=state["task_description"][:60])

    prompt = f"""Tu es un développeur {state['language']} expert.
                Écris UNIQUEMENT le code d'implémentation pour la tâche suivante.
                N'écris PAS de tests, PAS d'imports pytest, PAS de bloc if __name__.
                Retourne uniquement les fonctions demandées, sans balises markdown.

                Tâche : {state['task_description']}
                """
    code = await llm.chat(
        task="code_generation",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1500,
        temperature=0.1,
    )
    code = _strip_fences(code)

    return {
        **state,
        "code": code,
        "history": [f"[coder] Code généré ({len(code)} caractères)"],
    }


# ── Nœud 2 : Tester ──────────────────────────────────────────

async def tester_node(state: TDDState) -> TDDState:
    """Génère des tests pour le code, puis les exécute vraiment."""
    log.info("tdd.tester", iteration=state.get("fix_iterations", 0))

    prompt = f"""Tu es un ingénieur QA senior.
Écris une suite de tests pour ce code écrit en {state['language']}.

Règles importantes :
- Si {state['language']} est Python, utilise `pytest` et importe avec : `from solution import <nom_de_la_fonction>`
- Si {state['language']} est Java, écris une classe nommée `TestSolution` avec une méthode `public static void main(String[] args)`. Utilise des mots-clés `assert` standards (ou lève des `RuntimeException` en cas d'échec). Ne mets aucune déclaration de `package`.
- Si {state['language']} est JavaScript, utilise le module natif `node:test` et `node:assert`, et importe depuis `./solution.js` (assure-toi d'utiliser la syntaxe CommonJS `require`).
- Si {state['language']} est C++, utilise des assertions standards (`#include <cassert>`) dans une fonction `main()`. Ne fais pas de `#include "solution.cpp"`, le système s'en charge.
- Ne teste PAS le comportement sur des types invalides sauf si la tâche le demande explicitement.
- Retourne UNIQUEMENT le code de test, sans explication, sans balises markdown.

Code à tester :
{state['code']}
"""
    tests = await llm.chat(
        task="test_generation",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=3000,
        temperature=0.1,
    )
    tests = _strip_fences(tests)
    test_output, passed = _run_tests_safely(state["code"], tests, state["language"])

    return {
        **state,
        "tests":       tests,
        "test_output": test_output,
        "test_passed": passed,
        "history":     [f"[tester] Tests {'OK ✓' if passed else 'KO ✗'} — {test_output[:150]}"],
    }


# ── Nœud 3 : Fixer ───────────────────────────────────────────

async def fixer_node(state: TDDState) -> TDDState:
    """Corrige le code en se basant sur les erreurs de tests."""
    iteration = state.get("fix_iterations", 0) + 1
    log.info("tdd.fixer", iteration=iteration)

    prompt = f"""Tu es un développeur {state['language']} senior.
Le code suivant échoue à ses tests. Corrige TOUS les problèmes.
Retourne UNIQUEMENT le code corrigé, sans explication, sans balises markdown.

Tâche originale : {state['task_description']}

Code qui échoue :
{state['code']}

Erreurs de tests :
{state['test_output']}
"""
    fixed_code = await llm.chat(
        task="code_fix",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1500,
        temperature=0.1,
    )
    fixed_code = _strip_fences(fixed_code)

    return {
        **state,
        "code":           fixed_code,
        "fix_iterations": iteration,
        "history":        [f"[fixer] Tentative de correction #{iteration}"],
    }

def route_after_test(state: TDDState) -> str:
    if state["test_passed"]:
        return "done"
    if state.get("fix_iterations", 0) >= MAX_FIX_ITERATIONS:
        log.warning("tdd.max_iterations_reached")
        return "done"
    return "fix"

def build_tdd_graph() -> StateGraph:
    g = StateGraph(TDDState)

    # Déclaration des nœuds
    g.add_node("coder",  coder_node)
    g.add_node("tester", tester_node)
    g.add_node("fixer",  fixer_node)

    # Point d'entrée
    g.set_entry_point("coder")

    # Transitions fixes
    g.add_edge("coder",  "tester")
    g.add_edge("fixer",  "tester")   # après fix → retour au test

    # Transition conditionnelle après test
    g.add_conditional_edges(
        "tester",
        route_after_test,
        {"done": END, "fix": "fixer"},
    )

    return g.compile()

tdd_graph = build_tdd_graph()


# ── Point d'entrée public ─────────────────────────────────────

async def run_tdd(task: str, language: str = "python") -> dict:
    """Lance le pipeline TDD complet et retourne l'état final."""
    initial_state: TDDState = {
        "task_description": task,
        "language":         language,
        "code":             "",
        "tests":            "",
        "test_output":      "",
        "fix_iterations":   0,
        "test_passed":      False,
        "history":          [],
    }
    final = await tdd_graph.ainvoke(initial_state)
    return {
        "code":        final["code"],
        "tests":       final["tests"],
        "test_passed": final["test_passed"],
        "iterations":  final["fix_iterations"],
        "history":     final["history"],
        "test_output": final["test_output"],
    }


# ── Helpers ───────────────────────────────────────────────────

def _strip_fences(text: str) -> str:
    """Enlève les balises markdown ```python ... ``` si le LLM en met."""
    lines = text.strip().splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines)


def _run_tests_safely(code: str, tests: str, language: str = "python") -> tuple[str, bool]:
    """Exécute les tests dans un conteneur Docker éphémère."""
    
    # --- Configuration par langage ---
    LANG_CONFIG = {
        "python": {
            "ext": ".py",
            "test_ext": "test_solution.py",
            "cmd": ["python", "-B", "-m", "pytest", "test_solution.py", "-v", "--tb=short", "--no-header"]
        },
        "java": {
            "ext": ".java",
            "test_ext": "TestSolution.java",
            "cmd": ["sh", "-c", "javac TestSolution.java && java TestSolution"]
        },
        "javascript": {
            "ext": ".js",
            "test_ext": "test_solution.js",
            "cmd": ["node", "--test", "test_solution.js"]
        },
        "cpp": {
            "ext": ".cpp",
            "test_ext": "test_solution.cpp",
            "cmd": ["sh", "-c", "g++ test_solution.cpp -o test_bin && ./test_bin"]
        }
    }

    lang = language.lower()
    if lang not in LANG_CONFIG:
        return f"Exécution des tests non supportée pour le langage : {lang}", False

    config = LANG_CONFIG[lang]
    base_tmp_dir = os.getenv("SHARED_TMP", "/tmp/multiagent")
    
    with tempfile.TemporaryDirectory(dir=base_tmp_dir) as tmpdir:
        os.chmod(tmpdir, 0o777)
        
        # Fichier source
        solution_path = os.path.join(tmpdir, f"solution{config['ext']}")
        with open(solution_path, "w", encoding="utf-8") as f:
            f.write(code)
        os.chmod(solution_path, 0o777)
        
        # Fichier de tests
        test_path = os.path.join(tmpdir, config['test_ext'])
        with open(test_path, "w", encoding="utf-8") as f:
            if lang == "python":
                f.write("import sys, os\nsys.path.insert(0, '/app')\n")
            elif lang == "cpp":
                f.write('#include "solution.cpp"\n\n')
            f.write(tests)
        os.chmod(test_path, 0o777)

        docker_cmd = [
            "docker", "run", "--rm",
            "--network", "none",
            "--memory", "256m",
            "--cpus", "0.5",
            "--pids-limit", "50",
            "-v", f"{tmpdir}:/app:ro",
            "-w", "/app",
            "pytest-sandbox:latest"
        ] + config["cmd"]

        try:
            result = subprocess.run(docker_cmd, capture_output=True, text=True, timeout=30)
            output = result.stdout + result.stderr
            return output, result.returncode == 0
        except subprocess.TimeoutExpired:
            return "Échec : Timeout de 30s dépassé. Boucle infinie détectée ?", False
        except Exception as e:
            return f"Erreur interne système : {str(e)}", False