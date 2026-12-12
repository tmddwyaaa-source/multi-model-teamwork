"""Run in a fresh process with python tests/test_dsh.py. No models or network."""
from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "dsh/scripts"), str(root / "codex/tests")]
import teamwork, gemini_director, gemini_review
import test_teamwork

if __name__ == "__main__":
    for module in (teamwork, gemini_director, gemini_review):
        if Path(module.__file__).resolve().parent != root / "dsh/scripts":
            raise RuntimeError("Expected DSH implementation")
    suite = unittest.TestSuite(test_teamwork.TeamworkGateTest("test_" + name) for name in (
        "experience_needs_its_own_current_trace",
        "visual_prompt_has_motion_once",
        "old_candidate_cannot_be_closed_after_a_change",
    ))
    sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
