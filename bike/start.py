import argparse
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from bike.core import CONTROL, DATA, UPDATE_END, digest, features, fit, predict, read_rows, request_at, score, write_model


def verify(rows):
    # Monday 08:00 points to 168 hours earlier, not to the 168th previous row.
    mini = {'2012-06-11T08:00': (True, 123), '2012-06-18T08:00': (True, 912)}
    request = request_at(mini, CONTROL)
    assert features(request, 0) == (32, 123)
    del mini['2012-06-11T08:00']
    assert features(request_at(mini, CONTROL), 0) == (32, None)
    with TemporaryDirectory() as tmp:
        bad = Path(tmp) / 'invalid.csv'
        with DATA.open(newline='') as source, bad.open('w', newline='') as dest:
            reader = csv.DictReader(source)
            writer = csv.DictWriter(dest, [name for name in reader.fieldnames if name != 'cnt'], extrasaction='ignore')
            writer.writeheader()
            writer.writerow(next(reader))
        try:
            read_rows(bad)
        except ValueError as exc:
            assert 'missing columns: cnt' in str(exc)
            error = str(exc)
        else:
            raise AssertionError('missing target passed validation')
    small = {
        '2012-06-11T08:00': (True, 10), '2012-06-18T08:00': (True, 13),
        '2012-06-11T09:00': (True, 20), '2012-06-18T09:00': (True, 15),
    }
    assert score(fit(small, until=UPDATE_END, kind='weekly'), small) == {'mae': 4.0, 'count': 2, 'sum_absolute_error': 8.0}
    return {'correct_rows': len(rows), 'invalid_input_rejected': error, 'feature_test': 'same wall-clock hour seven days earlier; missing lag stays null', 'manual_mae': '(3 + 5) / 2 = 4'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--write-weekly', type=Path)
    parser.add_argument('--checks', action='store_true')
    args = parser.parse_args()
    rows = read_rows()
    model = fit(rows, kind='weekly')
    if args.write_weekly:
        write_model(args.write_weekly, model)
    request = request_at(rows, CONTROL)
    out = {'data_sha256': digest(DATA), 'model': model, 'request': request, 'prediction': predict(model, request)}
    if args.checks:
        out['checks'] = verify(rows)
        out['weekly_control_score'] = score(model, rows)
    print(json.dumps(out, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
