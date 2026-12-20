"""
Leave-one-out occlusion for HF sequence classifiers.

The importance of a word is how much the target label's score drops when that word alone is deleted from the
text: p(target | x) - p(target | x without the word). Positive means the word supports the label. It needs one
forward pass per word (batched) and no gradients.

On the fine-tuned SST-2 model this ranking is more faithful than Integrated Gradients by the ERASER measures
(comprehensiveness 0.428 vs 0.357, sufficiency 0.023 vs 0.043 over 872 validation sentences; see
scripts/evaluate_explanations.py), and for short texts it is also cheaper. It does not capture interactions
between words (deleting "not" and "good" together), and its cost grows with the number of words.
"""

from typing import List

from backend.core.constants import NLPTask
from backend.core.exceptions import ModelInferenceError
from backend.explainability.base_explainer import BaseExplainer, TokenAttribution
from backend.explainability.integrated_gradients import Explanation


class OcclusionExplainer(BaseExplainer):
    def __init__(self, model, task: NLPTask, max_length: int = 128, batch_size: int = 32) -> None:
        # `model` is a BertModel-family strategy (predict_batch with raw per-label scores, hf_tokenizer).
        self._model = model
        self._task = task
        self._max_length = max_length
        self._batch = batch_size

    def explain(self, text: str, predicted_label: str) -> List[TokenAttribution]:
        return self.explain_full(text, predicted_label).attributions

    def explain_full(self, text: str, target_label: str) -> Explanation:
        tokenizer = self._model.hf_tokenizer
        if not getattr(tokenizer, "is_fast", False):
            raise ModelInferenceError("Explanations need a fast tokenizer for word alignment.")
        spans = word_spans(tokenizer, text, self._max_length)
        variants = [text] + [_without(text, start, end) for start, end in spans]
        scores = self._scores(variants, target_label)
        full = scores[0]
        attributions = [
            TokenAttribution(token=text[start:end], importance=round(full - s, 6))
            for (start, end), s in zip(spans, scores[1:])
        ]
        return Explanation(
            label=target_label,
            target_score=round(full, 6),
            baseline_score=None,
            convergence_delta=None,
            attributions=attributions,
        )

    def _scores(self, texts: List[str], label: str) -> List[float]:
        out: List[float] = []
        for i in range(0, len(texts), self._batch):
            for preds in self._model.predict_batch(texts[i : i + self._batch], self._task):
                raw = preds[0].raw_scores or {}
                if label not in raw:
                    raise ModelInferenceError(f"Label '{label}' is not produced by this model.")
                out.append(float(raw[label]))
        return out


def word_spans(tokenizer, text: str, max_length: int) -> List[tuple[int, int]]:
    """Character spans of the words the model sees (the fast tokenizer's word alignment, after truncation)."""
    encoding = tokenizer(text, truncation=True, max_length=max_length)
    spans: dict[int, tuple[int, int]] = {}
    for tok_idx, word_id in enumerate(encoding.word_ids(0)):
        if word_id is None:
            continue
        start, end = encoding.token_to_chars(0, tok_idx)
        prev = spans.get(word_id)
        spans[word_id] = (start, end) if prev is None else (min(prev[0], start), max(prev[1], end))
    return [spans[w] for w in sorted(spans)]


def _without(text: str, start: int, end: int) -> str:
    """The text with [start, end) deleted and the surrounding whitespace collapsed to one space."""
    return (text[:start].rstrip() + " " + text[end:].lstrip()).strip()
