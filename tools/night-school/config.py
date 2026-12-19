"""All requests in this demo are generated synthetic cases."""
import os
from pathlib import Path

DB = Path(os.getenv("NIGHT_DB", "night-school.sqlite3"))
OLLAMA = "http://127.0.0.1:11434"
TEACHER = os.getenv("NIGHT_TEACHER", "reference")  # reference | ollama
TEACHER_MODEL = os.getenv("NIGHT_TEACHER_MODEL", "qwen2.5:1.5b")
IDLE_SECONDS = int(os.getenv("NIGHT_IDLE_SECONDS", "60"))
MIN_TRAIN = 64
POLICY_VERSION = "courier-demo-v1"
PASS = 0.90
