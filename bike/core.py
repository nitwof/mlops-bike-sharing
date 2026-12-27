"""Forecast rentals at the start of an hour from calendar and past counts."""

import csv
import hashlib
import json
import math
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path('data/hour.csv')
BASE_END = '2012-06-11T00:00'
UPDATE_END = '2012-06-18T00:00'
CONTROL_END = '2012-06-25T00:00'
CONTROL = '2012-06-18T08:00'
CONTROL_START = UPDATE_END
FIELDS = {'dteday', 'hr', 'workingday', 'cnt'}


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def read_rows(path=DATA):
    rows = {}
    with Path(path).open(newline='', encoding='ascii') as source:
        reader = csv.DictReader(source)
        missing = FIELDS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'missing columns: {", ".join(sorted(missing))}')
        for row in reader:
            try:
                hour, work, count = (int(row[key]) for key in ('hr', 'workingday', 'cnt'))
                timestamp = f'{row["dteday"]}T{hour:02d}:00'
                parse_hour(timestamp)
                if work not in (0, 1) or count < 0 or timestamp in rows:
                    raise ValueError('invalid flag/count or duplicate hour')
            except (TypeError, ValueError) as exc:
                raise ValueError(f'line {reader.line_num}: {exc}') from exc
            rows[timestamp] = (bool(work), count)
    if not rows:
        raise ValueError('no observations')
    return rows


def parse_hour(value):
    if not isinstance(value, str):
        raise ValueError('timestamp must be a string')
    hour = datetime.fromisoformat(value)
    if hour.isoformat(timespec='minutes') != value or hour.tzinfo or hour.minute:
        raise ValueError('timestamp must be YYYY-MM-DDTHH:00 in the dataset calendar')
    return hour


def request_at(rows, timestamp):
    work, _ = rows[timestamp]
    lag_time = (parse_hour(timestamp) - timedelta(days=7)).isoformat(timespec='minutes')
    lag = rows.get(lag_time)
    return {'timestamp': timestamp, 'workingday': work, 'lag_week': lag[1] if lag else None}


def features(request, offset):
    if not isinstance(request, dict) or request.keys() != {'timestamp', 'workingday', 'lag_week'}:
        raise ValueError('expected timestamp, workingday and lag_week only')
    work, lag = request['workingday'], request['lag_week']
    if type(work) is not bool or (lag is not None and (type(lag) is not int or lag < 0)):
        raise ValueError('workingday must be boolean and lag_week a nonnegative integer or null')
    hour = (parse_hour(request['timestamp']).hour + offset) % 24
    return hour + 24 * work, lag


def fit(rows, until=BASE_END, ridge=1.0, kind='regression'):
    if until > CONTROL_START or kind not in ('weekly', 'regression') or not math.isfinite(ridge) or ridge <= 0:
        raise ValueError('invalid training cutoff, kind or regularization')
    times = sorted(time for time in rows if time < until)
    if not times:
        raise ValueError('empty training slice')
    mean = sum(rows[t][1] for t in times) / len(times)
    model = {'kind': kind, 'mean': mean, 'train_until': until, 'train_count': len(times)}
    if kind == 'weekly':
        return model
    # Ridge with a fixed global mean, a scaled weekly lag and one offset per group.
    # Eliminate the 48 group offsets from the normal equations before solving for the lag weight.
    groups = [[0, 0.0, 0.0] for _ in range(48)]
    squares, cross = ridge, 0.0
    for time in times:
        group, lag = features(request_at(rows, time), 0)
        x = (lag - mean) / 100 if lag is not None else 0.0
        y = rows[time][1] - mean
        stats = groups[group]
        stats[0] += 1
        stats[1] += x
        stats[2] += y
        squares += x * x
        cross += x * y
    for n, sx, sy in groups:
        squares -= sx * sx / (n + ridge)
        cross -= sx * sy / (n + ridge)
    slope = cross / squares
    model.update(ridge=ridge, slope=slope, offsets=[(sy - slope * sx) / (n + ridge) for n, sx, sy in groups])
    return model


def predict(model, request, *, hour_offset=0):
    group, lag = features(request, hour_offset)
    mean = model['mean']
    if model['kind'] == 'weekly':
        value = lag if lag is not None else mean
    else:
        x = (lag - mean) / 100 if lag is not None else 0.0
        value = mean + model['offsets'][group] + model['slope'] * x
    return round(max(0.0, float(value)), 6)


def control_times(rows):
    times = sorted(t for t in rows if CONTROL_START <= t < CONTROL_END)
    if not times:
        raise ValueError('empty control slice')
    return times


def score(model, rows):
    times = control_times(rows)
    errors = (abs(predict(model, request_at(rows, t)) - rows[t][1]) for t in times)
    total = round(math.fsum(errors), 6)
    return {'mae': total / len(times), 'count': len(times), 'sum_absolute_error': total}


def model_bytes(model):
    return (json.dumps(model, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode('ascii')


def write_model(path, model):
    Path(path).write_bytes(model_bytes(model))


def read_model(path):
    model = json.loads(Path(path).read_bytes())
    if not isinstance(model, dict) or model.get('kind') not in ('regression', 'weekly'):
        raise ValueError('unknown model kind')
    if not math.isfinite(model['mean']):
        raise ValueError('invalid mean')
    if model['kind'] == 'regression' and (not math.isfinite(model['slope']) or len(model['offsets']) != 48 or not all(map(math.isfinite, model['offsets']))):
        raise ValueError('invalid regression parameters')
    return model
