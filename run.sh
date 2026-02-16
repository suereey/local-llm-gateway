#!/usr/bin/env bash
set -euo pipefail

if [ ! -f ".env" ]; then
  echo "Copy .env.example to .env and set API_KEY"
  exit 1
fi

uvicorn app:app --host 127.0.0.1 --port 8000
