"""Rank next-track candidates in the start-v1 aggregate."""

import json
from pathlib import Path


MODEL = Path(__file__).parent / "start-v1" / "model.json"


def rank(frequencies):
    return [item for item, _ in sorted(frequencies, key=lambda pair: (-pair[1], pair[0]))]


def recommend(history, model):
    neighbors = model["neighbors"].get(str(history[-1]), ()) if history else ()
    candidates = rank(neighbors) + rank(model["popular"])
    return list(dict.fromkeys(candidates))[:5]


if __name__ == "__main__":
    with MODEL.open(encoding="utf-8") as source:
        print(json.dumps(recommend([7095297], json.load(source))))
