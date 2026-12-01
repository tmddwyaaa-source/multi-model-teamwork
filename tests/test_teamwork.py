from pathlib import Path
import subprocess
import hashlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import teamwork
import gemini_director
from gemini_review import Acp, ReviewError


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

    def test_gemini_dispatch_records_origin_and_locks_scope(self):
        scope = self.args.round
        scope.mkdir()
        spec = scope / "job.json"
        teamwork.save(spec, {
            "project": str(self.project), "base": teamwork.head(self.project), "allowed": ["view.css"],
            "brief": "Visual brief", "locked": "Locked scoring", "model": None, "effort": None, "timeout": 4,
        })
        title = {"location": "比分牌", "change": "收窄标牌", "acceptance": "分数可读"}
        def build(worker):
            plan = teamwork.plan_record(worker)
            self.assertEqual(plan["allowed"], ["view.css"])
            self.assertEqual(plan["directives"], [title])
            self.assertIn("Locked scoring", teamwork.read(worker.round / "worker-brief.txt"))
            return {"status": "build_returned", "files": ["view.css"]}
        with patch.object(teamwork, "build", side_effect=build) as launch:
            result = gemini_director.work_order(spec, {"directives": [title]})
            self.assertEqual(result["status"], "build_returned")
            self.assertEqual(teamwork.load(scope / "order.json")["source"], "gemini_mcp")
            with self.assertRaises(teamwork.WorkflowError):
                gemini_director.work_order(spec, {"directives": [title]})
            launch.assert_called_once()

    def test_rework_invalidates_a_pass_in_the_same_gemini_reply(self):
        self.make_candidate()
        plan = teamwork.plan_record(self.args)
        plan["session"] = "fictional-session"
        plan["worker_timeout"] = 4
        plan["gameplay_lock"] = plan["brief"]
        folder = self.args.round / "incoming"
        folder.mkdir()
        evidence = teamwork.snapshot(self.brief, folder, "evidence.txt")
        work = {"source": "gemini_mcp", "directives": plan["directives"]}
        with patch.object(teamwork, "call_director", return_value=({"reply": '{"verdict":"pass"}'}, work)):
            result = teamwork.review_art_direction(self.args, plan, self.args.candidate, folder, evidence, [])
        self.assertEqual(result["verdict"], "changes")
        self.assertEqual(result["source"], "gemini_mcp")
        second = self.args.round / "next-review"
        second.mkdir()
        evidence = teamwork.snapshot(self.brief, second, "evidence.txt")
        claim = {"reply": '{"verdict":"changes","observations":"not sent","source":"gemini_mcp"}'}
        with patch.object(teamwork, "call_director", return_value=(claim, None)):
            result = teamwork.review_art_direction(self.args, plan, self.args.candidate, second, evidence, [])
        self.assertNotIn("source", result)

    def test_dispatch_permission_is_limited_to_the_named_tool(self):
        bridge = object.__new__(Acp)
        bridge.permitted_tool = gemini_director.ACP_TOOL
        request = {"id": 1, "method": "session/request_permission", "params": {
            "toolCall": {"name": gemini_director.ACP_TOOL}, "options":
                [{"kind": "allow_once", "optionId": "one"}, {"kind": "allow_always", "optionId": "all"}]}}
        with patch.object(bridge, "send") as send:
            bridge.handle_agent_message(request)
            self.assertEqual(send.call_args.kwargs["result"]["outcome"]["optionId"], "one")
            request["params"]["toolCall"]["name"] = "other_tool"
            with self.assertRaises(ReviewError):
                bridge.handle_agent_message(request)
            self.assertEqual(send.call_args.kwargs["result"]["outcome"]["outcome"], "cancelled")

    def test_upgrade_keeps_notes_outside_managed_block(self):
        path = self.project / "AGENTS.md"
        old = f"{teamwork.BEGIN}\nOld automation\n{teamwork.END}"
        path.write_text("User prefix\n" + old + "\nUser suffix\n", encoding="utf-8")
        with patch.object(teamwork, "PREVIOUS_RULE_SHA256", hashlib.sha256(old.encode()).hexdigest()):
            self.assertEqual(teamwork.install(self.args)["status"], "upgraded")
        result = teamwork.read(path)
        self.assertEqual(result, "User prefix\n" + teamwork.PROJECT_RULE + "\nUser suffix\n")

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
