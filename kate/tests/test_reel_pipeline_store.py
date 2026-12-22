"""Behavior checks for dependencies and preservation of editable script artifacts."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/reel-pipeline/scripts/run_store.py"
spec = importlib.util.spec_from_file_location("run_store", SCRIPT)
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="reel-store-test-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        brief = root / "source.md"
        brief.write_text("Audience: junior; mechanism; no invented metrics", encoding="utf-8")
        self.run = store.Run.init(root / "run", brief)

    def put(self, stage, text=None):
        text = text or {"topics": "## T1\nOne\n## T2\nTwo",
                        "story": "## S1\nSituation\n## S2\nDiscovery"}.get(stage, f"Text for {stage}")
        self.run.file(stage).write_text(text, encoding="utf-8")
        self.run.record(stage, "codex", "Test artifact, not a generated reel")

    def complete(self):
        for stage in store.STAGES:
            self.put(stage)
            if stage in ("topics", "story"):
                self.run.choose(stage, "T1" if stage == "topics" else "S1", "codex", "Test choice")

    def test_inputs_and_actual_option_required(self):
        self.run.file("facts").write_text("F1", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.run.record("facts", "codex", "Too early")
        self.put("topics")
        with self.assertRaises(ValueError):
            self.run.record("facts", "codex", "No selection")
        with self.assertRaises(ValueError):
            self.run.choose("topics", "T8", "codex", "Absent option")
        self.run.choose("topics", "T1", "human", "Test human decision")
        self.run.record("facts", "codex", "Valid selection")

    def test_manual_fact_edit_preserved_and_blocks_final(self):
        self.complete()
        old = self.run.metadata("facts")["archive"]
        original = (self.run.path / old).read_bytes()
        self.run.approve("Synthetic approval only in test")
        self.run.file("facts").write_text("F1 corrected by test", encoding="utf-8")
        self.assertEqual(self.run.status()["unobserved_edits"], ["facts"])
        self.run.sync()
        self.assertEqual(self.run.metadata("facts")["status"], "edited")
        self.assertEqual(self.run.metadata("plain")["status"], "stale")
        self.assertEqual(self.run.state["approval"], "pending")
        self.assertEqual((self.run.path / old).read_bytes(), original)
        self.assertEqual(self.run.metadata("facts")["actor"], "external")
        self.assertNotIn("story", self.run.state["choices"])
        with self.assertRaises(ValueError):
            self.run.record("final", "codex", "Stale inputs")
        self.run.record("facts", "human", "Accepted test correction")
        self.assertEqual(self.run.metadata("facts")["status"], "current")
        self.assertEqual(self.run.metadata("explanation")["status"], "stale")

    def test_local_final_edit_leaves_earlier_stages_current(self):
        self.complete()
        self.run.file("final").write_text("Local new ending", encoding="utf-8")
        self.run.sync()
        self.assertTrue(all(self.run.metadata(s)["status"] == "current" for s in store.STAGES[:-1]))
        self.run.record("final", "human", "Accepted local ending")
        self.assertEqual(self.run.metadata("final")["revision"], 3)
        self.assertEqual(self.run.state["approval"], "pending")

    def test_choice_change_invalidates_descendants_and_preserves_text(self):
        self.complete()
        before = self.run.file("plain").read_bytes()
        self.run.choose("story", "S2", "human", "New test direction")
        self.assertEqual(self.run.metadata("plain")["status"], "stale")
        self.assertEqual(self.run.metadata("explanation")["status"], "current")
        self.assertEqual(self.run.file("plain").read_bytes(), before)

    def test_brief_edit_requires_acceptance_and_rebuild(self):
        self.complete()
        self.run.file("brief").write_text("Different audience", encoding="utf-8")
        self.run.sync()
        with self.assertRaises(ValueError):
            self.run.record("topics", "codex", "Brief not read")
        self.run.accept_brief("Read new audience in test")
        self.assertTrue(all(self.run.metadata(s)["status"] == "stale" for s in store.STAGES))
        self.assertEqual(self.run.state["choices"], {})

    def test_deleted_artifact_keeps_history_and_is_not_current(self):
        self.complete()
        archive = self.run.path / self.run.metadata("plain")["archive"]
        self.run.file("plain").unlink()
        self.run.sync()
        self.assertTrue(archive.is_file())
        self.assertEqual(self.run.metadata("plain")["status"], "missing")
        self.assertEqual(self.run.metadata("humor")["status"], "stale")

    def test_snapshot_and_refusal_to_overwrite_run(self):
        root = self.run.path
        self.assertTrue((root / "inputs/skill/SKILL.md").is_file())
        self.assertTrue((root / "inputs/skill-manifest.json").is_file())
        with self.assertRaises(ValueError):
            store.Run.init(root, root / "brief.md")

    def test_auto_mode_cli_does_not_invent_choices_or_approval(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "mode", str(self.run.path), "auto"],
                                capture_output=True, text=True, check=True)
        status = json.loads(result.stdout)
        self.assertEqual(status["mode"], "auto")
        self.assertEqual(status["choices"], {})
        self.run = store.Run(self.run.path)
        self.complete()
        self.assertEqual(self.run.state["approval"], "pending")
        self.assertTrue(all(c["actor"] == "codex" for c in self.run.state["choices"].values()))

    def test_pinned_package_manifest_matches_snapshot(self):
        root = self.run.path / "inputs"
        manifest = json.loads((root / "skill-manifest.json").read_text(encoding="utf-8"))
        self.assertIn("references/patterns.md", manifest)
        self.assertIn("scripts/run_store.py", manifest)
        self.assertTrue(all(store.digest(root / "skill" / p) == sha for p, sha in manifest.items()))


if __name__ == "__main__":
    unittest.main()
