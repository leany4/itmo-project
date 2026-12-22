import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from app import make_server
from core import Config, Memes, ROOT, STAGES, Service, read, validate, write
from model_api import ChatAPI, ModelError


def response(stage, brief, revision=False):
    hook = brief.get('author_hook') or 'Сам себе поставил пять, и статистика довольна.'
    if stage == 'topics':
        return dict(topics=[dict(id=f'T{i}', title=f'Тема {i}', angle='пример') for i in range(1,6)], chosen_id='T1', reason='модель')
    if stage == 'facts':
        return dict(facts=[dict(id=f'F{i}', claim=f'Тестовый факт {i}', caveat='', source_urls=['https://example.org/source'], status='verified', checked_on='invented') for i in range(1,3)])
    common = dict(fact_ids=['F1'], new_facts=[])
    if stage == 'story':
        return dict(**common, concepts=[dict(id=f'S{i}', hook=hook, transition='Так бывает и с рейтингом.',
                    example='Две оценки.', ending='Смотри число ответов.', meme_query='самодовольный хитрый человек') for i in (1,2)], chosen_id='S1', reason='модель')
    if stage == 'final':
        return dict(**common, title='Тестовый результат', speech=hook + (' Правка.' if revision else '') + ' Проверь число ответов.',
                    montage=dict(show_on=hook, hide_after='Проверь число ответов.', actions=['Показать таблицу.']), warnings=[])
    return dict(**common, text=hook + ' Проверь число ответов.')


class FakeModel:
    model = 'fixture-model'
    url = 'http://127.0.0.1/fixture'
    last_usage = None
    last_seconds = None
    def __init__(self):
        self.calls = []
        self.fail_stage = None
        self.systems = []

    def request(self, instructions, data):
        self.calls.append(data['stage'])
        self.systems.append(instructions)
        if self.fail_stage == data['stage']:
            raise ModelError('Тестовый таймаут.')
        return json.dumps(response(data['stage'], data['brief'], bool(data['feedback'])), ensure_ascii=False)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        write(base / 'config.json', dict(runs_dir='runs', prompts_dir=str(ROOT/'prompts'),
              meme_catalog=str(ROOT/'data/memes.json'), reference_catalogs=[], own_runs_dirs=[]))
        self.config = Config(base/'config.json')
        self.model = FakeModel()
        self.service = Service(self.config, lambda: self.model)

    def tearDown(self):
        self.service.shutdown()
        self.temp.cleanup()

    def create(self, **kw):
        state = self.service.create(dict(brief='Объясни средний рейтинг.', **kw))
        self.service.queue.join()
        return self.service.store.load(state['id'])

    def test_seven_stages_snapshot_facts_and_unreviewed_meme(self):
        state = self.create()
        self.assertEqual(self.model.calls, list(STAGES))
        self.assertEqual(state['execution'], 'completed')
        self.assertEqual(state['approval'], 'pending')
        self.assertEqual(state['meme_status'], 'unreviewed')
        self.assertIsNone(state['selected_meme'])
        self.assertEqual(state['result']['facts']['facts'][0]['status'], 'needs_review')
        self.assertIsNone(state['result']['facts']['facts'][0]['checked_on'])
        self.assertIsNone(state['cost'])
        self.service.store.verify(state)

    def test_topic_and_hook_are_preserved(self):
        hook = 'Даже мой кактус отказался ставить мне оценку.'
        state = self.create(topic='SQL и NULL', author_hook=hook, preserve_hook_verbatim=True)
        self.assertEqual(state['execution'], 'completed')
        self.assertNotIn('topics', self.model.calls)
        self.assertTrue(state['result']['speech'].startswith(hook))
        self.assertEqual(state['stages']['topics']['actor'], 'user')

    def test_no_candidates_keeps_speech(self):
        self.config.data['meme_catalog'] = 'missing.json'
        state = self.create()
        self.assertEqual(state['editorial'], 'needs_meme')
        self.assertTrue(state['result']['speech'])

    def test_meme_failure_keeps_speech_and_can_retry(self):
        with patch.object(self.service.memes, 'search', side_effect=TimeoutError):
            state = self.create()
        self.assertEqual(state['execution'], 'completed')
        self.assertTrue(state['meme_error'])
        calls = len(self.model.calls)
        self.service.enqueue(state['id'], 'memes')
        self.service.queue.join()
        self.assertEqual(len(self.model.calls), calls)
        self.assertEqual(self.service.store.load(state['id'])['meme_status'], 'unreviewed')

    def test_failure_resumes_only_missing_stages(self):
        self.model.fail_stage = 'plain'
        state = self.create()
        self.assertEqual(state['execution'], 'failed')
        self.assertEqual(state['stages']['story']['status'], 'current')
        self.model.fail_stage = None
        count = len(self.model.calls)
        self.service.enqueue(state['id'], 'resume')
        self.service.queue.join()
        self.assertEqual(self.model.calls[count:], ['plain','humor','final'])
        self.assertEqual(self.service.store.load(state['id'])['execution'], 'completed')

    def test_revise_is_versioned_and_retry_keeps_feedback(self):
        state = self.create()
        old = self.service.store.folder(state['id']) / state['stages']['final']['file']
        content = old.read_bytes()
        self.model.fail_stage = 'final'
        self.service.enqueue(state['id'], 'revise', 'Сделай короче.')
        self.service.queue.join()
        self.model.fail_stage = None
        self.service.enqueue(state['id'], 'resume')
        self.service.queue.join()
        current = self.service.store.load(state['id'])
        self.assertEqual(current['stages']['final']['revision'], 2)
        self.assertIn('Правка.', current['result']['speech'])
        self.assertEqual(old.read_bytes(), content)
        self.assertEqual(current['stages']['facts']['revision'], 1)

    def test_selection_and_export_copy_only_when_allowed(self):
        state = self.create()
        self.assertFalse(state['candidates'][0]['allow_export'])
        state = self.service.select_meme(state['id'], state['candidates'][0]['id'])
        self.assertEqual(state['selected_meme']['status'], 'human_selected')
        folder = self.service.store.folder(state['id'])
        package = folder / state['result']['exports']['package.zip'].split('/files/')[1]
        with zipfile.ZipFile(package) as z:
            self.assertFalse(any(n.endswith('.jpg') for n in z.namelist()))
        state['candidates'][0]['allow_export'] = True
        self.service.store.save(state)
        state = self.service.select_meme(state['id'], state['candidates'][0]['id'])
        package = folder / state['result']['exports']['package.zip'].split('/files/')[1]
        with zipfile.ZipFile(package) as z:
            self.assertIn('meme.jpg', z.namelist())
            self.assertIn('![Мем](meme.jpg)', z.read('final.md').decode())
            self.assertEqual(z.testzip(), None)

    def test_dependencies_invalidate_and_new_versions_rebuild(self):
        state = self.create()
        self.service.enqueue(state['id'], 'from_facts', 'Проверь охват.')
        self.service.queue.join()
        current = self.service.store.load(state['id'])
        self.assertEqual(current['stages']['topics']['revision'], 1)
        self.assertEqual(current['stages']['facts']['revision'], 2)
        self.assertEqual(current['stages']['final']['dependencies']['facts'], 2)
        self.service.store.verify(current)

    def test_invalid_json_can_resume(self):
        with patch.object(self.model, 'request', return_value='not json'):
            state = self.create()
        self.assertEqual(state['execution'], 'failed')
        self.assertIn('JSON', state['error'])
        self.service.enqueue(state['id'], 'resume')
        self.service.queue.join()
        self.assertEqual(self.service.store.load(state['id'])['execution'], 'completed')

    def test_snapshot_and_external_edits_are_detected(self):
        state = self.create()
        folder = self.service.store.folder(state['id'])
        (folder/'inputs/prompts/stages.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'снимок'):
            self.service.store.verify(state)

    def test_reference_catalog_exclusions_dedup_and_snapshot(self):
        catalog = Path(self.temp.name)/'references.json'
        write(catalog, {'entries': [
            {'id':'good','text':'рейтинг база данных','url':'https://example.org','eligible':True},
            {'id':'duplicate','text':'рейтинг база данных','eligible':True},
            {'id':'bad','text':'рейтинг','eligible':False,'exclusion_reasons':['asr']} ]})
        self.config.data['reference_catalogs'] = [str(catalog)]
        state = self.create()
        selected = read(self.service.store.folder(state['id'])/'inputs/references.json')['selected']
        self.assertEqual([x['id'] for x in selected],['good'])
        catalog.write_text('{}')
        self.assertEqual(read(self.service.store.folder(state['id'])/'inputs/references.json')['selected'],selected)

    def test_store_rejects_missing_predecessors_and_modified_history(self):
        state = self.create()
        broken = copy.deepcopy(state)
        broken['stages']['facts']['status'] = 'stale'
        with self.assertRaisesRegex(ValueError, 'facts'):
            self.service.store.record(broken,'plain',{})
        folder = self.service.store.folder(state['id'])
        (folder/state['stages']['final']['file']).write_text('{}')
        with self.assertRaisesRegex(ValueError, 'правка'):
            self.service.store.verify(state)

    def test_full_chain_over_chat_transport_fixture(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        calls = []
        class Fixture(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                data = json.loads(payload['messages'][1]['content'])
                calls.append(data['stage'])
                value = response(data['stage'],data['brief'])
                output = json.dumps({'choices':[{'message':{'content':json.dumps(value)},'finish_reason':'stop'}]}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(output)
        server = HTTPServer(('127.0.0.1',0),Fixture)
        thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            with patch.dict(os.environ, {'REELS_API_URL':f'http://127.0.0.1:{server.server_port}/chat/completions','REELS_API_MODEL':'fixture','REELS_API_KEY':''}):
                self.service.model_factory = ChatAPI
                state = self.create()
                self.assertEqual(state['execution'],'completed')
                self.assertEqual(calls,list(STAGES))
                self.assertIsNotNone(state['events'][-1]['measurements']['elapsed_seconds'])
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_validation_rejects_new_facts_and_changed_hook(self):
        state = self.create()
        stages = {name:self.service.store.stage(state,name) for name in STAGES}
        value = copy.deepcopy(stages['final'])
        value['new_facts'] = ['Новая техническая деталь']
        brief = read(self.service.store.folder(state['id'])/'inputs/brief.json')
        with self.assertRaisesRegex(ValueError, 'facts'):
            validate('final',value,brief,stages)
        value['new_facts'] = []
        brief.update(author_hook='Другая реплика.', preserve_hook_verbatim=True)
        with self.assertRaisesRegex(ValueError, 'хук'):
            validate('final',value,brief,stages)

    def test_http_create_status_artifacts_and_traversal(self):
        server = make_server(self.service,0)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            req = Request(base+'/runs',json.dumps({'brief':'Рейтинг'}).encode(),{'Content-Type':'application/json'})
            with urlopen(req) as res:
                self.assertEqual(res.status,202)
                state = json.load(res)
            self.service.queue.join()
            with urlopen(base+'/runs/'+state['id']) as res:
                self.assertEqual(json.load(res)['execution'],'completed')
            with urlopen(base+'/runs/'+state['id']+'/artifacts') as res:
                self.assertTrue(json.load(res)['files'])
            with self.assertRaises(HTTPError) as error:
                urlopen(base+'/runs/'+state['id']+'/files/../../config.json')
            self.assertEqual(error.exception.code,400)
            req = Request(base+'/runs',b'{}',{'Content-Type':'application/json','Origin':'https://example.org'})
            with self.assertRaises(HTTPError):
                urlopen(req)
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_local_meme_adapter_contract_exclusion(self):
        request = dict(query='хитрый человек',hook='реплика',limit=5,exclude_ids=['kate-roll-safe'])
        state = self.create()
        self.assertEqual(Memes(self.config).search(request,self.service.store.folder(state['id'])),[])


class TransportTests(unittest.TestCase):
    def test_real_transport_against_local_fixture(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        seen = []
        class Fixture(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                payload = json.dumps({'choices':[{'message':{'content':'{"ok":true}'},'finish_reason':'stop'}], 'usage':{'total_tokens':7}}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(payload)
        server = HTTPServer(('127.0.0.1',0),Fixture)
        thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            with patch.dict(os.environ, {'REELS_API_URL':f'http://127.0.0.1:{server.server_port}/chat/completions','REELS_API_MODEL':'fixture','REELS_API_KEY':'test-key'}):
                model = ChatAPI()
                self.assertEqual(json.loads(model.request('JSON',{})), {'ok':True})
                self.assertEqual(model.last_usage, {'total_tokens':7})
                self.assertIsNotNone(model.last_seconds)
            self.assertEqual(seen[0]['model'],'fixture')
        finally:
            server.shutdown(); server.server_close(); thread.join()

    def test_insecure_remote_endpoint_rejected(self):
        with patch.dict(os.environ, {'REELS_API_URL':'http://example.org/chat','REELS_API_MODEL':'fixture'}):
            with self.assertRaises(ModelError): ChatAPI()


if __name__ == '__main__':
    unittest.main()
