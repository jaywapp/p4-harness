"""Failure paths that must be safe even without a Perforce server."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from p4_harness.checks import verify, verify_required
from p4_harness.common import Config, HarnessError, digest, write_json
from p4_harness.hooks import patch_paths, run_hook
from p4_harness.install import install
from p4_harness.reporting import context_output
from p4_harness.workflow import Workflow


class GuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        profile = {"argv": [sys.executable, "-c", "pass"]}
        config = Config(self.root, {"checks": {"unit": profile}, "required_checks": ["unit"]})
        self.flow = Workflow(config, p4=Mock())
        self.flow.collect = Mock(return_value={"snapshot_id": "same"})
        self.flow.snapshot = Mock(return_value={"snapshot_id": "same", "files": []})
        self.task = {"id": "fixture", "change": 42, "owner": "codex", "session_id": "new",
                     "goal": "test", "scope": [], "status": "active", "prepared": {},
                     "checks": {"unit": {"status": "passed", "snapshot_id": "same",
                                         "profile_id": digest(profile)}}}
        self.flow.save(self.task)
        write_json(self.flow.state / "active.json", {"id": "fixture"})

    def test_interrupted_rerun_cannot_reuse_old_pass(self):
        with patch("p4_harness.checks.subprocess.Popen", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                verify(self.flow, "unit", "codex")
        with self.assertRaisesRegex(HarnessError, "unit"):
            self.flow.finish("codex")
        self.assertEqual(self.flow.active()["status"], "active")
        self.assertEqual(verify(self.flow, "unit", "codex")["status"], "passed")
        self.assertEqual(self.flow.finish("codex")["verification"], "passed")

    def test_invalid_required_list_is_rejected_before_collect(self):
        for invalid in ("", {}, ["unit", "unit"], [None]):
            self.flow.config.data["required_checks"] = invalid
            for action in (verify_required, context_output, Workflow.finish):
                with self.subTest(invalid=invalid, command=action.__name__):
                    with self.assertRaisesRegex(HarnessError, "required_checks"):
                        action(self.flow)
                    self.flow.collect.assert_not_called()
                    self.flow.snapshot.assert_not_called()

    def test_late_post_event_cannot_clear_next_owners_checks(self):
        event = {"hook_event_name": "PostToolUse", "tool_name": "Edit",
                 "tool_input": {"file_path": "fixture.txt"}}
        for provider, session in (("claude", "old"), ("codex", "old")):
            run_hook(self.flow, provider, dict(event, session_id=session))
            self.assertIn("unit", self.flow.active()["checks"])
        run_hook(self.flow, "codex", dict(event, session_id="new"))
        self.assertEqual(self.flow.active()["checks"], {})

    def test_invalid_hook_input_has_structured_denial(self):
        install(self.root, "fixture")
        runner = Path(__file__).resolve().parents[1] / "p4h.py"
        for payload in ("[]", "null", "42", "{}", '{"hook_event_name":"PreToolUse"}', "{"):
            with self.subTest(payload=payload):
                result = subprocess.run([sys.executable, str(runner), "--workspace", str(self.root),
                                         "hook", "--agent", "codex"], input=payload, capture_output=True,
                                        text=True, encoding="utf-8", timeout=10, env=dict(os.environ, P4IGNORE=""))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_utf8_hook_input_survives_a_non_utf8_console(self):
        install(self.root, "fixture")
        runner = Path(__file__).resolve().parents[1] / "p4h.py"
        event = {"hook_event_name": "SessionStart", "cwd": str(self.root / "한글")}
        result = subprocess.run([sys.executable, str(runner), "--workspace", str(self.root),
                                 "hook", "--agent", "codex"], capture_output=True, timeout=10,
                                input=json.dumps(event, ensure_ascii=False).encode("utf-8-sig"),
                                env=dict(os.environ, P4IGNORE=".p4ignore", PYTHONIOENCODING="ascii"))
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "SessionStart")
        self.assertIn("fixture", output["additionalContext"])

    def test_patch_requires_complete_envelope_and_accepts_crlf(self):
        body = "*** Begin Patch\n*** Add File: src/한글.txt\n+sample\n*** End Patch"
        self.assertEqual(patch_paths(body.replace("\n", "\r\n")), ["src/한글.txt"])
        for malformed in (body + " more", body + "\n*** Add File: another", body.replace("src/한글.txt", "")):
            with self.assertRaises(HarnessError):
                patch_paths(malformed)


if __name__ == "__main__":
    unittest.main()
