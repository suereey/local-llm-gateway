# local-llm-gateway

## Project overview

- **Run a local LLM with Ollama**
  - Ollama hosts the model locally on macOS and exposes an HTTP API.
- **Add a lightweight gateway in front of Ollama (FastAPI)**
  - Clients talk to the gateway instead of calling Ollama directly.
  - This keeps configuration (model name, timeouts, limits) and API shape consistent.
- **Add basic protections for local usage**
  - API key authentication via `X-API-Key`.
  - Concurrency limiting (returns 429 when the gateway is busy).
- **Add observability**
  - Prometheus metrics for requests, latency, in-flight requests, and (best-effort) token usage.
  - Prometheus + Grafana run in Docker for a reproducible local monitoring stack.

## Architecture:

`Client -> Gateway (auth, limits, metrics) -> Ollama -> Local LLM`

`Prometheus scrapes the gateway; Grafana visualizes dashboards.`

This repo is a small FastAPI gateway for a local Ollama model.

## Prerequisites

- **Ollama** installed and running locally
- **Python 3**
- **Docker** (optional, for Prometheus + Grafana)

## Quickstart

### Setup (one-time)

```bash
# Create an isolated Python environment
python3 -m venv .venv    

# Activate the venv and install dependencies (run once)
source .venv/bin/activate            
pip install -r requirements.txt      

# Create your local config file (never commit this)
cp .env.example .env                 

# Edit .env and set API_KEY to a random string
```

The gateway reads configuration (including `API_KEY`) from `.env` at startup.

### Run the gateway

```bash
# Activate the venv (run once per terminal session)
source .venv/bin/activate            

# Start the gateway on localhost:8000
# The server will stay running - keep this terminal open
uvicorn app:app --host 127.0.0.1 --port 8000
```

### Alternative: Helper script

You can also start the server with the helper script (you still need your venv activated and dependencies installed):

```bash
# Activate the venv (run once per terminal session)
source .venv/bin/activate

# Starts uvicorn on 127.0.0.1:8000 and fails fast if .env is missing
./run.sh
```

**Important**: Open a **new terminal window** to run the test commands below while the server runs in the first terminal.

## Test commands

### Health

```bash
curl http://127.0.0.1:8000/health
```

### Chat

```bash
curl -s http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: YOUR_API_KEY" \
  -d '{"message":"Say hello in one sentence."}'
```

### Metrics

```bash
curl http://127.0.0.1:8000/metrics
```

## Observability (Prometheus + Grafana)

Bring up Prometheus and Grafana:

```bash
cd observability
docker compose up -d
```

- Prometheus UI: http://localhost:9090
- Grafana UI: http://localhost:3000

Grafana datasource:
- Add a Prometheus datasource pointing to: `http://prometheus:9090`

Useful PromQL queries:

- `rate(llm_gateway_requests_total{status="200"}[1m])`
- `histogram_quantile(0.95, sum(rate(llm_gateway_request_latency_seconds_bucket[5m])) by (le))`

## Notes

- This is a learning project for single-user/local usage.
- Possible next steps:
  - KV cache experiments
  - llama.cpp exploration
