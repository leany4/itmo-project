"""Find candidate meme assets in local catalogs or through Brave Image Search."""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


RUNS_DIR = Path(__file__).resolve().parent / "runs"
DEFAULT_CATALOGS = [
    RUNS_DIR / "creator-pilot/web-memes.json",
    RUNS_DIR / "mirror-humor-context/web-memes.json",
]
BRAVE_ENDPOINT = "https://api.search.brave.com/res/v1/images/search"


def http_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("https", "http") and parsed.hostname:
            return value
    except ValueError:
        pass
    return None


def terms(value):
    return set(re.findall(r"[^\W_]+", value.casefold().replace("ё", "е")))


def search_local(query, limit, catalogs):
    query_terms = terms(query)
    matches = []
    for catalog in catalogs:
        items = json.loads(catalog.read_text(encoding="utf-8"))["items"]
        for item in items:
            if item.get("status") not in ("trial", "accepted", "candidate"):
                continue
            sources = item.get("sources", [])
            title = item["text"]
            metadata = " ".join(
                f"{source.get('title', '')} {source.get('evidence', '')}" for source in sources
            )
            score = 2 * len(query_terms & terms(title)) + len(query_terms & terms(metadata))
            if score:
                matches.append((score, {
                    "provider": "local",
                    "id": item["id"],
                    "title": title,
                    "status": item["status"],
                    "sources": sources,
                }))
    matches.sort(key=lambda match: match[0], reverse=True)
    return [item for _, item in matches[:limit]]


def search_brave(query, limit, language, api_key):
    params = urlencode({
        "q": query,
        "count": limit,
        "country": "ALL",
        "search_lang": language,
        "spellcheck": "false",
    })
    request = Request(f"{BRAVE_ENDPOINT}?{params}", headers={
        "Accept": "application/json",
        "X-Subscription-Token": api_key,
    })
    with urlopen(request, timeout=15) as response:
        payload = json.load(response)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        raise ValueError("Brave вернул ответ без списка results.")

    candidates = []
    seen = set()
    for result in results:
        if not isinstance(result, dict):
            continue
        page = http_url(result.get("url"))
        asset = http_url((result.get("properties") or {}).get("url"))
        thumbnail = http_url((result.get("thumbnail") or {}).get("src"))
        identity = asset or thumbnail or page
        if not identity or identity in seen:
            continue
        seen.add(identity)
        candidates.append({
            "provider": "brave",
            "status": "candidate",
            "title": result.get("title") or "",
            "source_url": page,
            "asset_url": asset,
            "preview_url": thumbnail,
        })
    return candidates[:limit]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help="Фраза мема или описание действия в кадре.")
    parser.add_argument("--provider", choices=("local", "brave"), default="local")
    parser.add_argument("--catalog", type=Path, action="append", help="Локальный web-memes.json. Можно повторить.")
    parser.add_argument("--language", choices=("ru", "en"), default="ru", help="Язык индекса Brave.")
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    query = args.query.strip()
    if not query or len(query) > 400 or len(query.split()) > 50:
        parser.error("Нужен запрос до 400 символов и 50 слов.")
    if not 1 <= args.limit <= 200:
        parser.error("--limit должен быть от 1 до 200.")
    if args.catalog and args.provider != "local":
        parser.error("--catalog используется с --provider local.")

    try:
        if args.provider == "local":
            results = search_local(query, args.limit, args.catalog or DEFAULT_CATALOGS)
        else:
            api_key = os.environ.get("BRAVE_SEARCH_API_KEY", "").strip()
            if not api_key:
                parser.error("Укажите BRAVE_SEARCH_API_KEY в окружении или используйте --provider local.")
            if not api_key.isascii() or not all("!" <= char <= "~" for char in api_key):
                parser.error("BRAVE_SEARCH_API_KEY содержит недопустимые символы.")
            results = search_brave(query, args.limit, args.language, api_key)
    except HTTPError as error:
        hints = {401: "Проверьте ключ.", 403: "Проверьте доступ ключа к Image Search.",
                 429: "Проверьте лимит запросов."}
        parser.exit(1, f"Brave HTTP {error.code}. {hints.get(error.code, '')}\n")
    except URLError:
        parser.exit(1, "Не удалось подключиться к Brave Image Search.\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Ошибка поиска: {error}\n")

    print(json.dumps({"query": query, "results": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
