# 🤖 Multi-Agent Educational Platform — CY Tech

A multi-agent educational platform for executing complex processing pipelines (TDD, Code Review, Autonomous CI and more) via Large Language Models (LLMs). Designed to optimize GPU resource sharing (2× NVIDIA L40S) across many concurrent users through an intelligent, dynamic queue system.

---

## ✨ Features

### Multi-Agent Pipelines (LangGraph)

| Pipeline | Description |
|---|---|
| 🛠️ **TDD Generation** | Iterative, test-driven code generation (Test-Driven Development) |
| 🔍 **Code Review** | Static analysis, bug detection, auto-correction, and pedagogical report generation |
| ⚙️ **Autonomous CI** | Clones a repo, runs tests, repairs failing code, and pushes fixes automatically |
| 💬 **General Chat** | Reactive conversational interface |

### Secure Execution (Sandboxing)

Student code and unit tests run inside ephemeral, isolated Docker containers (`pytest-sandbox`), ensuring full process-level isolation.

### Advanced Resource Management (Celery / Redis)

- **User Tiers** — Token and concurrency limits adapted to each profile: `student`, `researcher`, `admin`.
- **Temporal Prioritization** — Job priorities are dynamically adjusted based on the academic calendar (exam periods, holidays, summer research).

### Multiple Access Interfaces

- 🌐 **Web UI** — A user-friendly Streamlit application.
- 🔌 **MCP Server** — Direct integration into VSCode via the Continue extension.
- 🤖 **A2A Protocol** — JSON-RPC API for Agent-to-Agent communication.

---

## 🏗️ Hardware Architecture & LLM Routing

The LLM backend is optimized for a server equipped with **2× NVIDIA L40S GPUs (96 GB VRAM total)**:

| GPU | Stack | Model (example) | Role |
|---|---|---|---|
| GPU 0 | vLLM | `Gemma-4` | High-throughput generalist model — fast generation, RAG reasoning, chat |
| GPU 1 | Ollama | `Qwen2.5-Coder` | Specialist model — complex code review and repair tasks |

---

## 🚀 Prerequisites & Installation

### Prerequisites

- Docker & Docker Compose
- NVIDIA Container Toolkit (for GPU access)
- Python 3.12+ (for local use without Docker)

### Deployment

**1. Clone the repository:**
```bash
git clone <your-repo-url>
cd multiagent
```

**2. Build the Sandbox image:**


Launch the vLLM container if it is not:
```bash
docker run -d \
  --name vllm-gemma4 \
  --device /dev/nvidia0:/dev/nvidia0 \
  --device /dev/nvidiactl:/dev/nvidiactl \
  --device /dev/nvidia-uvm:/dev/nvidia-uvm \
  --device /dev/nvidia-uvm-tools:/dev/nvidia-uvm-tools \
  -v ~/nvidia-libs:/nvidia-libs \
  -v ~/.cache/huggingface:/root/.cache/huggingface \
  -e LD_LIBRARY_PATH=/nvidia-libs \
  -e CUDA_VISIBLE_DEVICES=0 \
  -e HF_TOKEN=$HF_TOKEN \
  --ipc=host \
  --network host \
  --shm-size 16G \
  vllm/vllm-openai:gemma4-0505-cu130 \
  --model google/gemma-4-E4B-it \
  --max-model-len 32768 \
  --gpu-memory-utilization 0.85 \
  --limit-mm-per-prompt '{"audio": 0}' \
  --dtype bfloat16 \
  --host 0.0.0.0 \
  --port 8000
```

This isolated image is required for secure test execution.
```bash
docker build -t pytest-sandbox:latest -f Dockerfile.sandbox .
```

**3. Start all services** (Database, Redis, API, Celery Workers, MCP):
```bash
docker compose up -d
```

**4. Create an admin user:**

This generates an API key used to authenticate with the interface.
```bash
docker exec -it multiagent-api python manage_users.py create <your_username> admin
```
You can do the same for other users

---

## 💻 Usage

### Web Interface (Streamlit)

Launch the graphical interface locally:
```bash
streamlit run app.py
```
Sign in with the API key generated in step 4 above.

### VSCode Integration (MCP Server)

The MCP server runs on port `8090` via Server-Sent Events (SSE). Add the following to your local extension configuration (e.g., Continue):

```yaml
mcpServers:
  - name: multiagent-education
    url: "http://<server_address>:8090/sse"
```
and run this command to expose the address in laptop:
```bash
ssh -N -L 8091:localhost:8090 project_name_access@<server_address>
```
But you will not use server ressources using that, you will only use the agents.

---

## 📂 Project Structure

```
/agents          # LLM clients (vLLM/Ollama routing) and polyglot file readers
/pipelines       # Agent graph definitions (TDD, Code Review, CI, Chat) + manifest.json
api.py           # FastAPI server (dynamic endpoints, WebSockets)
app.py           # Streamlit user interface
tasks.py         # Celery configuration and async pipeline execution
calendar_rules.py # Academic calendar-based priority logic
mcp_server.py    # Model Context Protocol server
a2a_server.py    # Agent-to-Agent communication protocol
```

---

## 🤝 Contributing

To add a new pipeline, create a new folder under `/pipelines` containing:

- `graph.py` — the LangGraph logic
- `manifest.json` — the pipeline configuration

The `registry.py` system will automatically discover and load it at startup.