"""Подготовка примера автором; не вызывается при контрольном предсказании."""

import argparse
import csv
import hashlib
import json
from itertools import islice
from pathlib import Path
from urllib.request import Request, urlopen

from sklearn.ensemble import GradientBoostingRegressor

from baseline import disagreement


URL = "https://storage.yandexcloud.net/yandex-research/shifts/weather/canonical-partitioned-dataset.tar"
ETAG = '"1204c97a419e61a15f42ca35dd271650-891"'
# Начало CSV внутри несжатого TAR, длина префикса, SHA-256 этого префикса.
TRAIN = (1022132224, 1048576, "a1a34b58dc1ebf0143ac1662b4d39aea16f063d00b3cae25eb49ccbbcdbcafc6")
CONTROL = (7388014592, 16384, "15670a64d43a3a058b4cb27b4ca7ffd687a76bfe4ddc5d0b22ea1dd3348c3f0b")


def rows(source, count):
    start, size, digest = source
    request = Request(URL, headers={"If-Match": ETAG, "Range": f"bytes={start}-{start + size - 1}"})
    with urlopen(request, timeout=30) as response:
        if response.status != 206:
            raise ValueError("Сервер не предоставил диапазон байтов")
        data = response.read(size)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Префикс архива отличается от версии example-v1")
    lines = data[:data.rindex(b"\n")].decode("utf-8").splitlines()
    return list(islice(csv.DictReader(lines), count))


def forecasts(row):
    return {key: float(row[key]) for key in ("gfs_temperature_sea", "cmc_0_0_0_2")}


def feature(row):
    x = forecasts(row)
    return [disagreement(x["gfs_temperature_sea"], x["cmc_0_0_0_2"])]


def prepare(output):
    train, control = rows(TRAIN, 512), rows(CONTROL, 2)
    target = [float(row["fact_temperature"]) - float(row["gfs_temperature_sea"]) for row in train]
    reg = GradientBoostingRegressor(n_estimators=6, max_depth=1, min_samples_leaf=16,
                                    learning_rate=0.25, loss="squared_error", random_state=0)
    reg.fit([feature(row) for row in train], target)
    stumps = []
    for estimator, in reg.estimators_:
        tree = estimator.tree_
        left = tree.value[tree.children_left[0], 0, 0] * reg.learning_rate
        right = tree.value[tree.children_right[0], 0, 0] * reg.learning_rate
        stumps.append([float(tree.threshold[0]), float(left), float(right)])
    model = {"offset": float(reg.init_.constant_[0, 0]), "stumps": stumps}
    output.mkdir(parents=True, exist_ok=True)
    for name, value in (("model", model), ("request", forecasts(control[0]))):
        (output / f"{name}.json").write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    for row, correction in zip(control, reg.predict([feature(row) for row in control])):
        gfs = float(row["gfs_temperature_sea"])
        print(row["fact_time"], row["fact_latitude"], row["fact_longitude"],
              gfs, gfs + correction, row["fact_temperature"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="каталог для model.json и request.json")
    prepare(parser.parse_args().output)
