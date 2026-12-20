"""
Faithfulness of the sentiment explanations (ERASER-style perturbation tests).

Completeness (attributions sum to F(x) - F(baseline)) only shows that the integral was computed accurately. It does
not show that the words Integrated Gradients highlights are the ones the model relies on. This script measures that
directly, on the fine-tuned DistilBERT and the SST-2 validation split:

- comprehensiveness: p(x) - p(x without the top-k% words). Higher means removing the highlighted words hurts the
  prediction more, so they mattered.
- sufficiency: p(x) - p(only the top-k% words). Lower means the highlighted words alone keep the prediction.

Both are averaged over k in {1, 5, 10, 20, 50}% of the words (AOPC, DeYoung et al., 2020), where p is the
probability of the class the model predicted on the full sentence. Word rankings compared:

- integrated_gradients: the served explainer (signed attribution towards the predicted class);
- random: a uniformly random word order, averaged over 5 seeds (the floor any explanation must beat);
- occlusion: the drop in p when each word is removed on its own (leave-one-out, n extra forward passes per sentence;
  a strong, directly model-based reference).

Differences are reported with paired bootstrap 95% confidence intervals over sentences.

    python scripts/evaluate_explanations.py [--limit 872] [--steps 32]

Writes reports/explanation_faithfulness.{json,md}.
"""

import argparse
import json
import math
import os
import platform
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.core.constants import NLPTask  # noqa: E402
from backend.explainability.integrated_gradients import IntegratedGradientsExplainer  # noqa: E402
from backend.nlp.inference.models.distilbert_model import DistilBertModel  # noqa: E402
from backend.services.evaluation_service import _load_sst2_validation  # noqa: E402

LOCAL = "artifacts/models/distilbert-sst2"
BINS = (0.01, 0.05, 0.10, 0.20, 0.50)
RANDOM_SEEDS = 5
METHODS = ("integrated_gradients", "random", "occlusion")


def word_spans(text: str, words: list[str]) -> list[str]:
    """The explainer's words, in order, as they appear in the text (used to rebuild perturbed inputs)."""
    out, pos = [], 0
    for w in words:
        idx = text.find(w, pos)
        if idx < 0:
            raise ValueError(f"word {w!r} not found in {text!r}")
        out.append(w)
        pos = idx + len(w)
    return out


def keep(words: list[str], keep_idx: set[int]) -> str:
    return " ".join(w for i, w in enumerate(words) if i in keep_idx)


class Scorer:
    """Batched p(target class | text) with a cache, since many perturbations repeat."""

    def __init__(self, model: DistilBertModel) -> None:
        self.model = model
        self.cache: dict[str, dict[str, float]] = {}

    def probs(self, texts: list[str]) -> list[dict[str, float]]:
        todo = list(dict.fromkeys(t for t in texts if t not in self.cache))
        for i in range(0, len(todo), 64):
            chunk = todo[i : i + 64]
            for t, pred in zip(chunk, self.model.predict_batch(chunk, NLPTask.SENTIMENT_ANALYSIS)):
                self.cache[t] = pred[0].raw_scores
        return [self.cache[t] for t in texts]


def aopc(scorer: Scorer, words: list[str], ranking: list[int], label: str, p_full: float) -> tuple[float, float]:
    n = len(words)
    comp_texts, suff_texts = [], []
    for frac in BINS:
        k = max(1, math.ceil(frac * n))
        top = set(ranking[:k])
        comp_texts.append(keep(words, set(range(n)) - top))
        suff_texts.append(keep(words, top))
    comp = [p_full - p[label] for p in scorer.probs(comp_texts)]
    suff = [p_full - p[label] for p in scorer.probs(suff_texts)]
    return float(np.mean(comp)), float(np.mean(suff))


def paired_ci(d: np.ndarray, rng: np.random.Generator, n_boot: int = 2000) -> dict:
    """Mean of per-sentence differences d (defined so that positive favours Integrated Gradients) with a bootstrap CI."""
    idx = rng.integers(0, len(d), size=(n_boot, len(d)))
    boots = d[idx].mean(axis=1)
    return {
        "mean_diff": float(d.mean()),
        "ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
        "sentences_ig_better": int((d > 0).sum()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=872, help="number of SST-2 validation sentences (seeded sample)")
    parser.add_argument("--steps", type=int, default=32, help="Integrated Gradients steps (the served default is 32)")
    parser.add_argument("--seed", type=int, default=13)
    args = parser.parse_args()
    started = time.perf_counter()

    if not os.path.isfile(os.path.join(LOCAL, "config.json")):
        sys.exit(f"fine-tuned model not found at {LOCAL} (scripts/train_sentiment.py or scripts/fetch_model.py)")
    model = DistilBertModel(os.path.abspath(LOCAL))
    explainer = IntegratedGradientsExplainer(model, n_steps=args.steps)
    scorer = Scorer(model)

    rng = np.random.default_rng(args.seed)
    examples = _load_sst2_validation()
    order = rng.permutation(len(examples))[: args.limit]
    sample = [examples[i] for i in sorted(order)]

    per_method = {m: {"comprehensiveness": [], "sufficiency": []} for m in METHODS}
    ig_seconds, deltas, skipped = [], [], 0
    for ex in sample:
        text = ex.text.strip()
        full = scorer.probs([text])[0]
        label = max(full, key=full.get)
        p_full = full[label]

        t0 = time.perf_counter()
        explanation = explainer.explain_full(text, label)
        ig_seconds.append(time.perf_counter() - t0)
        deltas.append(abs(explanation.convergence_delta))
        try:
            words = word_spans(text, [a.token for a in explanation.attributions])
        except ValueError:
            skipped += 1
            continue
        n = len(words)
        if n < 2:
            skipped += 1
            continue

        ig_rank = sorted(range(n), key=lambda i: -explanation.attributions[i].importance)
        loo = scorer.probs([keep(words, set(range(n)) - {i}) for i in range(n)])
        occ_rank = sorted(range(n), key=lambda i: -(p_full - loo[i][label]))

        for name, ranking in (("integrated_gradients", ig_rank), ("occlusion", occ_rank)):
            c, s = aopc(scorer, words, ranking, label, p_full)
            per_method[name]["comprehensiveness"].append(c)
            per_method[name]["sufficiency"].append(s)
        rc, rs = zip(*(aopc(scorer, words, list(rng.permutation(n)), label, p_full) for _ in range(RANDOM_SEEDS)))
        per_method["random"]["comprehensiveness"].append(float(np.mean(rc)))
        per_method["random"]["sufficiency"].append(float(np.mean(rs)))

    arrays = {m: {k: np.array(v) for k, v in d.items()} for m, d in per_method.items()}
    boot_rng = np.random.default_rng(args.seed + 1)
    ig, rnd, occ = arrays["integrated_gradients"], arrays["random"], arrays["occlusion"]
    report = {
        "model": LOCAL,
        "data": "SST-2 validation split",
        "sentences": len(ig["comprehensiveness"]),
        "skipped": skipped,
        "settings": {"bins": BINS, "random_seeds": RANDOM_SEEDS, "ig_steps": args.steps, "sample_seed": args.seed},
        "aopc": {
            m: {k: float(v.mean()) for k, v in d.items()} for m, d in arrays.items()
        },
        # Every difference is oriented so that a positive value favours Integrated Gradients.
        "paired": {
            "comprehensiveness, IG vs random (IG - random)": paired_ci(ig["comprehensiveness"] - rnd["comprehensiveness"], boot_rng),
            "comprehensiveness, IG vs occlusion (IG - occlusion)": paired_ci(ig["comprehensiveness"] - occ["comprehensiveness"], boot_rng),
            "sufficiency, IG vs random (random - IG)": paired_ci(rnd["sufficiency"] - ig["sufficiency"], boot_rng),
            "sufficiency, IG vs occlusion (occlusion - IG)": paired_ci(occ["sufficiency"] - ig["sufficiency"], boot_rng),
        },
        "integrated_gradients": {
            "median_seconds_per_explanation": float(np.median(ig_seconds)),
            "median_abs_completeness_gap": float(np.median(deltas)),
        },
        "environment": {"python": platform.python_version(), "seconds": round(time.perf_counter() - started, 1)},
    }

    os.makedirs("reports", exist_ok=True)
    with open("reports/explanation_faithfulness.json", "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)

    lines = [
        "# Explanation faithfulness",
        "",
        f"{report['sentences']} SST-2 validation sentences ({skipped} skipped), fine-tuned DistilBERT, "
        f"Integrated Gradients with {args.steps} steps. AOPC over k = 1, 5, 10, 20, 50% of the words.",
        "",
        "| Word ranking | Comprehensiveness (higher is better) | Sufficiency (lower is better) |",
        "|---|---|---|",
    ]
    for m in METHODS:
        a = report["aopc"][m]
        lines.append(f"| {m.replace('_', ' ')} | {a['comprehensiveness']:.3f} | {a['sufficiency']:.3f} |")
    lines += ["", "Paired differences, oriented so that positive favours IG (95% bootstrap CI over sentences):", ""]
    for name, d in report["paired"].items():
        lines.append(
            f"- {name}: {d['mean_diff']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}], "
            f"IG better on {d['sentences_ig_better']} of {report['sentences']} sentences"
        )
    lines += [
        "",
        f"Median IG time per explanation: {report['integrated_gradients']['median_seconds_per_explanation'] * 1000:.0f} ms; "
        f"median |completeness gap|: {report['integrated_gradients']['median_abs_completeness_gap']:.4f}.",
        "",
    ]
    with open("reports/explanation_faithfulness.md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
