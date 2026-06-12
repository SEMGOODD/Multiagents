"""
Test suite for the multi-agent educational platform.

Covers:
  - Bug regression tests (the 3 fixes)
  - Config & calendar rules
  - Pipeline graph structure (TDD + Code Review)
  - File reader agent
  - A2A protocol helpers
  - Dockerfile correctness
  - Task key alignment (pipeline ↔ celery task ↔ API)
"""

import ast
import json
import os
import sys
import re
import tempfile
from datetime import datetime
from unittest.mock import AsyncMock, patch, MagicMock

import pytest

# ── Setup path ────────────────────────────────────────────────────────────────
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
os.chdir(PROJECT_ROOT)


# ═════════════════════════════════════════════════════════════════════════════
# 1. BUG REGRESSION TESTS
# ═════════════════════════════════════════════════════════════════════════════

class TestBug1_TaskKeyMismatch:
    """Bug 1: tasks.py used wrong keys from pipeline results.
    - run_tdd_task used 'tests_passed' instead of 'test_passed'
    - run_tdd_task used 'final_code' instead of 'code'
    - run_review_task used 'tests_passed' instead of 'test_passed'
    """

    def test_tdd_pipeline_returns_test_passed_not_tests_passed(self):
        """TDD pipeline returns 'test_passed', tasks.py must use that key."""
        with open("scenarios/tdd_pipeline.py") as f:
            source = f.read()
        # The run_tdd function returns "test_passed"
        assert '"test_passed"' in source
        assert '"tests_passed"' not in source

    def test_tdd_pipeline_returns_code_not_final_code(self):
        """TDD pipeline returns 'code', tasks.py must use that key."""
        with open("scenarios/tdd_pipeline.py") as f:
            source = f.read()
        # run_tdd returns "code", not "final_code"
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_tdd":
                func_source = ast.get_source_segment(source, node)
                assert '"code"' in func_source
                assert '"final_code"' not in func_source
                break
        else:
            pytest.fail("run_tdd function not found")

    def test_tasks_tdd_uses_correct_keys(self):
        """tasks.py run_tdd_task must read 'test_passed' and 'code'."""
        with open("tasks.py") as f:
            source = f.read()
        # Extract run_tdd_task function body
        assert 'result.get("test_passed"' in source
        assert 'result.get("code"' in source
        # Must NOT contain the old buggy keys
        assert 'result.get("tests_passed"' not in source
        assert 'result.get("final_code"' not in source

    def test_tasks_review_uses_correct_keys(self):
        """tasks.py run_review_task must read 'test_passed', not 'tests_passed'."""
        with open("tasks.py") as f:
            source = f.read()
        # Find the run_review_task section — check it uses test_passed
        review_section = source[source.index("def run_review_task"):]
        assert 'result.get("test_passed"' in review_section
        assert 'result.get("tests_passed"' not in review_section


class TestBug2_SubmitBrokenKey:
    """Bug 2: submit.py used TIER_LIMITS[tier]['priority'] which doesn't exist.
    The correct key is 'base_priority'.
    """

    def test_config_has_base_priority(self):
        from config import TIER_LIMITS
        for tier, limits in TIER_LIMITS.items():
            assert "base_priority" in limits, f"Missing 'base_priority' in tier '{tier}'"
            assert "priority" not in limits, f"Unexpected 'priority' key in tier '{tier}'"

    def test_submit_uses_base_priority(self):
        with open("submit.py") as f:
            source = f.read()
        assert '["base_priority"]' in source
        # Must NOT contain the old broken key
        assert '["priority"]' not in source

    def test_api_uses_base_priority(self):
        """api.py should also use 'base_priority' consistently."""
        with open("api.py") as f:
            source = f.read()
        # Every priority= should come from base_priority
        assert '["base_priority"]' in source
        # No bare ["priority"] lookups on TIER_LIMITS
        lines = source.split('\n')
        for line in lines:
            if 'TIER_LIMITS' in line and '["priority"]' in line:
                pytest.fail(f"api.py still uses ['priority']: {line.strip()}")


class TestBug3_DockerfileMissingFiles:
    """Bug 3: Dockerfile.api didn't COPY a2a_server.py and a2a_agent_card.json.
    Since api.py imports a2a_server, the container would crash with ImportError.
    """

    def test_dockerfile_api_copies_a2a_server(self):
        with open("Dockerfile.api") as f:
            content = f.read()
        assert "a2a_server.py" in content

    def test_dockerfile_api_copies_agent_card(self):
        with open("Dockerfile.api") as f:
            content = f.read()
        assert "a2a_agent_card.json" in content

    def test_dockerfile_api_copies_all_required_files(self):
        """Verify every Python import in api.py has its file COPY'd."""
        with open("Dockerfile.api") as f:
            dockerfile = f.read()
        # api.py imports: tasks, config, a2a_server
        for required in ["api.py", "tasks.py", "config.py", "calendar_rules.py",
                         "a2a_server.py", "a2a_agent_card.json"]:
            assert required in dockerfile, f"Dockerfile.api missing COPY for {required}"

    def test_dockerfile_celery_has_required_files(self):
        """Celery doesn't need a2a but needs tasks, config, calendar_rules."""
        with open("Dockerfile.celery") as f:
            dockerfile = f.read()
        for required in ["tasks.py", "config.py", "calendar_rules.py"]:
            assert required in dockerfile, f"Dockerfile.celery missing COPY for {required}"


# ═════════════════════════════════════════════════════════════════════════════
# 2. CONFIG & CALENDAR RULES
# ═════════════════════════════════════════════════════════════════════════════

class TestConfig:

    def test_tier_limits_structure(self):
        from config import TIER_LIMITS
        required_keys = {"queue", "max_tokens_per_hour", "max_concurrent_jobs", "base_priority"}
        for tier in ("student", "researcher", "admin"):
            assert tier in TIER_LIMITS
            assert set(TIER_LIMITS[tier].keys()) == required_keys

    def test_priority_ordering(self):
        """Admin should have lowest (= highest priority) base_priority number."""
        from config import TIER_LIMITS
        assert TIER_LIMITS["admin"]["base_priority"] < TIER_LIMITS["researcher"]["base_priority"]
        assert TIER_LIMITS["researcher"]["base_priority"] < TIER_LIMITS["student"]["base_priority"]

    def test_queue_assignment(self):
        from config import TIER_LIMITS
        assert TIER_LIMITS["student"]["queue"] == "low"
        assert TIER_LIMITS["researcher"]["queue"] == "default"
        assert TIER_LIMITS["admin"]["queue"] == "high"

    def test_concurrent_limits_ordering(self):
        from config import TIER_LIMITS
        assert TIER_LIMITS["student"]["max_concurrent_jobs"] < TIER_LIMITS["researcher"]["max_concurrent_jobs"]
        assert TIER_LIMITS["researcher"]["max_concurrent_jobs"] < TIER_LIMITS["admin"]["max_concurrent_jobs"]


class TestCalendarRules:

    def test_normal_period_multiplier_is_1(self):
        from calendar_rules import get_calendar_multiplier
        # March is not a special period
        normal = datetime(2026, 3, 15)
        assert get_calendar_multiplier("student", normal) == 1.0
        assert get_calendar_multiplier("researcher", normal) == 1.0

    def test_exam_period_student_deprioritized(self):
        from calendar_rules import get_calendar_multiplier
        exam = datetime(2026, 5, 20)
        mult = get_calendar_multiplier("student", exam)
        assert mult < 1.0, "Students should be deprioritized during exams"

    def test_exam_period_researcher_boosted(self):
        from calendar_rules import get_calendar_multiplier
        exam = datetime(2026, 5, 20)
        mult = get_calendar_multiplier("researcher", exam)
        assert mult > 1.0, "Researchers should be boosted during exams"

    def test_summer_research_period(self):
        from calendar_rules import get_calendar_multiplier
        summer = datetime(2026, 7, 15)
        assert get_calendar_multiplier("student", summer) == 0.3
        assert get_calendar_multiplier("researcher", summer) == 2.0

    def test_effective_priority_clamped(self):
        from calendar_rules import get_effective_priority
        # Even with extreme multipliers, result should stay in [1, 9]
        assert get_effective_priority(1, "student", datetime(2026, 7, 15)) >= 1
        assert get_effective_priority(9, "researcher", datetime(2026, 7, 15)) <= 9

    def test_effective_priority_lower_means_higher_priority(self):
        from calendar_rules import get_effective_priority
        summer = datetime(2026, 7, 15)
        # Researcher boosted in summer → lower number → higher priority
        r_prio = get_effective_priority(4, "researcher", summer)
        s_prio = get_effective_priority(7, "student", summer)
        assert r_prio < s_prio


# ═════════════════════════════════════════════════════════════════════════════
# 3. PIPELINE GRAPH STRUCTURE
# ═════════════════════════════════════════════════════════════════════════════

class TestTDDPipelineStructure:

    def test_tdd_graph_compiles(self):
        from scenarios.tdd_pipeline import build_tdd_graph
        graph = build_tdd_graph()
        assert graph is not None

    def test_tdd_graph_has_required_nodes(self):
        from scenarios.tdd_pipeline import build_tdd_graph
        graph = build_tdd_graph()
        node_names = set(graph.nodes.keys())
        # LangGraph adds __start__ and __end__ nodes
        assert "coder" in node_names
        assert "tester" in node_names
        assert "fixer" in node_names

    def test_tdd_state_has_required_fields(self):
        from scenarios.tdd_pipeline import TDDState
        annotations = TDDState.__annotations__
        required = {"task_description", "language", "code", "tests",
                     "test_output", "fix_iterations", "test_passed", "history"}
        assert required.issubset(set(annotations.keys()))

    def test_strip_fences(self):
        from scenarios.tdd_pipeline import _strip_fences
        assert _strip_fences("```python\nprint('hi')\n```") == "print('hi')"
        assert _strip_fences("no fences") == "no fences"
        assert _strip_fences("```\ncode\n```") == "code"

    def test_run_tests_passes_valid_code(self):
        from scenarios.tdd_pipeline import _run_tests
        code = "def add(a, b): return a + b"
        tests = "from solution import add\ndef test_add(): assert add(1, 2) == 3"
        output, passed = _run_tests(code, tests, "python")
        assert passed is True
        assert "1 passed" in output

    def test_run_tests_fails_bad_code(self):
        from scenarios.tdd_pipeline import _run_tests
        code = "def add(a, b): return a - b"  # wrong
        tests = "from solution import add\ndef test_add(): assert add(1, 2) == 3"
        output, passed = _run_tests(code, tests, "python")
        assert passed is False

    def test_run_tests_unsupported_language(self):
        from scenarios.tdd_pipeline import _run_tests
        output, passed = _run_tests("code", "tests", "java")
        assert passed is False
        assert "non supporté" in output.lower()

    def test_max_fix_iterations_constant(self):
        from scenarios.tdd_pipeline import MAX_FIX_ITERATIONS
        assert MAX_FIX_ITERATIONS >= 1
        assert MAX_FIX_ITERATIONS <= 10

    def test_route_after_test_done_on_pass(self):
        from scenarios.tdd_pipeline import route_after_test
        state = {"test_passed": True, "fix_iterations": 0}
        assert route_after_test(state) == "done"

    def test_route_after_test_fix_on_fail(self):
        from scenarios.tdd_pipeline import route_after_test
        state = {"test_passed": False, "fix_iterations": 0}
        assert route_after_test(state) == "fix"

    def test_route_after_test_done_on_max_iterations(self):
        from scenarios.tdd_pipeline import route_after_test, MAX_FIX_ITERATIONS
        state = {"test_passed": False, "fix_iterations": MAX_FIX_ITERATIONS}
        assert route_after_test(state) == "done"


class TestCodeReviewPipelineStructure:

    def test_review_graph_compiles(self):
        from scenarios.code_review_pipeline import build_review_graph
        graph = build_review_graph()
        assert graph is not None

    def test_review_graph_has_required_nodes(self):
        from scenarios.code_review_pipeline import build_review_graph
        graph = build_review_graph()
        node_names = set(graph.nodes.keys())
        for name in ("reader", "reviewer", "improver", "tester", "reporter"):
            assert name in node_names, f"Missing node: {name}"

    def test_review_state_has_required_fields(self):
        from scenarios.code_review_pipeline import ReviewState
        annotations = ReviewState.__annotations__
        required = {"file_path", "raw_code", "language", "student_id",
                     "source_code", "review", "improved_code", "tests",
                     "test_output", "test_passed", "report", "history"}
        assert required.issubset(set(annotations.keys()))

    def test_route_after_reader_no_source(self):
        from scenarios.code_review_pipeline import route_after_reader
        assert route_after_reader({"source_code": ""}) == "report"

    def test_route_after_reader_has_source(self):
        from scenarios.code_review_pipeline import route_after_reader
        assert route_after_reader({"source_code": "def foo(): pass"}) == "review"


# ═════════════════════════════════════════════════════════════════════════════
# 4. FILE READER AGENT
# ═════════════════════════════════════════════════════════════════════════════

class TestFileReader:

    def test_read_nonexistent_file(self):
        from agents.file_reader import read_file
        result = read_file("/nonexistent/path.py")
        assert result["error"] is not None
        assert result["content"] == ""

    def test_read_python_file(self):
        from agents.file_reader import read_file
        with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False) as f:
            f.write("def hello(): pass")
            f.flush()
            result = read_file(f.name)
        os.unlink(f.name)
        assert result["error"] is None
        assert result["language"] == "python"
        assert "def hello" in result["content"]

    def test_read_content_inline(self):
        from agents.file_reader import read_content
        result = read_content("x = 1", "python")
        assert result["content"] == "x = 1"
        assert result["language"] == "python"
        assert result["filename"] == "<inline>"
        assert result["error"] is None

    def test_code_extensions_mapping(self):
        from agents.file_reader import CODE_EXTENSIONS
        assert CODE_EXTENSIONS[".py"] == "python"
        assert CODE_EXTENSIONS[".js"] == "javascript"
        assert CODE_EXTENSIONS[".rs"] == "rust"


# ═════════════════════════════════════════════════════════════════════════════
# 5. A2A PROTOCOL HELPERS
# ═════════════════════════════════════════════════════════════════════════════

class TestA2AProtocol:

    def test_agent_card_valid_json(self):
        with open("a2a_agent_card.json") as f:
            card = json.load(f)
        assert card["protocolVersion"] == "1.0"
        assert "skills" in card
        assert len(card["skills"]) >= 2

    def test_agent_card_has_tdd_skill(self):
        with open("a2a_agent_card.json") as f:
            card = json.load(f)
        skill_ids = [s["id"] for s in card["skills"]]
        assert "tdd_pipeline" in skill_ids

    def test_agent_card_has_review_skill(self):
        with open("a2a_agent_card.json") as f:
            card = json.load(f)
        skill_ids = [s["id"] for s in card["skills"]]
        assert "code_review" in skill_ids

    def test_agent_card_security_scheme(self):
        with open("a2a_agent_card.json") as f:
            card = json.load(f)
        assert "securitySchemes" in card
        assert "apiKeyAuth" in card["securitySchemes"]

    def test_a2a_jsonrpc_response_format(self):
        from a2a_server import make_jsonrpc_response
        resp = make_jsonrpc_response(1, {"status": "ok"})
        assert resp["jsonrpc"] == "2.0"
        assert resp["id"] == 1
        assert resp["result"] == {"status": "ok"}

    def test_a2a_jsonrpc_error_format(self):
        from a2a_server import make_jsonrpc_error
        resp = make_jsonrpc_error(1, -32600, "Invalid request")
        assert resp["jsonrpc"] == "2.0"
        assert resp["error"]["code"] == -32600
        assert resp["error"]["message"] == "Invalid request"

    def test_a2a_task_object_structure(self):
        from a2a_server import make_task_object
        task = make_task_object("t1", "ctx1", "submitted")
        assert task["id"] == "t1"
        assert task["contextId"] == "ctx1"
        assert task["status"]["state"] == "submitted"

    def test_a2a_text_message(self):
        from a2a_server import make_text_message
        msg = make_text_message("agent", "Hello")
        assert msg["role"] == "agent"
        assert msg["parts"][0]["text"] == "Hello"
        assert "messageId" in msg

    def test_a2a_artifact(self):
        from a2a_server import make_artifact
        art = make_artifact("result", {"code": "x=1"})
        assert art["name"] == "result"
        assert art["parts"][0]["data"] == {"code": "x=1"}

    def test_skill_detection_tdd(self):
        from a2a_server import detect_skill
        assert detect_skill("Write a function to sort a list") == "tdd_pipeline"
        assert detect_skill("Create a class for a binary tree") == "tdd_pipeline"
        assert detect_skill("implement fibonacci") == "tdd_pipeline"

    def test_skill_detection_review(self):
        from a2a_server import detect_skill
        assert detect_skill("Review this code for bugs") == "code_review"
        assert detect_skill("Analyze my implementation") == "code_review"
        assert detect_skill("Check my code quality") == "code_review"

    def test_skill_detection_none(self):
        from a2a_server import detect_skill
        assert detect_skill("hello how are you") is None

    def test_celery_to_a2a_state_mapping(self):
        from a2a_server import CELERY_TO_A2A_STATE
        assert CELERY_TO_A2A_STATE["PENDING"] == "submitted"
        assert CELERY_TO_A2A_STATE["STARTED"] == "working"
        assert CELERY_TO_A2A_STATE["SUCCESS"] == "completed"
        assert CELERY_TO_A2A_STATE["FAILURE"] == "failed"
        assert CELERY_TO_A2A_STATE["REVOKED"] == "canceled"

    def test_method_handlers_registered(self):
        from a2a_server import METHOD_HANDLERS
        assert "message/send" in METHOD_HANDLERS
        assert "tasks/get" in METHOD_HANDLERS
        assert "tasks/cancel" in METHOD_HANDLERS


# ═════════════════════════════════════════════════════════════════════════════
# 6. LLM CLIENT
# ═════════════════════════════════════════════════════════════════════════════

class TestLLMClient:

    def test_task_routing_table(self):
        from agents.llm_client import TASK_ROUTING
        assert TASK_ROUTING["code_generation"] == "vllm"
        assert TASK_ROUTING["test_generation"] == "vllm"
        assert TASK_ROUTING["code_review"].startswith("ollama:")
        assert TASK_ROUTING["code_fix"].startswith("ollama:")

    def test_strip_thinking_removes_think_tags(self):
        from agents.llm_client import _strip_thinking
        text = "<think>internal reasoning</think>def foo(): pass"
        assert _strip_thinking(text) == "def foo(): pass"

    def test_strip_thinking_no_tags(self):
        from agents.llm_client import _strip_thinking
        text = "def foo(): pass"
        assert _strip_thinking(text) == "def foo(): pass"

    def test_llm_router_resolve_vllm(self):
        from agents.llm_client import LLMRouter
        router = LLMRouter()
        client, model = router._resolve("code_generation")
        assert client is router.vllm

    def test_llm_router_resolve_ollama(self):
        from agents.llm_client import LLMRouter
        router = LLMRouter()
        client, model = router._resolve("code_review")
        assert client is router.ollama
        assert "qwen" in model.lower()

    def test_llm_router_resolve_unknown_defaults_vllm(self):
        from agents.llm_client import LLMRouter
        router = LLMRouter()
        client, model = router._resolve("nonexistent_task")
        assert client is router.vllm


# ═════════════════════════════════════════════════════════════════════════════
# 7. END-TO-END KEY ALIGNMENT (pipeline → task → API)
# ═════════════════════════════════════════════════════════════════════════════

class TestKeyAlignment:
    """Verify that the data flows correctly through all layers."""

    def test_tdd_pipeline_to_task_key_alignment(self):
        """All keys returned by run_tdd() must be consumed by run_tdd_task."""
        with open("scenarios/tdd_pipeline.py") as f:
            pipeline_src = f.read()
        with open("tasks.py") as f:
            tasks_src = f.read()

        # Extract keys from run_tdd return dict
        match = re.search(r'def run_tdd\(.*?return\s*\{(.*?)\}', pipeline_src, re.DOTALL)
        assert match, "Could not find run_tdd return dict"
        return_block = match.group(1)
        pipeline_keys = set(re.findall(r'"(\w+)"', return_block))

        # Extract keys consumed in run_tdd_task
        task_section = tasks_src[tasks_src.index("def run_tdd_task"):tasks_src.index("def run_review_task")]
        consumed_keys = set(re.findall(r'result\.get\("(\w+)"', task_section))

        # Every consumed key must exist in pipeline output
        missing = consumed_keys - pipeline_keys
        assert not missing, f"tasks.py reads keys not in pipeline output: {missing}"

    def test_review_pipeline_to_task_key_alignment(self):
        """All keys returned by run_code_review() must be consumed by run_review_task."""
        with open("scenarios/code_review_pipeline.py") as f:
            pipeline_src = f.read()
        with open("tasks.py") as f:
            tasks_src = f.read()

        match = re.search(r'def run_code_review\(.*?return\s*\{(.*?)\}', pipeline_src, re.DOTALL)
        assert match, "Could not find run_code_review return dict"
        return_block = match.group(1)
        pipeline_keys = set(re.findall(r'"(\w+)"', return_block))

        task_section = tasks_src[tasks_src.index("def run_review_task"):]
        consumed_keys = set(re.findall(r'result\.get\("(\w+)"', task_section))

        missing = consumed_keys - pipeline_keys
        assert not missing, f"tasks.py reads keys not in pipeline output: {missing}"


# ═════════════════════════════════════════════════════════════════════════════
# 8. DOCKER-COMPOSE VALIDATION
# ═════════════════════════════════════════════════════════════════════════════

class TestDockerCompose:

    def test_docker_compose_valid_yaml(self):
        import yaml
        with open("docker-compose.yml") as f:
            dc = yaml.safe_load(f)
        assert "services" in dc

    def test_all_services_present(self):
        import yaml
        with open("docker-compose.yml") as f:
            dc = yaml.safe_load(f)
        services = set(dc["services"].keys())
        assert {"redis", "vllm", "celery", "api"}.issubset(services)

    def test_celery_depends_on_redis(self):
        import yaml
        with open("docker-compose.yml") as f:
            dc = yaml.safe_load(f)
        deps = dc["services"]["celery"].get("depends_on", {})
        assert "redis" in deps

    def test_api_exposes_port_8080(self):
        import yaml
        with open("docker-compose.yml") as f:
            dc = yaml.safe_load(f)
        ports = dc["services"]["api"].get("ports", [])
        assert any("8080" in str(p) for p in ports)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])