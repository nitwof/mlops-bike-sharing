"""HW1: compare two locally trained models, then recover both from ClearML."""

import argparse
import hashlib
import json
from math import fsum, isclose
from pathlib import Path
from shutil import copyfile
from struct import pack, unpack
from urllib.request import urlopen

from . import core

PROJECT = 'UCI Bike Sharing/HW1'
RIDGES = (1.0, 1000.0)
MODELS = Path('state/models')
EVIDENCE = Path('pilot-evidence/hw1')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(name, value):
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / name).write_text(
        json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8'
    )


def control_metadata(control):
    return {
        'control_start_inclusive': core.CONTROL_START,
        'control_end_exclusive': core.CONTROL_END,
        'control_count': len(control),
        'control_ids_sha256': hashlib.sha256(('\n'.join(control) + '\n').encode('ascii')).hexdigest(),
    }


def check_score(model, rows, control):
    result = core.score(model, rows)
    independent_sum = fsum(abs(core.predict(model, core.request_at(rows, t)) - rows[t][1]) for t in control)
    require(result['count'] == len(control), 'score used a different number of rows')
    require(isclose(result['sum_absolute_error'], independent_sum, rel_tol=1e-12), 'wrong MAE numerator')
    require(isclose(result['mae'], independent_sum / len(control), rel_tol=1e-12), 'wrong MAE')
    return result


def reject_bad_request(model):
    try:
        core.predict(model, {'timestamp': '2012-06-18T08:30', 'workingday': True, 'lag_week': 0})
    except ValueError:
        return
    raise ValueError('the model accepted a non-hourly timestamp')


def track(path, metadata, metric):
    from clearml import Task

    task = Task.init(
        project_name=PROJECT,
        task_name=path.stem,
        reuse_last_task_id=False,
        output_uri=True,
        auto_connect_arg_parser=False,
        auto_connect_frameworks=False,
        auto_connect_streams=False,
        auto_resource_monitoring=False,
    )
    task_id = task.id
    try:
        # Raw string representation round-trips exactly via ClearML hyperparameters.
        task.set_parameters_as_dict({'experiment': {k: str(v) for k, v in metadata.items()}})
        for name, value in metric.items():
            task.get_logger().report_scalar('control', name, value, iteration=0)
        require(task.upload_artifact('model', str(path), wait_on_upload=True), 'model upload failed')
    except Exception:
        task.mark_failed()
        raise
    finally:
        task.close()
    require(Task.get_task(task_id=task_id).status == 'completed', f'task {task_id} did not complete')
    return task_id


def train():
    rows = core.read_rows()
    control = core.control_times(rows)
    metadata = {
        **control_metadata(control),
        'training_code_sha256': core.digest(Path(core.__file__)),
        'driver_code_sha256': core.digest(Path(__file__)),
        'data_sha256': core.digest(core.DATA),
    }
    weekly_path = MODELS / 'weekly.json'
    weekly = core.read_model(weekly_path)
    require(weekly['kind'] == 'weekly', 'week 1 reference is not the weekly model')
    reject_bad_request(weekly)
    save('control-ids.json', control)
    copyfile(weekly_path, EVIDENCE / 'weekly.json')
    baseline = {
        'name': 'weekly',
        'parameters': {'kind': 'weekly', 'train_end_exclusive': core.BASE_END, **metadata},
        'metric': check_score(weekly, rows, control),
        'artifact_sha256': core.digest(weekly_path),
        'artifact_bytes': weekly_path.stat().st_size,
        'artifact': 'weekly.json',
    }
    candidates = []
    training_only = {t: row for t, row in rows.items() if t < core.BASE_END}
    for ridge in RIDGES:
        model = core.fit(rows, until=core.BASE_END, ridge=ridge)
        model_without_control = core.fit(training_only, until=core.BASE_END, ridge=ridge)
        require(core.model_bytes(model) == core.model_bytes(model_without_control), 'fit used rows beyond the training cutoff')
        reject_bad_request(model)
        name = f'ridge-{ridge:g}'
        path = MODELS / f'{name}.json'
        core.write_model(path, model)
        metric = check_score(core.read_model(path), rows, control)
        model_sha = core.digest(path)
        parameters = {
            **metadata,
            'kind': 'regression',
            'ridge': ridge,
            'train_end_exclusive': core.BASE_END,
            'artifact_sha256': model_sha,
            'artifact_bytes': path.stat().st_size,
            **metric,
        }
        task_id = track(path, parameters, metric)
        candidates.append({
            'name': name,
            'task_id': task_id,
            'parameters': parameters,
            'metric': metric,
            'artifact_sha256': model_sha,
            'artifact_bytes': path.stat().st_size,
            'artifact': path.name,
        })
    require(len({c['task_id'] for c in candidates}) == len(candidates), 'ClearML reused a task ID')
    save('before-restart.json', {'reference': baseline, 'candidates': candidates})
    save('checks.json', {
        'same_control_ids': metadata['control_ids_sha256'],
        'metric_components_recomputed_from_per_hour_predictions': True,
        'trained_with_and_without_post_cutoff_rows_identically': True,
        'non_hourly_timestamp_rejected': True,
    })


def recover(before_api, after_api):
    from clearml import Task

    require(before_api and after_api and before_api != after_api, 'API container was not recreated')
    before = json.loads((EVIDENCE / 'before-restart.json').read_text(encoding='utf-8'))
    rows = core.read_rows()
    require(core.digest(core.DATA) == before['reference']['parameters']['data_sha256'], 'data changed during restart')
    control = core.control_times(rows)
    recovered = []
    for expected in before['candidates']:
        task = Task.get_task(task_id=expected['task_id'])
        status = task.status
        require(status == 'completed', f'task {task.id} is {status}, not completed')
        parameters = task.get_parameters_as_dict()['experiment']
        require(parameters == {k: str(v) for k, v in expected['parameters'].items()}, f'parameters changed for {task.id}')
        scalars = task.get_reported_scalars()['control']
        for key, value in expected['metric'].items():
            require(scalars[key]['x'] == [0] and len(scalars[key]['y']) == 1, f'unexpected scalar series: {key}')
            # The server index stores scalar points as binary32; task parameters preserve the full value.
            indexed = unpack('!f', pack('!f', value))[0]
            require(scalars[key]['y'][0] == indexed, f'scalar changed for {task.id}: {key}')
        artifact = task.artifacts['model']
        downloaded = Path(artifact.get_local_copy(force_download=True, extract_archive=False, raise_on_error=True))
        actual_sha = core.digest(downloaded)
        require(actual_sha == expected['artifact_sha256'], f'file checksum changed for {task.id}')
        require(downloaded.stat().st_size == expected['artifact_bytes'], f'file size changed for {task.id}')
        metric = check_score(core.read_model(downloaded), rows, control)
        require(metric == expected['metric'], f'downloaded model scored differently for {task.id}')
        copyfile(downloaded, EVIDENCE / expected['artifact'])
        recovered.append({**expected, 'status': status, 'server_parameters': parameters, 'server_scalars': scalars})
    winner = min(recovered, key=lambda c: (c['metric']['mae'], c['artifact_bytes'], c['name']))
    copyfile(EVIDENCE / winner['artifact'], MODELS / 'chosen.json')
    copyfile(EVIDENCE / winner['artifact'], EVIDENCE / 'chosen.json')
    save('comparison.json', {
        'api_container_before': before_api,
        'api_container_after': after_api,
        'reference': before['reference'],
        'candidates': recovered,
        'selection_order': ['minimum control MAE', 'smaller artifact (bytes)', 'run name'],
        'chosen': {'task_id': winner['task_id'], 'artifact': 'chosen.json', 'sha256': winner['artifact_sha256']},
    })


def health(phase):
    endpoints = {
        'web': 'http://127.0.0.1:18781/',
        'api': 'http://127.0.0.1:18782/debug.ping',
        'files': 'http://127.0.0.1:18783/',
    }
    observed = {}
    for name, url in endpoints.items():
        with urlopen(url, timeout=5) as response:
            require(response.status == 200, f'ClearML {name} is not ready')
            observed[name] = {'url': url, 'status': response.status}
    save(f'health-{phase}.json', observed)


def reproduce(comparison_file):
    comparison = json.loads(comparison_file.read_text(encoding='utf-8'))
    chosen = comparison['chosen']
    candidate = next(c for c in comparison['candidates'] if c['task_id'] == chosen['task_id'])
    params = candidate['parameters']
    require(core.digest(core.DATA) == params['data_sha256'], 'reproduction used different data')
    require(core.digest(core.__file__) == params['training_code_sha256'], 'reproduction used different training code')
    require(core.digest(__file__) == params['driver_code_sha256'], 'reproduction used different experiment code')
    rows = core.read_rows()
    control = core.control_times(rows)
    require(all(params[k] == v for k, v in control_metadata(control).items()), 'reproduction changed control slice')
    model = core.fit(rows, until=params['train_end_exclusive'], ridge=params['ridge'], kind=params['kind'])
    metric = check_score(model, rows, control)
    model_sha = hashlib.sha256(core.model_bytes(model)).hexdigest()
    require(model_sha == chosen['sha256'] and metric == candidate['metric'], 'selected run was not reproduced')
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    core.write_model(EVIDENCE / 'reproduced.json', model)
    save('reproduction.json', {'task_id': chosen['task_id'], 'model_sha256': model_sha, 'metric': metric})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('train')
    recovery = actions.add_parser('recover')
    recovery.add_argument('before_api')
    recovery.add_argument('after_api')
    check = actions.add_parser('health')
    check.add_argument('phase', choices=('before', 'after'))
    repeat = actions.add_parser('reproduce')
    repeat.add_argument('comparison', nargs='?', default=EVIDENCE / 'comparison.json', type=Path)
    args = parser.parse_args()
    if args.action == 'train':
        train()
    elif args.action == 'recover':
        recover(args.before_api, args.after_api)
    elif args.action == 'reproduce':
        reproduce(args.comparison)
    else:
        health(args.phase)


if __name__ == '__main__':
    main()
