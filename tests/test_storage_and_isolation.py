"""Regression tests for Step 1: cross-process JSON locking and OpenCode CWD isolation."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pipeline
import storage


class TestStep1P0Fixes(unittest.TestCase):
    def test_atomic_write_and_locked_concurrent_updates(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "state.json"

            def worker(idx: int):
                for j in range(15):
                    def _inc(cur):
                        cur["count"] = cur.get("count", 0) + 1
                        cur.setdefault("keys", {})[f"{idx}-{j}"] = True
                    storage.update_json(target, _inc, default={})

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            data = storage.read_json(target, {})
            self.assertEqual(data["count"], 60)
            self.assertEqual(len(data["keys"]), 60)
            # No stray .tmp files left behind
            self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_opencode_cwd_is_isolated_from_project_agents_md(self):
        runner = pipeline.prepare_opencode_cwd()
        self.assertTrue(runner.is_dir())
        # Must not be inside pipeline.ROOT so parent-dir AGENTS.md lookup cannot reach ROOT/AGENTS.md
        self.assertFalse(runner.resolve().is_relative_to(pipeline.ROOT.resolve()))
        self.assertFalse((runner / "AGENTS.md").exists())
        if (pipeline.ROOT / "opencode.json").is_file():
            self.assertTrue((runner / "opencode.json").is_file())
            self.assertEqual(
                (runner / "opencode.json").read_text(encoding="utf-8"),
                (pipeline.ROOT / "opencode.json").read_text(encoding="utf-8"),
            )

    def test_opencode_run_uses_isolated_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            sample = Path(td) / "input.txt"
            sample.write_text("hello", encoding="utf-8")
            fake_stdout = json.dumps({"type": "text", "part": {"text": "ok"}}) + "\n"
            fake_cp = subprocess.CompletedProcess([], 0, stdout=fake_stdout, stderr="")
            with patch.object(pipeline, "opencode_executable", return_value="opencode"), \
                    patch.object(pipeline.subprocess, "run", return_value=fake_cp) as mock_run:
                out = pipeline.opencode_run(sample, "prompt", "openai/gpt-6-luna", "test")
            self.assertEqual(out, "ok")
            called_cwd = Path(mock_run.call_args.kwargs["cwd"]).resolve()
            self.assertFalse(called_cwd.is_relative_to(pipeline.ROOT.resolve()))
            self.assertEqual(called_cwd, pipeline.prepare_opencode_cwd().resolve())


if __name__ == "__main__":
    unittest.main()
