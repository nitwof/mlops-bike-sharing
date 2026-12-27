"""HTTP-сервис читает активную версию из реестра, не изменяя его."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from threading import Lock

from bike.core import digest, features, predict, read_model
from bike.release import active_release, artifact_path


class ModelCache:
    def __init__(self):
        self.lock = Lock()
        self.model_sha256 = None
        self.model = None

    def load(self):
        with self.lock:
            release = active_release()
            if release is None:
                return None
            model_sha256 = release['model_sha256']
            # При смене часовой поправки версия меняется, но файл модели остаётся прежним.
            if self.model_sha256 != model_sha256:
                path = artifact_path(model_sha256)
                if digest(path) != model_sha256:
                    raise ValueError('active artifact digest does not match release')
                self.model = read_model(path)
                self.model_sha256 = model_sha256
            return release, self.model


CACHE = ModelCache()


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def respond(self, status, payload):
        body = json.dumps(payload, allow_nan=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def load(self):
        try:
            current = CACHE.load()
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            self.log_error('Cannot load active release: %s', error)
            current = None
        if current is None:
            self.respond(503, {'error': 'no valid active model'})
        return current

    def do_GET(self):
        if self.path != '/ready':
            self.respond(404, {'error': 'not found'})
            return
        if (current := self.load()) is not None:
            release, _ = current
            self.respond(200, {key: release[key] for key in ('version', 'model_sha256')})

    def do_POST(self):
        if self.path != '/predict':
            self.respond(404, {'error': 'not found'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 4096:
                raise ValueError('expected a JSON body of 1–4096 bytes')
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError('incomplete request body')
            request = json.loads(body)
            group, _ = features(request, 0)
        except (ValueError, RecursionError, TimeoutError) as error:
            self.respond(400, {'error': str(error)})
            return
        if (current := self.load()) is not None:
            release, model = current
            offset = release['hour_offset']
            try:
                prediction = predict(model, request, hour_offset=offset)
            except (ValueError, OverflowError) as error:
                self.respond(400, {'error': str(error)})
                return
            self.respond(
                200,
                {
                    'prediction': prediction,
                    'version': release['version'],
                    'feature_hour': (group + offset) % 24,
                },
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=18780)
    args = parser.parse_args()
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
