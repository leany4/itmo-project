"""Run a writing or editorial pass through Google Antigravity or Gemini."""

import argparse
from base64 import b64encode
import getpass
import json
import mimetypes
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
BASE_PROMPT = Path(__file__).with_name("PROMPT.txt")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def interaction(opener, key, url=API_URL, body=None, timeout=50):
    headers = {
        "x-goog-api-key": key,
        "Content-Type": "application/json",
        "Api-Revision": "2026-05-20",
    }
    data = json.dumps(body).encode() if body is not None else None
    with opener.open(Request(url, data=data, headers=headers), timeout=timeout) as response:
        return json.load(response)


def output_text(result):
    return result.get("output_text") or "\n\n".join(
        block["text"]
        for step in result.get("steps", [])
        if step.get("type") == "model_output"
        for block in step.get("content", [])
        if block.get("type") == "text"
    )


def stream_model(opener, key, model, prompt, thinking, search):
    url = f"{MODELS_URL}/{quote(model, safe='')}:streamGenerateContent?alt=sse"
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    if thinking:
        payload["generationConfig"] = {"thinkingConfig": {"thinkingLevel": thinking}}
    if search:
        payload["tools"] = [{"googleSearch": {}}]
    headers = {"x-goog-api-key": key, "Content-Type": "application/json", "Accept": "text/event-stream"}
    request = Request(url, data=json.dumps(payload).encode(), headers=headers)

    parts, searches, finish_reason = [], set(), ""
    with opener.open(request, timeout=100) as response:
        for raw in response:
            if not raw.startswith(b"data:"):
                continue
            event = json.loads(raw[5:])
            if event.get("error"):
                raise ValueError(event["error"].get("message", "Ошибка потока Gemini."))
            for candidate in event.get("candidates", []):
                finish_reason = candidate.get("finishReason") or finish_reason
                for part in candidate.get("content", {}).get("parts", []):
                    if "text" in part and not part.get("thought"):
                        parts.append(part["text"])
                searches.update(candidate.get("groundingMetadata", {}).get("webSearchQueries", []))
    if finish_reason != "STOP":
        raise ValueError(f"Поток Gemini завершился со статусом {finish_reason or 'без статуса'}.")
    return "".join(parts), len(searches)


def reference_inputs(prompt, videos):
    """Attach YouTube links or small local videos to an Interactions request."""
    items = [{"type": "text", "text": prompt}]
    encoded_size = len(json.dumps(items).encode())
    for index, source in enumerate(videos, 1):
        parsed = urlsplit(source)
        if parsed.scheme == "https" and parsed.hostname in {"youtube.com", "www.youtube.com", "youtu.be"}:
            label = source
            video = {"type": "video", "uri": source}
        else:
            path = Path(source).expanduser()
            mime_type, _ = mimetypes.guess_type(path)
            if not mime_type or not mime_type.startswith("video/"):
                raise ValueError(f"Укажите MP4, видео другого поддерживаемого формата или ссылку YouTube: {source}")
            size = path.stat().st_size
            encoded_size += 4 * ((size + 2) // 3)
            if encoded_size >= 19_000_000:
                raise ValueError("Видео не помещаются в один запрос Gemini. Уменьшите размер файлов или передайте YouTube-ссылки.")
            label = path.name
            video = {"type": "video", "data": b64encode(path.read_bytes()).decode("ascii"), "mime_type": mime_type}
        items.extend([{"type": "text", "text": f"Референсное видео {index}: {label}"}, video])
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief", type=Path, help="Задание на поиск, варианты или редактуру")
    parser.add_argument("--brief-only", action="store_true", help="Передать бриф без базового промпта")
    parser.add_argument("--draft", type=Path, help="Сохранённый ответ предыдущего прохода")
    parser.add_argument("--output", type=Path, required=True, help="Новый Markdown-файл")
    parser.add_argument("--search", action="store_true", help="Подключить Google Search")
    parser.add_argument("--model", help="Модель Gemini для прямого запроса")
    parser.add_argument("--reference-video", action="append", default=[], metavar="MP4_ИЛИ_YOUTUBE",
                        help="Передать Gemini видео как референс. Можно указать несколько раз")
    parser.add_argument("--background", action="store_true", help="Ожидать ответ Gemini через опрос статуса")
    parser.add_argument("--thinking", choices=("low", "medium", "high", "xhigh"), help="Глубина рассуждения Gemini")
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("Укажите новый файл в существующей папке.")
    if (args.background or args.thinking) and not args.model:
        parser.error("--background и --thinking для прямого запроса требуют --model.")
    if args.brief_only and not args.brief:
        parser.error("--brief-only требует --brief.")
    if args.reference_video and not (args.model and args.background):
        parser.error("--reference-video требует --model и --background.")

    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and sys.stdin.isatty():
        key = getpass.getpass("Gemini API key (hidden): ").strip()
    if not key or not all("!" <= char <= "~" for char in key):
        parser.error("Укажите корректный GEMINI_API_KEY.")

    try:
        prompt = "" if args.brief_only else BASE_PROMPT.read_text(encoding="utf-8")
        if args.brief:
            prompt = "\n\n".join(filter(None, (prompt, args.brief.read_text(encoding="utf-8"))))
        if args.draft:
            draft = args.draft.read_text(encoding="utf-8")
            prompt += f"\n\n<результат_предыдущего_прохода>\n{draft}\n</результат_предыдущего_прохода>"

        opener = build_opener(NoRedirect())
        if args.model and not args.background:
            print(f"Запрос: {args.model}", file=sys.stderr, flush=True)
            raw_text, query_count = stream_model(opener, key, args.model, prompt, args.thinking, args.search)
            body = raw_text.strip().replace(key, "[redacted]")
            if not body:
                raise ValueError(f"{args.model} вернул пустой текст.")
            with args.output.open("x", encoding="utf-8") as response:
                response.write(body + "\n")
            if args.search:
                print(f"Запросов Google Search в ответе: {query_count}", file=sys.stderr)
            print(args.output.resolve())
            return 0

        payload = {"input": reference_inputs(prompt, args.reference_video) if args.reference_video else prompt}
        if args.model:
            payload.update(model=args.model, store=True, background=True)
            if args.thinking:
                payload["generation_config"] = {"thinking_level": args.thinking}
        else:
            payload.update(agent="antigravity-preview-09-2026", environment="remote", background=True)
        if args.search:
            payload["tools"] = [{"type": "google_search"}]
        provider = args.model or "Antigravity"
        print(f"Запрос: {provider}", file=sys.stderr, flush=True)
        result = interaction(opener, key, body=payload, timeout=170 if args.model else 50)
        print(f"{provider}: {result.get('status')}", file=sys.stderr, flush=True)
        if args.background and result.get("id"):
            print(f"Идентификатор запроса: {result['id']}", file=sys.stderr, flush=True)
        deadline = time.monotonic() + (900 if args.reference_video else 570)
        while result.get("status") in ("in_progress", "queued", "pending"):
            if time.monotonic() >= deadline:
                raise ValueError(f"Истекло время ожидания {provider}.")
            time.sleep(6)
            poll_url = f"{API_URL}/{quote(result['id'], safe='')}"
            try:
                result = interaction(opener, key, poll_url)
            except HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504):
                    raise
                error.close()
                time.sleep(6)

        if result.get("status") != "completed":
            raise ValueError(f"{provider}: {result.get('status')}. {result.get('error') or ''}")
        body = output_text(result).strip().replace(key, "[redacted]")
        if not body:
            raise ValueError(f"{provider} вернул пустой текст.")
        with args.output.open("x", encoding="utf-8") as response:
            response.write(body + "\n")
        search_steps = {step["type"] for step in result.get("steps", []) if "search" in step.get("type", "")}
        if args.search:
            print("Шаги поиска: " + (", ".join(sorted(search_steps)) or "не указаны в ответе"),
                  file=sys.stderr)
        print(args.output.resolve())
        return 0
    except HTTPError as error:
        with error:
            try:
                detail = json.load(error).get("error", {}).get("message", "")
            except (ValueError, AttributeError, OSError):
                detail = ""
        print(f"Google API HTTP {error.code}: {detail.replace(key, '[redacted]')}", file=sys.stderr)
    except (OSError, URLError, ValueError, KeyError) as error:
        print(str(error).replace(key, "[redacted]"), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
