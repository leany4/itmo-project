import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import reels
from model_api import ChatAPI, ModelError


class FakeHTTP:
    def __init__(self, replies, fail_stage=None):
        self.replies = replies
        self.requests = []
        self.fail_stage = fail_stage

    def open(self, request, timeout):
        payload = json.loads(request.data)
        self.requests.append((request, payload))
        instruction = payload["messages"][0]["content"]
        stage = next(prefix for prefix in self.replies if prefix in instruction)
        if stage == self.fail_stage:
            raise ModelError("fixture interruption")
        value = self.replies[stage]
        if stage == "Создай idea_count" and sum("Создай idea_count" in p["messages"][0]["content"] for _, p in self.requests) == 1:
            value = {}
        raw = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]}
        return io.BytesIO(json.dumps(raw).encode())


class AutomationTests(unittest.TestCase):
    def test_cli_recovers_and_applies_only_the_selected_exact_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "runs/test"
            packet = reels.load_packet(reels.BASE / "examples/workshop_v2_packet.json")
            reels.write_json(run / "packet.json", packet)
            draft = reels.read_json(reels.BASE / "examples/workshop_v2_passes/draft.json")
            for script in draft["scripts"]:
                script["memes"] = []
                script["no_meme_reason"] = "Ждём авторскую реплику."
                for source in script["sources"]:
                    source["checked_on"] = ""
            final = copy.deepcopy(draft)
            final["scripts"][0]["development"]["changes"].append("Внесена проверочная правка.")
            ideas = {"ideas": draft["ideas"], "directions": [
                {"idea_id": s["idea_id"], "options": s["development"]["directions"], "chosen": 1,
                 "reason": "Причина выбора.", "mode": s["origin"]["mode"], "reference_ids": s["reference_ids"]}
                for s in draft["scripts"]
            ]}
            script = next(s for s in final["scripts"] if s["id"] == "speed")
            scene = script["scenes"][-1]
            plan = {"items": [
                {"input_id": "h001", "status": "proposed", "reason": "Ирония после результата.",
                 "options": [{"script_id": "speed", "scene_index": len(script["scenes"]),
                              "anchor": scene["voice"].strip(), "channel": "voice", "why_here": "Закрывает контраст."}]},
                {"input_id": "h002", "status": "needs_context", "reason": "Как это произносишь?", "options": []},
            ]}
            fake = FakeHTTP({
                "Создай idea_count": ideas,
                "Напиши полный ответ": draft,
                "Для каждого сценария": {"notes": [{"script_id": s["id"], "keep": "Конфликт.", "fix": "Переход."} for s in draft["scripts"]]},
                "Верни весь сценарный": final,
                "Предложи места": plan,
            }, fail_stage="Для каждого сценария")

            def cli(*args):
                return reels.main(["--workspace", tmp, *args, "--run", "test"])

            env = {"REELS_API_URL": "https://example.test/v1/chat/completions",
                   "REELS_API_MODEL": "fixture-model", "REELS_API_KEY": "test-token"}
            with patch.dict("os.environ", env), patch("model_api.build_opener", return_value=fake), redirect_stdout(io.StringIO()):
                self.assertEqual(cli("generate", "--backend", "api"), 2)
                self.assertEqual(len(reels.revision_dirs(run)), 1)
                fake.fail_stage = None
                self.assertEqual(cli("generate", "--backend", "api"), 0)
                self.assertEqual(len(reels.revision_dirs(run)), 2)
                self.assertEqual(sum("Напиши полный ответ" in p["messages"][0]["content"] for _, p in fake.requests), 1)
                self.assertEqual(cli("humor", "--text", "W завоз", "--context", "Ироничная реакция"), 0)
                self.assertEqual(cli("humor", "--text", "бебра"), 0)
                self.assertEqual(cli("humor-plan"), 0)
                self.assertEqual(cli("humor-apply", "--pick", "h002.1"), 2)
                self.assertEqual(cli("humor-apply", "--pick", "h001.1"), 0)
                revision = reels.current_revision(run)
                response = reels.read_json(revision / "response.json")
                self.assertIn("W завоз.", response["scripts"][0]["scenes"][-1]["voice"])
                self.assertEqual(response["scripts"][0]["claims"], script["claims"])
                self.assertIn("W завоз", (revision / "scripts.md").read_text())
                self.assertEqual(cli("humor-apply", "--pick", "h001.1"), 2)
                before = len(fake.requests)
                self.assertEqual(cli("generate", "--backend", "api"), 0)
                self.assertEqual(len(fake.requests), before)
                self.assertEqual(reels.current_revision(run), revision)
                request, payload = fake.requests[0]
                self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
                self.assertEqual(payload["model"], "fixture-model")
                self.assertEqual(payload["response_format"], {"type": "json_object"})
                for path in (run / "api").glob("*.json"):
                    self.assertNotIn("test-token", path.read_text())

    def test_nonlocal_plain_http_is_rejected(self):
        with patch.dict("os.environ", {"REELS_API_URL": "http://example.test/complete", "REELS_API_MODEL": "test"}):
            with self.assertRaises(ModelError):
                ChatAPI()


if __name__ == "__main__":
    unittest.main()
