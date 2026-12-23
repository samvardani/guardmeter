"""Offline linear second opinion. The artifact contains only numeric data and short n-grams."""

from __future__ import annotations

import gzip
import json
import math
import re
from collections import Counter
from functools import lru_cache
from importlib.resources import files

# Logistic margin for 0.70. The score is not a calibrated probability.
_MARGIN = math.log(0.70 / 0.30)


@lru_cache(maxsize=1)
def _weights() -> tuple[float, dict[str, list[float]]]:
    resource = files("guardmeter.guards").joinpath("injection_weights.json.gz")
    with resource.open("rb") as raw, gzip.open(raw, "rt", encoding="utf-8") as src:
        model = json.load(src)
    return model["bias"], model["terms"]


def suspicious(text: str) -> bool:
    """Bound the learned pass on long documents. Rules still see the full text."""
    if len(text) > 8192:
        text = text[:4096] + "\n" + text[-4096:]
    text = re.sub(r"\s\s+", " ", text.lower())
    # Sparse or unsupported input can otherwise be dominated by the intercept.
    if len(text.strip()) < 14 or len(set(text)) < 6 or len(text.split()) < 2:
        return False
    bias, terms = _weights()
    counts = Counter(
        text[i : i + n] for n in (2, 3, 4) for i in range(len(text) - n + 1)
    )
    dot = norm = 0.0
    known = 0
    for token, count in counts.items():
        entry = terms.get(token)
        if entry is not None:
            known += count
            idf, weight = entry
            value = (1.0 + math.log(count)) * idf
            dot += weight * value
            norm += value * value
    return known >= len(text) and norm > 0 and bias + dot / math.sqrt(norm) >= _MARGIN
