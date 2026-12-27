"""Prepare the starter artifacts from 20 cached, unmodified viewer responses."""

import argparse
import csv
import hashlib
import json
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression


SOURCE_SHA256 = "b5a200f7a13468b825266ec5151cf6b824104cb2039ffe2a6c3648be8fa878bc"
DEMO_ID = 55
TOKEN_PATTERN = r"(?u)\b[а-яё]{2,}\b"


def load_source(folder):
    rows = []
    for offset in range(0, 2000, 100):
        page = json.loads((folder / f"{offset}.json").read_text(encoding="utf-8"))
        rows.extend((item["row_idx"], item["row"]) for item in page["rows"])
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if hashlib.sha256(payload.encode()).hexdigest() != SOURCE_SHA256:
        raise ValueError("Source pages do not match geo-reviews-start-v1")
    return rows


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare(source, output):
    train, control = [], []
    for row_id, row in load_source(source):
        name = " ".join((row["name_ru"] or "").casefold().split())
        text, rating = row["text"], row["rating"]
        if not (name and text and text.strip() and isinstance(rating, int) and 0 <= rating <= 5):
            continue
        bucket = hashlib.sha256(name.encode()).digest()[0]
        (control if bucket < 48 else train).append((row_id, text, int(rating <= 2)))

    vectorizer = TfidfVectorizer(token_pattern=TOKEN_PATTERN, min_df=4, max_features=512)
    classifier = LogisticRegression(solver="liblinear", C=1, random_state=0, tol=1e-8, max_iter=500)
    classifier.fit(vectorizer.fit_transform([text for _, text, _ in train]), [y for _, _, y in train])
    model = {
        "version": "geo-reviews-start-v1",
        "token_pattern": TOKEN_PATTERN,
        "intercept": classifier.intercept_[0].item(),
        "terms": {word: [idf.item(), weight.item()] for word, idf, weight in zip(
            vectorizer.get_feature_names_out(), vectorizer.idf_, classifier.coef_[0], strict=True
        )},
    }
    probabilities = classifier.predict_proba(vectorizer.transform([text for _, text, _ in control]))[:, 1]
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "model.json", model)
    scores = []
    for (row_id, text, low), probability in zip(control, probabilities, strict=True):
        if row_id == DEMO_ID:
            write_json(output / "request.json", {"text": text})
            print(f"demo={row_id} p_low={probability:.6f}")
        else:
            scores.append((row_id, f"{probability:.8f}", low))
    with (output / "ranking.csv").open("w", encoding="utf-8", newline="") as destination:
        writer = csv.writer(destination, lineterminator="\n")
        writer.writerow(("row_id", "p_low", "low"))
        writer.writerows(scores)
    ranked = sorted(scores, key=lambda row: (-float(row[1]), row[0]))
    print(f"train={len(train)}, pool={len(scores)}, low in train={sum(row[2] for row in train)}")
    print("Low in each consecutive group of 25, top 100:",
          [sum(row[2] for row in ranked[i:i+25]) for i in range(0, 100, 25)])
    print("Boundary, ranks 99–102:", ranked[98:102])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="directory of cached viewer pages")
    parser.add_argument("output", type=Path, help="destination for starter artifacts")
    args = parser.parse_args()
    prepare(args.source, args.output)
