"""End-to-end CLI tests: run the real command line as a subprocess, offline.

The benchmark and most unit tests call modules directly, so the CLI dispatch and
its exit-code contract (the thing README/the CI gate promise) had no end-to-end
coverage: breaking every run subcommand left the whole suite green.  These tests
create a real temporary run and check:

* ``0`` -- the audit ran and found nothing unsafe;
* ``1`` -- the audit ran and found a weak/unsafe claim (``partially_supported``);
* ``2`` -- the audit could not run at all (missing report).

They also pin ``python -m scripts.cli --version`` and that a passing audit writes
``outputs/audit.json``.  No network is used: ``--no-fetch`` + ``--llm none``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import util  # noqa: E402

RUN_TIMEOUT_SECONDS = 180


def make_run(root: Path, snapshot: str) -> Path:
    """Create an offline run directory with one hash-verified snapshot."""
    run_dir = root / "run"
    (run_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    snapshot_bytes = snapshot.encode("utf-8")
    (run_dir / "snapshots" / "s1.md").write_bytes(snapshot_bytes)
    rows = [
        {
            "source_id": "s1",
            "url": "https://example.test/a",
            "final_url": "https://example.test/a",
            "fetched_at": util.now_iso(),
            "status": 200,
            "status_source": "http",
            "content_hash": util.sha256_bytes(snapshot_bytes),
            "snapshot_path": "snapshots/s1.md",
            "title": "测试来源",
            "publisher": "e2e",
            "published_at": util.now_iso(),
            "method": "e2e",
        }
    ]
    util.write_jsonl(run_dir / "sources.jsonl", rows)
    util.write_json(
        run_dir / "manifest.json",
        {
            "run_id": "e2e",
            "status": "running",
            "snapshot_hashes": {"s1": rows[0]["content_hash"]},
        },
    )
    return run_dir


def run_cli(*args: str) -> subprocess.CompletedProcess:
    """Run ``python -m scripts.cli ...`` from the project root, UTF-8 forced."""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "scripts.cli", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=RUN_TIMEOUT_SECONDS,
    )


class CliAuditEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vr-cli-e2e-")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_only_partially_supported_report_fails_the_gate(self) -> None:
        # The snapshot mixes up/down directions, so the deterministic verifier
        # can only say partially_supported for this claim.
        run_dir = make_run(
            self.root / "partial", "2024年公司营业收入同比增长8%，净利润同比下降3%。"
        )
        report = self.root / "partial.md"
        report.write_text(
            "# 简报\n\n2024年公司营业收入同比增长8%。\n", encoding="utf-8"
        )
        proc = run_cli(
            "audit", "--report", str(report), "--run", str(run_dir),
            "--no-fetch", "--llm", "none",
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        audit_json = run_dir / "outputs" / "audit.json"
        self.assertTrue(audit_json.is_file(), proc.stderr)
        summary = json.loads(audit_json.read_text(encoding="utf-8"))
        self.assertEqual(summary["counts"], {"partially_supported": 1})
        self.assertEqual(summary["unsafe"], 1)

    def test_missing_report_is_unverifiable(self) -> None:
        run_dir = make_run(self.root / "missing", "2024年公司营业收入12.35亿元。")
        proc = run_cli(
            "audit", "--report", str(self.root / "does-not-exist.md"),
            "--run", str(run_dir), "--no-fetch", "--llm", "none",
        )
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("report not found", proc.stderr)

    def test_supported_report_passes_and_writes_audit_json(self) -> None:
        run_dir = make_run(
            self.root / "ok", "2024年公司实现营业收入12.35亿元，同比增长8.2%。"
        )
        report = self.root / "ok.md"
        report.write_text(
            "# 简报\n\n2024年公司营业收入12.35亿元。\n", encoding="utf-8"
        )
        proc = run_cli(
            "audit", "--report", str(report), "--run", str(run_dir),
            "--no-fetch", "--llm", "none",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        audit_json = run_dir / "outputs" / "audit.json"
        self.assertTrue(audit_json.is_file(), proc.stderr)
        summary = json.loads(audit_json.read_text(encoding="utf-8"))
        self.assertEqual(summary["counts"], {"supported": 1})
        self.assertEqual(summary["unsafe"], 0)

    def test_version_exits_zero(self) -> None:
        proc = run_cli("--version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("veriresearch", proc.stdout)


if __name__ == "__main__":
    unittest.main()
