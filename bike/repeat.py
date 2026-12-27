import json
from pathlib import Path
from time import perf_counter

from bike.core import (
    CONTROL,
    DATA,
    control_times,
    digest,
    fit,
    model_bytes,
    predict,
    read_model,
    read_rows,
    request_at,
    score,
)


def main():
    saved_path = Path('chosen.json')
    saved = read_model(saved_path)
    started = perf_counter()
    rows = read_rows()
    fit_started = perf_counter()
    replica = fit(rows, until=saved['train_until'], ridge=saved['ridge'], kind=saved['kind'])
    fit_seconds = perf_counter() - fit_started
    result, saved_result = score(replica, rows), score(saved, rows)
    assert result == saved_result
    assert model_bytes(replica) == saved_path.read_bytes(), 'chosen model is not byte reproducible'
    request = request_at(rows, CONTROL)
    print(
        json.dumps(
            {
                'artifact_sha256': digest(saved_path),
                'data_sha256': digest(DATA),
                'model_bytes_equal': True,
                'first_score': saved_result,
                'repeated_score': result,
                'control_ids': control_times(rows),
                'request': request,
                'prediction': predict(saved, request),
                'pure_fit_s': fit_seconds,
                'end_to_end_s': perf_counter() - started,
            },
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
