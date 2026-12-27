"""Повтор запросов к сервису: оповещение, поздние измерения и проверка отката."""

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from bike.core import read_rows, request_at
from bike.release import publish

UPSTREAM = 'http://127.0.0.1:18780'
EVIDENCE = Path('pilot-evidence')
WINDOW_SECONDS = 2
SLOTS = 4
SLO_ERROR_LIMIT = 0.25
ALERT_WINDOWS = 2


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def exchange(path, payload=None, *, timeout=2):
    request = Request(UPSTREAM + path)
    if payload is not None:
        request = Request(
            UPSTREAM + path, json.dumps(payload).encode(), {'Content-Type': 'application/json'}
        )
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            # Для счётчика ошибок нужен только статус. Тело ответа может быть не в JSON.
            return error.code, error.read().decode(errors='replace')


def ready():
    status, response = exchange('/ready')
    require(status == 200 and response.get('version'), 'Upstream is not ready')
    return response['version']


def record(payload, timeout=2):
    sent = utc_now()
    start = monotonic()
    status, response = exchange('/predict', payload, timeout=timeout)
    return {
        'sent_at': sent,
        'completed_at': utc_now(),
        'request': payload,
        'latency_ms': round((monotonic() - start) * 1000, 3),
        'http_status': status,
        'response': response,
    }


def save(name, value):
    EVIDENCE.mkdir(exist_ok=True)
    path = EVIDENCE / f'{name}.json'
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    return str(path)


def slo(rows):
    version = ready()
    payload = request_at(rows, '2012-07-02T08:00')
    malformed = {key: value for key, value in payload.items() if key != 'workingday'}
    windows, alerts = [], []
    streak, firing = 0, False
    origin = monotonic()
    for index, invalid_slots in enumerate(((), (1, 3), (1, 3), ())):
        start = origin + index * WINDOW_SECONDS
        end = start + WINDOW_SECONDS
        opened_at = utc_now()
        requests = []
        for slot in range(SLOTS):
            sleep(max(0, start + slot * WINDOW_SECONDS / SLOTS - monotonic()))
            remaining = end - monotonic()
            require(remaining > 0, 'Request would start after its window closed')
            entry = record(
                malformed if slot in invalid_slots else payload, timeout=min(remaining, 0.4)
            )
            require(monotonic() <= end, 'Request completed outside its replay window')
            requests.append(entry)
        sleep(max(0, end - monotonic()))
        errors = sum(not 200 <= entry['http_status'] < 300 for entry in requests)
        proportion = errors / len(requests)
        streak = streak + 1 if requests and proportion > SLO_ERROR_LIMIT else 0
        active = streak >= ALERT_WINDOWS
        closed_at = utc_now()
        if firing != active:
            alerts.append(
                {
                    'state': 'firing' if active else 'resolved',
                    'at': closed_at,
                    'window': index + 1,
                    'errors': errors,
                    'requests': len(requests),
                    'error_proportion': proportion,
                }
            )
        firing = active
        windows.append(
            {
                'window': index + 1,
                'opened_at': opened_at,
                'closed_at': closed_at,
                'errors': errors,
                'count': len(requests),
                'error_proportion': proportion,
                'consecutive_breaches': streak,
                'controlled_invalid_count': len(invalid_slots),
                'requests': requests,
            }
        )
    path = save(
        'week5-http-slo',
        {
            'upstream': UPSTREAM,
            'version': version,
            'slo': {
                'max_error_proportion': SLO_ERROR_LIMIT,
                'window_seconds': WINDOW_SECONDS,
                'consecutive_nonempty_breaches_to_fire': ALERT_WINDOWS,
                'denominator': 'all /predict HTTP responses from this replay; 4xx included',
                'scope': 'client-side teaching SLO, not a production availability SLI',
            },
            'windows': windows,
            'alert_events': alerts,
        },
    )
    require(
        [(e['window'], e['state']) for e in alerts] == [(3, 'firing'), (4, 'resolved')],
        f'Unexpected alert transitions: {path}',
    )
    for window in windows:
        for slot, entry in enumerate(window['requests']):
            if window['controlled_invalid_count'] and slot in (1, 3):
                require(
                    entry['http_status'] == 400, f'Invalid request did not get HTTP 400: {path}'
                )
            else:
                require(
                    entry['http_status'] == 200 and entry['response']['version'] == version,
                    f'Valid request failed or upstream version changed: {path}',
                )
    print(
        f'{path}: HTTP errors {[w["errors"] for w in windows]}/{SLOTS} per window, firing=3 resolved=4'
    )


def group(request):
    hour = int(request['timestamp'][11:13])
    return f'{"workday" if request["workingday"] else "nonworkday"}/{"morning" if hour < 12 else "afternoon"}'


def fetch(payloads, version):
    entries = []
    for payload in payloads:
        entry = record(payload)
        require(
            entry['http_status'] == 200 and entry['response']['version'] == version,
            f'Unexpected upstream status or version for {payload["timestamp"]}',
        )
        entries.append(entry)
    return entries


def mix_observe(rows):
    version = ready()
    cohorts = {}
    for name, first, last in [
        ('reference', '2012-07-02', '2012-07-09'),
        ('shifted', '2012-07-23', '2012-07-30'),
    ]:
        buckets = {}
        for timestamp in sorted(rows):
            if not first <= timestamp[:10] < last or timestamp[11:13] not in (
                '08',
                '09',
                '13',
                '14',
            ):
                continue
            payload = request_at(rows, timestamp)
            if payload['lag_week'] is not None:
                buckets.setdefault(group(payload), []).append(payload)
        payloads = []
        # В обоих потоках по 16 запросов. Меняем долю рабочих дней, сохраняя долю утренних часов.
        for key in (
            'workday/morning',
            'workday/afternoon',
            'nonworkday/morning',
            'nonworkday/afternoon',
        ):
            n = 4 if name == 'reference' else (6 if key.startswith('workday/') else 2)
            require(len(buckets.get(key, ())) >= n, f'Not enough replay rows: {name}/{key}')
            payloads.extend(buckets[key][:n])
        entries = fetch(payloads, version)
        cohorts[name] = {
            'range_start': first,
            'range_end_exclusive': last,
            'count': len(entries),
            'workday_count': sum(p['workingday'] for p in payloads),
            'workday_proportion': mean(p['workingday'] for p in payloads),
            'requests': entries,
        }
    path = save(
        'week5-input-mix-observed',
        {
            'version': version,
            'experiment': 'all-valid, controlled workday mix; separate from HTTP SLO replay',
            'cohorts': cohorts,
            'hypotheses_before_labels': [
                'Changing the workday share may change aggregate error even with stable within-group quality.',
                'Within comparable workday/hour groups the prediction error may also have changed.',
            ],
            'comparison_plan': 'After label release, compare MAE by workday and hour band and reweight shifted MAE to the reference group shares.',
        },
    )
    print(f'{path}: workday share 8/16 → 12/16; current-hour labels not emitted')


def labeled(entries, rows):
    return [{**entry, 'actual_count': rows[entry['request']['timestamp']][1]} for entry in entries]


def metrics(entries):
    errors = [abs(e['response']['prediction'] - e['actual_count']) for e in entries]
    return {
        'count': len(entries),
        'sum_absolute_error': sum(errors),
        'mae': mean(errors),
        'mean_actual_count': mean(e['actual_count'] for e in entries),
    }


def mix_labels(rows):
    source = EVIDENCE / 'week5-input-mix-observed.json'
    observed = json.loads(source.read_text())
    cohorts = {}
    for name, cohort in observed['cohorts'].items():
        entries = labeled(cohort['requests'], rows)
        buckets = {}
        for entry in entries:
            buckets.setdefault(group(entry['request']), []).append(entry)
        cohorts[name] = {
            'metrics': metrics(entries),
            'groups': {k: metrics(v) for k, v in buckets.items()},
            'labeled_requests': entries,
        }
    reference, shifted = cohorts['reference'], cohorts['shifted']
    require(
        reference['groups'].keys() == shifted['groups'].keys(),
        'Cohorts do not contain the same groups',
    )
    # Какой была бы ошибка второго потока при составе групп из первого?
    adjusted = (
        sum(
            group_metrics['count'] * shifted['groups'][key]['mae']
            for key, group_metrics in reference['groups'].items()
        )
        / reference['metrics']['count']
    )
    path = save(
        'week5-input-mix-labeled',
        {
            'observations': str(source),
            'labels_released_at': utc_now(),
            'version': observed['version'],
            'cohorts': cohorts,
            'shifted_mae_at_reference_group_weights': adjusted,
            'raw_mae_delta': shifted['metrics']['mae'] - reference['metrics']['mae'],
            'delta_at_reference_group_weights': adjusted - reference['metrics']['mae'],
            'limitations': 'Selected, separated July weeks; small groups (2–6), broad hour bands, no random assignment. Reweighting is descriptive and cannot identify the cause of within-group differences or establish production degradation.',
        },
    )
    print(
        f'{path}: MAE {reference["metrics"]["mae"]:.2f} → {shifted["metrics"]["mae"]:.2f}; shifted at reference weights {adjusted:.2f}'
    )


def costs():
    days, per_day = 30, 100_000
    labor_rate_cents, downtime_per_thousand_cents = 6000, 10000
    alternatives = {}
    for name, repair_minutes, incident_minutes, extra_compute_cents in (
        ('rollback_known_good', 15, 5, 0),
        ('fix_and_rebuild_before_releasing', 90, 60, 1200),
    ):
        affected = per_day * incident_minutes / 1440
        labor = repair_minutes * labor_rate_cents / 60
        impact = affected * downtime_per_thousand_cents / 1000
        alternatives[name] = {
            'engineer_minutes': repair_minutes,
            'degraded_minutes': incident_minutes,
            'expected_degraded_requests': round(affected, 2),
            'labor_usd': labor / 100,
            'impact_usd': round(impact / 100, 2),
            'extra_compute_usd': extra_compute_cents / 100,
            'incremental_total_usd': round((labor + impact + extra_compute_cents) / 100, 2),
        }
    return {
        'hypothetical_only': True,
        'days': days,
        'requests_per_day': per_day,
        'total_requests': days * per_day,
        'engineer_usd_per_hour': labor_rate_cents / 100,
        'impact_usd_per_1000_degraded_requests': downtime_per_thousand_cents / 100,
        'assumptions': 'One incident, uniform arrival rate, all requests in degraded minutes affected; common serving costs excluded. Impact is a scenario proxy, not measured customer loss.',
        'formulas': 'affected = requests_per_day * degraded_minutes / 1440; total = labor + extra compute + affected / 1000 * impact rate',
        'recovery_objective': 'Return to the known-good peak MAE (same paired test) within 10 minutes. At the assumed times, only rollback meets it.',
        'alternatives': alternatives,
        'tradeoff': 'Rollback restores service sooner if the known-good artifact is still compatible. Forward repair costs more; at these rates it would need at least the difference in expected benefit over the same period to break even. Neither cost includes unrelated planned model improvements.',
    }


def defense(rows, model):
    active = ready()
    if model is None:
        model = Path('state/release-artifacts') / f'{active}.json'
    good = hashlib.sha256(model.read_bytes()).hexdigest()
    require(active == good, 'Pass the currently active known-good, zero-offset model artifact')
    timestamps = [f'2012-07-{day:02d}T{hour:02d}:00' for day in range(16, 23) for hour in (7, 8, 9)]
    payloads = [request_at(rows, timestamp) for timestamp in timestamps]
    require(all(p['lag_week'] is not None for p in payloads), 'Missing lag in fixed defense sample')
    before = fetch(payloads, good)
    incident = uuid4().hex
    # Модель и запросы остаются теми же. Меняется только час, по которому выбирается поправка.
    bad_release = publish(model, f'defense-offset-{incident}', offset=1)
    try:
        bad = bad_release['version']
        require(bad != good, 'Offset release must have a distinct version')
        during = fetch(payloads, bad)
    finally:
        restored_release = publish(model, f'defense-rollback-{incident}')
    require(restored_release['version'] == ready() == good, 'Known-good version was not restored')
    after = fetch(payloads, good)
    representative = payloads.index(
        next(p for p in payloads if p['timestamp'] == '2012-07-16T08:00')
    )
    pairs = list(zip(before, during, after, strict=True))
    for normal, shifted, restored in pairs:
        hour = int(normal['request']['timestamp'][11:13])
        require(
            normal['response']['feature_hour'] == hour
            and shifted['response']['feature_hour'] == (hour + 1) % 24,
            'Incorrect feature-hour shift on otherwise unchanged request',
        )
        require(
            normal['response'] == restored['response'],
            'Restored response differs from known-good response',
        )
    example = pairs[representative]
    require(
        example[0]['response']['prediction'] != example[1]['response']['prediction'],
        'Representative peak prediction did not change',
    )
    stages = {}
    for name, entries in [('before', before), ('offset', during), ('restored', after)]:
        entries = labeled(entries, rows)
        stages[name] = {'metrics': metrics(entries), 'labeled_requests': entries}
    path = save(
        'week6-defense',
        {
            'upstream': UPSTREAM,
            'model': str(model),
            'known_good_sha256': good,
            'fixed_sample': '2012-07-16 through 2012-07-22, every day at 07:00, 08:00, 09:00; strictly after June control',
            'offset_release': bad_release,
            'restored_release': restored_release,
            'representative_same_request': dict(
                zip(('before', 'offset', 'restored'), example, strict=True)
            ),
            'stages': stages,
            'hypothesis_test': 'A real demand shift could change actual counts and residuals over time but cannot change feature_hour for the identical request. Paired versions replay identical inputs against identical actual counts; the observed hour shift isolates the serving defect, not historical demand trends.',
            'decision': 'Republish the same known-good artifact without retraining; test the restored version on every fixed morning-peak request.',
            'limitations': 'One July week and one service instance; rollback validation is not a long-term quality guarantee.',
            'costs': costs(),
        },
    )
    print(
        f'{path}: 21 paired requests per stage; MAE '
        + ' → '.join(f'{stage["metrics"]["mae"]:.2f}' for stage in stages.values())
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('week5-slo', 'week5-observe', 'week5-labels'):
        commands.add_parser(name)
    commands.add_parser('week6').add_argument(
        'active_model',
        type=Path,
        nargs='?',
        help='known-good artifact; defaults to the active registry artifact',
    )
    args = parser.parse_args()
    rows = read_rows()
    if args.command == 'week6':
        defense(rows, args.active_model)
    else:
        {'week5-slo': slo, 'week5-observe': mix_observe, 'week5-labels': mix_labels}[args.command](
            rows
        )


if __name__ == '__main__':
    main()
