"""Scheduled sales runner: Closer response queue first, then qualified cold leads."""
from pathlib import Path
import sys

# Executing a file under scripts/ places that directory, not the repo root, on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.outbound_scheduler import main

if __name__ == "__main__":
    raise SystemExit(main())
