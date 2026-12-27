#!/usr/bin/env python3
"""Собирает для каждой недели код, инструкцию и модели, нужные к началу занятия."""

import io
import json
from pathlib import Path
import tarfile

from bike.core import digest

EVIDENCE = Path('pilot-evidence')
CHECKPOINTS = EVIDENCE / 'checkpoints'
COMMON = ['compose.yaml', 'bike/core.py', 'bike/DATA.md', '.gitignore']
START = ['bike/start.py', 'scripts/start.sh']
EXPERIMENT = START + [
    'bike/experiments.py',
    'bike/repeat.py',
    'scripts/experiments.sh',
    'scripts/restore-check.sh',
    'compose.clearml.yaml',
    'clearml/requirements.lock',
    'scripts/clearml.sh',
    'clearml/probe.py',
]
SERVE = ['bike/release.py', 'bike/serve.py', 'Dockerfile.service', 'compose.model.yaml']
RELEASE = SERVE + ['scripts/release_check.py']
UPDATE = RELEASE + ['dags/bike_update.py', 'scripts/update_check.py', 'compose.airflow.yaml']
REPLAY = SERVE + ['bike/replay.py']


def as_file(bundle, name, text):
    body = text.encode('utf-8')
    header = tarfile.TarInfo(name)
    header.size = len(body)
    bundle.addfile(header, io.BytesIO(body))


def main():
    book = Path('README.md').read_text(encoding='utf-8')
    stages = {}
    for section in book.split('\n## ')[1:]:
        number, separator, _ = section.partition('. ')
        if separator and number.isdigit():
            stages[int(number)] = section
    intro = (
        '# Прогноз спроса на велопрокат\n\n'
        'Восстановите [данные UCI](bike/DATA.md) в `data/hour.csv`. '
        'Запускайте команды из корня распакованного проекта в Bash '
        'на Linux x86_64 с Docker Compose и Python 3.14. '
        'Результаты сохраняются в `pilot-evidence/`.\n'
    )
    updated = Path(json.loads((EVIDENCE / 'week4-update.json').read_text())['active_artifact'])
    baseline = Path('state/models/weekly.json')
    chosen = Path('state/models/chosen.json')
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)
    resume = (
        'Перед шагом ниже запустите службу модели из чистого каталога:\n\n'
        '```sh\nexport PILOT_UID=$(id -u)\n'
        'python3 -B -m bike.release state/models/active.json checkpoint-update\n'
        'docker compose -p mlops-bike-pilot -f compose.yaml -f compose.model.yaml up -d --wait --build model\n```\n'
    )
    for number, (files, prelude, artifacts) in enumerate(
        [
            (START, '', []),
            (EXPERIMENT, '', [(baseline, str(baseline))]),
            (RELEASE, '', [(baseline, str(baseline)), (chosen, str(chosen))]),
            (
                UPDATE,
                'Сначала выполните раздел 3 ниже: он оставляет исходную версию активной.\n',
                [(baseline, str(baseline)), (chosen, str(chosen))],
            ),
            (REPLAY, resume, [(updated, 'state/models/active.json')]),
            (REPLAY, resume, [(updated, 'state/models/active.json')]),
        ],
        start=1,
    ):
        manifest = {}
        instructions = stages[number]
        if number == 4:
            instructions = stages[3] + '\n## ' + instructions
        target = CHECKPOINTS / f'week{number}.tar.gz'
        with tarfile.open(target, 'w:gz') as bundle:
            for source, dest in [(Path(s), s) for s in COMMON + files] + artifacts:
                bundle.add(source, arcname=dest)
                manifest[dest] = digest(source)
            as_file(bundle, 'README.md', intro + '\n' + prelude + '\n## ' + instructions)
            as_file(
                bundle,
                'SHA256SUMS',
                ''.join(f'{value}  {name}\n' for name, value in sorted(manifest.items())),
            )
        print(f'{digest(target)}  {target.name}')


if __name__ == '__main__':
    main()
