"""Version 1 import, reference-source and export boundaries for Raman data.

A snapshot is a projection for SDK calls, not the native RREF or RPFF format.
Only the host opens user files, commits imports, updates libraries or chooses an
export destination. A source contribution does not by itself grant network or
customer-data access. External Python's OS permissions are a separate concern.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

from .background import SpectrumView
from .common import BandView, ComputeContext, Parameters, freeze_parameters


IMPORTER_SLOT = "data.importer"
REFERENCE_SOURCE_SLOT = "data.reference_source"
REFERENCE_CODEC_SLOT = "data.reference_codec"
EXPORT_FORMAT_SLOT = "export.format"


def _freeze_tuples(snapshot: object, *names: str) -> None:
    for name in names:
        object.__setattr__(snapshot, name, tuple(getattr(snapshot, name)))


@dataclass(frozen=True, slots=True)
class ReferenceCodec:
    """Translate a reference file to/from native UTF-8 Raman card JSON bytes.

    At least one direction is required. Only the host opens the chosen file,
    validates the native document, and publishes output. This byte-only API
    does not sandbox approved Python code.
    """

    suffix: str
    decode: Callable[[bytes], bytes] | None = None
    encode: Callable[[bytes], bytes] | None = None


@dataclass(frozen=True, slots=True)
class ReferenceFormatInfo:
    """Detached description of an available native or contributed format."""

    id: str
    label: str
    suffix: str
    can_import: bool
    can_export: bool


@dataclass(frozen=True, slots=True)
class MeasurementConditions:
    """Optional reported conditions; unknown is None, never a physical zero.

    Temperature is absolute, laser wavelength is excitation in nm, and power
    and integration time are in mW and s. Pressure and resolution keep their
    reported text (including any units) rather than assuming a unit.
    """

    laser_nm: float | None = None
    temperature_K: float | None = None
    laser_power_mW: float | None = None
    integration_time_s: float | None = None
    pressure: str | None = None
    sample_form: str | None = None
    orientation: str | None = None
    polarization: str | None = None
    instrument: str | None = None
    resolution: str | None = None
    acquisition_mode: str | None = None
    operator: str | None = None
    laboratory: str | None = None
    measurement_date: str | None = None


@dataclass(frozen=True, slots=True)
class MeasurementMetadata:
    """Host-selected metadata, not a local path or vendor session object."""

    sample_name: str | None = None
    formula: str | None = None
    origin: str | None = None
    citation: str | None = None
    doi: str | None = None
    conditions: MeasurementConditions | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class ImportRequest:
    """One host-read input. Filename is an optional basename hint only."""

    content: bytes
    filename_hint: str | None = None
    media_type: str | None = None
    parameters: Parameters = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.content, bytes):
            raise TypeError("Import content must be immutable bytes.")
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class ImportedSpectrum:
    """Decoded measurement in its reported units; not yet a project object.

    An empty unit string in SpectrumView means not reported. The importer must
    not infer cm^-1 from the fact this is a Raman measurement or silently
    normalize, calibrate, or overwrite the input.
    """

    spectrum: SpectrumView
    name: str | None = None
    metadata: MeasurementMetadata | None = None


@dataclass(frozen=True, slots=True)
class ImportResult:
    """Observations in input order; an empty tuple creates no observations."""

    spectra: tuple[ImportedSpectrum, ...]
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "spectra", "warnings")


class Importer(Protocol):
    """Decode host-supplied bytes; project selection and commit stay in the host."""

    def __call__(self, request: ImportRequest, context: ComputeContext) -> ImportResult: ...


@dataclass(frozen=True, slots=True)
class ReferenceKey:
    """Persistent source namespace and opaque entry ID, not a phase or path."""

    source_id: str
    entry_id: str


@dataclass(frozen=True, slots=True)
class ReferenceEditTarget:
    """Pinned user-library entry. Its revision is checked again at commit."""

    key: ReferenceKey
    revision: str


@dataclass(frozen=True, slots=True)
class ReferenceEditSnapshot:
    """Lossless native card JSON, including profiles and extension fields."""

    target: ReferenceEditTarget
    document_json: str


ReferenceSourceKind = Literal["literature", "database", "measurement", "calculation", "unknown"]


@dataclass(frozen=True, slots=True)
class ReferenceOrigin:
    """One card-local provenance item, linkable by its ID from several fields."""

    id: str
    kind: ReferenceSourceKind = "unknown"
    citation: str | None = None
    doi: str | None = None
    url: str | None = None
    database: str | None = None
    record_id: str | None = None
    laboratory: str | None = None


@dataclass(frozen=True, slots=True)
class ReferenceLine:
    """Line position, FWHM and uncertainty are Raman shifts in cm^-1.

    Optional intensity retains the reported scale; a qualitative label is not
    a numerical intensity. BandView.vibration carries the assignment text.
    """

    band: BandView
    intensity_label: str | None = None
    symmetry: str | None = None
    orientation: str | None = None
    polarization: str | None = None
    confidence: str | None = None
    confidence_value: float | None = None
    comment: str | None = None
    profile_id: str | None = None
    source_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "source_ids")


@dataclass(frozen=True, slots=True)
class ReferenceProfile:
    """Card-local measurement ID. Profile axes retain their declared units.

    Empty unit strings are unknown; a profile can only be used as Raman shift
    after the host verifies compatible units or supplies a valid conversion.
    A metadata-only listing can omit samples without dropping the profile ID.
    """

    id: str
    spectrum: SpectrumView | None = None
    state: str | None = None
    conditions: MeasurementConditions | None = None
    source_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "source_ids")


@dataclass(frozen=True, slots=True)
class ReferenceCard:
    """One immutable source entry; can have lines, profiles, or both.

    Band order is part of the snapshot: an index identifies a line within this
    snapshot only. No profile is selected implicitly. Profile IDs are unique
    within the card, and source/profile links resolve within this snapshot.
    """

    key: ReferenceKey
    name: str | None = None
    formula: str | None = None
    alternative_name: str | None = None
    origin: str | None = None
    citation: str | None = None
    doi: str | None = None
    conditions: MeasurementConditions | None = None
    notes: str | None = None
    revision: str | None = None
    sources: tuple[ReferenceOrigin, ...] = ()
    source_ids: tuple[str, ...] = ()
    bands: tuple[ReferenceLine, ...] = ()
    profiles: tuple[ReferenceProfile, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "sources", "source_ids", "bands", "profiles")


@dataclass(frozen=True, slots=True)
class ReferenceSearchRequest:
    """Catalog-only query, without an observed spectrum or project data.

    The formula is a composition hint, not a phase ID. Required and excluded
    elements are explicit composition filters. Start with cursor=None and
    reuse a continuation only for the same source and unchanged query.
    """

    text: str = ""
    formula: str | None = None
    required_elements: frozenset[str] = frozenset()
    excluded_elements: frozenset[str] = frozenset()
    limit: int = 100
    cursor: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "required_elements", frozenset(self.required_elements))
        object.__setattr__(self, "excluded_elements", frozenset(self.excluded_elements))


@dataclass(frozen=True, slots=True)
class ReferenceSourceInfo:
    """Availability in a local read-only catalog, not a request to prepare it."""

    id: str
    name: str
    status: Literal["ready", "empty", "not_indexed", "unavailable"]
    count: int | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SourceConnection:
    kind: Literal["csv", "folder", "json", "rest"]
    location: str
    fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SourcePackageView:
    key: str
    label: str
    cached: bool = False


@dataclass(frozen=True, slots=True)
class SourceOperationView:
    id: str
    label: str
    available: bool = True


@dataclass(frozen=True, slots=True)
class SourceSettingsRow:
    id: str
    name: str
    category: Literal["builtin", "user", "plugin"]
    status: str
    enabled: bool
    count: int | None = None
    detail: str = ""
    description: str = ""
    website: str = ""
    connection: SourceConnection | None = None
    packages: tuple[SourcePackageView, ...] = ()
    operations: tuple[SourceOperationView, ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceCandidate:
    """Lightweight listing; None is unknown availability, False is absent."""

    key: ReferenceKey
    name: str | None = None
    formula: str | None = None
    revision: str | None = None
    has_bands: bool | None = None
    has_profiles: bool | None = None
    source_name: str | None = None
    laser_nm: float | None = None


@dataclass(frozen=True, slots=True)
class ReferenceSearchResult:
    """At most limit candidates; None continuation marks the end of listing."""

    candidates: tuple[ReferenceCandidate, ...]
    next_cursor: str | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "candidates", "warnings")


@dataclass(frozen=True, slots=True)
class ReferenceFetchRequest:
    """Fetch one entry, optionally pinned to a known source-data revision.

    Set include_profile_samples to False for bounded line-only search batches.
    Profile metadata and IDs can still be returned, but not the sample arrays.
    """

    key: ReferenceKey
    expected_revision: str | None = None
    include_profile_samples: bool = True


@dataclass(frozen=True, slots=True)
class ReferenceFetchResult:
    """Card is present only for found; must match the requested key/revision.

    A source must not silently substitute a different revision for a pinned
    request. Transport or authorization failure is not 'not_found'.
    """

    status: Literal["found", "not_found", "revision_unavailable"]
    card: ReferenceCard | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "warnings")


class ReferenceSource(Protocol):
    """Read-only catalog adapter; neither call writes cards or grants I/O."""

    def search(self, request: ReferenceSearchRequest, context: ComputeContext) -> ReferenceSearchResult: ...

    def fetch(self, request: ReferenceFetchRequest, context: ComputeContext) -> ReferenceFetchResult: ...


@dataclass(frozen=True, slots=True)
class ExportSpectrum:
    """Selected numerical view and bands, with positions in its x unit."""

    spectrum_id: str
    revision: int
    spectrum: SpectrumView
    name: str | None = None
    metadata: MeasurementMetadata | None = None
    bands: tuple[BandView, ...] = ()

    def __post_init__(self) -> None:
        _freeze_tuples(self, "bands")


@dataclass(frozen=True, slots=True)
class ExportSnapshot:
    """Only data explicitly selected for export, not the project or plot state."""

    spectra: tuple[ExportSpectrum, ...] = ()
    references: tuple[ReferenceCard, ...] = ()
    title: str | None = None

    def __post_init__(self) -> None:
        _freeze_tuples(self, "spectra", "references")


@dataclass(frozen=True, slots=True)
class ExportRequest:
    snapshot: ExportSnapshot
    parameters: Parameters = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class ExportArtifact:
    """Encoded artifact. Host validates any basename hint and writes the file."""

    content: bytes
    media_type: str
    filename_hint: str | None = None
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.content, bytes):
            raise TypeError("Export content must be immutable bytes.")
        _freeze_tuples(self, "warnings")


class Exporter(Protocol):
    """Encode a supported snapshot; no project, filesystem or UI handles."""

    def __call__(self, request: ExportRequest, context: ComputeContext) -> ExportArtifact: ...
