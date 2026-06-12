import ollama
import subprocess

Model = "qwen3.5:9b"

def extract_code(text: str) -> str:
    if "```python" in text:
        text = text.split("```python")[1].split("```")[0]
    elif "```" in text:
        text = text.split("```")[1].split("```")[0]
    return text.strip()

def run_code(code: str) -> str:
    try:
        result = subprocess.run(
            ["python3", "-c", code],
            capture_output=True, text=True, timeout=15
        )
        return result.stdout if result.stdout else result.stderr
    except subprocess.TimeoutExpired:
        return "Error: code execution timed out"

def agent(task: str) -> dict:
    print(f"\n[Agent] Task: {task}")
    
    # Step 1: generate code
    print("[Agent] Generating code...")
    response = ollama.chat(
        model=Model,
        messages=[{
            "role": "user",
            "content": (
                f"Write Python code to: {task}\n"
                "Return ONLY the code, no explanation, no markdown."
            )
        }]
    )

    raw = response["message"]["content"]
    code = extract_code(raw)
    print(f"[Agent] Generated code:\n{code}\n")
    
    # Step 2: run code
    print("[Agent] Running code...")
    output = run_code(code)
    print(f"[Agent] Output: {output}")
    
    return {"task": task, "code": code, "output": output}

if __name__ == "__main__":
    # Test with a few simple tasks
    tasks = [
        "generate dynamic programming code of fibonacci"
    ]
    
    for task in tasks:
        result = agent(task)
        print("-" * 50)