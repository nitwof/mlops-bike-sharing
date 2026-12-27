"""Обновление прогноза: обучение, сравнение с действующей моделью и выпуск."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path

from airflow.exceptions import AirflowSkipException
from airflow.sdk import dag, get_current_context, task

from bike import core, release

UPDATES = Path('state/updates')
MODELS = Path('state/models')


def emit(event, **details):
    ti = get_current_context()['ti']
    record = dict(
        event=event, dag_run_id=ti.run_id, task_id=ti.task_id, try_number=ti.try_number, **details
    )
    path = UPDATES / ti.run_id / f'{ti.task_id}-{ti.try_number}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(record, sort_keys=True, allow_nan=False)
    path.write_text(data + '\n', encoding='utf-8')
    print(f'PILOT_UPDATE {data}', flush=True)
    return record


def same_inputs(spec):
    if core.digest(core.DATA) != spec['data_sha256']:
        raise ValueError('dataset changed since prepare')
    if core.digest(core.__file__) != spec['trainer_sha256']:
        raise ValueError('trainer changed since prepare')
    if core.digest(spec['reference_artifact']) != spec['reference_sha256']:
        raise ValueError('quality reference changed since prepare')


@dag(
    dag_id='bike_update',
    schedule=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=['bike-pilot'],
)
def bike_update():
    @task
    def prepare():
        conf = get_current_context()['dag_run'].conf
        case = conf.get('case')
        if case not in ('standard', 'over_regularized'):
            raise ValueError('choose the standard or over_regularized candidate')
        ridge = core.read_model(MODELS / 'chosen.json')['ridge'] if case == 'standard' else 1e9
        active = release.active_release()
        if active is None or active['hour_offset'] != 0:
            raise ValueError('update requires a known active, zero-offset model')
        specification = {
            'data_sha256': core.digest(core.DATA),
            'reference_sha256': active['model_sha256'],
            'reference_artifact': str(release.artifact_path(active['model_sha256'])),
            'trainer_sha256': core.digest(core.__file__),
            'train_before': core.UPDATE_END,
            'kind': 'regression',
            'ridge': ridge,
            'gate': {
                'metric': 'mae',
                'reference': 'active-when-prepared',
                'allowed_mae_increase': 0.0,
                'control_start': core.CONTROL_START,
                'control_end_exclusive': core.CONTROL_END,
            },
        }
        # После выпуска эталон для сравнения меняется. При повторе на тех же данных
        # это не должно менять идентификатор выпуска.
        logical_input = {k: v for k, v in specification.items() if not k.startswith('reference_')}
        logical_id = sha256(json.dumps(logical_input, sort_keys=True).encode('ascii')).hexdigest()
        return emit('prepared', case=case, logical_id=logical_id, specification=specification)

    @task(retries=1, retry_delay=timedelta(seconds=10))
    def train(prepared):
        ctx = get_current_context()
        ti = ctx['ti']
        spec = prepared['specification']
        same_inputs(spec)
        path = UPDATES / ti.run_id / 'candidate.json'
        reused = path.is_file()
        if not reused:
            rows = core.read_rows()
            model = core.fit(
                rows, until=spec['train_before'], ridge=spec['ridge'], kind=spec['kind']
            )
            temp = path.with_suffix('.tmp')
            core.write_model(temp, model)
            temp.replace(path)
        model = core.read_model(path)
        if (model['kind'], model['train_until'], model['ridge']) != (
            spec['kind'],
            spec['train_before'],
            spec['ridge'],
        ):
            raise ValueError(
                'persisted candidate does not match the prepared training specification'
            )
        details = dict(
            logical_id=prepared['logical_id'],
            artifact=str(path),
            artifact_sha256=core.digest(path),
            reused_artifact=reused,
            train_n=model['train_count'],
        )
        # Имитируем сбой после записи файла, но до подтверждения успеха задачи.
        if ctx['dag_run'].conf.get('fail_after_save') is True and ti.try_number == 1:
            emit('transient_failure_after_artifact_save', **details)
            raise RuntimeError(
                'pilot transient failure: candidate saved before training task completed'
            )
        return dict(emit('trained', **details), specification=spec)

    @task
    def evaluate(trained):
        spec = trained['specification']
        same_inputs(spec)
        if core.digest(trained['artifact']) != trained['artifact_sha256']:
            raise ValueError('candidate digest changed since training')
        rows = core.read_rows()
        reference = core.score(core.read_model(spec['reference_artifact']), rows)
        candidate = core.score(core.read_model(trained['artifact']), rows)
        if candidate['count'] != reference['count']:
            raise ValueError('quality comparison has inconsistent denominators')
        limit = reference['mae'] + spec['gate']['allowed_mae_increase']
        accepted = candidate['mae'] <= limit
        result = emit(
            'quality_accepted' if accepted else 'quality_rejected',
            logical_id=trained['logical_id'],
            artifact=trained['artifact'],
            artifact_sha256=trained['artifact_sha256'],
            n=candidate['count'],
            candidate=candidate,
            reference=reference,
            reference_sha256=spec['reference_sha256'],
            maximum_mae=limit,
        )
        if not accepted:
            raise AirflowSkipException(
                'candidate MAE exceeds the predeclared active-model quality gate'
            )
        return result

    @task
    def publish(evaluated):
        if core.digest(evaluated['artifact']) != evaluated['artifact_sha256']:
            raise ValueError('candidate digest changed since evaluation')
        event = release.publish(evaluated['artifact'], f"bike-update:{evaluated['logical_id']}")
        emit(
            'published' if event['changed'] else 'already_published',
            logical_id=evaluated['logical_id'],
            artifact_sha256=evaluated['artifact_sha256'],
            n=evaluated['n'],
            publication=event,
        )

    prepared = prepare()
    trained = train(prepared)
    publish(evaluate(trained))


bike_update()
