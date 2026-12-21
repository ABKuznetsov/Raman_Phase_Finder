"""Fixed numerical evaluator for a model-only Match package."""

from __future__ import annotations

from dataclasses import dataclass
import json


MODEL_PATH = "payload/model.json"
FEATURES = ("position", "coverage", "matched_fraction")


@dataclass(frozen=True, slots=True)
class MatchFeatures:
    position: float
    coverage: float
    matched_fraction: float


@dataclass(frozen=True, slots=True)
class LocalMatchModel:
    bias: float
    weights: tuple[float, float, float]

    def score(self, features: MatchFeatures) -> float:
        return self.bias + sum(
            weight * getattr(features, name) for name, weight in zip(FEATURES, self.weights, strict=True)
        )


def parse_model(contents: bytes) -> LocalMatchModel:
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Duplicate Match model field.")
        return data

    try:
        data = json.loads(contents, object_pairs_hook=unique)
    except RecursionError as exc:
        raise ValueError("The Match model is too deeply nested.") from exc
    if not isinstance(data, dict) or set(data) != {"bias", "weights"}:
        raise ValueError("The Match model accepts only a bias and weights.")
    weights = data["weights"]
    if not isinstance(weights, dict) or set(weights) != set(FEATURES):
        raise ValueError("The Match model requires position, coverage, and matched_fraction weights.")
    values = (data["bias"], *(weights[key] for key in FEATURES))
    if any(type(value) not in (int, float) or not -10 <= value <= 10 for value in values):
        raise ValueError("Match model coefficients must be finite numbers from -10 to 10.")
    bias, position, coverage, matched_fraction = map(float, values)
    return LocalMatchModel(bias, (position, coverage, matched_fraction))
