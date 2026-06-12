import subprocess
import tempfile
import os
from typing import TypedDict, Annotated
import operator

from langgraph.graph import StateGraph, END
import structlog

from agents.llm_client import llm
from agents.file_reader import read_file, read_content

log = structlog.get_logger()


# ── État partagé ──────────────────────────────────────────────

class ReviewState(TypedDict):
    # Entrée
    file_path:     str
    raw_code:      str
    language:      str
    student_id:    str

    # Sorties des nœuds
    source_code:   str
    review:        str
    improved_code: str
    tests:         str
    test_output:   str
    test_passed:   bool
    report:        str

    history: Annotated[list[str], operator.add]


# ── Nœud 1 : Reader ──────────────────────────────────────────

async def reader_node(state: ReviewState) -> ReviewState:
    """Lit le fichier ou le code inline. Détecte le langage."""
    log.info("review.reader", file=state.get("file_path") or "inline")

    if state.get("raw_code"):
        file_info = read_content(state["raw_code"], state.get("language", "python"))
    else:
        file_info = read_file(state["file_path"])

    if file_info["error"]:
        return {**state,
                "source_code": "",
                "history": [f"[reader] ERREUR : {file_info['error']}"]}

    detected_language = file_info["language"] if file_info["language"] != "unknown" \
                        else state.get("language", "python")

    return {
        **state,
        "source_code": file_info["content"],
        "language":    detected_language,
        "history":     [f"[reader] '{file_info['filename']}' lu "
                        f"({file_info['size']} chars, langage={detected_language})"],
    }


# ── Nœud 2 : Reviewer ────────────────────────────────────────

async def reviewer_node(state: ReviewState) -> ReviewState:
    """Analyse le code : bugs, style, bonnes pratiques."""
    log.info("review.reviewer")

    if not state["source_code"]:
        return {**state, "review": "Pas de code à analyser.",
                "history": ["[reviewer] Skippé — source vide"]}

    # Pour un PDF : on fait une analyse de document, pas de code
    if state["language"] == "pdf":
        prompt = f"""Tu es un assistant pédagogique.
                Résume ce document de manière structurée pour un étudiant.
                Identifie : les concepts clés, les points importants, les questions que ce document soulève.

                Document :
                {state['source_code'][:4000]}
                """
    else:
        prompt = f"""Tu es un professeur expert en {state['language']} qui corrige le code d'un étudiant.

                Analyse ce code et produis une revue structurée avec ces 4 sections :

                1. POINTS POSITIFS : ce que l'étudiant a bien fait
                2. BUGS ET ERREURS : problèmes qui causent des erreurs à l'exécution (avec numéro de ligne)
                3. MAUVAISES PRATIQUES : code qui fonctionne mais mal écrit
                4. SUGGESTIONS : conseils concrets et pédagogiques pour progresser

                Code à analyser :
                {state['source_code']}
                """

    review = await llm.chat(
        task="code_review",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1500,
        temperature=0.3,
    )

    return {**state, "review": review,
            "history": ["[reviewer] Analyse terminée"]}


# ── Nœud 3 : Improver ────────────────────────────────────────

async def improver_node(state: ReviewState) -> ReviewState:
    """Réécrit une version corrigée et améliorée du code."""
    log.info("review.improver")

    if state["language"] == "pdf":
        return {**state, "improved_code": "",
                "history": ["[improver] Skippé — document PDF"]}

    if not state["source_code"]:
        return {**state, "improved_code": "",
                "history": ["[improver] Skippé — source vide"]}

    prompt = f"""Tu es un développeur {state['language']} senior.
                En te basant sur la revue ci-dessous, réécris une version corrigée et améliorée du code.

                RÈGLES STRICTES :
                - Garde exactement les mêmes fonctionnalités
                - Corrige tous les bugs identifiés dans la revue
                - Applique les bonnes pratiques du langage
                - Ajoute des docstrings si elles manquent
                - Retourne UNIQUEMENT le code, sans explication, sans balises markdown

                Revue de code :
                {state['review']}

                Code original :
                {state['source_code']}
                """
    improved = await llm.chat(
        task="code_fix",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=2000,
        temperature=0.1,
    )
    improved = _strip_fences(improved)

    return {**state, "improved_code": improved,
            "history": [f"[improver] Code amélioré ({len(improved)} chars)"]}


# ── Nœud 4 : Tester ──────────────────────────────────────────

async def tester_node(state: ReviewState) -> ReviewState:
    """Génère et exécute des tests pour le code amélioré (Polyglotte)."""
    log.info("review.tester")

    if not state["improved_code"]:
        return {**state,
                "tests": "", "test_output": "Tests non applicables", "test_passed": False,
                "history": ["[tester] Skippé"]}

    prompt = f"""Tu es un ingénieur QA.
Écris des tests pour ce code {state['language']}.

Règles :
- Si Python : utilise pytest, importe avec `from solution import <nom_de_la_fonction>`
- Si JavaScript : utilise `node:test` et `require('./solution.js')`
- Si C++ : `#include <cassert>` dans `main()`. Le système inclura la solution automatiquement.
- Si Java : classe `TestSolution` avec `public static void main`. Pas de package. Utilise `assert`.

Code à tester :
{state['improved_code']}
"""
    tests = await llm.chat(
        task="test_generation",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=3000,
        temperature=0.1,
    )
    tests = _strip_fences(tests)
    
    test_output, passed = _run_tests_safely(state["improved_code"], tests, state["language"])

    return {**state,
            "tests": tests,
            "test_output": test_output,
            "test_passed": passed,
            "history": [f"[tester] Tests {'OK ✓' if passed else 'KO ✗'}"]}

# ── Nœud 5 : Reporter ────────────────────────────────────────

async def reporter_node(state: ReviewState) -> ReviewState:
    """Produit un rapport final lisible pour l'étudiant."""
    log.info("review.reporter")

    # Bloc test à inclure dans le rapport
    if state["test_output"] and state["test_output"] != "Tests non applicables":
        test_section = f"Tests automatiques : {'✓ Passés' if state['test_passed'] else '✗ Échoués'}"
    else:
        test_section = "Tests automatiques : non applicables"

    prompt = f"""Tu es un professeur bienveillant. Rédige un rapport de correction clair et motivant
                pour l'étudiant {state['student_id']}.

                Structure du rapport :
                # Rapport de correction

                ## Résumé
                (2-3 phrases résumant la qualité globale du travail)

                ## Analyse détaillée
                (reprend les points clés de la revue de manière pédagogique)

                ## Ce qui a été corrigé
                (liste les corrections apportées dans le code amélioré)

                ## {test_section}

                ## Conseils pour progresser
                (2-3 conseils personnalisés et encourageants)

                Données disponibles :
                - Revue : {state['review'][:1000]}
                - Code original : {state['source_code'][:500]}
                - Code amélioré disponible : {'oui' if state['improved_code'] else 'non'}
                """
    report = await llm.chat(
        task="summarization",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=1000,
        temperature=0.4,
    )

    return {**state, "report": report,
            "history": ["[reporter] Rapport final généré"]}


# ── Routage conditionnel ──────────────────────────────────────

def route_after_reader(state: ReviewState) -> str:
    """Si la lecture a échoué, on saute directement au reporter."""
    if not state["source_code"]:
        return "report"
    return "review"


# ── Construction du graphe ────────────────────────────────────

def build_review_graph() -> StateGraph:
    g = StateGraph(ReviewState)

    g.add_node("reader",   reader_node)
    g.add_node("reviewer", reviewer_node)
    g.add_node("improver", improver_node)
    g.add_node("tester",   tester_node)
    g.add_node("reporter", reporter_node)

    g.set_entry_point("reader")
    g.add_conditional_edges("reader", route_after_reader,
                            {"review": "reviewer", "report": "reporter"})

    g.add_edge("reviewer", "improver")
    g.add_edge("improver", "tester")
    g.add_edge("tester",   "reporter")
    g.add_edge("reporter", END)

    return g.compile()


review_graph = build_review_graph()


# ── Point d'entrée public ─────────────────────────────────────

async def run_code_review(
    student_id: str,
    file_path:  str = "",
    raw_code:   str = "",
    language:   str = "python",
) -> dict:
    """
    Lance le pipeline complet.
    Passe soit file_path (chemin fichier), soit raw_code (code inline).
    """
    initial: ReviewState = {
        "file_path":     file_path,
        "raw_code":      raw_code,
        "language":      language,
        "student_id":    student_id,
        "source_code":   "",
        "review":        "",
        "improved_code": "",
        "tests":         "",
        "test_output":   "",
        "test_passed":   False,
        "report":        "",
        "history":       [],
    }
    final = await review_graph.ainvoke(initial)
    return {
        "report":        final["report"],
        "improved_code": final["improved_code"],
        "tests":         final["tests"],
        "test_passed":   final["test_passed"],
        "review":        final["review"],
        "history":       final["history"],
    }


# ── Helpers ───────────────────────────────────────────────────

def _strip_fences(text: str) -> str:
    lines = text.strip().splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines)

def _run_tests_safely(code: str, tests: str, language: str = "python") -> tuple[str, bool]:
    """Exécute les tests dans un conteneur Docker éphémère"""
    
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