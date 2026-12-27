"""Уточнение численного прогноза температуры на высоте двух метров."""

import json
from pathlib import Path


EXAMPLE = Path(__file__).with_name("example-v1")


def disagreement(gfs_c, cmc_k):
    """Разность двух прогнозов в десятых долях градуса Цельсия."""
    return round(10 * ((cmc_k - 273.15) - gfs_c))


def predict(model, request):
    gfs_c = request["gfs_temperature_sea"]
    diff = disagreement(gfs_c, request["cmc_0_0_0_2"])
    correction = model["offset"]
    for threshold, left, right in model["stumps"]:
        correction += left if diff <= threshold else right
    return gfs_c + correction


if __name__ == "__main__":
    model = json.loads((EXAMPLE / "model.json").read_text(encoding="utf-8"))
    request = json.loads((EXAMPLE / "request.json").read_text(encoding="utf-8"))
    print(f"temperature_c={predict(model, request):.3f}")
