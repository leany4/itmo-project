"""Place sourced memes in a Reels pipeline revision and export a shooting copy."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse


def require_unique_memes(reels, response):
    owners = {}
    for script in response["scripts"]:
        inserts = script.get("memes", []) + script.get("author_humor", [])
        for insert in inserts:
            meme_id = insert.get("web_meme_id") or insert.get("author_input_id") or insert.get("input_id")
            family = insert.get("web_meme_family")
            text = insert.get("text") or insert.get("exact_line") or ""
            signature = " ".join(reels.words(text.replace("-", " ")))
            for kind, value in (("id", meme_id), ("family", family), ("text", signature)):
                if not value:
                    continue
                key = (kind, value.strip().casefold())
                previous = owners.setdefault(key, script["id"])
                reels.require(previous == script["id"],
                              f"Мем «{text or meme_id or family}» повторяется в {previous} и {script['id']}.")


def apply_placements(reels, response, catalog, plan, words_per_minute):
    reels.require(isinstance(catalog, dict) and isinstance(catalog.get("items"), list),
                  "В каталоге нужен список items.")
    reels.require(isinstance(plan.get("placements"), list) and plan["placements"],
                  "Укажите хотя бы одну вставку в placements.")
    sources = {}
    for item in catalog["items"]:
        reels.require(isinstance(item, dict) and reels.valid_text(item.get("id")),
                      "У мема должен быть id.")
        reels.require(item["id"] not in sources, f"Мем {item['id']} указан дважды.")
        sources[item["id"]] = item

    scripts = {script["id"]: script for script in response["scripts"]}
    if response.get("shooting_format") == "continuous":
        reels.require(all(reels.valid_text(script.get("screen_demo")) for script in scripts.values()),
                      "В компактной версии у каждого сценария нужен screen_demo.")
    for placement in plan["placements"]:
        reels.require(isinstance(placement, dict), "Вставка должна быть объектом.")
        meme_id, script_id = placement.get("meme_id"), placement.get("script_id")
        reels.require(reels.valid_text(meme_id) and meme_id in sources, "Неизвестный meme_id.")
        reels.require(reels.valid_text(script_id) and script_id in scripts, "Неизвестный script_id.")
        item, script = sources[meme_id], scripts[script_id]
        reels.require(item.get("status") in ("trial", "accepted"),
                      f"Мем {meme_id} отклонён или ещё не отобран для пробы.")
        reels.require(reels.valid_text(item.get("text")), f"Мем {meme_id} без реплики или названия.")
        reels.require("family" not in item or reels.valid_text(item["family"]),
                      f"Мем {meme_id}: family должен быть непустой строкой.")
        scene_index, anchor = placement.get("scene_index"), placement.get("anchor")
        reels.require(type(scene_index) is int and 1 <= scene_index <= len(script["scenes"]),
                      f"{script_id}: неверная сцена вставки {meme_id}.")
        scene = script["scenes"][scene_index - 1]
        voice = scene["voice"]
        reels.require(reels.valid_text(anchor) and voice.count(anchor) == 1,
                      f"{script_id}: фраза для вставки {meme_id} должна встретиться в сцене ровно один раз.")
        timing, duration = placement.get("timing"), placement.get("duration_sec")
        embedded = placement.get("embedded", False)
        reels.require(type(embedded) is bool and (not embedded or timing == "overlay"),
                      f"{script_id}: мем внутри примера идёт вместе со сценой.")
        reels.require(timing in ("overlay", "insert") and type(duration) in (int, float) and 0 < duration <= 5,
                      f"{script_id}: укажите наложение или отдельную вставку длительностью до 5 секунд.")
        if timing == "insert":
            reels.require(voice.rstrip().endswith(anchor),
                          f"{script_id}: поставьте отдельную вставку {meme_id} после последней фразы сцены.")
        else:
            remaining_words = len(reels.words(voice[voice.index(anchor):]))
            available = remaining_words * 60 / words_per_minute + scene["pause_sec"]
            reels.require(duration <= available, f"{script_id}: вставка {meme_id} выходит за конец сцены.")
        prior = script.get("memes", []) + script.get("author_humor", [])
        reels.require(all(m["scene_index"] != scene_index for m in prior),
                      f"{script_id}: в сцене {scene_index} уже есть вставка.")
        reels.require(all(m.get("web_meme_id") != meme_id for m in prior),
                      f"{script_id}: мем {meme_id} уже использован.")

        links = item.get("sources")
        reels.require(isinstance(links, list) and links, f"Мем {meme_id} без ссылки.")
        source_ids = []
        for number, link in enumerate(links, 1):
            reels.require(isinstance(link, dict) and reels.valid_text(link.get("url")),
                          f"Мем {meme_id} без ссылки.")
            parsed = urlparse(link["url"])
            reels.require(parsed.scheme in ("http", "https") and parsed.hostname,
                          f"Мем {meme_id}: нужен адрес HTTP или HTTPS.")
            source_id = f"web-{meme_id}-{number}"
            reels.require(not any(s["id"] == source_id for s in script["sources"]),
                          f"{script_id}: источник {source_id} уже указан.")
            script["sources"].append({**link, "id": source_id})
            source_ids.append(source_id)
        fields = ("scene_index", "anchor", "role", "visual", "why_here", "timing",
                  "duration_sec", "fallback", "asset_status")
        meme = {
            **{field: placement.get(field) for field in fields},
            "text": item["text"],
            "web_meme_id": meme_id,
            "web_meme_status": item["status"],
            "source_ids": source_ids,
        }
        if "family" in item:
            meme["web_meme_family"] = item["family"]
        if embedded:
            meme["embedded"] = True
        script.setdefault("memes", []).append(meme)
        script["no_meme_reason"] = ""
    require_unique_memes(reels, response)
    return response


def shooting_copy(reels, revision):
    response = reels.read_json(revision / "response.json")
    review = reels.read_json(revision / "review.json")
    continuous = response.get("shooting_format") == "continuous"
    intro = ("Время расчётное. Ссылки на мемы под текстом." if continuous else
             "Текст для записи и монтаж по сценам. Время расчётное. Номера мемов пригодятся для аппрува.")
    lines = ["# Сценарии с мемами", "", intro, ""]
    for number, (script, report) in enumerate(zip(response["scripts"], review["scripts"]), 1):
        lines += [f"## {number:02}. {script['title']} · ≈{report['estimated_duration_sec']} с", ""]
        sources = {source["id"]: source for source in script["sources"]}
        if continuous:
            scenes = script["scenes"]
            context = script.get("reader_context")
            if reels.valid_text(context):
                lines += [f"*{context}*", ""]
            lines += [" ".join(scene["voice"] for scene in scenes), "",
                      f"*На экране — {script['screen_demo']}.*", ""]
        for scene, timing in zip(script["scenes"], report["timeline"]):
            if not continuous:
                lines += [f"**{timing['start_sec']:g}–{timing['end_sec']:g} с** · {scene['voice']}", "",
                          f"*Кадр. {scene['visual']} На экране — {scene['on_screen']}.*", ""]
            for meme in script.get("memes", []):
                if meme["scene_index"] != timing["scene"] or "web_meme_id" not in meme:
                    continue
                label = "на пробу" if meme["web_meme_status"] == "trial" else "принят"
                links = [f"[{sources[s]['title']}]({sources[s]['url']})" for s in meme["source_ids"]]
                if meme.get("embedded"):
                    lines += [f"*Мем в примере · {meme['web_meme_id']} · {label}.* {' · '.join(links)}", ""]
                    continue
                when = "после" if meme["timing"] == "insert" else "на фразе"
                lines += [f"**{meme['web_meme_id']} · {label} · {meme['duration_sec']:g} с** {when} «{meme['anchor']}»  ",
                          f"{meme['visual']} {' · '.join(links)}", ""]
        if not continuous:
            refs = " · ".join(f"`{reference}`" for reference in script["reference_ids"])
            lines += [f"Референсы · {refs}", ""]
    output = revision / "shooting-copy.md"
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline-dir", type=Path, default=Path(__file__).resolve().parents[1] / "reels-pipeline")
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--run", required=True, help="Имя запуска с сохранённым черновиком")
    parser.add_argument("--catalog", type=Path, help="По умолчанию web-memes.json в папке запуска")
    parser.add_argument("--plan", type=Path, help="По умолчанию web-placements.json в папке запуска")
    args = parser.parse_args()

    pipeline_dir = args.pipeline_dir.expanduser().resolve()
    if not (pipeline_dir / "reels.py").is_file():
        parser.error(f"В {pipeline_dir} не найден reels.py. Укажите --pipeline-dir.")
    sys.path.insert(0, str(pipeline_dir))
    import reels

    try:
        run = args.workspace.expanduser().resolve() / "runs" / reels.slug(args.run)
        packet = reels.load_packet(run / "packet.json")
        reels.require(packet.get("version", 1) >= 2, "Для вставок нужен запуск версии 2.")
        plan = reels.read_json(args.plan or run / "web-placements.json")
        catalog = reels.read_json(args.catalog or run / "web-memes.json")
        reels.require(isinstance(plan, dict), "План вставок должен быть объектом.")
        revisions = {revision.name: revision for revision in reels.revision_dirs(run)}
        base = plan.get("base_revision")
        reels.require(reels.valid_text(base) and base in revisions, "Не найдена базовая ревизия плана.")
        response = apply_placements(reels, reels.read_json(revisions[base] / "response.json"),
                                    catalog, plan, packet["config"]["words_per_minute"])
        report = reels.review_response(response, packet)
        failures = [f"{s['id']}: {issue}" for s in report["scripts"] for issue in s["failures"]]
        reels.require(not failures, "Исправьте ошибки ревью:\n" + "\n".join(failures))
        latest = reels.current_revision(run)
        if reels.digest(reels.read_json(latest / "response.json")) == reels.digest(response):
            print(shooting_copy(reels, latest))
            return 0
        reels.require(latest.name == base, "Черновик изменился. Обновите base_revision и проверьте якоря.")
        with TemporaryDirectory() as staging:
            path = Path(staging) / "response.json"
            reels.write_json(path, response)
            revision = reels.submit(run, path)
        print(shooting_copy(reels, revision))
        return 0
    except (reels.PipelineError, OSError, ValueError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
