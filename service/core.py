"""Seven-stage service; independent store schema, no changes to historical kate runs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from providers import ModelError, NoRedirect, create_model, legacy_settings, profile_settings

STAGES = ('topics', 'facts', 'explanation', 'story', 'plain', 'humor', 'final')
ROOT = Path(__file__).resolve().parent


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def words(text):
    return set(re.findall(r'[\w]+', text.lower()))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def normalize(raw):
    require(isinstance(raw, dict), 'Ожидается объект брифа.')
    require(nonempty(raw.get('brief')), 'Заполните бриф.')
    result = dict(brief=raw['brief'], topic='', audience='программисты', prerequisites='',
                  technical_level='plain', explanation_depth='mechanism', word_budget='110–150',
                  author_hook='', preserve_hook_verbatim=False, humor_notes='')
    for key in result:
        if key in raw:
            if key == 'preserve_hook_verbatim':
                require(isinstance(raw[key], bool), 'preserve_hook_verbatim должен быть boolean.')
            else:
                require(isinstance(raw[key], str) and len(raw[key]) <= 20000, f'Неверное поле {key}.')
            result[key] = raw[key]
    return result


class Config:
    def __init__(self, path=None):
        path = Path(path or ROOT / 'config.example.json').resolve()
        self.base = path.parent
        self.data = read(path)
        self.runs = self.resolve(self.data.get('runs_dir', 'workspace/runs'))
        self.prompts = self.resolve(self.data.get('prompts_dir', 'prompts'))

    def resolve(self, value):
        return (self.base / value).resolve()


def references(config, query):
    candidates, seen = [], set()
    for name in config.data.get('reference_catalogs', []):
        path = config.resolve(name)
        if not path.is_file():
            continue
        for item in read(path).get('entries', []):
            if item.get('eligible') is not True or item.get('exclusion_reasons'):
                continue
            candidates.append(dict(id=item['id'], text=item.get('text', ''),
                                   source_url=item.get('url'), kind='donor', human_approved=False))
    for name in config.data.get('own_runs_dirs', []):
        root = config.resolve(name)
        if not root.is_dir():
            continue
        for path in sorted(root.glob('*/final.md')):
            candidates.append(dict(id=path.parent.name, text=path.read_text(encoding='utf-8-sig'),
                                   source_url=None, source_path=f'{name}/{path.parent.name}/final.md',
                                   kind='own_previous', human_approved=False))
    selected = []
    query_words = words(query)
    for item in sorted(candidates, key=lambda x: -len(words(x['text']) & query_words)):
        fingerprint = hashlib.sha256(' '.join(item['text'].split()).encode()).hexdigest()
        if fingerprint in seen or not item['text'].strip():
            continue
        seen.add(fingerprint)
        if query_words & words(item['text']):
            selected.append(item)
        if len(selected) >= config.data.get('reference_limit', 3):
            break
    previous = [dict(id=i['id'], title=i['text'].splitlines()[0])
                for i in candidates if i['kind'] == 'own_previous']
    return {'selected': selected, 'previous_topics': previous,
            'method': 'lexical, deduplicated; human approval unknown'}


class Memes:
    def __init__(self, config):
        self.config = config

    def search(self, request, folder):
        endpoint = self.config.data.get('meme_endpoint', '')
        if endpoint:
            parsed = urlsplit(endpoint)
            require(parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in
                    ('127.0.0.1', 'localhost', '::1')), 'Неверный endpoint мемов.')
            require(not (parsed.username or parsed.password or parsed.query or parsed.fragment),
                    'Endpoint мемов не должен содержать секреты или параметры.')
            req = Request(endpoint, json.dumps(request).encode(), {'Content-Type': 'application/json'})
            with build_opener(NoRedirect()).open(req, timeout=20) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
            require(len(raw) <= 2 * 1024 * 1024, 'Слишком большой каталог мемов.')
            entries = json.loads(raw)['candidates']
            adapter = 'http_proposed_contract'
            catalog = None
        else:
            catalog = self.config.resolve(self.config.data.get('meme_catalog', 'data/memes.json'))
            entries = read(catalog).get('entries', []) if catalog.is_file() else []
            adapter = 'local_fixture'
        require(isinstance(entries, list), 'Кандидаты должны быть массивом.')
        tokens = words(request['query'])
        entries = sorted(entries, key=lambda x: -len(tokens & words(str(x.get('description', '')))))
        result, seen = [], set()
        for item in entries:
            if not isinstance(item, dict) or not nonempty(item.get('id')):
                continue
            if item['id'] in request.get('exclude_ids', []) or item['id'] in seen:
                continue
            seen.add(item['id'])
            if not nonempty(item.get('description')) or not nonempty(item.get('source_url')):
                continue
            clean = {k: item.get(k) for k in ('id', 'description', 'caption', 'source_url',
                     'preview_url', 'asset_url', 'collected_at', 'published_at', 'author',
                     'reused_from', 'publication_terms')}
            clean.update(status='unreviewed', adapter=adapter, allow_export=item.get('allow_export') is True)
            # Only configured local catalog may grant access to a local path. Never trust network file fields.
            if catalog and item.get('file'):
                path = (catalog.parent / item['file']).resolve()
                require(path.is_relative_to(catalog.parent), 'Файл мема вне каталога.')
                if path.is_file() and path.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
                    target = folder / 'inputs' / 'memes' / f'{sha(path)[:16]}{path.suffix.lower()}'
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        shutil.copyfile(path, target)
                    clean['local_file'] = target.relative_to(folder).as_posix()
                    clean['sha256'] = sha(target)
            if not clean.get('local_file') and not (clean.get('preview_url') or clean.get('asset_url')):
                continue
            result.append(clean)
            if len(result) >= request.get('limit', 5):
                break
        return result


class Store:
    """Versioned service schema 1; actors api_model/user, explicit dependency revisions."""
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def folder(self, run_id):
        require(bool(re.fullmatch(r'[0-9a-f]{32}', run_id)), 'Неверный ID.')
        path = self.root / run_id
        if not path.is_dir():
            raise FileNotFoundError('Запуск не найден.')
        return path

    def load(self, run_id):
        return read(self.folder(run_id) / 'state.json')

    def save(self, state):
        state['updated_at'] = now()
        write(self.folder(state['id']) / 'state.json', state)

    def stage(self, state, name):
        meta = state['stages'].get(name)
        return read(self.folder(state['id']) / meta['file']) if meta else None

    def record(self, state, name, result, actor='api_model', measurements=None):
        index = STAGES.index(name)
        dependencies = {}
        for before in STAGES[:index]:
            require(state['stages'].get(before, {}).get('status') == 'current', f'Нужен этап {before}.')
            dependencies[before] = state['stages'][before]['revision']
        folder = self.folder(state['id'])
        history = folder / 'history' / name
        history.mkdir(parents=True, exist_ok=True)
        revision = max([int(p.stem) for p in history.glob('*.json')] or [0]) + 1
        target = history / f'{revision:04d}.json'
        with target.open('x', encoding='utf-8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        state['stages'][name] = dict(revision=revision, status='current',
                                    file=target.relative_to(folder).as_posix(), sha256=sha(target),
                                    dependencies=dependencies, actor=actor)
        for later in STAGES[index+1:]:
            if later in state['stages']:
                state['stages'][later]['status'] = 'stale'
        state['events'].append(dict(at=now(), action='record', stage=name, revision=revision,
                                    actor=actor, measurements=measurements))
        state['approval'] = 'pending'
        self.save(state)

    def verify(self, state):
        folder = self.folder(state['id'])
        for name, meta in state['stages'].items():
            require(sha(folder / meta['file']) == meta['sha256'], f'Внешняя правка {name}: создайте новую версию.')
            if meta['status'] == 'current':
                for key, revision in meta['dependencies'].items():
                    require(state['stages'][key]['status'] == 'current' and
                            state['stages'][key]['revision'] == revision, 'Зависимости устарели.')
        for name, expected in read(folder / 'inputs' / 'manifest.json').items():
            require(sha(folder / 'inputs' / name) == expected, 'Изменён снимок входов.')


def validate(stage, value, brief, stages):
    require(isinstance(value, dict), 'Модель должна вернуть JSON-объект.')
    if stage == 'topics':
        cards = value.get('topics')
        require(isinstance(cards, list) and len(cards) == (1 if brief['topic'] else 5), 'Неверное число тем.')
        require(all(isinstance(x, dict) and nonempty(x.get('id')) and nonempty(x.get('title')) for x in cards), 'Неверные карточки тем.')
        require(len({x['id'] for x in cards}) == len(cards), 'Повтор ID темы.')
        require(value.get('chosen_id') in [x['id'] for x in cards], 'Тема не выбрана.')
        if brief['topic']:
            require(cards[0]['id'] == 'T1' and cards[0]['title'] == brief['topic'], 'Изменена заданная тема.')
    elif stage == 'facts':
        facts = value.get('facts')
        require(isinstance(facts, list) and 2 <= len(facts) <= 5, 'Нужны 2–5 фактов.')
        require(all(isinstance(x, dict) and nonempty(x.get('id')) and nonempty(x.get('claim'))
                    and isinstance(x.get('source_urls'), list)
                    and all(isinstance(u, str) for u in x['source_urls']) for x in facts), 'Неверный формат фактов.')
        require(len({x['id'] for x in facts}) == len(facts), 'Повтор ID факта.')
        for item in facts:
            item.update(status='needs_review', checked_on=None)
    else:
        require(value.get('new_facts') == [], 'Новые утверждения: вернитесь к facts через retry action=from_facts.')
        ids = value.get('fact_ids')
        known = {x['id'] for x in stages['facts']['facts']}
        require(isinstance(ids, list) and bool(ids) and all(isinstance(x, str) and x in known for x in ids), 'Неверные fact_ids.')
        if stage == 'story':
            require(not value.get('hook_conflict'), 'Авторский хук конфликтует с темой/фактами.')
            cards = value.get('concepts')
            require(isinstance(cards, list) and len(cards) == 2, 'Нужны две концепции.')
            require(all(isinstance(x, dict) and all(nonempty(x.get(k)) for k in
                        ('id', 'hook', 'transition', 'example', 'ending', 'meme_query')) for x in cards), 'Неверная концепция.')
            require({x['id'] for x in cards} == {'S1', 'S2'} and value.get('chosen_id') in {'S1', 'S2'}, 'Замысел не выбран.')
            if brief['preserve_hook_verbatim'] and brief['author_hook']:
                require(all(x['hook'] == brief['author_hook'] for x in cards), 'Авторский хук изменён.')
        elif stage == 'final':
            require(nonempty(value.get('title')) and nonempty(value.get('speech')), 'Пустой финал.')
            speech, montage = value['speech'], value.get('montage')
            require(isinstance(montage, dict) and isinstance(montage.get('actions'), list)
                    and all(isinstance(x, str) for x in montage['actions']), 'Неверный монтаж.')
            anchors = (montage.get('show_on'), montage.get('hide_after'))
            require(all(nonempty(x) and x in speech for x in anchors), 'Монтажные реплики отсутствуют в речи.')
            require(speech.index(anchors[0]) <= speech.index(anchors[1]), 'Неверный порядок показа.')
            require(isinstance(value.get('warnings', []), list) and all(isinstance(x, str) for x in value.get('warnings', [])), 'Неверные предупреждения.')
        else:
            require(nonempty(value.get('text')), 'Пустой текст этапа.')
        if stage in ('humor', 'final') and brief['preserve_hook_verbatim'] and brief['author_hook']:
            require(value.get('speech', value.get('text', '')).startswith(brief['author_hook']), 'Дословный хук изменён.')


class Service:
    def __init__(self, config, model_factory=None):
        self.config = config
        self.store = Store(config.runs)
        self.model_factory = model_factory
        self.memes = Memes(config)
        self.lock = threading.RLock()
        self.queue = queue.Queue()
        # A previous process may have stopped mid-request; never silently pay for automatic replay.
        for path in config.runs.glob('*/state.json'):
            state = read(path)
            if state['execution'] in ('queued', 'running'):
                state.update(execution='failed', error='Сервис остановился. Нажмите «Продолжить».')
                self.store.save(state)
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()

    def create(self, raw):
        brief = normalize(raw)
        settings = profile_settings(self.config.data, raw.get('model_profile'))
        if self.model_factory is None:
            create_model(settings)  # validate configuration before freezing an unusable run; no network call
        with self.lock:
            run_id = uuid.uuid4().hex
            folder = self.config.runs / run_id
            inputs = folder / 'inputs'
            inputs.mkdir(parents=True)
            write(inputs / 'request.json', raw)
            write(inputs / 'brief.json', brief)
            write(inputs / 'model.json', settings)
            shutil.copytree(self.config.prompts, inputs / 'prompts', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
            write(inputs / 'references.json', references(self.config, brief['brief'] + ' ' + brief['topic']))
            write(inputs / 'manifest.json', {p.relative_to(inputs).as_posix(): sha(p) for p in inputs.rglob('*') if p.is_file()})
            state = dict(schema='service-store/1', id=run_id, created_at=now(), execution='queued',
                         editorial='draft', approval='pending', facts_status='needs_review',
                         meme_status='needs_meme', stages={}, events=[], candidates=[], selected_meme=None,
                         error=None, current_stage=None, result=None, cost=None, action='generate', feedback='',
                         model={k: settings[k] for k in ('profile', 'provider', 'model')})
            self.store.save(state)
            self.queue.put(run_id)
            return state

    def enqueue(self, run_id, action, feedback=''):
        require(action in ('resume', 'from_facts', 'revise', 'memes'), 'Неизвестное действие.')
        with self.lock:
            state = self.store.load(run_id)
            require(state['execution'] not in ('running', 'queued'), 'Запуск уже выполняется.')
            if action == 'resume' and state['execution'] == 'failed' and state['action'] == 'revise':
                action, feedback = 'revise', state['feedback']
            if action == 'revise':
                require(nonempty(feedback), 'Введите замечание.')
                require(state['stages'].get('final', {}).get('status') == 'current', 'Нет актуального финала.')
            if action == 'memes':
                require(state['stages'].get('story', {}).get('status') == 'current', 'Нет замысла.')
            if action == 'from_facts':
                require(state['stages'].get('topics', {}).get('status') == 'current', 'Нет темы.')
                for name in STAGES[1:]:
                    if name in state['stages']:
                        state['stages'][name]['status'] = 'stale'
                state.update(selected_meme=None, candidates=[], meme_status='needs_meme', result=None)
            state.update(execution='queued', error=None, action=action, feedback=feedback, approval='pending')
            state['events'].append(dict(at=now(), actor='user', action=action, feedback=feedback))
            self.store.save(state)
            self.queue.put(run_id)
            return state

    def select_meme(self, run_id, meme_id):
        with self.lock:
            state = self.store.load(run_id)
            require(state['execution'] not in ('queued', 'running'), 'Дождитесь завершения.')
            candidates = [i for i in state['candidates'] if i['id'] == meme_id]
            require(bool(candidates), 'Неизвестный кандидат.')
            state['selected_meme'] = dict(candidates[0], status='human_selected')
            state['meme_status'] = 'human_selected'
            state['events'].append(dict(at=now(), action='select_meme', actor='user', meme_id=meme_id))
            if state['stages'].get('final', {}).get('status') == 'current':
                self.export(state)
                state['editorial'] = 'needs_review'
            self.store.save(state)
            return state

    def work(self):
        while True:
            run_id = self.queue.get()
            if run_id is None:
                self.queue.task_done()
                return
            try:
                self.execute(run_id)
            except Exception as exc:
                with self.lock:
                    state = self.store.load(run_id)
                    # Do not expose provider response bodies, URLs, credentials or arbitrary exception strings.
                    message = str(exc) if isinstance(exc, (ValueError, ModelError)) else 'Ошибка обработки; записанные этапы сохранены.'
                    secret = os.getenv('REELS_API_KEY', '')
                    if secret:
                        message = message.replace(secret, '[скрыто]')
                    for variable in ('OPENAI_API_KEY', 'GEMINI_API_KEY'):
                        if os.getenv(variable):
                            message = message.replace(os.environ[variable], '[скрыто]')
                    state.update(execution='failed', editorial='needs_review', error=message[:500])
                    self.store.save(state)
            finally:
                self.queue.task_done()

    def search_memes(self, state, stages):
        story = stages['story']
        concept = next(x for x in story['concepts'] if x['id'] == story['chosen_id'])
        request = dict(query=concept['meme_query'], hook=concept['hook'], language='ru', limit=5, exclude_ids=[])
        folder = self.store.folder(state['id'])
        try:
            candidates = self.memes.search(request, folder)
            error = None
        except Exception:
            candidates, error = [], 'Адаптер мемов недоступен или вернул неверный ответ.'
        index = len(list((folder / 'history' / 'memes').glob('*.json'))) + 1
        write(folder / 'history' / 'memes' / f'{index:04d}.json', dict(request=request, candidates=candidates, error=error))
        state.update(candidates=candidates, selected_meme=None,
                     meme_status='unreviewed' if candidates else 'needs_meme', meme_error=error)
        self.store.save(state)

    def execute(self, run_id):
        with self.lock:
            state = self.store.load(run_id)
            self.store.verify(state)
            state.update(execution='running')
            self.store.save(state)
        folder = self.store.folder(run_id)
        brief = read(folder / 'inputs' / 'brief.json')
        prompts = read(folder / 'inputs' / 'prompts' / 'stages.json')
        stages = {name: self.store.stage(state, name) for name, meta in state['stages'].items() if meta['status'] == 'current'}
        if state['action'] == 'memes':
            self.search_memes(state, stages)
        else:
            if self.model_factory is not None:
                model = self.model_factory()  # explicit injection for isolated tests only
            else:
                settings_path = folder / 'inputs' / 'model.json'
                if settings_path.is_file():
                    settings = read(settings_path)
                else:
                    # Pre-provider runs remain legacy. Refuse silent replacement of an already used model.
                    settings = legacy_settings()
                    recorded = [e['measurements'] for e in state['events'] if e.get('measurements')]
                    if recorded:
                        require(all(e.get('endpoint') == settings['url'] and e.get('model') == settings['model']
                                    for e in recorded),
                                'Для старого запуска восстановите прежние REELS_API_URL/MODEL; новую модель запускайте отдельно.')
                model = create_model(settings)
            for name in STAGES:
                if name in stages and not (name == 'final' and state['action'] == 'revise'):
                    continue
                with self.lock:
                    state['current_stage'] = name
                    self.store.save(state)
                if name == 'topics' and brief['topic']:
                    value = dict(topics=[dict(id='T1', title=brief['topic'], angle='по брифу')], chosen_id='T1', reason='Тема пользователя')
                    measurements, actor = None, 'user'
                else:
                    data = dict(stage=name, brief=brief, stages=stages,
                                references=read(folder / 'inputs' / 'references.json'),
                                feedback=state['feedback'] if name == 'final' or state['action'] == 'from_facts' else '')
                    rules = prompts['system'] + '\n' + prompts[name]
                    # Read only the per-run frozen writing package, not the current installation.
                    refnames = {'topics': ['topics'], 'facts': ['facts'], 'explanation': ['explanation'],
                                'story': ['story', 'memes', 'patterns', 'hook-transition'],
                                'plain': ['spoken'], 'humor': ['humor', 'hook-transition'], 'final': ['final', 'hook-transition']}
                    for refname in refnames[name]:
                        path = folder / 'inputs' / 'prompts' / 'skill' / 'references' / f'{refname}.md'
                        if path.is_file():
                            rules += '\n' + path.read_text(encoding='utf-8-sig')
                    rules += '\nСервисный JSON-контракт имеет приоритет над форматом Markdown в справочниках.\n' + prompts[name]
                    text = model.request(rules, data)
                    try:
                        value = json.loads(text)
                    except (json.JSONDecodeError, TypeError):
                        raise ValueError('Модель вернула неверный JSON; нажмите «Продолжить».') from None
                    measurements = dict(model=model.model, endpoint=model.url,
                                        provider=getattr(model, 'provider', 'test_adapter'),
                                        reported_model=getattr(model, 'last_reported_model', None),
                                        usage=getattr(model, 'last_usage', None),
                                        elapsed_seconds=getattr(model, 'last_seconds', None), cost=None)
                    actor = 'api_model'
                try:
                    validate(name, value, brief, stages)
                except ValueError:
                    # Preserve a rejected structured response for editorial repair, not as a current stage.
                    attempts = folder / 'history' / 'rejected' / name
                    number = len(list(attempts.glob('*.json'))) + 1
                    write(attempts / f'{number:04d}.json', {'response': value, 'at': now(), 'actor': actor})
                    raise
                with self.lock:
                    self.store.record(state, name, value, actor, measurements)
                    stages[name] = value
                    if name == 'story':
                        self.search_memes(state, stages)
        with self.lock:
            if state['stages'].get('final', {}).get('status') == 'current':
                self.export(state)
            state.update(execution='completed', current_stage=None,
                         editorial='needs_meme' if state['meme_status'] == 'needs_meme' else 'needs_review')
            self.store.save(state)

    def export(self, state):
        folder = self.store.folder(state['id'])
        final = self.store.stage(state, 'final')
        facts = self.store.stage(state, 'facts')
        number = len(list((folder / 'exports').glob('*'))) + 1 if (folder / 'exports').exists() else 1
        target = folder / 'exports' / f'{number:04d}'
        target.mkdir(parents=True)
        speech = final['speech']
        montage = final['montage']
        md = f"# {final['title']}\n\n## Речь\n\n{speech}\n\n## Для монтажа\n\n"
        meme = state['selected_meme']
        warnings = ['Факты и юмор требуют человеческого ревью.', 'Локальный адаптер мемов — тестовая интеграция.']
        if self.config.data.get('meme_endpoint'):
            warnings[1] = 'HTTP-адаптер использует предлагаемый контракт; готовность сервиса l проверяется отдельно.'
        if meme:
            md += f"Мем: {meme['id']}, источник: {meme['source_url']}\n\n"
            if meme.get('local_file') and meme['allow_export']:
                filename = 'meme' + Path(meme['local_file']).suffix
                shutil.copyfile(folder / meme['local_file'], target / filename)
                md += f'![Мем]({filename})\n\n'
            else:
                md += 'Файл картинки не включён: доступна ссылка, разрешение на экспорт локальной копии не задано.\n\n'
        else:
            md += 'Мем не выбран. Кандидаты, если доступны, ожидают просмотра человеком.\n\n'
        md += f"Показать на «{montage['show_on']}», убрать после «{montage['hide_after']}».\n\n"
        md += '\n'.join('- ' + x for x in montage['actions']) + '\n\n## Факты и источники\n\n'
        for fact in facts['facts']:
            md += f"- {fact['id']}: {fact['claim']} — needs_review; checked_on не задан. {fact.get('caveat', '')}\n"
            md += ''.join('  ' + url + '\n' for url in fact['source_urls'])
        warnings.extend(final.get('warnings', []))
        md += '\n## Статус\n\nОдобрение человека ожидается.\n\n' + '\n'.join('- ' + w for w in warnings) + '\n'
        (target / 'final.md').write_text(md, encoding='utf-8')
        (target / 'speech.txt').write_text(speech + '\n', encoding='utf-8')
        write(target / 'result.json', dict(final=final, facts=facts, meme=meme, warnings=warnings))
        with zipfile.ZipFile(target / 'package.zip', 'x', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(target.iterdir()):
                if path.name != 'package.zip':
                    archive.write(path, path.name)
        prefix = target.relative_to(folder).as_posix()
        state['result'] = {**final, 'facts': facts, 'meme': meme, 'warnings': warnings,
                           'exports': {name: f'/runs/{state["id"]}/files/{prefix}/{name}'
                                       for name in ('final.md', 'speech.txt', 'package.zip')}}

    def shutdown(self):
        self.queue.put(None)
        self.worker.join(timeout=3)
