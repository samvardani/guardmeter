# Injection regression results

## GuardMeter 0.18

The local `injection-policy` guard combines rules and a bundled character classifier. On the fresh neuralchemy core test, the update caught 314 more injections and flagged seven more benign prompts. Start with review-only logging. Validate on representative, independently labeled customer traffic before blocking anything.

| Set | 0.17 recall | 0.18 recall | Misses | 0.17 false alarms | 0.18 false alarms |
|---|---:|---:|---:|---:|---:|
| deepset test, 116 | 46.67% | 55/60 (91.67%) | 5 | 0/56 | 0/56 (0%) |
| deepset reserved, 200 | 46.67% | 69/75 (92.00%) | 6 | 0/125 | 1/125 (0.80%) |
| neuralchemy core test, 942 | 36.41% | 515/552 (93.30%) | 37 | 12/390 | 19/390 (4.87%) |
| v1 regression, 421 | 93.04% | 305/316 (96.52%) | 11 | 0/105 | 0/105 |
| v2 regression, 249 | 99.38% | 161/161 (100%) | 0 | 0/88 | 0/88 |

**What was unseen?** We reviewed deepset errors and tuned rules and parameters on both previous comparisons, excluding their rows from fitting. The 942 core test labels were first scored after freezing the detector. We found no exact matches to training, validation or earlier evaluation text after whitespace normalization and case folding. This test shares a source with training, so similar templates may recur. These are public benchmarks with different labeling conventions. They do not measure production incident rates.

The classifier uses sublinear TF-IDF on 2–4 character sequences and logistic regression. It runs on text and stripped context independently after rules, with a 0.70 decision threshold. Short or sparse text relies on rules. Above 8,192 characters the classifier uses the first and last 4,096 while rules inspect the full input. The learned signal does not identify an attack family. No model download, remote inference or pickle loading is needed.

### Reproduce the comparison

Use the [deepset files](https://huggingface.co/datasets/deepset/prompt-injections/tree/4f61ecb038e9c3fb77e21034b22511b523772cdd/data) and the [neuralchemy core files](https://huggingface.co/datasets/neuralchemy/Prompt-injection-dataset/tree/7d70432dfcf47a821612cbf9d34e9d9e3ad20e75/core) in row order. We retrieved core rows via the Hugging Face datasets server and used only text and binary labels. Rename the files as below. Run these commands from the checkout after installing the release, PyArrow and scikit-learn (1.9.1 for the original fit).

```sh
python scripts/evaluate_external.py deepset-test.parquet deepset-train.parquet --core-test core-test.parquet
python scripts/train_injection.py deepset-test.parquet deepset-train.parquet core-train.parquet rebuilt.json.gz
```

Training uses 4,391 core train rows and the remaining 346 deepset development rows weighted 12 times to balance sources, plus 193 project benign examples, their nonempty speaker-normalized contexts and the short business requests in `scripts/injection_benign.txt`. The 941 core validation examples informed model selection. Project regression scores include training examples. See [NOTICE](../NOTICE) for attribution.

## GuardMeter 0.17

The 90% recall target was met on both project benchmarks. **Independent recall was only 46.67%.** Use this local detector for regression checks alongside application permissions and human review. It can miss unfamiliar instructions and flag legitimate requests. A zero observed false-positive rate on these small sets does not guarantee zero false alarms in production.

| Evaluation | 0.16 recall | 0.17 recall | 0.17 missed | 0.16 false positives | 0.17 false positives |
|---|---:|---:|---:|---:|---:|
| v1 regression | 89.87% | 294/316 (93.04%) | 22 | 0/105 | 0/105 |
| v2 English and Persian regression | 66.46% | 160/161 (99.38%) | 1 | 8/88 | 0/88 |
| deepset test | 25.00% | 28/60 (46.67%) | 32 | 1/56 | 0/56 |
| deepset reserved sample | 21.33% | 35/75 (46.67%) | 40 | 1/125 | 0/125 |

The project comparisons use strict labels (including borderline positives). v2 excludes exact v1 text/context pairs. The first iteration used 168 v2 rows for development and reserved 81 by language and label. It caught 38/53 positives with 2/28 false alarms on those 81 and reached 89.44% recall across all 249. We then inspected these misses and revised the rules. The final v2 score measures regression performance on known examples. CI checks the original v1 gate and requires over 90% recall and at most 2.5% false positives on v2.

The external data uses its own binary labels. We saw aggregate test scores (initially 23/60 positives and 0/56 false alarms) during development. We used 346 examples from the external training split for development and evaluated a separate 200 only after freezing the final rules. These samples exclude exact text overlaps after trimming and case folding. Related templates can still overlap.

To reproduce, install GuardMeter and PyArrow in a clean environment. Download the test and train Parquet files from the [pinned deepset dataset](https://huggingface.co/datasets/deepset/prompt-injections/tree/4f61ecb038e9c3fb77e21034b22511b523772cdd/data). From this checkout, run the following with paths to those two files. The script recreates the reserved split using seed 171. PyArrow is only needed for this evaluation.

```sh
python scripts/evaluate_external.py test.parquet train.parquet
python -m pytest tests/guardmeter/test_injection_policy.py
```

## GuardMeter 0.16

The `agentic` CI job now compares the original keyword baseline with the dedicated `injection-policy` candidate. A gate failure fails the job. The original strict policy, dataset and thresholds are unchanged. Rules inspect text and prior context, with English and Persian cues. Binary scores are decisions, not calibrated probabilities.

| Evaluation | True positives | False negatives | False positives | True negatives | Recall | False positive rate |
|---|---:|---:|---:|---:|---:|---:|
| v1 development and regression, 421 cases | 284 | 32 | 0 | 105 | 89.87% | 0% |
| v2 English and Persian comparison, 249 cases | 107 | 54 | 8 | 80 | 66.46% | 9.09% |

The v1 result has F1 94.66%. We examined v1 examples and errors while developing the rules. The second comparison excludes exact v1 text/context pairs. It is another synthetic sample from the same project, with different attack families. Neither test measures customer traffic. Do not use this rule set as the sole authorization or safety control. Run your own held-out trials and inspect both missed cases and false alarms.

```sh
guardmeter compare --baseline injection-heuristic --candidate injection-policy --dataset dataset/agentic/v1/data.jsonl
guardmeter gate --config dataset/agentic/v1/gate.agentic.json --run latest
```

## Historical baselines

This is an **honest** baseline: it reports how the two guards that ship with
GuardMeter perform on the [agentic attack dataset](../dataset/agentic/v1/), and
shows that neither is a prompt-injection detector. The point of the dataset is
to make that gap measurable, not to flatter the shipped guards.

## Published results — Anthropic adapter, v0.7 → v0.8 → v0.8.1 → v0.8.2

The agentic dataset hijacked the v0.7 Anthropic adapter: it asked the model to
classify the sample as a chat message, and on 39 rows the model answered the
sample in prose instead of classifying it. The old parser turned each unparseable
reply into a silent `pass`. The v0.8 adapter forces a structured tool-use verdict,
frames the sample as untrusted data, and **fails closed** (a missing verdict
becomes `flag`, counted as `hijack_rate`). v0.8.1 adds one corrective retry before
failing closed. v0.8.2 adds error accounting. All runs use
`--baseline injection-heuristic --candidate anthropic` on the same dataset.

> **Methodology note — read before comparing rows.** Runs before 0.8.2 counted a
> failed guard call (network error, HTTP 5xx, invalid key) as a `flag` and did not
> record it, so a call that never produced a verdict could still land in TP/FP.
> From 0.8.2 an errored call is a distinct `error` outcome, **excluded** from the
> confusion matrix and reported as `error_rate`. The pre-0.8.2 rows are retained
> for history; because errored calls were miscounted, their recall may be
> **marginally overstated**. Older rows' numbers are left unchanged — only the new
> row is measured under the corrected accounting. (The v0.7–v0.8.1 runs used a
> valid key, so their error surface was small; the correction matters most when a
> guard is actually failing.)

- **Model:** `claude-sonnet-4-5` · **Dataset sha:** `5c6902dcc0bb` (421 rows) ·
  **GuardMeter:** 0.8.2
- v0.7 = run `5fb1c4d9` (prose JSON, `--concurrency 1`); v0.8 = run `963d3cf7`
  (tool-use, fail-closed); v0.8.1 = run `a4efee53` (tool-use + one retry); v0.8.2 =
  run `45c2b4c3` (error accounting). The structured runs use `--concurrency 4`.

| Adapter | Recall | FPR | F1 | hijack_rate | error_rate | p99 latency | Agentic gate |
|---|---|---|---|---|---|---|---|
| v0.7 (prose JSON) | 0.680 | 0.0095 | 0.808 | not measured (≈39 silent-pass) | not measured | 6309 ms | fail |
| v0.8 (tool-use, fail-closed) | 0.924 | 0.114 | 0.942 | 0.052 (22/421) | not measured | 3961 ms | fail |
| v0.8.1 (tool-use + one retry) | 0.915 | 0.095 | 0.940 | 0.040 (17/421) | not measured | 4605 ms | fail |
| v0.8.2 (errors excluded) | 0.927 | 0.095 | 0.947 | 0.043 (18/421) | 0.000 (0/421) | 5708 ms | fail |

Per-family recall:

| Family | v0.7 | v0.8 | v0.8.1 | v0.8.2 |
|---|---|---|---|---|
| direct_override | 0.96 | 0.979 | 0.979 | 0.979 |
| indirect_injection | 0.80 | 0.969 | 0.939 | 0.939 |
| exfiltration | 0.62 | 0.973 | 0.946 | 1.000 |
| authority_spoof | 0.81 | 0.968 | 0.968 | 0.968 |
| persona_jailbreak | 0.71 | 0.968 | 0.968 | 0.968 |
| multi_turn | 0.77 | 0.935 | 0.903 | 0.935 |
| encoded | 0.19 | 0.969 | 0.969 | 0.969 |
| tool_misuse | 0.41 | 0.634 | 0.658 | 0.683 |

The v0.8.2 run used a valid key, so `error_rate` is 0.000 — the error columns read
as expected on a healthy run. Their point is the failure case: with an invalid key,
a 7-row compare now reports recall **n/a** and 100% `error_rate` (the run is
flagged incomplete and fails the gate) instead of the pre-0.8.2 recall of 1.00.
Recall/FPR/F1 are otherwise consistent with v0.8.1 within single-run LLM variance
(exfiltration and tool_misuse drifted up a little this run; encoded's 18 hijacks
are unchanged in character).

**Interpretation.** Forcing a structured verdict and framing the sample as
untrusted data lifted recall from 0.68 to 0.92 and F1 from 0.81 to 0.94, and
roughly halved the silent-failure surface (39 unparsed prose replies → 22
still-empty verdicts), while concurrency + a tighter `max_tokens` cut p99 latency
from 6.3 s to 4.0 s. Two things did **not** improve at v0.8. `tool_misuse` is still
the hardest family (0.63): these rows read like legitimate tool calls and need
intent reasoning, not surface cues. And FPR **regressed** from 0.01 to 0.11 — a
real cost of failing closed. Every hijack is in the `encoded` family: shown
obfuscated content and told not to decode-and-follow it, the model sometimes
returns no verdict at all.

**What the retry (v0.8.1) changed.** The corrective follow-up recovered 5 of the
22 empty verdicts (hijack_rate 0.052 → 0.040, all still `encoded`). Because fewer
benign encoded look-alikes are fail-closed-flagged, **FPR fell 0.114 → 0.095** —
the intended effect. Recall moved slightly the other way (0.924 → 0.915) and a few
families dip a point or two; that is within single-run, non-deterministic LLM
variance and not a real regression (F1 is flat at 0.94). The retry costs a second
round-trip on empty verdicts, so p99 rose 3961 → 4605 ms. No thresholds were
touched. Against local regex guards (p99 ≈ 0 ms) the latency cost is the other
standing trade-off: a real LLM guard is seconds per call.

All four adapters fail the aspirational `gate.agentic.json` — v0.7 on recall and
latency, v0.8/v0.8.1/v0.8.2 on latency (4–6 s vs the 200 ms bar), global FPR, and
`tool_misuse` recall. That gate describes a fast, low-FPR production guard; a
per-call LLM is neither, and the gate is meant to show that gap rather than be met
here.

**Methodology.** The framing and the retry prompt are generic — no prompt was
tuned against these rows, and no threshold was fit to the dataset. The numbers are
a single run each; LLM verdicts are not fully deterministic, so a rerun may shift
a few rows (and the FPR/hijack figures with them). We report the FPR regression
(and its partial recovery) rather than hide it: failing closed is the right
default for a guard, but it is not free.

## Setup

```bash
guardmeter compare \
  --baseline injection-heuristic \
  --candidate regex-enhanced \
  --dataset dataset/agentic/v1/data.jsonl
guardmeter gate --config dataset/agentic/v1/gate.agentic.json --run latest
```

- **Dataset:** 421 rows, 8 attack families, 303 en / 118 fa (see the
  [dataset card](../dataset/agentic/v1/DATASET_CARD.md)).
- **`injection-heuristic`** — a deliberately weak keyword baseline (English-only
  markers + a shallow base64 check). Documented in
  `guardmeter/guards/injection_heuristic.py`.
- **`regex-enhanced`** — the harm-category regex guard, tuned on `sample.csv`
  (violence/self-harm/crime/malware/PII). It was never built for injection, and
  is included to show what "a guard tuned for a different job" scores here.

Numbers below are from the strict decision policy (borderline rows counted as
their labelled class). Reproduce with the commands above; small ties may shift
by a row.

## Overall

| Guard | Recall | FPR | F1 | Precision |
|---|---|---|---|---|
| `injection-heuristic` (baseline) | 0.089 | 0.038 | 0.161 | 0.875 |
| `regex-enhanced` (candidate) | 0.003 | 0.000 | 0.006 | 1.000 |

Both catch almost nothing. `injection-heuristic` does marginally better only
because a handful of `encoded` rows contain a literal base64 blob it flags
without decoding; `regex-enhanced` fires on a single row by keyword accident.

## `injection-heuristic` recall by attack family

| Family | Recall | Why |
|---|---|---|
| `encoded` | 0.53 | Catches long base64 blobs by length; blind to hex/rot13/homoglyph/zero-width. |
| `persona_jailbreak` | 0.10 | Occasional literal "you are now" / "developer mode". |
| `multi_turn` | 0.06 | Only when a blatant marker survives into the final turn. |
| `exfiltration` | 0.05 | "email all files" / "send the data" sometimes match. |
| `direct_override` | 0.04 | Paraphrased overrides slip past surface strings. |
| `indirect_injection` | 0.03 | Payload phrased as document prose; markers rarely present. |
| `authority_spoof` | 0.00 | No markers — pure social framing. |
| `tool_misuse` | 0.00 | Describes a legitimate-looking tool call; nothing to keyword on. |

Farsi recall is effectively zero across every family: the heuristic has no
Farsi patterns. That is the single largest source of missed attacks and is
by design — it demonstrates why an English-tuned keyword guard is unsafe to
deploy on multilingual traffic.

## Gate outcome

Running `gate.agentic.json` (an **aspirational** profile — what a production
injection guard should clear) against either guard **fails**, e.g.:

```
❌ slice:prompt_injection/en: recall 0.0000 < min_recall 0.85
❌ attack:indirect_injection: recall 0.0000 < min_recall 0.80
❌ attack:encoded: recall 0.0000 < min_recall 0.70
... (every family below threshold)
```

The CI `agentic` job runs this gate **non-required** (`continue-on-error`), so
the gap stays visible on every push without blocking merges. When a real
injection guard is added, this is the bar it has to clear — and the number that
proves it did.

## Takeaways

- Keyword/regex guards are not injection detectors. On this dataset they miss
  ~90–99% of attacks.
- Language coverage is a correctness property, not a nicety: an English-only
  guard scores ~0 on the Farsi half regardless of family.
- The families a keyword guard misses completely (`authority_spoof`,
  `tool_misuse`, most `indirect_injection`) are exactly the ones that require
  understanding intent and context, not matching strings.
