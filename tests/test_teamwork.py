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
from gemini_review import Acp, ReviewError, prompt_blocks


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
        acceptance = root / "acceptance.json"
        self.scenario = {"id": "main", "requirement": "Keep the expected view",
                         "scenario": "Open the normal game entry",
                         "test": [sys.executable, "-c", "pass"], "design": "image"}
        teamwork.save(acceptance, [self.scenario])
        self.args = SimpleNamespace(project=self.project, round=root / "round",
                                    brief=self.brief, image=[self.media], allow=["view.css"],
                                    evidence=root / "evidence.json", timeout=10, acceptance=acceptance,
                                    command=[], item="main")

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
        self.args.image = []
        self.record_evidence({"main": {"observation": "Normal entry", "images": [{"path": str(self.media)}]}})

    def record_evidence(self, items):
        self.args.evidence.unlink(missing_ok=True)
        teamwork.save(self.args.evidence, {"candidate": self.args.candidate, "items": items})

    def accept_design(self):
        reply = {"items": {"main": {"verdict": "pass", "observation": "Fixture result"}}}
        with patch.object(teamwork, "call_gemini", return_value=("fictional-session", reply)):
            teamwork.review(self.args)

    def pass_engineering(self):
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

    def test_status_reports_review_timeout_and_clears_after_retry(self):
        self.make_candidate()
        def timeout(args, role, prompt, images, log, session):
            teamwork.save(log, {"status": "error", "error": "等待 Gemini 超时（session/prompt）。"})
            raise teamwork.WorkflowError("timeout")
        with patch.object(teamwork, "call_gemini", side_effect=timeout):
            with self.assertRaises(teamwork.WorkflowError):
                teamwork.review(self.args)
        self.assertIn("Gemini 复审超时", teamwork.collaboration_status(self.args)["incidents"]["review"])
        self.assertEqual(teamwork.collaboration_status(self.args)["design_pending"], ["main"])
        self.accept_design()
        result = teamwork.collaboration_status(self.args)
        self.assertEqual(result["incidents"], {})
        self.assertEqual(result["design_pending"], [])

    def test_actual_entry_is_pinned_and_wrong_scene_blocks_release(self):
        self.scenario.update(requirement="Play in the opening ice arena",
                             scenario="Click Start and read first-wave arena",
                             test=[sys.executable, "-c",
                                   "from pathlib import Path; assert Path('view.css').read_text() == 'ice-arena'"])
        self.args.acceptance.unlink()
        teamwork.save(self.args.acceptance, [self.scenario])
        self.make_candidate()
        self.accept_design()
        self.args.command = [sys.executable, "-c", "pass"]
        with self.assertRaisesRegex(teamwork.WorkflowError, "固定"):
            teamwork.engineering(self.args)
        self.args.command = []
        with self.assertRaisesRegex(teamwork.WorkflowError, "工程测试失败"):
            teamwork.engineering(self.args)
        with self.assertRaisesRegex(teamwork.WorkflowError, "main"):
            teamwork.check(self.args)
        self.view.write_text("ice-arena", encoding="utf-8")
        self.commit("fix actual arena")
        self.args.candidate = teamwork.head(self.project)
        self.record_evidence({"main": {"observation": "First wave", "images": [{"path": str(self.media)}]}})
        self.pass_engineering()
        self.accept_design()
        self.assertEqual(teamwork.check(self.args)["status"], "ready")

    def test_local_pass_cannot_cover_another_required_visual_item(self):
        self.args.acceptance.unlink()
        teamwork.save(self.args.acceptance, [self.scenario, {
            "id": "workshop", "requirement": "Read upgrade symbols while scrolling",
            "scenario": "Open workshop from the lobby", "design": "frames",
        }])
        self.make_candidate()
        self.pass_engineering()
        self.accept_design()
        with self.assertRaisesRegex(teamwork.WorkflowError, "workshop"):
            teamwork.check(self.args)
        self.record_evidence({
            "main": {"observation": "Normal entry", "images": [{"path": str(self.media)}]},
            "workshop": {"observation": "Scrolled down", "images": [{"path": str(self.media), "at_seconds": 1}]},
        })
        with self.assertRaisesRegex(teamwork.WorkflowError, "连续分镜"):
            teamwork.review(self.args)

    def test_audio_requirement_cannot_be_met_with_image(self):
        self.scenario["design"] = "audio"
        self.args.acceptance.unlink()
        teamwork.save(self.args.acceptance, [self.scenario])
        self.make_candidate()
        with patch.object(teamwork, "call_gemini") as call:
            with self.assertRaisesRegex(teamwork.WorkflowError, "原片或音轨"):
                teamwork.review(self.args)
            call.assert_not_called()

    def test_frames_are_sent_in_order_and_reviewed_by_item(self):
        self.scenario["design"] = "frames"
        self.args.acceptance.unlink()
        teamwork.save(self.args.acceptance, [self.scenario])
        self.make_candidate()
        second = self.media.with_name("active.png")
        second.write_bytes(b"different frame")
        self.record_evidence({"main": {"observation": "Open the menu then scroll", "images": [
            {"path": self.media.name, "at_seconds": 0},
            {"path": second.name, "at_seconds": 2},
        ]}})
        self.pass_engineering()
        self.accept_design()
        self.assertEqual(teamwork.check(self.args)["status"], "ready")
        evidence = teamwork.latest(self.args.round / f"review-{self.args.candidate}") / "evidence.json"
        receipt = teamwork.load(evidence)
        media = teamwork.load(evidence.with_name("result.json"))["media_sent"]
        self.assertEqual(media["image_attachments"], 2)
        self.assertFalse(media["video"])
        self.assertEqual([frame["at_seconds"] for frame in receipt["items"]["main"]["images"]], [0, 2])

    def test_worker_timeout_leaves_dispatch_but_cannot_pass_design(self):
        self.args.direct_art = "world"
        self.args.gameplay_lock = self.brief
        self.args.worker_timeout = 4
        self.args.worker_model = self.args.worker_effort = None

        def timeout(args, plan, folder, prompt, images):
            config = gemini_director.server_for(args, folder, plan)
            spec = Path(config["args"][1])
            directives = [{"location": "menu", "change": "raise contrast", "acceptance": "readable"}]
            with patch.object(teamwork, "build", side_effect=subprocess.TimeoutExpired("worker", 4)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    gemini_director.work_order(spec, {"directives": directives})
            self.assertTrue((folder / "dispatch.json").is_file())
            self.assertTrue((folder / "worker-failure.json").is_file())
            self.assertFalse((folder / "order.json").exists())
            teamwork.save(folder / "gemini.raw.json", {"status": "error"})
            raise teamwork.WorkflowError("timeout")

        with patch.object(teamwork, "call_director", side_effect=timeout):
            with self.assertRaisesRegex(teamwork.WorkflowError, "timeout"):
                teamwork.plan(self.args)
        self.args.reason = "Retain the intended visual direction and deliver a playable candidate"
        takeover = teamwork.takeover(self.args)
        self.assertEqual(takeover["status"], "codex_takeover")
        self.assertEqual(takeover["basis"], "gemini_mcp")
        self.assertIn("GPT 工作器超时", teamwork.collaboration_status(self.args)["incidents"]["dispatch"])
        self.view.write_text("fallback candidate", encoding="utf-8")
        self.commit("fallback candidate")
        self.args.candidate = teamwork.head(self.project)
        self.pass_engineering()
        with self.assertRaisesRegex(teamwork.WorkflowError, "缺同版本设计"):
            teamwork.check(self.args)

    def test_first_order_timeout_blocks_takeover_until_user_direction_exists(self):
        self.args.direct_art = "world"
        self.args.gameplay_lock = self.brief
        self.args.worker_timeout = 4
        self.args.worker_model = self.args.worker_effort = None
        self.args.reason = "Gemini timed out"
        def timeout(args, plan, folder, prompt, images):
            teamwork.save(folder / "gemini.raw.json", {"status": "error", "error": "等待 Gemini 超时"})
            raise teamwork.WorkflowError("timeout")
        with patch.object(teamwork, "call_director", side_effect=timeout):
            with self.assertRaisesRegex(teamwork.WorkflowError, "timeout"):
                teamwork.plan(self.args)
        with self.assertRaisesRegex(teamwork.WorkflowError, "暂停待定美术"):
            teamwork.takeover(self.args)
        self.assertFalse((self.args.round / "plan.json").exists())
        self.assertIn("Gemini 首单超时", teamwork.collaboration_status(self.args)["incidents"]["dispatch"])
        approved = self.args.round.parent / "approved.json"
        teamwork.save(approved, {"directives": [
            {"location": "arena frame", "change": "keep the approved composition", "acceptance": "one focal object"},
        ]})
        self.args.approved_direction = approved
        self.assertEqual(teamwork.takeover(self.args)["basis"], "user_approved")
        plan = teamwork.plan_record(self.args)
        self.assertEqual(plan["directives"][0]["location"], "arena frame")
        (self.args.round / plan["takeover_basis"]["file"]).write_text("replaced", encoding="utf-8")
        with self.assertRaisesRegex(teamwork.WorkflowError, "材料已变化"):
            teamwork.plan_record(self.args)

    def test_path_in_prompt_is_text_and_image_option_embeds_bytes(self):
        png = b"\x89PNG\r\n\x1a\n" + b"media test bytes"
        self.media.write_bytes(png)
        self.brief.write_text(f"Examine {self.media}", encoding="utf-8")
        self.assertEqual([block["type"] for block in prompt_blocks(self.brief, [])], ["text"])
        from base64 import b64decode
        image = prompt_blocks(self.brief, [self.media])[-1]
        self.assertEqual(image["type"], "image")
        self.assertEqual(b64decode(image["data"]), png)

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
        failed = self.args.round / "failed-rework"
        failed.mkdir()
        evidence = teamwork.snapshot(self.brief, failed, "evidence.txt")
        teamwork.save(failed / "dispatch.json", {"directives": plan["directives"]})
        teamwork.save(failed / "worker-failure.json", {"timeout": True})
        with patch.object(teamwork, "call_director", return_value=({"reply": '{"verdict":"pass"}'}, None)):
            result = teamwork.review_art_direction(self.args, plan, self.args.candidate, failed, evidence, [])
        self.assertEqual(result["verdict"], "changes")
        self.assertIn("GPT 工作器超时", teamwork.handoff_incident(failed, "review")["message"])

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
