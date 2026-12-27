"""Три запуска графа: сбой при обучении, повтор обновления и отказ по качеству."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from bike import core, release
from scripts.release_check import model_observation, record, require

AIRFLOW = 'http://127.0.0.1:8080'
MODEL = 'http://model:8780'
DAG = '/api/v2/dags/bike_update'
UPDATES = Path('state/updates')
TASKS = {'prepare', 'train', 'evaluate', 'publish'}


def api(path, *, token=None, payload=None):
    body = json.dumps(payload).encode('utf-8') if payload is not None else None
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = f'Bearer {token}'
    with urlopen(Request(AIRFLOW + path, data=body, headers=headers), timeout=5) as response:
        return response.status, json.load(response)


def connect():
    credentials = Path(os.environ['AIRFLOW_HOME']) / 'simple_auth_manager_passwords.json.generated'
    deadline = time.monotonic() + 90
    while True:
        try:
            password = json.loads(credentials.read_text(encoding='utf-8'))['pilot']
            _, authorization = api(
                '/auth/token', payload={'username': 'pilot', 'password': password}
            )
            token = authorization['access_token']
            _, version = api('/api/v2/version', token=token)
            status, details = api(DAG + '/tasks', token=token)
            graph = {
                task['task_id']: sorted(task['downstream_task_ids'] or ())
                for task in details['tasks']
            }
            if set(graph) == TASKS:
                return token, {
                    'version': version['version'],
                    'graph_http_status': status,
                    'graph': graph,
                }
        except (FileNotFoundError, URLError, TimeoutError, json.JSONDecodeError, KeyError) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(f'Airflow API or parsed DAG not available: {error}') from error
        if time.monotonic() >= deadline:
            raise RuntimeError('Airflow DAG tasks not available')
        time.sleep(1)


def task_snapshot(task):
    return {key: task[key] for key in ('task_id', 'state', 'try_number', 'start_date', 'end_date')}


def run(token, label, case, *, fail_after_save=False):
    run_id = f'pilot-{label}-{uuid4().hex}'
    runs = DAG + '/dagRuns'
    instance = f'{runs}/{run_id}'
    conf = {'case': case, 'fail_after_save': fail_after_save}
    status, created = api(
        runs, token=token, payload={'dag_run_id': run_id, 'logical_date': None, 'conf': conf}
    )
    require(created['dag_run_id'] == run_id, 'Airflow returned the wrong run ID')
    timeline = []
    previous = None
    elapsed = time.monotonic()
    while True:
        _, current = api(instance, token=token)
        _, collection = api(instance + '/taskInstances', token=token)
        tasks = {item['task_id']: task_snapshot(item) for item in collection['task_instances']}
        train = tasks.get('train', {})
        observed = (current['state'], train.get('state'), train.get('try_number'))
        if observed != previous:
            timeline.append(
                dict(
                    at=datetime.now(timezone.utc).isoformat(),
                    dag_state=observed[0],
                    train_state=observed[1],
                    train_try=observed[2],
                )
            )
            previous = observed
        if current['state'] in ('failed', 'success'):
            break
        require(time.monotonic() - elapsed < 90, f'Airflow run did not finish: {run_id}, {tasks}')
        time.sleep(0.75)
    directory = UPDATES / run_id
    events = {
        path.stem: json.loads(path.read_text(encoding='utf-8'))
        for path in directory.glob('*.json')
        if path.name != 'candidate.json'
    }
    require(
        current['state'] == 'success' and set(tasks) == TASKS,
        f'Airflow run {run_id} failed: {tasks}; task records: {events}',
    )
    history_status, tries = api(instance + '/taskInstances/train/tries', token=token)
    return {
        'dag_run_id': run_id,
        'conf': conf,
        'trigger_http_status': status,
        'state': current['state'],
        'tasks': tasks,
        'timeline': timeline,
        'train_history_http_status': history_status,
        'train_history': [task_snapshot(t) for t in tries['task_instances']],
        'events': events,
    }


def check_quality(run_record, accepted):
    events = run_record['events']
    preparation = events['prepare-1']['specification']
    evaluation = events['evaluate-1']
    candidate, reference = evaluation['candidate'], evaluation['reference']
    accepted_state = 'success' if accepted else 'skipped'
    require(run_record['tasks']['evaluate']['state'] == accepted_state, 'incorrect evaluate state')
    require(run_record['tasks']['publish']['state'] == accepted_state, 'incorrect publish state')
    require(
        evaluation['n'] == candidate['count'] == reference['count'] > 0,
        'incorrect control denominators',
    )
    require(
        evaluation['reference_sha256'] == preparation['reference_sha256'],
        'incorrect reference identity',
    )
    for score in (candidate, reference):
        require(
            score['mae'] == score['sum_absolute_error'] / evaluation['n'],
            'incorrect MAE calculation',
        )
    limit = reference['mae'] + preparation['gate']['allowed_mae_increase']
    require(
        evaluation['maximum_mae'] == limit and (candidate['mae'] <= limit) == accepted,
        'Airflow action contradicts the predeclared quality policy',
    )
    require(
        evaluation['event'] == ('quality_accepted' if accepted else 'quality_rejected'),
        'incorrect quality event',
    )
    require(
        core.digest(evaluation['artifact']) == evaluation['artifact_sha256'],
        'incorrect candidate digest',
    )
    return evaluation


def main():
    token, airflow = connect()
    require(airflow['version'] == '3.2.2', f"unexpected Airflow version: {airflow['version']}")
    require(
        airflow['graph']
        == {'prepare': ['train'], 'train': ['evaluate'], 'evaluate': ['publish'], 'publish': []},
        'unexpected Airflow task dependencies',
    )
    rows = core.read_rows()
    request = core.request_at(rows, core.CONTROL)
    start = model_observation(MODEL, request, 'state/models/weekly.json')
    original_history = release.history()
    accepted = run(token, 'accepted', 'standard', fail_after_save=True)
    evaluation = check_quality(accepted, True)
    first, second = (accepted['events'][key] for key in ('train-1', 'train-2'))
    require(
        first['event'] == 'transient_failure_after_artifact_save'
        and not first['reused_artifact']
        and second['event'] == 'trained'
        and second['reused_artifact']
        and first['artifact'] == second['artifact']
        and first['artifact_sha256'] == second['artifact_sha256']
        and accepted['tasks']['train']['try_number'] == 2
        and any(try_['try_number'] == 1 for try_ in accepted['train_history']),
        'Airflow did not retry the same task after persisting its intermediate artifact',
    )
    publication = accepted['events']['publish-1']['publication']
    after_accepted = release.history()
    require(
        publication['changed']
        and not publication['reused']
        and after_accepted[:-1] == original_history
        and after_accepted[-1]['run_id'] == publication['run_id']
        and after_accepted[-1]['model_sha256'] == evaluation['artifact_sha256'],
        'expected one atomic release',
    )
    active_path = release.artifact_path(evaluation['artifact_sha256'])
    active = model_observation(MODEL, request, active_path)
    accepted['serving'] = active

    replayed = run(token, 'replayed', 'standard')
    repeat = check_quality(replayed, True)
    repeated_publication = replayed['events']['publish-1']['publication']
    require(
        accepted['dag_run_id'] != replayed['dag_run_id']
        and repeat['logical_id'] == evaluation['logical_id']
        and repeat['artifact_sha256'] == evaluation['artifact_sha256']
        and repeat['candidate'] == evaluation['candidate']
        and repeated_publication['run_id'] == publication['run_id']
        and repeated_publication['reused']
        and not repeated_publication['changed']
        and release.history() == after_accepted,
        'repeating the same logical input duplicated or changed publication',
    )
    replayed['serving'] = model_observation(MODEL, request, active_path)

    rejected = run(token, 'rejected', 'over_regularized')
    poor = check_quality(rejected, False)
    require(
        poor['artifact_sha256'] != evaluation['artifact_sha256']
        and poor['n'] == evaluation['n']
        and poor['reference'] == evaluation['candidate']
        and poor['reference_sha256'] == evaluation['artifact_sha256']
        and 'publish-1' not in rejected['events']
        and release.history() == after_accepted,
        'rejected candidate changed the active release or control',
    )
    rejected['serving'] = model_observation(MODEL, request, active_path)
    require(
        active == replayed['serving'] == rejected['serving'],
        'serving changed after replay or reject',
    )
    record(
        'week4-update.json',
        {
            'airflow': airflow,
            'control_request': request,
            'before': start,
            'accepted': accepted,
            'replayed': replayed,
            'rejected': rejected,
            'active_artifact': str(active_path),
            'release_history': {'before': original_history, 'after': after_accepted},
        },
    )


if __name__ == '__main__':
    main()
