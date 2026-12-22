"""Native OpenAI/Gemini and legacy chat adapters. No keys in serialized settings."""
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def legacy_settings():
    return dict(profile='legacy', provider='chat_completions',
                url=os.getenv('REELS_API_URL', '').strip(),
                model=os.getenv('REELS_API_MODEL', '').strip(), key_env='REELS_API_KEY',
                json_mode=os.getenv('REELS_API_JSON_MODE', '1') == '1',
                timeout=os.getenv('REELS_API_TIMEOUT', '120'))


def check_public_url(url):
    if not url:
        return
    try:
        parsed = urlsplit(url)
        valid = bool(parsed.hostname) and (parsed.scheme == 'https' or
                (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'}))
    except ValueError:
        raise ModelError('Неверный endpoint модели.') from None
    if not valid or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ModelError('Endpoint: HTTPS (или loopback HTTP), без учётных данных, параметров и фрагмента.')


def profile_settings(config, profile=None):
    """Resolve public settings once, at run creation; never serialize a credential."""
    profiles = config.get('model_profiles')
    if profiles is None:
        if profile not in (None, '', 'legacy'):
            raise ModelError('Этот конфиг поддерживает только legacy-профиль.')
        settings = legacy_settings()
        check_public_url(settings['url'])
        return settings
    if not isinstance(profiles, dict) or not profiles:
        raise ModelError('Нужен непустой model_profiles.')
    profile = profile or config.get('default_model_profile')
    if not isinstance(profile, str) or profile not in profiles:
        raise ModelError('Выберите известный профиль модели.')
    item = profiles[profile]
    if not isinstance(item, dict):
        raise ModelError('Неверные настройки профиля модели.')
    provider = item.get('provider')
    defaults = {
        'openai': ('https://api.openai.com/v1/responses', 'OPENAI_API_KEY', 'OPENAI_MODEL'),
        'gemini': ('https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent', 'GEMINI_API_KEY', 'GEMINI_MODEL'),
        'chat_completions': ('', 'REELS_API_KEY', 'REELS_API_MODEL'),
    }
    if provider not in defaults:
        raise ModelError('Неизвестный provider: доступны openai, gemini, chat_completions.')
    default_url, default_key_env, default_model_env = defaults[provider]
    model_env = item.get('model_env', default_model_env)
    key_env = item.get('key_env', default_key_env)
    if not all(isinstance(s, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', s) for s in (model_env, key_env)):
        raise ModelError('Неверное имя переменной окружения модели/ключа.')
    model = os.getenv(model_env, item.get('model', ''))
    url = item.get('url', default_url)
    if not isinstance(model, str) or not isinstance(url, str):
        raise ModelError('model и url должны быть строками.')
    model = model.strip()
    if provider == 'gemini':
        model = model.removeprefix('models/')
        url = url.replace('{model}', quote(model, safe=''))
    check_public_url(url)
    result = dict(profile=profile, provider=provider, url=url, model=model, key_env=key_env,
                  json_mode=item.get('json_mode', True), timeout=item.get('timeout', 120))
    if 'max_output_tokens' in item:
        result['max_output_tokens'] = item['max_output_tokens']
    return result


def public_profiles(config):
    profiles = config.get('model_profiles')
    ids = list(profiles) if isinstance(profiles, dict) else ['legacy']
    result = []
    for profile in ids:
        settings = profile_settings(config, profile)
        try:
            create_model(settings)
            configured = True
        except ModelError:
            configured = False
        label = profiles[profile].get('label', profile) if profiles else 'Совместимый API'
        result.append(dict(id=profile, label=label, provider=settings['provider'],
                           model=settings['model'], configured=configured))
    return dict(default=config.get('default_model_profile', 'legacy'), profiles=result)


class HTTPModel:
    """HTTP restrictions/retries adapted from leanya/model_api.py; wire formats below."""
    provider = ''

    def __init__(self, settings):
        self.settings = dict(settings)
        self.url = settings.get('url', '')
        self.model = settings.get('model', '')
        self.key_env = settings.get('key_env', '')
        self.json_mode = settings.get('json_mode', True)
        try:
            self.timeout = float(settings.get('timeout', 120))
        except (ValueError, TypeError):
            raise ModelError('Таймаут модели должен быть числом от 0 до 600 секунд.') from None
        if not isinstance(self.url, str) or not isinstance(self.model, str):
            raise ModelError('Неверные url/model.')
        try:
            parsed = urlsplit(self.url)
            local = parsed.hostname in {'localhost', '127.0.0.1', '::1'}
            valid = bool(parsed.hostname) and parsed.scheme in {'http', 'https'}
        except ValueError:
            raise ModelError('Неверный endpoint модели.') from None
        if not valid or (parsed.scheme == 'http' and not local):
            raise ModelError('Задайте полный endpoint модели; HTTP разрешён только на loopback.')
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError('Endpoint модели должен быть без учётных данных, параметров и фрагмента.')
        if not self.model.strip() or not 0 < self.timeout <= 600:
            raise ModelError('Задайте ID модели в конфигурации/окружении и таймаут до 600 секунд.')
        if not isinstance(self.json_mode, bool):
            raise ModelError('json_mode должен быть boolean.')
        if not isinstance(self.key_env, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.key_env):
            raise ModelError('Неверное имя переменной ключа.')
        self.key = os.getenv(self.key_env, '').strip()
        if not self.key and not local:
            raise ModelError(f'Настройте ключ в переменной {self.key_env} и перезапустите сервис.')
        self.max_output_tokens = settings.get('max_output_tokens')
        if self.max_output_tokens is not None and (type(self.max_output_tokens) is not int or self.max_output_tokens <= 0):
            raise ModelError('max_output_tokens должен быть положительным целым числом.')
        self.identity = [self.provider, self.url, self.model, self.json_mode, self.max_output_tokens]
        self.opener = build_opener(NoRedirect())
        self.last_usage = self.last_seconds = self.last_reported_model = None

    def payload(self, instructions, data):
        raise NotImplementedError

    def parse(self, envelope):
        raise NotImplementedError

    def headers(self):
        result = {'Content-Type': 'application/json'}
        if self.key:
            result['Authorization'] = f'Bearer {self.key}'
        return result

    def request(self, instructions, data):
        started = time.monotonic()
        self.last_usage = self.last_seconds = self.last_reported_model = None
        request = Request(self.url, data=json.dumps(self.payload(instructions, data), ensure_ascii=False).encode(),
                          headers=self.headers(), method='POST')
        for attempt in range(3):
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    raw = response.read(4 * 1024 * 1024 + 1)
                break
            except HTTPError as exc:
                code = exc.code
                exc.close()
                if code not in {408, 429, 500, 502, 503, 504} or attempt == 2:
                    raise ModelError(f'API модели вернул HTTP {code}. Проверьте endpoint, модель, ключ и JSON mode.') from None
            except (URLError, TimeoutError, OSError):
                if attempt == 2:
                    raise ModelError('Не удалось получить ответ API модели. Проверьте соединение и таймаут.') from None
            time.sleep(2 ** attempt)
        if len(raw) > 4 * 1024 * 1024:
            raise ModelError('Ответ API превышает 4 МиБ.')
        try:
            envelope = json.loads(raw)
            content = self.parse(envelope)
            if not isinstance(content, str) or not content.strip():
                raise ModelError('Модель вернула пустой текст.')
        except (AttributeError, KeyError, IndexError, TypeError, UnicodeError, json.JSONDecodeError):
            raise ModelError('Ответ API не соответствует протоколу выбранного провайдера.') from None
        finally:
            self.last_seconds = round(time.monotonic() - started, 3)
        return content


class ChatAPI(HTTPModel):
    """Legacy OpenAI-compatible Chat Completions; keep existing configs working."""
    provider = 'chat_completions'

    def __init__(self, settings=None):
        super().__init__(settings if settings is not None else legacy_settings())

    def payload(self, instructions, data):
        result = dict(model=self.model, stream=False, messages=[
            dict(role='system', content=instructions),
            dict(role='user', content=json.dumps(data, ensure_ascii=False))])
        if self.json_mode:
            result['response_format'] = {'type': 'json_object'}
        if self.max_output_tokens is not None:
            result['max_completion_tokens'] = self.max_output_tokens
        return result

    def parse(self, envelope):
        self.last_usage = envelope.get('usage')
        self.last_reported_model = envelope.get('model')
        choice = envelope['choices'][0]
        if choice.get('finish_reason') != 'stop':
            raise ModelError('Chat Completions не завершил текст: лимит, фильтр или неподдерживаемый тип ответа.')
        if choice['message'].get('refusal'):
            raise ModelError('Модель отказалась выполнить запрос; автоматического переключения нет.')
        return choice['message']['content']


class OpenAIAPI(HTTPModel):
    provider = 'openai'

    def payload(self, instructions, data):
        result = dict(model=self.model, instructions=instructions,
                      input=json.dumps(data, ensure_ascii=False), store=False)
        if self.json_mode:
            result['text'] = {'format': {'type': 'json_object'}}
        if self.max_output_tokens is not None:
            result['max_output_tokens'] = self.max_output_tokens
        return result

    def parse(self, envelope):
        self.last_usage = envelope.get('usage')
        self.last_reported_model = envelope.get('model')
        if envelope.get('status') != 'completed':
            raise ModelError('OpenAI не завершил ответ: ошибка, фильтр или лимит токенов. Сохранённые этапы доступны.')
        texts = []
        for item in envelope['output']:
            if item.get('type') != 'message':
                continue
            for part in item['content']:
                if part.get('type') == 'refusal':
                    raise ModelError('OpenAI отказался выполнить запрос; автоматического переключения нет.')
                if part.get('type') == 'output_text':
                    texts.append(part['text'])
        return ''.join(texts)


class GeminiAPI(HTTPModel):
    provider = 'gemini'

    def headers(self):
        result = {'Content-Type': 'application/json'}
        if self.key:
            result['x-goog-api-key'] = self.key
        return result

    def payload(self, instructions, data):
        result = dict(systemInstruction={'parts': [{'text': instructions}]},
                      contents=[{'role': 'user', 'parts': [{'text': json.dumps(data, ensure_ascii=False)}]}])
        generation = {}
        if self.json_mode:
            generation['responseMimeType'] = 'application/json'
        if self.max_output_tokens is not None:
            generation['maxOutputTokens'] = self.max_output_tokens
        if generation:
            result['generationConfig'] = generation
        return result

    def parse(self, envelope):
        self.last_usage = envelope.get('usageMetadata')
        self.last_reported_model = envelope.get('modelVersion')
        if envelope.get('promptFeedback', {}).get('blockReason') not in (None, 'BLOCK_REASON_UNSPECIFIED'):
            raise ModelError('Gemini заблокировал запрос; автоматического переключения нет.')
        candidate = envelope['candidates'][0]
        if candidate.get('finishReason') != 'STOP':
            raise ModelError('Gemini не завершил ответ: лимит, фильтр или неподдерживаемый тип ответа.')
        return ''.join(part['text'] for part in candidate['content']['parts']
                       if not part.get('thought') and isinstance(part.get('text'), str))


def create_model(settings):
    adapters = {'openai': OpenAIAPI, 'gemini': GeminiAPI, 'chat_completions': ChatAPI}
    provider = settings.get('provider')
    if provider not in adapters:
        raise ModelError('Неизвестный provider в снимке модели.')
    return adapters[provider](settings)
