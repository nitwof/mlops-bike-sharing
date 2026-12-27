"""Offline first prediction for the Geo Reviews starter."""

from collections import Counter
import json
import math
from pathlib import Path
import re


SAMPLE = Path(__file__).resolve().parent / "sample"


def probability_low(text, model):
    counts = Counter(re.findall(model["token_pattern"], text.lower()))
    terms = model["terms"]
    squared_norm = weighted_sum = 0.0
    for token, count in counts.items():
        if token in terms:
            idf, coefficient = terms[token]
            tfidf = count * idf
            squared_norm += tfidf * tfidf
            weighted_sum += coefficient * tfidf
    logit = model["intercept"]
    if squared_norm:
        logit += weighted_sum / math.sqrt(squared_norm)
    return 1.0 / (1.0 + math.exp(-logit))


if __name__ == "__main__":
    model = json.loads((SAMPLE / "model.json").read_text(encoding="utf-8"))
    request = json.loads((SAMPLE / "request.json").read_text(encoding="utf-8"))
    print(f"{model['version']} p_low={probability_low(request['text'], model):.6f}")
