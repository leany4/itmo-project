"""Collect the author's references and prepare a handoff, without guessing slang."""
import json
from datetime import datetime, timezone

KINDS = ("phrase", "situation", "link", "delivery", "avoid")

INSTRUCTION = """# Юмор автора

Этот этап заменяет самостоятельное придумывание шуток моделью.
Прочитай author-humor.json как авторский материал и ограничения. Это дополнение к брифу,
а не изменение сохранённых сценарных ревизий. Свежесть мема не определяется датой добавления.

Автор может просто накидать слова, ситуацию, ссылку, реплику, интонацию или сказать, что не нравится.
Не требуй от него готовой шутки или заполнения анкеты. Контекст уточняй только там, где иначе
придётся угадывать смысл, адресата или интонацию. «Альтушка», «бебра», «W завоз» сами по себе
не задают, где и как это смешно. Не составляй из них случайный салат и не объявляй их трендами.

1. Сначала понятная история без авторских шуток. Существующие AI-геги не считать одобренными.
2. Покажи автору 2–3 места входа: короткий фрагмент до/после, какое отношение/реакцию там можно
   выразить, сколько времени есть. Если шутка становится основой всей истории, разрешено
   перестроить сценарий вокруг неё, а не только вставить фразу.
3. Возьми сырой материал автора. Для понятного предложи два размещения или две подводки.
   Сохраняй его словарь, короткость и интонацию. Не переводить сленг в канцелярит и не объяснять
   шутку внутри речи. Варианты — предложения для автора, а не принятое редакторское решение.
4. Непонятный контекст вынеси в один конкретный вопрос автору. До ответа не сочиняй применение.
   Ссылки не считаются просмотренными автоматически. Если их содержимое недоступно, так и скажи.
5. Сохрани humor-placement.json: input_id, status (proposed/needs_context/not_used),
   question_or_reason, варианты {script_id, scene_index, lead_in, exact_author_line, follow_up}.
   Не заставляй использовать все вбросы. avoid — ограничение, не материал для шутки.
6. После выбора автором встроить его вариант в новую ревизию; проверить только связность,
   точность объяснения, тайминг и постановку. Финальное «смешно/кринж/оставить» решает автор.

Без материала/ответа автора: memes=[], no_meme_reason с указанием ожидания, места входа
остаются только в рабочей карточке. Метки [ПРИКОЛ АВТОРА] не попадут в текст для записи.
Не заявляй, что автор одобрил шутку или что модель проверила её актуальность в ленте.
"""


def collect(run, packet_id, read_json, write_json, require, *, text=None,
            kind="phrase", context="", script_id="", scripts=None, item_id=None):
    path = run / "author-humor.json"
    bank = read_json(path) if path.exists() else {"packet_id": packet_id, "items": []}
    require(bank.get("packet_id") == packet_id, "Банк юмора относится к другому пакету.")
    require(kind in KINDS, "Неизвестный вид авторского материала.")
    if script_id and scripts:
        require(script_id in {s["id"] for s in scripts}, "Не найден сценарий для авторского материала.")
    if item_id:
        item = next((i for i in bank["items"] if i["id"] == item_id), None)
        require(item is not None and bool(context.strip()) and text is None and not script_id,
                "Для --item укажите существующий id и новый --context.")
        item["context"] = context
    elif text is not None:
        require(bool(text.strip()), "Авторский материал не должен быть пустым.")
        bank["items"].append({"id": f"h{len(bank['items'])+1:03}", "kind": kind,
                              "text": text, "context": context, "script_id": script_id,
                              "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              "status": "unplaced"})
    write_json(path, bank)
    lines = [INSTRUCTION, "\n## Что прислал автор\n"]
    if not bank["items"]:
        lines.append("Пока пусто. Можно прислать в чат любую фразу/ситуацию/ссылку, без формата.\n")
    for item in bank["items"]:
        lines += [f"### {item['id']} · {item['kind']} · {item['script_id'] or 'без привязки'}\n",
                  "Сырой материал (дословно):\n", json.dumps(item["text"], ensure_ascii=False),
                  "\nКонтекст автора: " + (item["context"] or "Не задан. Смысл и интонацию не угадывать.") + "\n"]
    lines += ["\n## Места для обсуждения\n",
              "Фрагменты ниже извлечены из текущего черновика. Это навигация, не одобрение прежних шуток. Выбор места и подводки делается при редактуре.\n"]
    for script in scripts or []:
        lines += [f"### {script['id']} — {script['title']}\n"]
        count = len(script["scenes"])
        for i in sorted({1, max(1, count//2), count}):
            lines += [f"**Сцена {i}:** {script['scenes'][i-1]['voice']}\n",
                      "Автор может предложить реплику, ситуацию, реакцию, подачу или оставить без шутки.\n"]
    output = run / "AUTHOR_HUMOR.md"
    output.write_text("\n".join(lines), encoding="utf-8")
    return output
