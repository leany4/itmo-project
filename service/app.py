"""Loopback-only HTTP service with a single generation worker, Python 3.10+."""
import argparse
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from core import Config, ROOT, Service, require
from providers import ModelError, public_profiles


def make_server(service, port=8765):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # no brief, credentials, or query strings in access logs

        def send(self, code, body, content_type='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: http://localhost:* http://127.0.0.1:*; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.dispatch('GET')

        def do_POST(self):
            self.dispatch('POST')

        def dispatch(self, method):
            try:
                # Reject cross-origin writes and DNS rebinding to the local service.
                require(self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}', 'Откройте страницу через 127.0.0.1.')
                if method == 'POST':
                    origin = self.headers.get('Origin')
                    require(origin in (None, f'http://127.0.0.1:{self.server.server_port}'), 'Другой origin запрещён.')
                    require(self.headers.get('Content-Type', '').split(';')[0] == 'application/json', 'Нужен application/json.')
                    length = int(self.headers.get('Content-Length', '0'))
                    require(0 < length <= 128 * 1024, 'Неверный размер запроса.')
                    data = json.loads(self.rfile.read(length))
                    require(isinstance(data, dict), 'Нужен JSON-объект.')
                path = unquote(urlsplit(self.path).path)
                if method == 'GET' and path in ('/', '/ui.js', '/style.css'):
                    filename = {'/': 'index.html', '/ui.js': 'ui.js', '/style.css': 'style.css'}[path]
                    return self.send(200, (ROOT / filename).read_bytes(), mimetypes.guess_type(filename)[0] + '; charset=utf-8')
                if method == 'GET' and path == '/health':
                    models = public_profiles(service.config.data)
                    return self.send(200, {'status': 'ok', 'scope': 'local', 'model_configured': any(p['configured'] for p in models['profiles'])})
                if method == 'GET' and path == '/models':
                    return self.send(200, public_profiles(service.config.data))
                if method == 'POST' and path == '/runs':
                    return self.send(202, service.create(data))
                parts = path.strip('/').split('/')
                require(len(parts) >= 2 and parts[0] == 'runs', 'Маршрут не найден.')
                run_id = parts[1]
                with service.lock:
                    state = service.store.load(run_id)
                if len(parts) == 2 and method == 'GET':
                    return self.send(200, state)
                if len(parts) == 3 and parts[2] == 'artifacts' and method == 'GET':
                    folder = service.store.folder(run_id)
                    files = [p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file() and p.suffix != '.tmp']
                    return self.send(200, {'files': [{'name': name, 'url': f'/runs/{run_id}/files/{name}'} for name in sorted(files)]})
                if len(parts) >= 4 and parts[2] == 'files' and method == 'GET':
                    folder = service.store.folder(run_id).resolve()
                    target = folder.joinpath(*parts[3:]).resolve()
                    require(target.is_relative_to(folder), 'Путь вне прогона.')
                    require(target.suffix.lower() in ('.json', '.md', '.txt', '.zip', '.jpg', '.jpeg', '.png', '.webp', '.gif'), 'Тип файла недоступен.')
                    if not target.is_file():
                        raise FileNotFoundError()
                    return self.send(200, target.read_bytes(), mimetypes.guess_type(target.name)[0] or 'application/octet-stream')
                if len(parts) == 3 and method == 'POST':
                    action = parts[2]
                    if action == 'select-meme':
                        return self.send(200, service.select_meme(run_id, data.get('id')))
                    if action in ('revise', 'retry', 'memes'):
                        selected_action = data.get('action', 'resume') if action == 'retry' else action
                        feedback = data.get('feedback', '')
                        require(isinstance(feedback, str) and len(feedback) <= 20000, 'Слишком длинное замечание.')
                        return self.send(202, service.enqueue(run_id, selected_action, feedback))
                self.send(404, {'error': 'Маршрут не найден.'})
            except FileNotFoundError:
                self.send(404, {'error': 'Файл или запуск не найден.'})
            except ModelError as exc:
                self.send(400, {'error': str(exc)})
            except (ValueError, KeyError, TypeError):
                # Client validation messages are safe; no raw request/provider payloads.
                self.send(400, {'error': 'Неверный запрос или действие недоступно в текущем состоянии.'})
            except Exception:
                self.send(500, {'error': 'Ошибка сервиса. Сохранённые этапы доступны после перезапуска.'})

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    service = Service(Config(args.config))
    server = make_server(service, args.port)
    print(f'Откройте http://127.0.0.1:{server.server_port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.shutdown()


if __name__ == '__main__':
    main()
