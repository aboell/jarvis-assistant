"""End-to-end smoke test against the running local model. Run: uv run python scripts/smoke_test.py"""

import sys
import time
from pathlib import Path

from jarvis.cli import build, check_server
from jarvis.config import load_config

PROMPTS = sys.argv[1:] or [
    "What time is it?",
    "How's my PC doing? Give me CPU, RAM and GPU memory.",
    "What's the weather in Springfield, Illinois?",
    "Who was Ada Lovelace? One sentence.",
    "Remind me in 30 minutes to stretch.",
    "What reminders do I have?",
]

cfg = load_config()
cfg.db_path = Path(__file__).resolve().parents[1] / "data" / "smoke_test.db"
if not check_server(cfg):
    sys.exit(1)
agent, memory = build(cfg, voice=False, confirm=lambda q: (print("CONFIRM?", q, "-> no"), False)[1])

for p in PROMPTS:
    t = time.perf_counter()
    print(f"\n>>> {p}")
    print(agent.ask(p))
    print(f"[{time.perf_counter() - t:.1f}s]")
