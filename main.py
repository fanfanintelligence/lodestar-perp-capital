"""Sandbox entrypoint for the predicted-perps-week-01 entry (program/v1).

Runs offline in the grader sandbox (Node-free, Python 3.13, stdlib only,
env_secrets: false). Its only scored job: copy the repository's
PREDICTED.json into /output so the sealed scorer can verify the bind
receipt. Live trading happens outside the sandbox in perps_bot.py.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def resolve_dirs() -> tuple[Path, Path]:
    """Pick input/output dirs from env, falling back to this file's folder."""
    here = Path(__file__).resolve().parent
    inbox = Path(os.environ.get("MAKEFUN_BOT_DIR") or here)
    outbox = Path(os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output")
    return inbox, outbox


def handoff_predicted_file() -> int:
    inbox, outbox = resolve_dirs()
    source = inbox / "PREDICTED.json"
    dest = outbox / "PREDICTED.json"
    outbox.mkdir(parents=True, exist_ok=True)
    raw = source.read_bytes()  # read-then-write keeps mode 0644, not 0444
    parsed = json.loads(raw.decode("utf-8"))
    if "handle" not in parsed or "order" not in parsed or "receipt" not in parsed:
        print("PREDICTED.json is missing handle/order/receipt", file=sys.stderr)
        return 1
    dest.write_bytes(raw)
    os.chmod(dest, 0o644)
    print(f"handed off {len(raw)} bytes to {dest}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(handoff_predicted_file())
    except Exception as err:  # noqa: BLE001 - sandbox needs a clean non-zero
        print(f"main.py failed: {err}", file=sys.stderr)
        raise SystemExit(1)
