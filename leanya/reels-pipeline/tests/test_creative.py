import copy
import tempfile
import unittest
from pathlib import Path

import creative
import reels


class CreativeTests(unittest.TestCase):
    def setUp(self):
        self.packet = reels.load_packet(reels.BASE / "examples/workshop_v2_packet.json")
        self.response = reels.read_json(reels.BASE / "examples/workshop_v2_response.json")

    def test_examples_have_grounded_adaptation_and_compilation(self):
        report = reels.review_response(self.response, self.packet)
        self.assertEqual([s["origin"]["mode"] for s in self.response["scripts"]], ["adapt", "compile", "compile"])
        for s in report["scripts"]:
            self.assertEqual(s["status"], "awaiting_editor")
            self.assertEqual(s["failures"], [])

    def test_meme_anchor_must_survive_rewrite(self):
        self.response["scripts"][0]["memes"][0]["anchor"] = "Этой фразы в финале уже нет"
        with self.assertRaisesRegex(reels.PipelineError, "anchor"):
            reels.validate_response(self.response, self.packet)

    def test_overlay_does_not_extend_time_but_insert_does(self):
        s = copy.deepcopy(self.response["scripts"][0])
        original, _ = reels.script_timing(s, 145)
        m = s["memes"][0]
        self.assertEqual(m["timing"], "insert")
        m["timing"] = "overlay"
        changed, _ = reels.script_timing(s, 145)
        self.assertAlmostEqual(original - changed, m["duration_sec"], places=1)

    def test_compilation_cannot_claim_one_source(self):
        s = self.response["scripts"][1]
        s["reference_ids"] = s["reference_ids"][:1]
        s["origin"]["contributions"] = s["origin"]["contributions"][:1]
        with self.assertRaisesRegex(reels.PipelineError, "минимум двух"):
            reels.validate_response(self.response, self.packet)

    def test_requested_mode_is_enforced(self):
        self.packet["mode"] = "original"
        with self.assertRaisesRegex(reels.PipelineError, "не соответствует"):
            reels.validate_response(self.response, self.packet)
        for s in self.response["scripts"]:
            s["origin"]["mode"] = "original"
        reels.validate_response(self.response, self.packet)

    def test_zero_memes_is_allowed_with_reason(self):
        s = self.response["scripts"][0]
        s["memes"] = []
        with self.assertRaisesRegex(reels.PipelineError, "отсутствие"):
            reels.validate_response(self.response, self.packet)
        s["no_meme_reason"] = "В этой версии пауза для схемы важнее шутки."
        reels.validate_response(self.response, self.packet)

    def test_budget_and_future_asset_status_are_explicit(self):
        self.packet["config"]["memes_max_per_script"] = 0
        with self.assertRaisesRegex(reels.PipelineError, "лимит"):
            reels.validate_response(self.response, self.packet)
        self.packet["config"]["memes_max_per_script"] = 2
        self.response["scripts"][0]["memes"][0]["asset_status"] = "downloaded"
        with self.assertRaisesRegex(reels.PipelineError, "ассет"):
            reels.validate_response(self.response, self.packet)

    def test_demo_preserves_draft_critique_and_final(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = reels.demo_run(Path(tmp), "v2", "workshop-v2")
            self.assertEqual(len(reels.revision_dirs(run)), 2)
            self.assertTrue((run / "passes/critique.md").exists())
            self.assertTrue((run / "passes/06_rewrite.md").exists())
            exported = (reels.current_revision(run) / "scripts.md").read_text()
            self.assertIn("Мемы и монтаж", exported)
            self.assertIn("Из чего собран сценарий", exported)
            self.assertIn("Ожидает редакторского решения", exported)

    def test_discovery_includes_unreliable_visual_references(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = copy.deepcopy(self.packet["references"][0])
            entry.update(eligible=False, exclusion_reasons=["мало речи"])
            output = creative.discover({"source": tmp, "entries": [entry]}, Path(tmp))
            self.assertIn(entry["id"], output.read_text())
            self.assertIn("нет — мало речи", output.read_text())


if __name__ == "__main__":
    unittest.main()
