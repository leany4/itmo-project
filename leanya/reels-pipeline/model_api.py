"""Configurable JSON chat-completions transport. No SDK dependency."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ChatAPI:
    def __init__(self):
        self.url = os.getenv("REELS_API_URL", "").strip()
        self.model = os.getenv("REELS_API_MODEL", "").strip()
        self.key = os.getenv("REELS_API_KEY", "").strip()
        self.json_mode = os.getenv("REELS_API_JSON_MODE", "1") == "1"
        self.timeout = float(os.getenv("REELS_API_TIMEOUT", "120"))
        parsed = urlsplit(self.url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if not parsed.hostname or parsed.scheme not in {"http", "https"} or (parsed.scheme == "http" and not local):
            raise ModelError("Задайте полный REELS_API_URL. HTTP разрешён только для локального сервера.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError("REELS_API_URL должен быть без учётных данных, параметров и фрагмента.")
        if not self.model or not 0 < self.timeout <= 600:
            raise ModelError("Задайте REELS_API_MODEL и таймаут от 0 до 600 секунд.")
        self.identity = [self.url, self.model, self.json_mode]
        self.opener = build_opener(NoRedirect())

    def request(self, instructions, data):
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
            ],
            "stream": False,
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        request = Request(self.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        for attempt in range(3):
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    raw = response.read(4 * 1024 * 1024 + 1)
                break
            except HTTPError as exc:
                code = exc.code
                exc.close()
                if code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                    raise ModelError(f"API вернул HTTP {code}. Проверьте endpoint, модель, ключ и JSON mode.") from None
            except (URLError, TimeoutError):
                if attempt == 2:
                    raise ModelError("Не удалось получить ответ API. Проверьте соединение и таймаут.") from None
            time.sleep(2 ** attempt)
        if len(raw) > 4 * 1024 * 1024:
            raise ModelError("Ответ API превышает 4 МиБ.")
        try:
            choice = json.loads(raw)["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ModelError("Модель обрезала ответ. Уменьшите число сценариев или выберите модель с большим лимитом.")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
            return content
        except (AttributeError, KeyError, IndexError, TypeError, UnicodeError, json.JSONDecodeError):
            raise ModelError("Ответ API не соответствует формату choices[0].message.content.") from None
