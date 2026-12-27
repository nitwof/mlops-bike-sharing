"""Verify a fresh scalar round trip, not just HTTP availability."""
from time import monotonic, sleep
from clearml import Task


def main():
    task = Task.init(project_name='Stand checks', task_name='scalar round trip',
                     reuse_last_task_id=False, auto_connect_arg_parser=False,
                     auto_connect_frameworks=False, auto_connect_streams=False,
                     auto_resource_monitoring=False)
    task_id = task.id
    try:
        task.get_logger().report_scalar('readiness', 'sentinel', 0.625, iteration=1)
    finally:
        task.close()
    deadline = monotonic() + 15
    while True:
        remote = Task.get_task(task_id=task_id)
        point = remote.get_reported_scalars().get('readiness', {}).get('sentinel')
        if point:
            if point['x'] != [1] or point['y'] != [0.625]:
                raise RuntimeError(f'Некорректная метрика в {task_id}')
            print(f'ClearML: запись и чтение метрики подтверждены ({task_id})')
            return
        if monotonic() >= deadline:
            raise TimeoutError(f'Нет контрольной точки в {task_id}')
        sleep(1)


if __name__ == '__main__':
    main()
