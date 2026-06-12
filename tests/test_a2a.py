import argparse
import json
import sys
import time

import requests

# ─── Config ──────────────────────────────────────────────────────────────────

DEFAULT_BASE_URL = "http://localhost:8081"
DEFAULT_API_KEY = None 


def jsonrpc_request(method: str, params: dict, request_id: int = 1) -> dict:
    """Build a JSON-RPC 2.0 request body."""
    return {
        "jsonrpc": "2.0",
        "method": method,
        "params": params,
        "id": request_id,
    }


def print_json(label: str, data: dict):
    """Pretty-print JSON with a label."""
    print(f"\n{'─' * 60}")
    print(f"  {label}")
    print(f"{'─' * 60}")
    print(json.dumps(data, indent=2, ensure_ascii=False))


# ─── Test Steps ──────────────────────────────────────────────────────────────

def test_discovery(base_url: str) -> dict:
    """Step 1: Fetch the Agent Card."""
    print("\n🔍 STEP 1 — Agent Discovery")
    url = f"{base_url}/.well-known/agent.json"
    resp = requests.get(url)
    resp.raise_for_status()
    card = resp.json()

    print(f"   Agent : {card['name']}")
    print(f"   Version : {card['version']}")
    print(f"   Skills :")
    for skill in card.get("skills", []):
        print(f"     - {skill['id']}: {skill['name']}")
        print(f"       Tags: {', '.join(skill.get('tags', []))}")
    return card


def test_tdd_send(base_url: str, api_key: str) -> str:
    """Step 2: Send a TDD task via message/send."""
    print("\n STEP 2 — message/send (TDD Pipeline)")

    body = jsonrpc_request("message/send", {
        "message": {
            "role": "user",
            "parts": [
                {"text": "Write a Python function called is_palindrome that checks if a string is a palindrome, ignoring case and spaces."}
            ],
            "messageId": "msg-001",
        },
    })

    print_json("Request", body)

    resp = requests.post(
        f"{base_url}/a2a",
        json=body,
        headers={"X-API-Key": api_key, "Content-Type": "application/json"},
    )
    result = resp.json()
    print_json("Response", result)

    task_id = result.get("result", {}).get("id")
    print(f"\n   → Task ID: {task_id}")
    print(f"   → State: {result.get('result', {}).get('status', {}).get('state')}")
    return task_id


def test_tasks_get(base_url: str, api_key: str, task_id: str, poll: bool = True) -> dict:
    """Step 3: Poll task status via tasks/get."""
    print(f"\n STEP 3 — tasks/get (polling task {task_id[:12]}...)")

    max_polls = 5 if poll else 1
    for i in range(max_polls):
        body = jsonrpc_request("tasks/get", {"id": task_id}, request_id=i + 10)

        resp = requests.post(
            f"{base_url}/a2a",
            json=body,
            headers={"X-API-Key": api_key},
        )
        result = resp.json()
        state = result.get("result", {}).get("status", {}).get("state", "unknown")

        if poll:
            print(f"   Poll {i + 1}/{max_polls} — state: {state}")

        if state in ("completed", "failed", "canceled"):
            print_json("Final Result", result)
            return result

        if poll:
            time.sleep(5)

    print("  Timeout — task still running after max polls")
    return result


def test_review_send(base_url: str, api_key: str) -> str:
    """Step 4: Send a Code Review task with embedded code."""
    print("\n STEP 4 — message/send (Code Review)")

    sample_code = '''def fibonacci(n):
    if n <= 0:
        return 0
    if n == 1:
        return 1
    a = 0
    b = 1
    for i in range(2, n + 1):
        c = a + b
        a = b
        b = c
    return b
'''

    body = jsonrpc_request("message/send", {
        "message": {
            "role": "user",
            "parts": [
                {"text": "Review this code for quality and best practices"},
                {
                    "data": {
                        "code": sample_code,
                        "filename": "fibonacci.py",
                    },
                    "metadata": {"mediaType": "application/json"},
                },
            ],
            "messageId": "msg-002",
        },
    })

    print_json("Request", body)

    resp = requests.post(
        f"{base_url}/a2a",
        json=body,
        headers={"X-API-Key": api_key},
    )
    result = resp.json()
    print_json("Response", result)

    task_id = result.get("result", {}).get("id")
    print(f"\n   → Task ID: {task_id}")
    return task_id


def test_tasks_cancel(base_url: str, api_key: str, task_id: str):
    """Step 5: Cancel a task via tasks/cancel."""
    print(f"\nSTEP 5 — tasks/cancel ({task_id[:12]}...)")

    body = jsonrpc_request("tasks/cancel", {"id": task_id}, request_id=99)

    resp = requests.post(
        f"{base_url}/a2a",
        json=body,
        headers={"X-API-Key": api_key},
    )
    result = resp.json()
    print_json("Response", result)


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Test A2A protocol integration")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--api-key", required=True, help="API key (from manage_users.py)")
    parser.add_argument("--no-poll", action="store_true", help="Don't poll for results")
    parser.add_argument("--skip-cancel", action="store_true", help="Skip cancel test")
    args = parser.parse_args()

    print("=" * 60)
    print("  A2A Protocol Test Client")
    print(f"  Server: {args.base_url}")
    print("=" * 60)

    # 1. Discovery
    card = test_discovery(args.base_url)

    # 2. Submit TDD
    tdd_task_id = test_tdd_send(args.base_url, args.api_key)

    if tdd_task_id and not args.no_poll:
        # 3. Poll TDD result
        test_tasks_get(args.base_url, args.api_key, tdd_task_id, poll=True)

    # 4. Submit Code Review
    review_task_id = test_review_send(args.base_url, args.api_key)

    # 5. Cancel the review task (demo)
    if review_task_id and not args.skip_cancel:
        time.sleep(2)
        test_tasks_cancel(args.base_url, args.api_key, review_task_id)

    print("\n" + "=" * 60)
    print("  A2A test complete")
    print("=" * 60)


if __name__ == "__main__":
    main()