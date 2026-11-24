from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fanout  # noqa: E402


class FanoutTests(unittest.TestCase):
    def _command(self) -> str:
        mock = ROOT / "tests" / "mock_task_agent.py"
        return f'"{sys.executable}" "{mock}"'

    def test_parallel_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            tasks = fanout.load_tasks_from_data([
                {"id": "qidian", "goal": "Research Qidian", "urls": ["https://example.com/q"]},
                {"id": "fanqie", "goal": "Research Fanqie", "urls": ["https://example.com/f"]},
            ])
            summary = fanout.run_tasks(
                run_dir, tasks, agent_command=self._command(), workers=2, retries=0
            )
            self.assertEqual(summary["completed"], 2)
            self.assertEqual(summary["failed"], 0)
            for task_id in ("qidian", "fanqie"):
                path = run_dir / "outputs" / f"{task_id}.md"
                self.assertTrue(path.exists())
                self.assertIn(task_id, path.read_text(encoding="utf-8"))
            self.assertTrue((run_dir / "fanout" / "tasks.jsonl").exists())

    def test_output_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            task = fanout.normalize_task({
                "id": "bad",
                "goal": "Bad path",
                "output": "../escape.md",
            }, 1)
            with self.assertRaises(SystemExit):
                fanout.run_task(task, run_dir, self._command(), retries=0)

    def test_failed_task_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            task = fanout.normalize_task({"id": "fail", "goal": "Fail"}, 1)
            summary = fanout.run_tasks(
                run_dir, [task],
                agent_command=f'"{sys.executable}" -c "import sys; sys.exit(1)"',
                workers=1, retries=0,
            )
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["results"][0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
