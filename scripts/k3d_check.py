"""Сравнение ответов через Service в Kubernetes с ответами тех же моделей в Compose."""

import argparse
import json
from pathlib import Path
from shutil import copyfile
import subprocess as sp
from tempfile import TemporaryDirectory
from time import monotonic

from bike.core import digest

HERE = Path('pilot-evidence/k3d')
KUBE = ['state/k3d/bin/kubectl', '--kubeconfig=state/k3d/kubeconfig.yaml', '--namespace=bike-demo']
IMAGE = 'local/mlops-bike-k3d'
DEPLOY = 'deployment/bike'
PROBE = '''import json, sys, time, urllib.error, urllib.request
root = 'http://bike:8780'
req = urllib.request.Request(root + '/predict', data=sys.argv[1].encode(), headers={'Content-Type': 'application/json'})
target, known = sys.argv[2], json.loads(sys.argv[3])
deadline, refusals, history = time.monotonic() + 8, 0, []
while True:
    try:
        with urllib.request.urlopen(root + '/ready', timeout=2) as ready, urllib.request.urlopen(req, timeout=2) as answer:
            result = {'ready_status': ready.status, 'ready': json.load(ready),
                      'prediction_status': answer.status, 'prediction': json.load(answer)}
    except urllib.error.URLError as error:
        if not isinstance(error.reason, ConnectionRefusedError):
            raise
        refusals += 1
    else:
        r, p = result['ready']['version'], result['prediction']['version']
        if (result['ready_status'] != 200 or result['prediction_status'] != 200 or
                r not in known or result['ready'] != {'version': r, 'model_sha256': r} or
                result['prediction'] != known.get(p)):
            raise ValueError(f'Unexpected model or response: {result}')
        history.append({'ready_version': r, 'prediction_version': p, 'prediction': result['prediction']['prediction']})
        if r == p == target:
            print(json.dumps({**result, 'connection_refusals': refusals, 'route_observations': history}))
            break
    if time.monotonic() >= deadline:
        raise TimeoutError(f'ClusterIP did not reach expected release {target}: refusals={refusals}, responses={history}')
    time.sleep(0.2)
'''


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def kube(*args, check=True):
    return sp.run(KUBE + list(args), check=check, capture_output=True, timeout=50, text=True)


def kube_json(*args):
    return json.loads(kube(*args, '-o', 'json').stdout)


def save(name, value):
    HERE.mkdir(parents=True, exist_ok=True)
    (HERE / f'{name}.json').write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def build(reference):
    with TemporaryDirectory() as work:
        root = Path(work)
        (root / 'bike').mkdir()
        for name in ('core.py', 'release.py', 'serve.py'):
            copyfile(Path('bike') / name, root / 'bike' / name)
        for name, stage in (('weekly', 'baseline'), ('chosen', 'chosen')):
            model = Path(f'state/models/{name}.json')
            require(
                digest(model) == reference[stage]['version'], f'{model} is not the Compose release'
            )
            copyfile(model, root / 'model.json')
            sp.run(
                ['docker', 'build', '-f', 'k3d/Dockerfile', '-t', f'{IMAGE}:{name}', str(root)],
                check=True,
            )


def observations(request, expected, previous):
    models = {model['version']: model for model in (expected, previous) if model is not None}
    return json.loads(
        kube(
            'exec',
            DEPLOY,
            '--',
            'python',
            '-B',
            '-c',
            PROBE,
            json.dumps(request),
            expected['version'],
            json.dumps(models),
        ).stdout
    )


def rollout():
    return kube('rollout', 'status', DEPLOY, '--timeout=30s').stdout.strip()


def change(image, path):
    container = {
        'name': 'model',
        'image': f'{IMAGE}:{image}',
        'readinessProbe': {'httpGet': {'path': path}},
    }
    patch = {'spec': {'template': {'spec': {'containers': [container]}}}}
    return kube('patch', DEPLOY, '--type=strategic', '-p', json.dumps(patch)).stdout.strip()


def run(request, reference):
    events = {}
    start = monotonic()

    def record(stage, expected, previous=None, **details):
        target = kube_json('get', DEPLOY)
        result = observations(request, expected, previous)
        events[stage] = {
            'seconds_since_start': round(monotonic() - start, 3),
            'revision': target['metadata']['annotations']['deployment.kubernetes.io/revision'],
            'requested_image': target['spec']['template']['spec']['containers'][0]['image'],
            'result': result,
            **details,
        }
        save('release', {'request': request, 'stages': events})

    kube('create', 'namespace', 'bike-demo')
    kube('apply', '-f', 'k3d/model.yaml')
    record('baseline', reference['baseline'], rollout=rollout())
    change('chosen', '/not-ready')
    negative = kube('rollout', 'status', DEPLOY, '--timeout=7s', check=False)
    require(
        negative.returncode == 1 and 'timed out' in negative.stderr,
        f'unexpected failed rollout result: {negative.stderr}',
    )
    failures = [
        item['message']
        for item in kube_json('get', 'events', '--field-selector=reason=Unhealthy')['items']
        if 'Readiness probe failed' in item.get('message', '') and '404' in item['message']
    ]
    require(failures, 'the Deployment did not report the expected readiness probe failure')
    record('bad-readiness', reference['baseline'], rollout_timeout=True, probe_events=failures)
    change('chosen', '/ready')
    record('updated', reference['chosen'], reference['baseline'], rollout=rollout())
    kube('rollout', 'undo', DEPLOY, f"--to-revision={events['baseline']['revision']}")
    record('rollback', reference['rollback'], reference['chosen'], rollout=rollout())
    print(f'{HERE / "release.json"}: four responses verified against the Compose control')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build', 'run'))
    args = parser.parse_args()
    compose = json.loads(Path('pilot-evidence/week3-release.json').read_text())
    reference = {stage['stage']: stage['predict']['body'] for stage in compose['stages']}
    if args.action == 'build':
        build(reference)
    else:
        run(compose['control_request'], reference)


if __name__ == '__main__':
    try:
        main()
    except sp.CalledProcessError as error:
        if error.stderr:
            print(error.stderr, end='')
        raise
