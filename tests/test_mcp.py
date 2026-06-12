import json
import os
import sys
from datetime import datetime
from unittest.mock import patch, MagicMock

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
os.chdir(PROJECT_ROOT)


# ═════════════════════════════════════════════════════════════════════════════
# 1. MCP SERVER STRUCTURE
# ═════════════════════════════════════════════════════════════════════════════

class TestMCPServerRegistration:
    """Verify all tools, resources, and prompts are registered."""

    def _get_mcp(self):
        from mcp_server import mcp
        return mcp

    @pytest.mark.asyncio
    async def test_tools_registered(self):
        mcp = self._get_mcp()
        tools = await mcp.list_tools()
        tool_names = {t.name for t in tools}
        expected = {
            "run_tdd", "run_code_review", "get_job_status",
            "cancel_job", "run_python_tests", "list_supported_languages",
            "get_user_quota",
        }
        assert expected.issubset(tool_names), f"Missing tools: {expected - tool_names}"

    @pytest.mark.asyncio
    async def test_resources_registered(self):
        mcp = self._get_mcp()
        resources = await mcp.list_resources()
        resource_uris = {r.uri for r in resources}
        expected = {
            "config://tiers",
            "config://calendar",
            "stats://queues",
            "config://gpu",
        }
        # URI objects may be AnyUrl, compare as strings
        resource_uri_strs = {str(u) for u in resource_uris}
        for exp in expected:
            assert any(exp in u for u in resource_uri_strs), \
                f"Missing resource: {exp}"

    @pytest.mark.asyncio
    async def test_prompts_registered(self):
        mcp = self._get_mcp()
        prompts = await mcp.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert "tdd_task" in prompt_names
        assert "code_review_task" in prompt_names


# ═════════════════════════════════════════════════════════════════════════════
# 2. TOOL LOGIC (unit tests, mocking Redis/Celery)
# ═════════════════════════════════════════════════════════════════════════════

class TestRunTDDTool:

    def test_invalid_tier_rejected(self):
        from mcp_server import run_tdd
        result = run_tdd("write fibonacci", tier="superadmin")
        assert "error" in result
        assert "Invalid tier" in result["error"]

    @patch("mcp_server.check_rate_limit", return_value=(False, 0))
    def test_rate_limit_exceeded(self, mock_rl):
        from mcp_server import run_tdd
        result = run_tdd("write fibonacci", username="alice", tier="student")
        assert result["error"] == "rate_limit_exceeded"

    @patch("mcp_server.check_concurrent_limit", return_value=False)
    @patch("mcp_server.check_rate_limit", return_value=(True, 50000))
    def test_concurrent_limit_exceeded(self, mock_rl, mock_cl):
        from mcp_server import run_tdd
        result = run_tdd("write fibonacci", username="alice", tier="student")
        assert result["error"] == "concurrent_limit_exceeded"

    @patch("mcp_server.run_tdd_task")
    @patch("mcp_server.check_concurrent_limit", return_value=True)
    @patch("mcp_server.check_rate_limit", return_value=(True, 47000))
    def test_successful_submission(self, mock_rl, mock_cl, mock_task):
        mock_async = MagicMock()
        mock_async.id = "test-job-123"
        mock_task.apply_async.return_value = mock_async

        from mcp_server import run_tdd
        result = run_tdd("write fibonacci", username="alice", tier="student")

        assert result["job_id"] == "test-job-123"
        assert result["status"] == "queued"
        assert result["queue"] == "low"  # student queue


class TestRunCodeReviewTool:

    def test_invalid_tier_rejected(self):
        from mcp_server import run_code_review
        result = run_code_review("def foo(): pass", tier="superadmin")
        assert "error" in result

    def test_code_too_short_rejected(self):
        from mcp_server import run_code_review
        result = run_code_review("x=1", tier="student")
        assert "error" in result
        assert "too short" in result["error"]

    @patch("mcp_server.run_review_task")
    @patch("mcp_server.check_concurrent_limit", return_value=True)
    @patch("mcp_server.check_rate_limit", return_value=(True, 195000))
    def test_successful_submission(self, mock_rl, mock_cl, mock_task):
        mock_async = MagicMock()
        mock_async.id = "review-456"
        mock_task.apply_async.return_value = mock_async

        from mcp_server import run_code_review
        result = run_code_review(
            "def fibonacci(n):\n    if n <= 1:\n        return n\n    return fibonacci(n-1) + fibonacci(n-2)",
            username="bob",
            tier="researcher",
        )

        assert result["job_id"] == "review-456"
        assert result["queue"] == "default"  # researcher queue


class TestRunPythonTestsTool:

    def test_passing_tests(self):
        from mcp_server import run_python_tests
        code = "def add(a, b): return a + b"
        tests = "from solution import add\ndef test_add(): assert add(2, 3) == 5"
        result = run_python_tests(code, tests)
        assert result["passed"] is True
        assert result["returncode"] == 0

    def test_failing_tests(self):
        from mcp_server import run_python_tests
        code = "def add(a, b): return a - b"
        tests = "from solution import add\ndef test_add(): assert add(2, 3) == 5"
        result = run_python_tests(code, tests)
        assert result["passed"] is False

    def test_syntax_error_in_code(self):
        from mcp_server import run_python_tests
        code = "def add(a, b) return a + b"  # missing colon
        tests = "from solution import add\ndef test_add(): assert add(2, 3) == 5"
        result = run_python_tests(code, tests)
        assert result["passed"] is False


class TestListLanguagesTool:

    def test_returns_languages(self):
        from mcp_server import list_supported_languages
        result = list_supported_languages()
        assert "python" in result["languages"]
        assert result["languages"]["python"]["test_execution"] is True
        assert result["default"] == "python"


class TestGetJobStatusTool:

    @patch("mcp_server.AsyncResult")
    def test_pending_job(self, mock_ar):
        mock_result = MagicMock()
        mock_result.status = "PENDING"
        mock_ar.return_value = mock_result

        from mcp_server import get_job_status
        result = get_job_status("job-789")
        assert result["status"] == "PENDING"
        assert "result" not in result

    @patch("mcp_server.AsyncResult")
    def test_success_job(self, mock_ar):
        mock_result = MagicMock()
        mock_result.status = "SUCCESS"
        mock_result.result = {"code": "def fib(n): ...", "test_passed": True}
        mock_ar.return_value = mock_result

        from mcp_server import get_job_status
        result = get_job_status("job-789")
        assert result["status"] == "SUCCESS"
        assert result["result"]["test_passed"] is True

    @patch("mcp_server.AsyncResult")
    def test_failed_job(self, mock_ar):
        mock_result = MagicMock()
        mock_result.status = "FAILURE"
        mock_result.result = RuntimeError("LLM timeout")
        mock_ar.return_value = mock_result

        from mcp_server import get_job_status
        result = get_job_status("job-789")
        assert result["status"] == "FAILURE"
        assert "LLM timeout" in result["error"]


# ═════════════════════════════════════════════════════════════════════════════
# 3. RESOURCES
# ═════════════════════════════════════════════════════════════════════════════

class TestResources:

    def test_tier_config_resource(self):
        from mcp_server import get_tier_config
        data = json.loads(get_tier_config())
        assert "student" in data
        assert "researcher" in data
        assert "admin" in data
        assert "base_priority" in data["student"]

    def test_calendar_config_resource(self):
        from mcp_server import get_calendar_config
        data = json.loads(get_calendar_config())
        assert "rules" in data
        assert "current_period" in data
        assert "tier_effects" in data["current_period"]

    def test_gpu_config_resource(self):
        from mcp_server import get_gpu_config
        data = json.loads(get_gpu_config())
        assert "gpu_0" in data
        assert "gpu_1" in data
        assert data["gpu_0"]["backend"] == "vLLM"
        assert data["gpu_1"]["backend"] == "Ollama"
        assert "routing" in data


# ═════════════════════════════════════════════════════════════════════════════
# 4. PROMPTS
# ═════════════════════════════════════════════════════════════════════════════

class TestPrompts:

    def test_tdd_prompt_template(self):
        from mcp_server import tdd_prompt
        result = tdd_prompt("implement binary search", language="python")
        assert "run_tdd" in result
        assert "binary search" in result
        assert "python" in result

    def test_review_prompt_template(self):
        from mcp_server import review_prompt
        result = review_prompt("def foo(): pass", student_name="Alice")
        assert "run_code_review" in result
        assert "Alice" in result
        assert "def foo(): pass" in result


# ═════════════════════════════════════════════════════════════════════════════
# 5. INTEGRATION: MCP uses same config as API/tasks
# ═════════════════════════════════════════════════════════════════════════════

class TestMCPIntegration:
    """Ensure MCP server uses the same config as the rest of the platform."""

    def test_mcp_uses_same_tier_limits(self):
        from mcp_server import TIER_LIMITS as mcp_tiers
        from config import TIER_LIMITS as config_tiers
        assert mcp_tiers is config_tiers  # same object, not a copy

    def test_mcp_uses_same_celery_tasks(self):
        from mcp_server import run_tdd_task, run_review_task
        from tasks import run_tdd_task as tasks_tdd, run_review_task as tasks_review
        assert run_tdd_task is tasks_tdd
        assert run_review_task is tasks_review

    def test_mcp_queue_matches_config(self):
        """MCP tool should route to the same queue as API."""
        from config import TIER_LIMITS
        from mcp_server import run_tdd

        for tier, limits in TIER_LIMITS.items():
            with patch("mcp_server.check_rate_limit", return_value=(True, 99999)), \
                 patch("mcp_server.check_concurrent_limit", return_value=True), \
                 patch("mcp_server.run_tdd_task") as mock_task:

                mock_async = MagicMock()
                mock_async.id = f"test-{tier}"
                mock_task.apply_async.return_value = mock_async

                result = run_tdd("test task", username=f"user_{tier}", tier=tier)
                assert result["queue"] == limits["queue"], \
                    f"MCP queue mismatch for tier {tier}"

    def test_dockerfile_mcp_has_required_files(self):
        with open("Dockerfile.mcp") as f:
            content = f.read()
        for required in ["mcp_server.py", "tasks.py", "config.py", "calendar_rules.py"]:
            assert required in content, f"Dockerfile.mcp missing {required}"

    def test_docker_compose_has_mcp_service(self):
        import yaml
        with open("docker-compose.yml") as f:
            dc = yaml.safe_load(f)
        assert "mcp" in dc["services"]
        mcp_svc = dc["services"]["mcp"]
        assert "8090" in str(mcp_svc.get("ports", []))
        assert "redis" in str(mcp_svc.get("depends_on", {}))