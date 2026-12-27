# Прогноз спроса на велопрокат

В 07:55 диспетчер запрашивает прогноз на 08:00–09:00 по всей сети Вашингтона. Неделю назад за этот час началась 651 поездка. Первая модель возвращает ровно это число. Регрессия учитывает ещё и то, рабочий ли сегодня день.

В [журнале проекта](project-journal.md) — сравнение моделей, решение о выпуске и разбор сбоя. Ниже — команды, чтобы повторить все шесть этапов. Для домашних заданий сделайте форк `mlops-practice`, а не этого проекта.

Скачайте [почасовые данные UCI](bike/DATA.md) в `data/hour.csv`. Запускайте команды из корня проекта в Bash. Для первого прогноза нужен Docker с Compose, со второго этапа — ещё и Python 3.14. Пример проверен на Linux x86_64.

Файлы с результатами ищите в `pilot-evidence/`, модели и историю выпусков — в `state/`.

## 1. Первый прогноз

```sh
bash scripts/start.sh
```

В `week1-start.json` найдите `request` и `prediction`. На 18 июня 2012 года, 08:00, прогноз — **651 поездка**. Столько же было 11 июня в 08:00. В [коде модели](bike/core.py) этот час ищется по дате: в ряду есть пропуски.

Скрипт повторяет расчёт в чистой копии, сравнивает ответы и сохраняет модель в `state/models/weekly.json`.

## 2. Сравнение моделей в ClearML

Освободите на диске Docker не менее 30 ГиБ. Если запущен ClearML из стартера, остановите его: оба проекта используют порты 18781–18783.

```sh
bash scripts/experiments.sh setup
bash scripts/experiments.sh start
bash scripts/experiments.sh track
```

Откройте [ClearML](http://127.0.0.1:18781), проект `UCI Bike Sharing/HW1`. У моделей `ridge-1` и `ridge-1000` различается только сила регуляризации. В обеих записях `control/count` должен быть равен 168. Сравните `control/mae`: меньшее значение у `ridge-1` (46,81 поездки за час).

```sh
bash scripts/experiments.sh restart
bash scripts/experiments.sh readback
bash scripts/experiments.sh stop
bash scripts/restore-check.sh
```

После пересоздания контейнеров `readback` скачивает обе модели, сверяет контрольные суммы и сохраняет победителя в `state/models/chosen.json`. Последняя команда повторяет обучение без ClearML. В `week2-clean-repeat.json` проверьте `model_bytes_equal: true`.

## 3. Выпуск и откат

Нужны `weekly.json` и `chosen.json` в `state/models/`. Начните с пустой истории выпусков. Если `state/release.db` уже есть, возьмите чистую копию проекта и перенесите в неё данные и обе модели.

```sh
export PILOT_UID=$(id -u)
mkdir -p pilot-evidence
docker compose -p mlops-bike-pilot -f compose.yaml -f compose.model.yaml up -d --build model
python3 -B -m scripts.release_check
```

До первого выпуска `/ready` отвечает HTTP 503. В `week3-release.json` сравните три ответа `/predict` на один запрос: **651 → 562,554745 → 651**. После отката должна вернуться и исходная версия. [Сервис](bike/serve.py) читает её из [реестра выпусков](bike/release.py). Оставьте сервис включённым.

## 4. Обновление через Airflow

[Граф обновления](dags/bike_update.py) добавляет к обучению ещё неделю. Для проверки нужна исходная модель после отката.

```sh
export PILOT_UID=$(id -u)
stack=(docker compose -p mlops-bike-pilot -f compose.yaml -f compose.model.yaml -f compose.airflow.yaml)
"${stack[@]}" up -d airflow
"${stack[@]}" exec -T airflow python -B -m scripts.update_check
"${stack[@]}" stop airflow
```

В `week4-update.json` проследите три запуска:

- `accepted` — обучение прервалось после записи модели. Повторная попытка использовала сохранённый файл и выпустила модель один раз.
- `replayed` — тот же граф прошёл заново без второго выпуска.
- `rejected` — у нового кандидата ошибка выше допустимой. Сервис продолжил отвечать прежней версией.

Для следующих опытов оставьте включённым только сервис модели.

## 5. Оповещение и качество прогноза

```sh
python3 -B -m bike.replay week5-slo
python3 -B -m bike.replay week5-observe
```

Первый опыт считает долю ответов HTTP 4xx и 5xx. При превышении 25 % в двух непустых двухсекундных окнах подряд срабатывает оповещение. В `week5-http-slo.json` оно появляется в третьем окне и снимается в четвёртом.

Во втором опыте все запросы корректны. В `week5-input-mix-observed.json` сравните доли рабочих дней. Запишите, чем можно объяснить изменение средней ошибки, прежде чем открывать фактические числа поездок.

```sh
python3 -B -m bike.replay week5-labels
```

В `week5-input-mix-labeled.json` сравните ошибку до и после пересчёта с прежними долями групп.

## 6. Сбой в утренний час пик

```sh
python3 -B -m bike.replay week6
docker compose -p mlops-bike-pilot -f compose.yaml -f compose.model.yaml stop model
```

В `week6-defense.json` откройте `representative_same_request`. У запроса на 08:00 меняется `feature_hour`, хотя время в запросе осталось прежним. По `stages` проверьте, вернулись ли после отката ответы на все 21 запрос. В `costs` сравните стоимость отката и исправления с пересборкой.

## Как повторить отдельный этап

После обновления на этапе 4 командой `python3 -B -m scripts.checkpoints` можно собрать шесть архивов в `pilot-evidence/checkpoints/`. Сохраните прежние архивы отдельно, если они нужны: команда заменяет их.

Если есть архив `weekN.tar.gz`, распакуйте его в пустой каталог, выполните `sha256sum -c SHA256SUMS` и следуйте его README. В архивах недель 5 и 6 уже есть обновлённая модель. Запускать Airflow заново не нужно. Перед сменой каталога остановите службы предыдущей копии: они занимают те же порты и используют то же имя проекта Compose.

Дополнительно: [выпуск и откат в Kubernetes](k3d/README.md) на моделях из этапа 3.
