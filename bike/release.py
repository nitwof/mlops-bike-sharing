"""Реестр выпусков: файлы моделей хранятся по SHA-256, история переключений — в SQLite."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from bike.core import digest, model_bytes, read_model

DB = Path('state/release.db')
ARTIFACTS = Path('state/release-artifacts')
FIELDS = 'run_id, version, model_sha256, hour_offset, previous_version, published_at'


def _connect(*, read_only=False):
    if read_only:
        db = sqlite3.connect(f'{DB.resolve().as_uri()}?mode=ro', uri=True)
    else:
        db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    return db


def _active(db):
    return db.execute(
        f'SELECT {FIELDS} FROM publication WHERE changed = 1 ORDER BY seq DESC LIMIT 1'
    ).fetchone()


def active_release():
    if not DB.exists():
        return None
    with closing(_connect(read_only=True)) as db:
        row = _active(db)
        return dict(row) if row is not None else None


def history():
    if not DB.exists():
        return []
    with closing(_connect(read_only=True)) as db:
        return [
            dict(row)
            for row in db.execute(
                f'SELECT {FIELDS} FROM publication WHERE changed = 1 ORDER BY seq'
            )
        ]


def artifact_path(model_sha256):
    return ARTIFACTS / f'{model_sha256}.json'


def _store(path, contents, model_sha256):
    if path.exists():
        if digest(path) != model_sha256:
            raise ValueError(f'corrupt immutable artifact: {path}')
        return
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(contents)
            temporary.flush()
            os.fchmod(temporary.fileno(), 0o644)
            os.fsync(temporary.fileno())
            temporary_path.replace(path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary_path.unlink(missing_ok=True)


def publish(path_to_model, run_id, *, offset=0):
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError('run_id must be a nonempty string')
    if type(offset) is not int or not 0 <= offset < 24:
        raise ValueError('hour offset must be an integer in [0, 23]')
    contents = model_bytes(read_model(path_to_model))
    model_sha256 = sha256(contents).hexdigest()
    # Две настройки часа могут давать разные прогнозы с одним и тем же файлом модели.
    version = (
        sha256(f'{model_sha256}:hour_offset={offset}'.encode('ascii')).hexdigest()
        if offset
        else model_sha256
    )
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with closing(_connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS publication (
            seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
            version TEXT NOT NULL, model_sha256 TEXT NOT NULL, hour_offset INTEGER NOT NULL,
            previous_version TEXT, published_at TEXT NOT NULL,
            changed INTEGER NOT NULL CHECK (changed IN (0, 1))
        )''')
        db.execute(
            'CREATE INDEX IF NOT EXISTS publication_active ON publication(seq) WHERE changed = 1'
        )
        active = _active(db)
        active_version = active['version'] if active else None
        previous = db.execute(
            f'SELECT {FIELDS} FROM publication WHERE run_id = ?', (run_id,)
        ).fetchone()
        if previous is not None:
            if previous['version'] != version:
                raise ValueError(f'run_id {run_id!r} already associated with another release')
            return dict(previous, changed=False, reused=True, active_version=active_version)
        _store(artifact_path(model_sha256), contents, model_sha256)
        event = dict(
            run_id=run_id,
            version=version,
            model_sha256=model_sha256,
            hour_offset=offset,
            previous_version=active_version,
            published_at=datetime.now(timezone.utc).isoformat(),
        )
        changed = active_version != version
        db.execute(
            '''INSERT INTO publication
            (run_id, version, model_sha256, hour_offset, previous_version, published_at, changed)
            VALUES (:run_id, :version, :model_sha256, :hour_offset, :previous_version, :published_at, :changed)
        ''',
            dict(event, changed=int(changed)),
        )
        return dict(event, changed=changed, reused=False, active_version=version)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('model', nargs='?')
    parser.add_argument('run_id', nargs='?')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--history', action='store_true')
    args = parser.parse_args()
    if args.history:
        if args.model is not None or args.run_id is not None or args.offset:
            parser.error('--history does not take a model, run_id or offset')
        result = history()
    elif args.model is not None and args.run_id is not None:
        result = publish(args.model, args.run_id, offset=args.offset)
    else:
        parser.error('specify --history or MODEL RUN_ID')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
