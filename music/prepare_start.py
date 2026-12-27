"""Recreate the start-v1 aggregate on the author's machine; writes JSON to stdout."""

import hashlib
import json
from collections import Counter, defaultdict
from itertools import groupby, pairwise
from operator import itemgetter
from tempfile import TemporaryFile
from urllib.request import Request, urlopen

import pyarrow.parquet as pq


SOURCE = (
    "https://huggingface.co/datasets/yandex/yambda/resolve/"
    "4dcfdd370180347ac75f6ece07d76cac196e3da4/flat/50m/listens.parquet"
)
SIZE = 369110332
# First three column chunks in row group 0, and the footer of this exact file.
PARTS = (
    (0, 1976740, "4d04d03e1eb496c6aafbe66030541a5e6453ea7ac78bb32ed7e53a3b27e8fa87"),
    (SIZE - 262144, SIZE - 1, "6d709452258d08936abbe1ba45894e4593609daf5badb1eacc9137a9c8c07946"),
)
CUTOFF = 18_000_000
CONTROL = 7_095_297


def first_group():
    with TemporaryFile() as sparse:
        for start, end, digest in PARTS:
            request = Request(f"{SOURCE}?start={start}", headers={"Range": f"bytes={start}-{end}"})
            with urlopen(request, timeout=60) as response:
                if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{SIZE}":
                    raise ValueError("Source did not return the pinned byte range")
                block = response.read(end - start + 1)
            if hashlib.sha256(block).hexdigest() != digest:
                raise ValueError("Yambda source range checksum mismatch")
            sparse.seek(start)
            sparse.write(block)
        sparse.seek(0)
        data = pq.ParquetFile(sparse).read_row_group(0, columns=["uid", "timestamp", "item_id"]).to_pydict()
    return zip(data["uid"], data["timestamp"], data["item_id"], strict=True)


def make_model():
    rows = list(first_group())
    final_uid = rows[-1][0]  # The final user's sequence may continue into the next row group.
    popularity = Counter()
    transitions = Counter()
    listeners = Counter()
    targets = Counter()
    for uid, group in groupby(rows, key=itemgetter(0)):
        if uid == final_uid:
            break
        history = [(time, item) for _, time, item in group]
        training = [item for time, item in history if time < CUTOFF]
        popularity.update(training)
        local = Counter(pairwise(training))
        transitions.update(local)
        listeners.update(local.keys())
        for (_, previous), (time, item) in pairwise(history):
            if previous == CONTROL and time >= CUTOFF:
                targets[item] += 1

    def ranked(counts):
        return sorted(counts, key=lambda item: (-counts[item], item))[:5]

    popular = ranked(popularity)
    neighbors = defaultdict(dict)
    for (prev, item), count in transitions.items():
        if listeners[prev, item] >= 3:
            neighbors[prev][item] = count
    top = {prev: [[item, counts[item]] for item in sorted(ranked(counts))]
           for prev, counts in sorted(neighbors.items())}
    # Audit the hand calculation without writing any individual listening histories.
    union = sorted(set(popular) | {item for item, _ in top[CONTROL]})
    report = {"targets": sum(targets.values()), "candidate_counts": {i: targets[i] for i in union},
              "outside_catalog": sum(n for i, n in targets.items() if i not in popularity)}
    return {"popular": [[i, popularity[i]] for i in sorted(popular)], "neighbors": top}, report


if __name__ == "__main__":
    import sys

    model, control_counts = make_model()
    print(json.dumps(model, separators=(",", ":")))
    print(json.dumps(control_counts, separators=(",", ":")), file=sys.stderr)
