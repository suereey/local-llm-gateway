import os
import time
import logging
from dotenv import load_dotenv

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel
from typing import Optional

from prometheus_client import Counter, Histogram, Gauge, generate_latest, CONTENT_TYPE_LATEST
from fastapi.responses import Response


load_dotenv()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
MODEL = os.getenv("MODEL", "llama3.2:latest")
API_KEY = os.getenv("API_KEY", "")
TIMEOUT_SECONDS = float(os.getenv("TIMEOUT_SECONDS", "120"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

import asyncio
from contextlib import asynccontextmanager

MAX_CONCURRENT_REQUESTS = int(os.getenv("MAX_CONCURRENT_REQUESTS", "1"))
MAX_QUEUE_WAIT_SECONDS = float(os.getenv("MAX_QUEUE_WAIT_SECONDS", "0"))

_semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

@asynccontextmanager
async def acquire_slot():
    """
    Acquire a concurrency slot with a timeout.
    - If MAX_QUEUE_WAIT_SECONDS == 0, fail fast (no queue).
    - If > 0, wait up to that many seconds, then return 429.
    """
    timeout = MAX_QUEUE_WAIT_SECONDS
    try:
        if timeout <= 0:
            # Strict fail-fast: attempt acquire with near-zero wait
            await asyncio.wait_for(_semaphore.acquire(), timeout=0.0001)
        else:
            await asyncio.wait_for(_semaphore.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=429, detail="Too many requests (gateway busy)")
    try:
        yield
    finally:
        _semaphore.release()


logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("llm-gateway")

# Prometheus metrics
REQUESTS_TOTAL = Counter(
    "llm_gateway_requests_total",
    "Total number of requests",
    ["endpoint", "status"]
)

REQUEST_LATENCY = Histogram(
    "llm_gateway_request_latency_seconds",
    "Request latency in seconds",
    ["endpoint"]
)

INFLIGHT = Gauge(
    "llm_gateway_inflight_requests",
    "Number of in-flight requests",
    ["endpoint"]
)

OLLAMA_EVAL_TOKENS = Counter(
    "llm_gateway_ollama_gen_tokens_total",
    "Total generated tokens reported by Ollama (best-effort)",
    ["model"]
)

OLLAMA_PROMPT_TOKENS = Counter(
    "llm_gateway_ollama_prompt_tokens_total",
    "Total prompt tokens reported by Ollama (best-effort)",
    ["model"]
)



app = FastAPI(title="Local LLM Gateway")

class ChatRequest(BaseModel):
    message: str

@app.get("/health")
async def health():
    return {"ok": True, "model": MODEL, "ollama_base_url": OLLAMA_BASE_URL}

@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.middleware("http")
async def request_logging(request: Request, call_next):
    start = time.time()
    try:
        response = await call_next(request)
        return response
    finally:
        ms = int((time.time() - start) * 1000)
        logger.info("request method=%s path=%s status=%s latency_ms=%s",
                    request.method, request.url.path, getattr(locals().get("response", None), "status_code", "?"), ms)

@app.post("/chat")
async def chat(req: ChatRequest, x_api_key: Optional[str] = Header(default=None)):
    endpoint = "/chat"
    INFLIGHT.labels(endpoint=endpoint).inc()
    start = time.time()

    try:
        # Simple API key auth
        if API_KEY and x_api_key != API_KEY:
            REQUESTS_TOTAL.labels(endpoint=endpoint, status="401").inc()
            raise HTTPException(status_code=401, detail="Unauthorized")

        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": req.message}],
            "stream": False
        }

        t0 = time.time()
        async with acquire_slot():
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                r = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
        latency_ms = int((time.time() - t0) * 1000)

        if r.status_code != 200:
            REQUESTS_TOTAL.labels(endpoint=endpoint, status="502").inc()
            logger.error("ollama_error status=%s latency_ms=%s body=%s", r.status_code, latency_ms, r.text)
            raise HTTPException(status_code=502, detail=f"Ollama error: {r.text}")

        data = r.json()
        answer = (data.get("message") or {}).get("content", "")

        # Best-effort token stats
        prompt_tokens = data.get("prompt_eval_count")
        gen_tokens = data.get("eval_count")

        if isinstance(prompt_tokens, int) and prompt_tokens > 0:
            OLLAMA_PROMPT_TOKENS.labels(model=MODEL).inc(prompt_tokens)
        if isinstance(gen_tokens, int) and gen_tokens > 0:
            OLLAMA_EVAL_TOKENS.labels(model=MODEL).inc(gen_tokens)

        REQUESTS_TOTAL.labels(endpoint=endpoint, status="200").inc()

        REQUEST_LATENCY.labels(endpoint=endpoint).observe(time.time() - start)

        logger.info(
            "chat_ok model=%s latency_ms=%s prompt_tokens=%s gen_tokens=%s answer_chars=%s",
            MODEL, latency_ms, prompt_tokens, gen_tokens, len(answer)
        )

        return {
            "model": MODEL,
            "answer": answer,
            "metrics": {
                "gateway_latency_ms": latency_ms,
                "prompt_tokens": prompt_tokens,
                "gen_tokens": gen_tokens,
                "answer_chars": len(answer),
            },
            "raw": data
        }

    except HTTPException:
        # HTTPExceptions already have correct status, just re-raise after latency observe
        REQUEST_LATENCY.labels(endpoint=endpoint).observe(time.time() - start)
        raise

    except Exception as e:
        REQUESTS_TOTAL.labels(endpoint=endpoint, status="500").inc()
        REQUEST_LATENCY.labels(endpoint=endpoint).observe(time.time() - start)
        logger.exception("unexpected_error: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")

    finally:
        INFLIGHT.labels(endpoint=endpoint).dec()
