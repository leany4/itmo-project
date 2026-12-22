"""Native wire formats + full HTTP chains. All providers here are local fixtures."""
import copy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.error import URLError
from urllib.request import Request, urlopen

from app import make_server
from core import Config, ROOT, STAGES, Service, read, write
from providers import (ChatAPI, GeminiAPI, ModelError, OpenAIAPI, create_model,
                       profile_settings, public_profiles)
from test_service import response


def openai_response(text='{"ok":true}', **updates):
    result = dict(status='completed', model='gpt-fixture-revision', usage={'total_tokens':11},
                  output=[{'type':'reasoning'}, {'type':'message','content':[{'type':'output_text','text':text}]}])
    result.update(updates)
    return result


def gemini_response(text='{"ok":true}', **updates):
    result = dict(modelVersion='gemini-fixture-revision', usageMetadata={'totalTokenCount':13},
                  candidates=[{'finishReason':'STOP','content':{'parts':[
                      {'text':'not part of the final output','thought':True}, {'text':text}]}}])
    result.update(updates)
    return result


class LocalProvider:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.override = None
        self.fail_stage = None
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path.startswith('/responses'):
                    provider, data = 'openai', json.loads(payload['input'])
                elif self.path.startswith('/models/'):
                    provider, data = 'gemini', json.loads(payload['contents'][0]['parts'][0]['text'])
                else:
                    provider, data = 'chat_completions', json.loads(payload['messages'][1]['content'])
                owner.calls.append(dict(provider=provider, path=self.path, payload=payload, headers={k.lower():v for k,v in self.headers.items()}, data=data))
                status = 400 if owner.fail_stage is not None and data.get('stage') == owner.fail_stage else owner.status
                if owner.override is not None:
                    result = owner.override
                else:
                    value = response(data['stage'],data['brief'],bool(data.get('feedback'))) if 'stage' in data else {'ok':True}
                    text = json.dumps(value,ensure_ascii=False)
                    if provider == 'openai':
                        result = openai_response(text)
                    elif provider == 'gemini':
                        result = gemini_response(text)
                    else:
                        result = {'choices':[{'message':{'content':text},'finish_reason':'stop'}]}
                output = json.dumps(result,ensure_ascii=False).encode()
                self.send_response(status); self.end_headers(); self.wfile.write(output)
        self.server = HTTPServer(('127.0.0.1',0),Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.fixture = LocalProvider()
        self.env = patch.dict(os.environ, {'OPENAI_API_KEY':'gpt-test-secret','GEMINI_API_KEY':'gemini-test-secret'})
        self.env.start()

    def tearDown(self):
        self.env.stop(); self.fixture.close()

    def settings(self,provider):
        return dict(profile=provider, provider=provider, model='fixture',
                    url=self.fixture.url + ('/responses' if provider == 'openai' else '/models/fixture:generateContent'),
                    key_env='OPENAI_API_KEY' if provider=='openai' else 'GEMINI_API_KEY', json_mode=True, timeout=1)

    def test_openai_request_auth_json_usage_and_reported_model(self):
        model = create_model(self.settings('openai'))
        self.assertEqual(json.loads(model.request('Верни JSON',{'brief':'пример'})), {'ok':True})
        call = self.fixture.calls[-1]
        self.assertEqual(call['headers'].get('authorization'),'Bearer gpt-test-secret')
        self.assertNotIn('x-goog-api-key',call['headers'])
        self.assertEqual(call['payload']['text']['format'], {'type':'json_object'})
        self.assertFalse(call['payload']['store'])
        self.assertEqual(call['payload']['instructions'],'Верни JSON')
        self.assertEqual(model.last_usage,{'total_tokens':11})
        self.assertEqual(model.last_reported_model,'gpt-fixture-revision')

    def test_gemini_request_auth_json_usage_excludes_thought_parts(self):
        model = create_model(self.settings('gemini'))
        self.assertEqual(json.loads(model.request('Верни JSON',{'brief':'пример'})), {'ok':True})
        call = self.fixture.calls[-1]
        self.assertEqual(call['headers'].get('x-goog-api-key'),'gemini-test-secret')
        self.assertNotIn('authorization',call['headers'])
        self.assertNotIn('gemini-test-secret',call['path'])
        self.assertEqual(call['payload']['generationConfig']['responseMimeType'],'application/json')
        self.assertEqual(call['payload']['systemInstruction']['parts'][0]['text'],'Верни JSON')
        self.assertEqual(model.last_usage,{'totalTokenCount':13})
        self.assertEqual(model.last_reported_model,'gemini-fixture-revision')

    def test_provider_errors_are_bounded_and_do_not_expose_body(self):
        self.fixture.status = 401
        self.fixture.override = {'error':'gpt-test-secret gemini-test-secret sensitive provider body'}
        for provider in ('openai','gemini'):
            with self.subTest(provider=provider):
                with self.assertRaises(ModelError) as error:
                    create_model(self.settings(provider)).request('JSON',{})
                self.assertIn('401',str(error.exception))
                self.assertNotIn('secret',str(error.exception))
        self.assertEqual(len(self.fixture.calls),2)

    def test_transient_failure_has_three_attempts(self):
        self.fixture.status = 429
        with patch('providers.time.sleep') as sleep:
            with self.assertRaisesRegex(ModelError,'429'):
                create_model(self.settings('openai')).request('JSON',{})
        self.assertEqual(len(self.fixture.calls),3)
        self.assertEqual(sleep.call_count,2)

    def test_network_timeout_is_bounded_for_both_adapters(self):
        for provider in ('openai','gemini'):
            model = create_model(self.settings(provider))
            with patch.object(model.opener,'open',side_effect=URLError('private transport detail')) as opened:
                with patch('providers.time.sleep'):
                    with self.assertRaises(ModelError) as error:
                        model.request('JSON',{})
                self.assertEqual(opened.call_count,3)
                self.assertNotIn('private',str(error.exception))

    def test_incomplete_blocked_refused_and_wrong_envelopes(self):
        samples = [
            ('openai',openai_response(status='incomplete')),
            ('openai',openai_response(output=[{'type':'message','content':[{'type':'refusal','refusal':'private'}]}])),
            ('openai',gemini_response()),
            ('gemini',gemini_response(promptFeedback={'blockReason':'SAFETY'})),
            ('gemini',gemini_response(candidates=[{'finishReason':'MAX_TOKENS'}])),
            ('gemini',openai_response()),
        ]
        for provider,envelope in samples:
            with self.subTest(provider=provider,envelope=envelope):
                self.fixture.override = envelope
                with self.assertRaises(ModelError):
                    create_model(self.settings(provider)).request('JSON',{})

    def test_json_mode_can_be_disabled_and_token_limit_maps_per_provider(self):
        for provider in ('openai','gemini'):
            model = create_model(dict(self.settings(provider),json_mode=False,max_output_tokens=123))
            model.request('JSON',{})
            payload = self.fixture.calls[-1]['payload']
            if provider=='openai':
                self.assertNotIn('text',payload)
                self.assertEqual(payload['max_output_tokens'],123)
            else:
                self.assertNotIn('responseMimeType',payload['generationConfig'])
                self.assertEqual(payload['generationConfig']['maxOutputTokens'],123)


class ProfileTests(unittest.TestCase):
    def test_unknown_profile_and_provider_fail_without_fallback(self):
        config = {'default_model_profile':'gpt','model_profiles':{'gpt':{'provider':'openai'}}}
        with self.assertRaises(ModelError): profile_settings(config,'gemini')
        config['model_profiles']['gpt']['provider']='anything'
        with self.assertRaises(ModelError): profile_settings(config)

    def test_separate_keys_and_safe_public_profile_list(self):
        config = {'default_model_profile':'gpt','model_profiles':{
            'gpt':{'provider':'openai','model':'gpt-test'},'gemini':{'provider':'gemini','model':'models/gemini-test'}}}
        with patch.dict(os.environ,{'OPENAI_API_KEY':'only-gpt-key','GEMINI_API_KEY':'','OPENAI_MODEL':'','GEMINI_MODEL':''}):
            # Empty model env should not replace explicit model config: unset them here.
            os.environ.pop('OPENAI_MODEL'); os.environ.pop('GEMINI_MODEL')
            profiles = public_profiles(config)
            self.assertTrue(profiles['profiles'][0]['configured'])
            self.assertFalse(profiles['profiles'][1]['configured'])
            self.assertNotIn('only-gpt-key',json.dumps(profiles))
            settings = profile_settings(config,'gemini')
            self.assertEqual(settings['model'],'gemini-test')
            self.assertTrue(settings['url'].endswith('/models/gemini-test:generateContent'))
            self.assertNotIn('only-gpt-key',json.dumps(settings))

    def test_secrets_in_endpoint_are_rejected_before_snapshot(self):
        for url in ('https://user:secret@example.org/responses','https://example.org/responses?key=secret'):
            config = {'default_model_profile':'gpt','model_profiles':{'gpt':{'provider':'openai','url':url}}}
            with self.assertRaises(ModelError): profile_settings(config)


class MultiProviderServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fixture = LocalProvider()
        path = Path(self.temp.name)/'config.json'
        write(path,dict(runs_dir='runs',prompts_dir=str(ROOT/'prompts'), meme_catalog=str(ROOT/'data/memes.json'),
              default_model_profile='gpt',model_profiles={
                  'gpt':dict(provider='openai',model='gpt-fixture',url=self.fixture.url+'/responses'),
                  'gemini':dict(provider='gemini',model='gemini-fixture',url=self.fixture.url+'/models/{model}:generateContent')}))
        self.config = Config(path)
        self.env = patch.dict(os.environ,{'OPENAI_API_KEY':'gpt-test-secret','GEMINI_API_KEY':'gemini-test-secret'})
        self.env.start()
        os.environ.pop('OPENAI_MODEL',None); os.environ.pop('GEMINI_MODEL',None)
        self.service = Service(self.config)

    def tearDown(self):
        self.service.shutdown(); self.env.stop(); self.fixture.close(); self.temp.cleanup()

    def generate(self,profile):
        state = self.service.create({'brief':'Рейтинг и отсутствие ответов.','model_profile':profile})
        self.service.queue.join()
        return self.service.store.load(state['id'])

    def test_full_seven_stage_chain_for_each_provider_and_key_isolation(self):
        for profile,provider,key in [('gpt','openai','gpt-test-secret'),('gemini','gemini','gemini-test-secret')]:
            with self.subTest(profile=profile):
                state = self.generate(profile)
                self.assertEqual(state['execution'],'completed',state['error'])
                self.assertEqual(state['model']['profile'],profile)
                self.assertEqual(state['model']['provider'],provider)
                calls = [c for c in self.fixture.calls if c['provider']==provider]
                self.assertEqual([c['data']['stage'] for c in calls],list(STAGES))
                folder = self.service.store.folder(state['id'])
                for path in folder.rglob('*.json'):
                    self.assertNotIn(key,path.read_text(encoding='utf-8'))
                self.service.store.verify(state)

    def test_resume_and_revise_remain_pinned_after_config_and_env_change(self):
        self.fixture.fail_stage = 'plain'
        state = self.generate('gpt')
        self.assertEqual(state['execution'],'failed')
        snapshot = read(self.service.store.folder(state['id'])/'inputs/model.json')
        self.config.data['default_model_profile']='gemini'
        self.config.data['model_profiles']['gpt']['model']='replacement'
        os.environ['OPENAI_MODEL']='another-model'
        self.fixture.fail_stage=None
        self.service.enqueue(state['id'],'resume'); self.service.queue.join()
        self.service.enqueue(state['id'],'revise','Короче.'); self.service.queue.join()
        current = self.service.store.load(state['id'])
        self.assertEqual(current['execution'],'completed',current['error'])
        self.assertEqual(current['stages']['final']['revision'],2)
        self.assertTrue(all(c['provider']=='openai' and c['payload']['model']=='gpt-fixture' for c in self.fixture.calls))
        self.assertEqual(read(self.service.store.folder(state['id'])/'inputs/model.json'),snapshot)

    def test_new_default_applies_only_to_new_runs(self):
        self.config.data['default_model_profile']='gemini'
        state = self.service.create({'brief':'Поясни рейтинг.'})
        self.service.queue.join()
        self.assertEqual(state['model']['profile'],'gemini')

    def make_pre_provider_fixture(self):
        state = self.generate('gpt')
        folder = self.service.store.folder(state['id'])
        manifest=read(folder/'inputs/manifest.json')
        manifest.pop('model.json')
        (folder/'inputs/model.json').unlink()
        write(folder/'inputs/manifest.json',manifest)
        state.pop('model')
        for event in state['events']:
            if event.get('measurements'):
                event['measurements'].update(endpoint=self.fixture.url+'/chat',model='legacy-fixture')
        self.service.store.save(state)
        self.fixture.calls.clear()
        return state

    def test_legacy_run_continues_with_original_chat_protocol(self):
        state = self.make_pre_provider_fixture()
        with patch.dict(os.environ, {'REELS_API_URL':self.fixture.url+'/chat', 'REELS_API_MODEL':'legacy-fixture', 'REELS_API_KEY':''}):
            self.service.enqueue(state['id'],'revise','Короче.')
            self.service.queue.join()
        current=self.service.store.load(state['id'])
        self.assertEqual(current['execution'],'completed',current['error'])
        self.assertEqual([x['provider'] for x in self.fixture.calls],['chat_completions'])
        self.assertFalse((self.service.store.folder(state['id'])/'inputs/model.json').exists())

    def test_legacy_run_refuses_silent_model_replacement(self):
        state = self.make_pre_provider_fixture()
        with patch.dict(os.environ, {'REELS_API_URL':self.fixture.url+'/chat', 'REELS_API_MODEL':'different-model', 'REELS_API_KEY':''}):
            self.service.enqueue(state['id'],'revise','Короче.')
            self.service.queue.join()
        current=self.service.store.load(state['id'])
        self.assertEqual(current['execution'],'failed')
        self.assertIn('прежние',current['error'])
        self.assertEqual(self.fixture.calls,[])

    def test_unknown_profile_and_missing_configuration_make_no_provider_calls(self):
        with self.assertRaises(ModelError): self.generate('unknown')
        self.config.data['model_profiles']['gpt']['model']=''
        with self.assertRaises(ModelError): self.generate('gpt')
        self.assertEqual(self.fixture.calls,[])

    def test_models_endpoint_and_selection_via_http(self):
        server = make_server(self.service,0)
        thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            with urlopen(base+'/models') as res:
                models = json.load(res)
            self.assertEqual([x['id'] for x in models['profiles']],['gpt','gemini'])
            data = json.dumps({'brief':'SQL рейтинг','model_profile':'gemini'}).encode()
            req = Request(base+'/runs',data,{'Content-Type':'application/json'})
            with urlopen(req) as res:
                state=json.load(res)
            self.service.queue.join()
            self.assertEqual(self.service.store.load(state['id'])['model']['provider'],'gemini')
        finally:
            server.shutdown(); server.server_close(); thread.join()


if __name__=='__main__':
    unittest.main()
