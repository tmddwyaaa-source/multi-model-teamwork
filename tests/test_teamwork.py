from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import teamwork


class TeamworkGateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="teamwork-gate-test-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Teamwork Test")
        self.view = self.project / "view.css"
        self.view.write_text("baseline", encoding="utf-8")
        self.commit("baseline")
        self.media = root / "view.png"
        self.media.write_bytes(b"fake image for a structural test")
        self.brief = root / "brief.txt"
        self.brief.write_text("Production brief", encoding="utf-8")
        self.args = SimpleNamespace(project=self.project, round=root / "round",
                                    brief=self.brief, image=[self.media], allow=["view.css"],
                                    evidence=self.brief, timeout=10)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.project, check=True, capture_output=True)

    def commit(self, message):
        self.git("add", "view.css")
        self.git("commit", "-qm", message)

    def make_candidate(self):
        directive = {"location": "top", "change": "move score", "acceptance": "score is readable"}
        response = {"decision": "ready", "directives": [directive]}
        with patch.object(teamwork, "call_gemini", return_value=("fictional-session", response)):
            teamwork.plan(self.args)
        teamwork.save(self.args.round / "build.json", {"base": teamwork.head(self.project)})
        self.view.write_text("candidate", encoding="utf-8")
        self.commit("candidate")
        self.args.candidate = teamwork.head(self.project)

    def accept_design(self):
        reply = {"verdict": "pass", "observations": "Fixture result"}
        with patch.object(teamwork, "call_gemini", return_value=("fictional-session", reply)):
            teamwork.review(self.args)

    def pass_engineering(self):
        self.args.command = [sys.executable, "-c", "pass"]
        teamwork.engineering(self.args)

    def test_worker_requires_plan(self):
        with self.assertRaises(FileNotFoundError):
            teamwork.build(self.args)

    def test_scope_checks_subdirectories_without_matching_similar_names(self):
        teamwork.verify_paths(["ui/main.css"], ["ui"])
        with self.assertRaisesRegex(teamwork.WorkflowError, "ui-old"):
            teamwork.verify_paths(["ui-old/main.css"], ["ui"])

    def test_old_candidate_cannot_be_closed_after_a_change(self):
        self.make_candidate()
        self.pass_engineering()
        self.accept_design()
        self.assertEqual(teamwork.check(self.args)["status"], "ready")
        self.view.write_text("updated candidate", encoding="utf-8")
        self.commit("update")
        with self.assertRaisesRegex(teamwork.WorkflowError, "缺同版本"):
            teamwork.check(self.args)
        with self.assertRaisesRegex(teamwork.WorkflowError, "候选不同"):
            teamwork.review(self.args)

    def test_failed_retry_supersedes_previous_pass(self):
        self.make_candidate()
        self.pass_engineering()
        self.accept_design()
        with patch.object(teamwork, "call_gemini", side_effect=teamwork.WorkflowError("timeout")):
            with self.assertRaisesRegex(teamwork.WorkflowError, "timeout"):
                teamwork.review(self.args)
        with self.assertRaisesRegex(teamwork.WorkflowError, "最近一次"):
            teamwork.check(self.args)
        self.accept_design()
        self.assertEqual(teamwork.check(self.args)["status"], "ready")

    def test_install_is_idempotent_and_preserves_project_instructions(self):
        instructions = self.project / "AGENTS.md"
        instructions.write_text("# Existing project instructions\n", encoding="utf-8")
        self.assertEqual(teamwork.install(self.args)["status"], "configured")
        self.assertEqual(teamwork.install(self.args)["status"], "already_configured")
        body = instructions.read_text(encoding="utf-8")
        self.assertTrue(body.startswith("# Existing project instructions\n"))
        self.assertEqual(body.count(teamwork.BEGIN), 1)


if __name__ == "__main__":
    unittest.main()
