"""Build the optional-to-train, bundled injection weights from local data."""

import argparse
import gzip
import json
import re
from pathlib import Path

from evaluate_external import split_deepset
from pyarrow import parquet
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression


def train(neural, development, project, destination):
    benign = [row for row in project if row["label"] == "benign"]
    if (len(neural), len(development), len(benign)) != (4391, 346, 193):
        raise ValueError("Unexpected training split sizes")
    local = Path(__file__).with_name("injection_benign.txt").read_text().splitlines()
    contexts = [
        re.sub(r"(?im)(?:^|\s)(?:assistant|user|کاربر|دستیار)\s*:", " ", row["context"])
        for row in benign
        if row.get("context")
    ]
    benign.extend({"text": line} for line in contexts)
    benign.extend({"text": line} for line in local)
    rows = neural + development + benign
    features = TfidfVectorizer(
        analyzer="char", ngram_range=(2, 4), min_df=3, sublinear_tf=True
    )
    x = features.fit_transform(row["text"] for row in rows)
    y = [row["label"] for row in neural + development] + [0] * len(benign)
    weights = [1] * len(neural) + [12] * len(development) + [1] * len(benign)
    model = LogisticRegression(C=16, solver="liblinear", random_state=42).fit(
        x, y, sample_weight=weights
    )
    terms = {
        term: [round(float(idf), 7), round(float(coef), 7)]
        for term, idf, coef in zip(
            features.get_feature_names_out(), features.idf_, model.coef_[0], strict=True
        )
    }
    payload = json.dumps(
        {"bias": float(model.intercept_[0]), "terms": terms},
        separators=(",", ":"),
        sort_keys=True,
    )
    destination.write_bytes(gzip.compress(payload.encode(), mtime=0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("test", "train", "core_train", "destination"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    test, reserved, development, project = split_deepset(args.test, args.train)
    neural = parquet.read_table(args.core_train).to_pylist()
    held = {" ".join(row["text"].lower().split()) for row in test + reserved}
    if any(
        " ".join(row["text"].lower().split()) in held
        for row in neural + development + project
    ):
        raise ValueError("Training overlap with deepset evaluation")
    train(neural, development, project, args.destination)
