"""Serve bounded artifact reads from a scoped action's saved snapshot."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock, current_thread

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.plugin_api.artifacts import (
    MAX_REFERENCE_BANDS, MAX_SCIENTIFIC_ARTIFACTS, ReferenceSetResult, ScientificArtifact, SpectrumResult, _check_ref,
)
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.data_access import (
    DATA_REFERENCE_SET_READ, DATA_SPECTRUM_BLOCK_READ, MAX_REFERENCE_SET_BLOCK_CARDS, MAX_REFERENCE_SET_BLOCK_LINES,
    MAX_SPECTRUM_BLOCK_POINTS, REFERENCE_POSITION_UNIT, ArtifactDigest, DataAccess, ReferenceSetBlock,
    ReferenceSetDescriptor, SpectrumBlock, SpectrumDescriptor,
)
from vibrational_finder.plugin_host.artifact_content import reference_set_content_digest, spectrum_content_digest


_MAX_DESCRIPTIONS = 128
_MAX_READS = 128
_MAX_POINTS = 65_536
_current_access: ContextVar[_CallbackDataAccess | None] = ContextVar("artifact_data_access", default=None)


class DataAccessSession:
    """Own one action's saved artifact snapshot and cumulative read limits."""

    def __init__(
        self, artifacts: tuple[ScientificArtifact, ...], require_current: Callable[[], None],
        *, read_scopes: frozenset[str],
    ) -> None:
        if (type(artifacts) is not tuple or len(artifacts) > MAX_SCIENTIFIC_ARTIFACTS
                or any(type(item) is not ScientificArtifact for item in artifacts)):
            raise ValueError("A data access session needs a bounded snapshot of saved scientific artifacts.")
        if len({item.ref.id for item in artifacts}) != len(artifacts):
            raise ValueError("Saved scientific artifact IDs must be unique.")
        if not read_scopes or not read_scopes <= {DATA_SPECTRUM_BLOCK_READ, DATA_REFERENCE_SET_READ}:
            raise ValueError("A data access session needs explicit payload scopes.")
        self._read_scopes = frozenset(read_scopes)
        self._spectra = {
            item.ref: item.payload.spectrum for item in artifacts
            if DATA_SPECTRUM_BLOCK_READ in read_scopes and type(item.payload) is SpectrumResult
        }
        self._reference_sets = {
            item.ref: item.payload for item in artifacts
            if DATA_REFERENCE_SET_READ in read_scopes and type(item.payload) is ReferenceSetResult
        }
        self._guard = require_current
        self._descriptions = 0
        self._reads = 0
        self._points = 0
        self._reference_lines = 0
        self._digests: dict[ArtifactRef, ArtifactDigest] = {}
        self._hashed_points = 0
        self._hashed_lines = 0
        self._callback_lock = Lock()

    def _require_current(self) -> None:
        checkpoint()
        self._guard()
        checkpoint()

    def _spectrum(self, ref: ArtifactRef) -> SpectrumView:
        _check_ref(ref)
        if ref.kind != "spectrum":
            raise ValueError("Only saved spectrum artifacts support sample access.")
        spectrum = self._spectra.get(ref)
        if spectrum is None:
            raise ValueError("This saved spectrum is not available in the current action run.")
        return spectrum

    def _reference_set(self, ref: ArtifactRef) -> ReferenceSetResult:
        _check_ref(ref)
        if ref.kind != "references":
            raise ValueError("Only saved reference sets support reference block access.")
        saved = self._reference_sets.get(ref)
        if saved is None:
            raise ValueError("This saved reference set is not available in the current action run.")
        return saved

    def _consume_description(self) -> None:
        if self._descriptions >= _MAX_DESCRIPTIONS:
            raise ValueError(f"An action can request at most {_MAX_DESCRIPTIONS} artifact descriptions.")
        self._descriptions += 1

    def _consume_read(self) -> None:
        if self._reads >= _MAX_READS:
            raise ValueError(f"An action can read at most {_MAX_READS} artifact blocks.")
        self._reads += 1

    def _fingerprint(self, ref: ArtifactRef, payload: SpectrumView | ReferenceSetResult) -> ArtifactDigest:
        self._consume_description()
        previous = self._digests.get(ref)
        if previous is not None:
            self._require_current()
            return previous
        if isinstance(payload, SpectrumView):
            points = len(payload.x)
            if self._hashed_points + points > _MAX_POINTS:
                raise ValueError(f"An action can fingerprint at most {_MAX_POINTS:,} spectral pairs.")
            self._hashed_points += points
            result = spectrum_content_digest(payload)
        else:
            lines = sum(len(card.bands) for card in payload.references)
            if self._hashed_lines + lines > MAX_REFERENCE_BANDS:
                raise ValueError(f"An action can fingerprint at most {MAX_REFERENCE_BANDS:,} reference lines.")
            self._hashed_lines += lines
            result = reference_set_content_digest(payload)
        self._require_current()
        self._digests[ref] = result
        return result

    @contextmanager
    def open(self) -> Iterator[DataAccess]:
        """Supply a fresh facade for exactly one synchronous action callback."""
        if _current_access.get() is not None or not self._callback_lock.acquire(blocking=False):
            raise ValueError("Complete the current data access callback before opening another.")
        try:
            self._require_current()
            access = _CallbackDataAccess(self)
            token = _current_access.set(access)
            try:
                yield access
            finally:
                access._session = None
                _current_access.reset(token)
        finally:
            self._callback_lock.release()


class _CallbackDataAccess:
    __slots__ = ("_session", "_thread")

    def __init__(self, session: DataAccessSession) -> None:
        self._session: DataAccessSession | None = session
        self._thread = current_thread()

    def _active_session(self, scope: str) -> DataAccessSession:
        session = self._session
        if session is None or self._thread is not current_thread() or _current_access.get() is not self:
            raise ValueError("Artifact data access is only available during its action callback.")
        if scope not in session._read_scopes:
            raise ValueError(f"This action lacks permission for {scope!r}.")
        session._require_current()
        return session

    def describe(self, ref: ArtifactRef) -> SpectrumDescriptor:
        session = self._active_session(DATA_SPECTRUM_BLOCK_READ)
        spectrum = session._spectrum(ref)
        session._consume_description()
        descriptor = SpectrumDescriptor(ref, len(spectrum.x), spectrum.x_unit, spectrum.y_unit)
        session._require_current()
        return descriptor

    def read_block(self, ref: ArtifactRef, start: int, stop: int) -> SpectrumBlock:
        session = self._active_session(DATA_SPECTRUM_BLOCK_READ)
        spectrum = session._spectrum(ref)
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= len(spectrum.x):
            raise ValueError("A spectrum block needs a nonempty half-open interval within the saved samples.")
        points = stop - start
        if points > MAX_SPECTRUM_BLOCK_POINTS:
            raise ValueError(f"A spectrum block can contain at most {MAX_SPECTRUM_BLOCK_POINTS:,} paired samples.")
        if session._points + points > _MAX_POINTS:
            raise ValueError(f"An action can read at most {_MAX_POINTS:,} paired samples in total.")
        session._consume_read()
        session._points += points
        block = SpectrumBlock(ref, start, stop, spectrum.x[start:stop], spectrum.y[start:stop])
        session._require_current()
        return block

    def describe_reference_set(self, ref: ArtifactRef) -> ReferenceSetDescriptor:
        session = self._active_session(DATA_REFERENCE_SET_READ)
        references = session._reference_set(ref).references
        session._consume_description()
        descriptor = ReferenceSetDescriptor(
            ref, len(references), sum(len(card.bands) for card in references), REFERENCE_POSITION_UNIT,
        )
        session._require_current()
        return descriptor

    def read_reference_block(self, ref: ArtifactRef, start: int, stop: int) -> ReferenceSetBlock:
        session = self._active_session(DATA_REFERENCE_SET_READ)
        references = session._reference_set(ref).references
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= len(references):
            raise ValueError("A reference block needs a nonempty half-open interval within the saved set.")
        if stop - start > MAX_REFERENCE_SET_BLOCK_CARDS:
            raise ValueError(f"A reference block can contain at most {MAX_REFERENCE_SET_BLOCK_CARDS} cards.")
        cards = references[start:stop]
        lines = sum(len(card.bands) for card in cards)
        if lines > MAX_REFERENCE_SET_BLOCK_LINES:
            raise ValueError(f"A reference block can contain at most {MAX_REFERENCE_SET_BLOCK_LINES:,} lines.")
        if session._reference_lines + lines > MAX_REFERENCE_BANDS:
            raise ValueError(f"An action can read at most {MAX_REFERENCE_BANDS:,} reference lines in total.")
        session._consume_read()
        session._reference_lines += lines
        session._require_current()
        return ReferenceSetBlock(ref, start, stop, cards)

    def content_digest(self, ref: ArtifactRef) -> ArtifactDigest:
        _check_ref(ref)
        if ref.kind == "spectrum":
            session = self._active_session(DATA_SPECTRUM_BLOCK_READ)
            return session._fingerprint(ref, session._spectrum(ref))
        if ref.kind == "references":
            session = self._active_session(DATA_REFERENCE_SET_READ)
            return session._fingerprint(ref, session._reference_set(ref))
        raise ValueError("Only saved spectra and reference sets support content digests.")
