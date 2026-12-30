"""All requests in this demo are generated synthetic cases."""
import os
from pathlib import Path

DB = Path(os.getenv("NIGHT_DB", "night-school.sqlite3"))
# Optional TRAINING_RECEIPT v1 log for the coordinator's read-only status; unset writes none.
RECEIPT = Path(os.environ["NIGHT_RECEIPT"]) if os.getenv("NIGHT_RECEIPT") else None
OLLAMA = "http://127.0.0.1:11434"
TEACHER = os.getenv("NIGHT_TEACHER", "reference")  # reference | ollama
TEACHER_MODEL = os.getenv("NIGHT_TEACHER_MODEL", "qwen2.5:1.5b")
IDLE_SECONDS = int(os.getenv("NIGHT_IDLE_SECONDS", "60"))
MIN_TRAIN = 64
POLICY_VERSION = "courier-demo-v1"
PASS = 0.90
