from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from typing import TYPE_CHECKING

from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.core.recipe_history import RecipeHistory, cursor_for, history
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.processing_state import (
    MAX_PROCESSING_OPERATIONS, ProcessingOperation, SpectrumProcessingState, recipe_checkpoint,
)
from vibrational_finder.profile_state import SpectrumProfileState
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import observed_by_id, original_observed_for
from vibrational_finder.project_series import new_project_object_id
if TYPE_CHECKING:
    from vibrational_finder.services.phase_deconvolution import PhaseDeconvolutionFit, PhaseSubtractionFit


def can_replay_axis_only(operations) -> bool:
    _, remaining = recipe_checkpoint(operations)
    return all(operation.kind == "axis_offset" for operation in remaining)


def _shift_axis(x, operation):
    offset = float(operation.parameters.get("offset", 0.))
    if not isfinite(offset):
        raise ValueError("Invalid axis offset.")
    return [float(value) + offset for value in x]


@dataclass(frozen=True, slots=True)
class PreparedTransform:
    generation: object
    revision: int
    spectrum: ObservedSpectrum
    state: SpectrumProcessingState
    original: ObservedSpectrum
    needs_embed: bool
    change: object


class SpectrumProcessingController:
    """Apply per-spectrum recipes as atomic project-document transactions."""

    def __init__(self, document: ProjectDocument) -> None:
        self.document = document

    @property
    def project(self):
        return self.document.state

    def _current(self, spectrum_id: str) -> ObservedSpectrum:
        spectrum = observed_by_id(self.project).get(str(spectrum_id))
        if spectrum is None:
            raise ValueError(f"Unknown observed spectrum: {spectrum_id!r}.")
        return spectrum

    def _profile(self, spectrum_id: str) -> SpectrumProfileState | None:
        return self.project.profile_states.get(spectrum_id)

    def _original(self, spectrum_id: str) -> tuple[ObservedSpectrum, bool]:
        current = self._current(spectrum_id)
        original = original_observed_for(self.project, spectrum_id)
        if original is not None:
            return original, spectrum_id not in self.project.original_observed
        return deepcopy(current), True

    def _state_with_operation(
        self,
        spectrum_id: str,
        operation: ProcessingOperation,
    ) -> SpectrumProcessingState:
        profile = self._profile(spectrum_id)
        current_state = profile.processing if profile is not None else SpectrumProcessingState()
        operations = [*current_state.operations, operation]
        if len(operations) > MAX_PROCESSING_OPERATIONS and any(item.materialized is not None for item in operations):
            raise ValueError(f"Materialized history is limited to {MAX_PROCESSING_OPERATIONS} operations. Undo or reset first.")
        return SpectrumProcessingState(operations[-MAX_PROCESSING_OPERATIONS:], revision=current_state.revision + 1)

    def _display_result(
        self,
        spectrum_id: str,
        state: SpectrumProcessingState,
    ) -> tuple[ObservedSpectrum, ObservedSpectrum, bool]:
        current = self._current(spectrum_id)
        original, needs_embed = self._original(spectrum_id)
        if can_replay_axis_only(state.operations):
            samples, operations = recipe_checkpoint(state.operations)
            start, y = samples if samples is not None else (original, original.y)
            x = list(start.x)
            for operation in operations:
                x = _shift_axis(x, operation)
            SpectrumView(tuple(x), tuple(y), start.x_unit, start.y_unit)
            result = replace(original, x=x, y=list(y))
        else:
            from vibrational_finder.services.spectrum_processing import apply_processing_recipe

            result = apply_processing_recipe(original, state, generation=self.document._generation)
        result = replace(
            result,
            id=current.id,
            kind=current.kind,
            name=current.name,
            source_path=current.source_path,
            x_unit=current.x_unit,
            y_unit=current.y_unit,
        )
        return result, original, needs_embed

    def preview(self, spectrum_id: str, operation: ProcessingOperation) -> ObservedSpectrum:
        return self.prepare_transform(spectrum_id, operation).spectrum

    def prepare_transform(self, spectrum_id: str, operation: ProcessingOperation) -> PreparedTransform:
        if operation.materialized is not None:
            raise ValueError("A saved result must be applied through its preview.")
        generation, revision = self.document._generation, self.document.revision
        state = self._state_with_operation(spectrum_id, operation)
        profile = self._profile(spectrum_id)
        if operation.kind == "axis_offset" and (
            profile is None or len(profile.processing.operations) < MAX_PROCESSING_OPERATIONS
        ):
            current = self._current(spectrum_id)
            original, needs_embed = self._original(spectrum_id)
            x = _shift_axis(current.x, operation)
            SpectrumView(tuple(x), tuple(current.y), current.x_unit, current.y_unit)
            result = replace(current, x=x, y=list(current.y))
        else:
            result, original, needs_embed = self._display_result(spectrum_id, state)
        change = cursor_for(self.document, spectrum_id).validate(operation)
        return PreparedTransform(generation, revision, result, state, original, needs_embed, change)

    def apply_transform(self, preview: PreparedTransform) -> ObservedSpectrum:
        if preview.generation is not self.document._generation or preview.revision != self.document.revision:
            raise ValueError("The spectrum or project changed. Preview again.")
        return self._commit_result(preview.spectrum.id, preview.spectrum, preview.state,
                                   preview.original, preview.needs_embed, change=preview.change)

    def phase_subtraction_operation(
        self,
        spectrum_id: str,
        reference_id: str,
        *,
        factor: float | None = None,
        fit_range: tuple[float, float] | None = None,
    ) -> ProcessingOperation:
        from vibrational_finder.services.spectrum_processing import build_phase_subtraction_operation

        return build_phase_subtraction_operation(
            self._current(spectrum_id), self._current(reference_id), factor=factor, fit_range=fit_range,
        )

    def preview_phase_subtraction(self, spectrum_id: str, operation: ProcessingOperation) -> ObservedSpectrum:
        from vibrational_finder.services.spectrum_processing import apply_processing_recipe

        if operation.kind != "phase_subtraction" or operation.parameters.get("input_id") != spectrum_id:
            raise ValueError("The subtraction does not belong to the selected spectrum.")
        return apply_processing_recipe(self._current(spectrum_id), SpectrumProcessingState([operation]))

    def save_phase_residual(self, spectrum_id: str, operation: ProcessingOperation) -> ObservedSpectrum:
        preview = self.preview_phase_subtraction(spectrum_id, operation)
        current = self._current(spectrum_id)
        identity = new_project_object_id("spectrum")
        name = f"{current.name or current.id} − {operation.parameters['phase_name']}"
        residual = replace(preview, id=identity, name=name, source_path="")
        # The residual's recipe starts at the exact processed input used in the fit.
        original = replace(deepcopy(current), id=identity, name=name, source_path="")
        self.project.raman_spectra.append(residual)
        self.project.spectrum_order_ids.append(identity)
        self.project.visible_observed_keys.add(identity)
        self.project.original_observed[identity] = original
        self.project.profile_states[identity] = SpectrumProfileState(
            spectrum=residual, processing=SpectrumProcessingState([operation], revision=1),
        )
        self.document.sync_spectrum_index()
        self.document.mark_changed()
        return residual

    def save_phase_subtraction(
        self, spectrum_id: str, fit: PhaseSubtractionFit, phases: dict[str, tuple[str, str]],
    ) -> ObservedSpectrum:
        import numpy as np
        from vibrational_finder.services.phase_deconvolution import PHASE_SUBTRACTION_METADATA, pack_subtraction

        observed = self._current(spectrum_id)
        x, y = np.asarray(observed.x), np.asarray(observed.y)
        order = np.argsort(x)
        if not np.array_equal(x[order], fit.x) or not np.array_equal(y[order], fit.measured):
            raise ValueError("The measured spectrum changed. Recalculate before saving.")
        if not any(band.removed for band in fit.bands):
            raise ValueError("No bands were subtracted.")
        values = np.empty_like(fit.corrected)
        values[order] = fit.corrected
        identity = new_project_object_id("spectrum")
        derived = replace(
            observed, id=identity, name=f"{observed.name or observed.id} — phase subtraction",
            source_path="", x=list(observed.x), y=values.tolist(),
        )
        metadata = {
            "derivation": "known phase subtraction",
            "mixture_id": spectrum_id,
            PHASE_SUBTRACTION_METADATA: pack_subtraction(fit, phases),
        }
        for key, value in self.project.sample_metadata.get(spectrum_id, {}).items():
            if "laser" in key.lower() or "excitation" in key.lower():
                metadata[key] = value
        self.project.raman_spectra.append(derived)
        self.project.original_observed[identity] = deepcopy(derived)
        self.project.spectrum_order_ids.append(identity)
        self.project.visible_observed_keys.add(identity)
        self.project.sample_metadata[identity] = metadata
        self.document.sync_spectrum_index()
        self.document.mark_changed()
        return derived

    def save_deconvolved_phase(
        self,
        spectrum_id: str,
        main_reference: ObservedSpectrum,
        reference: ObservedSpectrum,
        fit: PhaseDeconvolutionFit,
        multiplier: float,
        *,
        output: str = "component",
    ) -> ObservedSpectrum:
        import numpy as np

        observed = self._current(spectrum_id)
        estimated = fit.estimated_band_counts is not None
        if estimated and not 0 <= multiplier <= 1:
            raise ValueError("An estimated band contribution can only be subtracted up to 100%.")
        identity = new_project_object_id("spectrum")
        output_x = fit.x.tolist()
        if output == "difference":
            derivation = "two-phase fit difference"
            suffix = "fit difference"
            values = fit.difference(multiplier)
        elif output == "without_additional":
            derivation = "additional phase subtraction"
            suffix = f"without {reference.name or reference.id}"
            output_x = list(observed.x)
            values = np.array(observed.y, dtype=float)
            order = np.argsort(output_x)
            coordinates = np.asarray(output_x)[order]
            overlap = (coordinates >= fit.x[0]) & (coordinates <= fit.x[-1])
            if not np.array_equal(coordinates[overlap], fit.x):
                raise ValueError("The spectrum changed after fitting; run Auto fit again.")
            values[order[overlap]] -= fit.additional * multiplier
        elif output == "component":
            derivation = "two-phase profile fit"
            suffix = f"{reference.name or reference.id} (fitted)"
            values = fit.additional * multiplier
        else:
            raise ValueError(f"Unknown phase fit output: {output}")
        derived = replace(
            observed, id=identity, name=f"{observed.name or observed.id} — {suffix}",
            source_path="", x=output_x, y=values.tolist(),
        )
        self.project.raman_spectra.append(derived)
        self.project.original_observed[identity] = deepcopy(derived)
        self.project.spectrum_order_ids.append(identity)
        self.project.visible_observed_keys.add(identity)
        metadata = {
            "derivation": derivation,
            "mixture_id": spectrum_id,
            "mixture_name": observed.name,
            "main_reference_id": main_reference.id,
            "main_reference_name": main_reference.name,
            "additional_reference_id": reference.id,
            "additional_reference_name": reference.name,
            "additional_multiplier": str(multiplier),
            "fit_offset": str(fit.offset),
            "fit_range": f"{fit.x[0]}–{fit.x[-1]} {observed.x_unit}",
        }
        if fit.estimated_band_counts is not None:
            main_count, additional_count = fit.estimated_band_counts
            metadata.update(
                fit_method="estimated from measured bands",
                main_band_count=str(main_count),
                additional_band_count=str(additional_count),
                ambiguous_band_count=str(fit.ambiguous_band_count),
            )
        else:
            metadata.update(main_scale=str(fit.scales[0]), additional_scale=str(fit.scales[1] * multiplier))
        self.project.sample_metadata[identity] = metadata
        self.document.sync_spectrum_index()
        self.document.mark_changed()
        return derived

    def commit(self, spectrum_id: str, operation: ProcessingOperation) -> ObservedSpectrum:
        return self.apply_transform(self.prepare_transform(spectrum_id, operation))

    def commit_materialized_background(
        self,
        spectrum_id: str,
        operation: ProcessingOperation,
        *,
        expected_processing_revision: int,
        expected_input_digest: str,
        preview=None,
    ) -> ObservedSpectrum:
        """Apply the exact displayed background result to the same live input."""
        if operation.materialized_background is None:
            raise ValueError("The operation does not contain a saved background result.")
        return self._commit_materialized(
            spectrum_id, operation, expected_processing_revision, expected_input_digest, "background", preview,
        )

    def commit_materialized_smoothing(
        self,
        spectrum_id: str,
        operation: ProcessingOperation,
        *,
        expected_processing_revision: int,
        expected_input_digest: str,
        preview=None,
    ) -> ObservedSpectrum:
        """Apply the exact displayed smoothing result to the same live input."""
        if operation.materialized_smoothing is None:
            raise ValueError("The operation does not contain a saved smoothing result.")
        return self._commit_materialized(
            spectrum_id, operation, expected_processing_revision, expected_input_digest, "smoothing", preview,
        )

    def _commit_materialized(
        self, spectrum_id: str, operation: ProcessingOperation,
        expected_processing_revision: int, expected_input_digest: str, method: str, preview,
    ) -> ObservedSpectrum:
        material, samples = operation.materialized, operation.materialized_samples
        if material is None or samples is None:
            raise ValueError("The operation does not contain a saved result.")
        current = self._current(spectrum_id)
        profile = self._profile(spectrum_id)
        revision = profile.processing.revision if profile is not None else 0
        if type(expected_processing_revision) is not int or expected_processing_revision != revision:
            raise ValueError(f"Spectrum processing changed. Preview the {method} again.")
        if (material.input_digest != expected_input_digest
                or background_input_digest(spectrum_view_for_background(current)) != expected_input_digest):
            raise ValueError(f"The spectrum input changed. Preview the {method} again.")
        state = self._state_with_operation(spectrum_id, operation)
        original, needs_embed = self._original(spectrum_id)
        if preview is not None and preview is not operation:
            raise ValueError("The operation does not match the preview.")
        view, output = samples
        result = replace(current, x=list(view.x), y=list(output))
        return self._commit_result(spectrum_id, result, state, original, needs_embed, preview=preview)

    def can_undo(self, spectrum_id: str) -> bool:
        profile = self._profile(spectrum_id)
        return bool(profile is not None and profile.processing.operations)

    def can_redo(self, spectrum_id):
        cursor = self.document._recipes.get(spectrum_id)
        profile = self._profile(spectrum_id)
        return bool(cursor and profile and cursor.revision == profile.processing.revision
                    and cursor.session.status()["redo"] is not None)

    def redo(self, spectrum_id):
        if not self.can_redo(spectrum_id):
            raise ValueError("No processing step to redo.")
        profile = self._profile(spectrum_id)
        cursor = history(self.document, spectrum_id, profile.processing)
        state = SpectrumProcessingState(list(cursor.target("redo")), profile.processing.revision + 1)
        result, original, needs_embed = self._display_result(spectrum_id, state)
        return self._commit_result(spectrum_id, result, state, original, needs_embed, move="redo")

    def undo(self, spectrum_id: str) -> ObservedSpectrum:
        current = self._current(spectrum_id)
        profile = self._profile(spectrum_id)
        if profile is None or not profile.processing.operations:
            return current
        state = SpectrumProcessingState(
            operations=list(history(self.document, spectrum_id, profile.processing).target("undo")),
            revision=profile.processing.revision + 1,
        )
        samples = profile.processing.operations[-1].materialized_samples
        if samples is None:
            result, original, needs_embed = self._display_result(spectrum_id, state)
        else:
            original, needs_embed = self._original(spectrum_id)
            saved_input, _ = samples
            result = replace(current, x=list(saved_input.x), y=list(saved_input.y),
                             x_unit=saved_input.x_unit, y_unit=saved_input.y_unit)
        return self._commit_result(spectrum_id, result, state, original, needs_embed, move="undo")

    def reset(self, spectrum_id: str) -> ObservedSpectrum:
        current = self._current(spectrum_id)
        profile = self._profile(spectrum_id)
        if profile is None or not profile.processing.operations:
            return current
        state = SpectrumProcessingState([], revision=profile.processing.revision + 1)
        result, original, needs_embed = self._display_result(spectrum_id, state)
        return self._commit_result(spectrum_id, result, state, original, needs_embed)

    def _commit_result(
        self,
        spectrum_id: str,
        result: ObservedSpectrum,
        state: SpectrumProcessingState,
        original: ObservedSpectrum,
        needs_embed: bool,
        *, move=None, preview=None, change=None,
    ) -> ObservedSpectrum:
        spectra = self.project.raman_spectra
        index = next((i for i, spectrum in enumerate(spectra) if spectrum.id == spectrum_id), None)
        if index is None:
            raise ValueError(f"Unknown observed spectrum: {spectrum_id!r}.")

        profile = self.project.profile_states.get(spectrum_id)
        profile = profile or SpectrumProfileState()
        if move or state.operations:
            cursor = history(self.document, spectrum_id, profile.processing)
            if move:
                cursor.move(move, state.operations)
            else:
                # A rolled recipe no longer has the same first step. Rebase before navigating.
                if len(cursor.current) == MAX_PROCESSING_OPERATIONS:
                    rebased = RecipeHistory(state)
                    self.document._recipes[spectrum_id] = rebased
                    cursor.close()
                    cursor = rebased
                else:
                    cursor.record(state.operations, preview=preview, change=change)
            cursor.revision = state.revision
        elif spectrum_id in self.document._recipes:
            self.document._recipes.pop(spectrum_id).close()
        self.project.profile_states[spectrum_id] = profile
        spectra[index] = result
        if needs_embed:
            self.project.original_observed[spectrum_id] = deepcopy(original)
        self.project.sample_bands.pop(spectrum_id, None)
        profile.spectrum = result
        profile.processing = state
        profile.results.clear()
        profile.residual_results.clear()
        profile.saved_gain = None
        profile.phase_fit = None
        profile.browse_records.clear()
        profile.selected_results.clear()
        profile.visible_selected_candidate_keys.clear()
        profile.cumulative_unassigned_bands.clear()
        self.document.mark_changed()
        return result
