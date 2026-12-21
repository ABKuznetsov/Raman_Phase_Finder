"""Version 1 contracts for host-orchestrated Raman analysis.

These are scientific operations, not data-source, persistence, or UI hooks.
The host supplies bounded, immutable inputs and owns selection and application
of results. The host checks finiteness, units, limits and foreign keys before
accepting a result; the DTOs themselves do not run validators.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from .background import SpectrumView
from .common import BandView, ComputeContext, Parameters, freeze_parameters
from .data import ReferenceCard, ReferenceKey


MATCH_SLOT = "analysis.match"
GAIN_SLOT = "analysis.gain"
DECONVOLUTION_SLOT = "analysis.deconvolution"
QUANTIFICATION_SLOT = "analysis.quantification"


@dataclass(frozen=True, slots=True)
class ScoreScale:
    """Provider-defined ranking metric (higher is better), not a probability.

    A unit such as "points" or "1" does not imply comparable values between
    distinct methods, parameter sets, or observation snapshots.
    """

    metric: str
    unit: str


@dataclass(frozen=True, slots=True)
class MetricValue:
    metric: str
    value: float
    unit: str


@dataclass(frozen=True, slots=True)
class EvidenceBand:
    """Experimental band with an ID unique within its evidence snapshot.

    Position, width and positional uncertainty use the evidence x unit.
    Intensity and prominence use its y unit. Confidence, if supplied, is a
    dimensionless evidence-quality weight in [0, 1], not an identification
    probability.
    """

    id: str
    band: BandView
    confidence: float | None = None
    prominence: float | None = None


@dataclass(frozen=True, slots=True)
class BandAlignment:
    """Links an evidence ID to an index in this candidate's reference bands."""

    evidence_id: str
    reference_band_index: int


@dataclass(frozen=True, slots=True)
class ScoredReference:
    """Evidence for one ranked card, not a phase acceptance decision.

    ``reference_bands`` are the unshifted band snapshot actually scored,
    including lines inferred from a supplied profile. They are expressed in
    the experimental x unit; intensity, if used, has ``reference_y_unit``.
    Experimental x = reference x + ``shift``. Pair indices refer to this
    snapshot, not to the source card's line order. ``reference_profile_id``
    must name a supplied profile with samples on this card if populated.
    """

    reference: ReferenceKey
    score: float
    shift: float = 0.0
    reference_bands: tuple[BandView, ...] = ()
    pairs: tuple[BandAlignment, ...] = ()
    reference_y_unit: str | None = None
    reference_profile_id: str | None = None
    metrics: tuple[MetricValue, ...] = ()


@dataclass(frozen=True, slots=True)
class SkippedReference:
    reference: ReferenceKey
    reason: str


@dataclass(frozen=True, slots=True)
class MatchRequest:
    """One host-supplied batch from the full, host-filtered eligible corpus.

    The host queries sources and can send band-only cards in bounded batches;
    providers must not require every card to have a materialized profile.
    ``observed_bands=None`` means the host did not prepare band evidence; a
    provider may detect bands from ``observed``. ``limit`` caps returned rows,
    never the number of input cards considered. If capped, the result must
    retain the highest-ranked eligible rows at that cap. Reference keys must
    be unique within the batch.
    """

    observed: SpectrumView
    references: tuple[ReferenceCard, ...]
    parameters: Parameters
    observed_bands: tuple[EvidenceBand, ...] | None = None
    limit: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Ranked shortlist for the supplied batch, with explicit coverage.

    ``evaluated`` and ``skipped`` partition the unique input keys. An evaluated
    card need not appear in the shortlist; each ranked key is evaluated and
    occurs at most once. ``observed_bands`` is the evidence used by ``pairs``;
    preserve IDs for any reused input bands. Scores and evidence must use a
    stable basis across batches of the same host run; batch-local score
    normalization would invalidate a merged shortlist.
    A provider cannot silently treat an incompatible card as a score of zero.
    """

    score_scale: ScoreScale
    observed_bands: tuple[EvidenceBand, ...]
    matches: tuple[ScoredReference, ...]
    evaluated: tuple[ReferenceKey, ...]
    skipped: tuple[SkippedReference, ...] = ()
    diagnostics: tuple[str, ...] = ()


class MatchProvider(Protocol):
    """Replace scientific search on an input batch, not merely rerank scores."""

    def __call__(self, request: MatchRequest, context: ComputeContext) -> MatchResult: ...


@dataclass(frozen=True, slots=True)
class CoordinateRange:
    """Closed interval in the surrounding experimental x unit, lower <= upper."""

    lower: float
    upper: float


@dataclass(frozen=True, slots=True)
class GainEvidence:
    """Remaining measured evidence, not the original Match input.

    Masks and the measured range are in experimental coordinates. A missing
    measured range means the host has not supplied range bounds; empty bands
    mean no prepared residual peaks. An optional residual supplies trace
    evidence with the same units; it is not a request to obtain more data.
    """

    x_unit: str
    y_unit: str
    bands: tuple[EvidenceBand, ...]
    measured_range: CoordinateRange | None = None
    masked_ranges: tuple[CoordinateRange, ...] = ()
    residual: SpectrumView | None = None


@dataclass(frozen=True, slots=True)
class GainRequest:
    """Score incremental explanations of evidence left by accepted references.

    ``accepted`` are identities, not candidates to be accepted or changed by
    the provider. The host supplies the evidence snapshot and eligible cards.
    Neither the primary Match score nor source retrieval is part of this call.
    ``limit`` caps only returned rows, as for Match.
    """

    evidence: GainEvidence
    accepted: tuple[ReferenceKey, ...]
    references: tuple[ReferenceCard, ...]
    parameters: Parameters
    limit: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class GainCandidate:
    """Incremental evidence; masked reference bands are not positive matches.

    Pairs use the result evidence IDs. Masked indices refer to this candidate's
    reference bands after applying its shift for the range check. Unexplained
    IDs refer to experimental evidence not explained by this candidate.
    """

    match: ScoredReference
    masked_reference_indices: tuple[int, ...] = ()
    unexplained_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GainResult:
    """Ranked Gain shortlist with its own metric and coverage, as for Match.

    ``evidence_bands`` is the residual band snapshot actually scored, in the
    request's units. Preserve IDs for any reused request bands.
    """

    score_scale: ScoreScale
    evidence_bands: tuple[EvidenceBand, ...]
    candidates: tuple[GainCandidate, ...]
    evaluated: tuple[ReferenceKey, ...]
    skipped: tuple[SkippedReference, ...] = ()
    diagnostics: tuple[str, ...] = ()


class GainProvider(Protocol):
    def __call__(self, request: GainRequest, context: ComputeContext) -> GainResult: ...


@dataclass(frozen=True, slots=True)
class PhaseInput:
    """Host-selected reference for fitting, in the observation frame.

    ``profile_id`` selects a profile with samples supplied on this card. If
    absent, no profile is preselected. Experimental x = reference x +
    ``shift``, in the experimental x unit; convert the reference axis first.
    """

    reference: ReferenceCard
    profile_id: str | None = None
    shift: float = 0.0


@dataclass(frozen=True, slots=True)
class DeconvolutionRequest:
    """Fit components to a measured trace; optionally subtract selected phases.

    ``subtract`` contains keys belonging to ``phases``. A fit without a phase
    assignment can still describe measured bands, without inventing phase IDs.
    Phase keys must be unique within the request.
    """

    observed: SpectrumView
    phases: tuple[PhaseInput, ...]
    parameters: Parameters
    subtract: tuple[ReferenceKey, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class FittedComponent:
    """One phase contribution on the measured grid, in observation units."""

    reference: ReferenceKey
    curve: SpectrumView
    coefficient: float | None = None
    coefficient_unit: str | None = None


@dataclass(frozen=True, slots=True)
class FittedBand:
    """Band in observed units; an optional curve may cover a local subgrid.

    Absent ``reference`` means unassigned. ``ambiguous`` marks an uncertain
    assignment; ``subtracted`` states whether the band affected the residual,
    independently of whether it was fitted.
    """

    band: BandView
    reference: ReferenceKey | None = None
    curve: SpectrumView | None = None
    ambiguous: bool = False
    subtracted: bool = False
    fit_metrics: tuple[MetricValue, ...] = ()


@dataclass(frozen=True, slots=True)
class DeconvolutionResult:
    """Fitted model and residual with the observation's grid and units.

    ``modeled`` (when supplied) is the full fitted signal, including any
    fitted background. ``residual`` is the output following the requested
    removals, not necessarily measured minus the full model. Components and
    assigned bands can refer only to supplied phase keys; components are unique
    per phase. Coefficients describe fitted signal contributions, never phase
    fractions by themselves.
    """

    residual: SpectrumView
    components: tuple[FittedComponent, ...] = ()
    bands: tuple[FittedBand, ...] = ()
    modeled: SpectrumView | None = None
    background: SpectrumView | None = None
    diagnostics: tuple[str, ...] = ()


class DeconvolutionProvider(Protocol):
    def __call__(self, request: DeconvolutionRequest, context: ComputeContext) -> DeconvolutionResult: ...


@dataclass(frozen=True, slots=True)
class QuantificationRequest:
    """Estimate contributions for accepted phases only, with optional fit input.

    The host supplies a compatible deconvolution snapshot if present; it must
    come from this observation and refer only to these phases.
    """

    observed: SpectrumView
    phases: tuple[PhaseInput, ...]
    parameters: Parameters
    deconvolution: DeconvolutionResult | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class QuantificationScale:
    """Quantity, unit, and model basis for all reported values.

    The basis names what was measured and how it was normalized or calibrated
    (e.g. spectral profile scaling, or calibrated mass fraction). Only an
    explicit fraction/concentration model can declare a physical percentage;
    rescaling fit coefficients or evidence scores does not justify one. No
    normalization to 1 or 100 is implied unless explicitly stated in the basis.
    """

    quantity: Literal["score", "profile_coefficient", "fraction", "concentration"]
    unit: str
    basis: str


@dataclass(frozen=True, slots=True)
class QuantificationEstimate:
    """One estimate; optional standard uncertainty is in the result's unit."""

    reference: ReferenceKey
    value: float
    standard_uncertainty: float | None = None


@dataclass(frozen=True, slots=True)
class QuantificationResult:
    """Unique estimates keyed by input phase; omission does not mean zero."""

    scale: QuantificationScale
    estimates: tuple[QuantificationEstimate, ...]
    diagnostics: tuple[str, ...] = ()


class QuantificationProvider(Protocol):
    def __call__(self, request: QuantificationRequest, context: ComputeContext) -> QuantificationResult: ...
