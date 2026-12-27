"""Проверка готовности и ответов на один запрос до выпуска, после него и после отката."""

from datetime import datetime, timezone
import json
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from bike import core, release

HOST = 'http://127.0.0.1:18780'
EVIDENCE = Path('pilot-evidence')


def call(base, path, *, payload=None, raw=None):
    if payload is not None:
        raw = json.dumps(payload).encode('utf-8')
    request = Request(base + path, data=raw, headers={'Content-Type': 'application/json'})
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        return {'http_status': response.status, 'body': json.load(response)}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def model_observation(base, request, model_path):
    model_sha = core.digest(model_path)
    expected = core.predict(core.read_model(model_path), request)
    ready = call(base, '/ready')
    prediction = call(base, '/predict', payload=request)
    require(
        ready['http_status'] == 200
        and ready['body']['version'] == model_sha
        and ready['body']['model_sha256'] == model_sha,
        f'unexpected readiness: {ready}',
    )
    require(
        prediction['http_status'] == 200
        and prediction['body']['version'] == model_sha
        and prediction['body']['prediction'] == expected
        and prediction['body']['feature_hour'] == core.parse_hour(request['timestamp']).hour,
        f'expected version {model_sha} and prediction {expected}, got {prediction}',
    )
    return {
        'ready': ready,
        'predict': prediction,
        'expected_prediction': expected,
        'source_artifact': str(model_path),
        'model_sha256': model_sha,
    }


def record(name, evidence):
    path = EVIDENCE / name
    path.write_text(
        json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8'
    )
    print(path, flush=True)


def main():
    rows = core.read_rows()
    request = core.request_at(rows, core.CONTROL)
    source = {
        'baseline': Path('state/models/weekly.json'),
        'chosen': Path('state/models/chosen.json'),
    }
    prefix = f'week3:{uuid4().hex}'
    evidence = {
        'started_at': datetime.now(timezone.utc).isoformat(),
        'url': HOST,
        'control_request': request,
        'observed_count': rows[core.CONTROL][1],
        'stages': [],
    }
    deadline = time.monotonic() + 30
    while True:
        try:
            evidence['before_first_release'] = call(HOST, '/ready')
            break
        except (URLError, ConnectionResetError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)
    require(
        evidence['before_first_release']['http_status'] == 503 and not release.history(),
        'week 3 starts with a running service and empty release history',
    )
    for stage in ('baseline', 'chosen', 'rollback'):
        model_path = source['baseline' if stage == 'rollback' else stage]
        model_sha = core.digest(model_path)
        event = release.publish(model_path, f'{prefix}:{stage}')
        stored = release.artifact_path(event['model_sha256'])
        stored_sha = core.digest(stored)
        require(
            event['changed'] and stored_sha == model_sha == event['version'],
            f'bad {stage} publication or stored artifact: {event}',
        )
        observation = model_observation(HOST, request, model_path)
        evidence['stages'].append(
            dict(
                observation,
                stage=stage,
                publication=event,
                stored_artifact=str(stored),
                stored_artifact_sha256=stored_sha,
            )
        )
    first, chosen, last = evidence['stages']
    require(
        first['predict'] == last['predict'], 'rollback did not restore the first control response'
    )
    require(
        chosen['expected_prediction'] != first['expected_prediction'],
        'control does not distinguish the releases',
    )
    malformed = b'{"timestamp":'
    invalid = dict(request, workingday='yes')
    evidence['malformed'] = [
        dict(call(HOST, '/predict', raw=malformed), raw_request=malformed.decode('ascii')),
        dict(call(HOST, '/predict', payload=invalid), request=invalid),
    ]
    require(
        all(response['http_status'] == 400 for response in evidence['malformed']),
        'malformed request accepted',
    )
    evidence['release_history'] = release.history()
    require(
        [row['run_id'] for row in evidence['release_history']]
        == [item['publication']['run_id'] for item in evidence['stages']],
        'unexpected release history',
    )
    record('week3-release.json', evidence)


if __name__ == '__main__':
    main()
