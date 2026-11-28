"""Output contract: one thin layer for results, diagnostics and machine JSON.

Why: 180 ``print`` calls were spread over 20 modules, so "human result" and
"diagnostic" streams were chosen ad hoc and nothing prevented a stray print from
corrupting a ``--json`` stdout.  This module gives every caller three channels:

* ``out`` / ``data``  -> stdout: human result / machine-readable JSON only
* ``info`` / ``warn`` / ``error`` -> stderr: human progress, warnings, errors
* ``debug`` -> stderr, only with ``VR_VERBOSE=1``

Environment: ``VR_QUIET=1`` silences ``info`` (never errors/warnings);
``VR_VERBOSE=1`` enables ``debug``.  Byte-for-byte output of existing commands is
unchanged; the contract is enforced by ``tests/test_ui_contract.py``.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def _flag(name: str) -> bool:
    return str(os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def verbose() -> bool:
    return _flag("VR_VERBOSE")


def quiet() -> bool:
    return _flag("VR_QUIET")


def out(text: Any = "") -> None:
    """Human-facing result line -> stdout."""
    print(text)


def data(payload: Any, *, indent: int | None = None) -> None:
    """Machine-readable JSON -> stdout.  The ONLY stdout a --json command emits."""
    print(json.dumps(payload, ensure_ascii=False, indent=indent))


def info(text: Any) -> None:
    """Progress/status line -> stderr (suppressed by VR_QUIET)."""
    if not quiet():
        print(text, file=sys.stderr)


def warn(text: Any) -> None:
    print(text, file=sys.stderr)


def error(text: Any) -> None:
    print(text, file=sys.stderr)


def debug(text: Any) -> None:
    if verbose():
        print(text, file=sys.stderr)


def log_event(run_dir: str | Path, event: str, **fields: Any) -> None:
    """Append one NDJSON event to ``<run>/logs/ui.ndjson`` (best effort)."""
    try:
        logs = Path(run_dir) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        payload = {"event": str(event), **fields}
        with open(logs / "ui.ndjson", "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except (OSError, ValueError):  # logging must never break the audit itself
        return
