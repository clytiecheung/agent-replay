#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python3 replay.py replay --implementation baseline --strict --trace fixtures/timeout.jsonl
python3 replay.py replay --implementation fixed --trace fixtures/timeout.jsonl
