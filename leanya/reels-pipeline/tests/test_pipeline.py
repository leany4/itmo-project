import copy
import json
import tempfile
import unittest
from pathlib import Path

import reels


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.packet = reels.load_packet(reels.BASE / "examples/pilot_packet.json")
        self.response = reels.read_json(reels.BASE / "examples/pilot_response.json")

    def fixture_run(self):
        run = self.root / "runs/test"
        reels.write_json(run / "packet.json", self.packet)
        return run

    def response_file(self, response):
        p = self.root / "response.json"
        reels.write_json(p, response)
        return p

    def test_pilot_is_complete_and_needs_human_review(self):
        report = reels.review_response(self.response, self.packet)
        self.assertEqual(len(self.response["ideas"]), 10)
        self.assertEqual(len(report["scripts"]), 3)
        for script in report["scripts"]:
            self.assertEqual(script["status"], "awaiting_editor")
            self.assertEqual(script["failures"], [])
            self.assertLessEqual(script["estimated_duration_sec"], 100)
            self.assertGreaterEqual(script["estimated_duration_sec"], 60)

    def test_revisions_idempotence_and_new_text_invalidates_approval(self):
        run = self.fixture_run()
        response_path = self.response_file(self.response)
        rev1 = reels.submit(run, response_path)
        reels.record_decision(run, "approve", "test editor", "test fixture only")
        self.assertEqual(reels.submit(run, response_path), rev1)
        changed = copy.deepcopy(self.response)
        changed["scripts"][0]["editorial_notes"].append("Новая правка.")
        rev2 = reels.submit(run, self.response_file(changed))
        self.assertNotEqual(rev1, rev2)
        self.assertTrue((rev1 / "decision.json").exists())
        self.assertFalse((rev2 / "decision.json").exists())
        self.assertEqual(reels.read_json(rev1 / "response.json"), self.response)

    def test_wrong_packet_is_rejected_without_partial_revision(self):
        run = self.fixture_run()
        self.response["packet_id"] = "other"
        with self.assertRaises(reels.PipelineError):
            reels.submit(run, self.response_file(self.response))
        self.assertFalse((run / "revisions").exists())

    def test_modified_packet_is_rejected(self):
        run = self.fixture_run()
        self.packet["topic"] = "modified"
        reels.write_json(run / "packet.json", self.packet)
        with self.assertRaises(reels.PipelineError):
            reels.submit(run, self.response_file(self.response))

    def test_unread_source_blocks_approval_but_keeps_draft(self):
        run = self.fixture_run()
        self.response["scripts"][0]["sources"][0]["checked_on"] = ""
        rev = reels.submit(run, self.response_file(self.response))
        self.assertTrue((rev / "scripts.md").exists())
        with self.assertRaises(reels.PipelineError):
            reels.record_decision(run, "approve", "test editor", "test fixture")
        reels.record_decision(run, "revise", "test editor", "Check primary source")

    def test_eight_word_copy_is_flagged(self):
        script = self.response["scripts"][0]
        script["scenes"][1]["voice"] += " " + " ".join(reels.words(self.packet["references"][0]["text"])[:12])
        report = reels.review_response(self.response, self.packet)
        self.assertTrue(any("Совпадение 8 слов" in f for f in report["scripts"][0]["failures"]))

    def test_invalid_claim_link_and_pause_are_rejected(self):
        for field, value in (("pause_sec", float("nan")), ("pause_sec", -1), ("voice", [])):
            response = copy.deepcopy(self.response)
            response["scripts"][0]["scenes"][0][field] = value
            with self.assertRaises(reels.PipelineError):
                reels.validate_response(response, self.packet)
        self.response["scripts"][0]["claims"][0]["source_ids"] = ["invented"]
        with self.assertRaises(reels.PipelineError):
            reels.validate_response(self.response, self.packet)

    def test_snapshot_survives_catalog_replacement(self):
        run = reels.demo_run(self.root, "example")
        reels.write_json(self.root / "catalog.json", {"entries": []})
        output = reels.export_run(run)
        self.assertIn("99%", output.read_text())
        with self.assertRaises(reels.PipelineError):
            reels.demo_run(self.root, "example")

    def test_index_excludes_bad_and_duplicate_references_and_reports_orphans(self):
        src = self.root / "source"
        text = " ".join("word" + str(i) for i in range(50))
        for name, mid, flags in (("1", "a", ["повторы"]), ("2", "a", []), ("3", "a", []), ("4", "b", [])):
            folder = src / "author" / name
            reels.write_json(folder / "meta.json", {"media_id": mid, "duration_sec": 30, "flags": flags, "language": "ru"})
            (folder / "transcript.txt").write_text(text)
            (folder / "video.mp4").write_bytes(b"fixture")
            (folder / "transcript.srt").write_text("fixture")
        (src / "author/orphan").mkdir()
        catalog = reels.index_library(src, self.root / "workspace")
        self.assertEqual(sum(e["eligible"] for e in catalog["entries"]), 1)
        self.assertEqual(catalog["entries"][1]["id"], "author/2")
        self.assertTrue(catalog["entries"][1]["eligible"])
        self.assertEqual(len(catalog["issues"]), 1)

    def test_selection_diversity_and_reliability(self):
        entries = []
        for i in range(12):
            entry = copy.deepcopy(self.packet["references"][0])
            entry.update(id=f"account{i//4}/{i}", account=f"account{i//4}", eligible=i != 0)
            entries.append(entry)
        picked = reels.select_references({"entries": entries}, "ML-модель", self.packet["config"])
        self.assertEqual(len(picked), 6)
        self.assertNotIn("account0/0", {e["id"] for e in picked})
        for account in {e["account"] for e in picked}:
            self.assertLessEqual(sum(e["account"] == account for e in picked), 2)

    def test_run_path_traversal_is_rejected(self):
        for name in ("../escape", "/tmp/escape", "", "test/name"):
            with self.assertRaises(reels.PipelineError):
                reels.slug(name)

    def test_manual_reference_selection(self):
        reels.write_json(self.root / "catalog.json", {"entries": self.packet["references"], "fingerprint": "fixture"})
        ref = self.packet["references"][0]["id"]
        run = reels.prepare_run(self.root, "manual", "Тема", self.packet["config"], [ref])
        self.assertEqual([e["id"] for e in reels.load_packet(run / "packet.json")["references"]], [ref])


if __name__ == "__main__":
    unittest.main()
