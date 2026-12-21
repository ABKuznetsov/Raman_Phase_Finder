"""Describe unavailable methods used by results already saved in a project."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import chain

from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.processing import SMOOTHING_SLOT
from vibrational_finder.plugins import PEAK_SHAPE, get_registry
from vibrational_finder.plugins.match_ranker import local_match_rankers
from vibrational_finder.plugins.peak_shapes import GAUSSIAN_ID, GAUSSIAN_VERSION
from vibrational_finder.project_state import VibrationalProjectState


@dataclass(frozen=True, slots=True)
class ProjectPluginNotice:
    method: str
    label: str
    build: str = ""

    @property
    def builtin_instruction(self) -> str:
        if self.method == "Match":
            return "Match: Identify compounds ▾ → Primary Match ranking → Standard Match."
        if self.method == "Background":
            return "Background: Processing → Background → choose built-in Auto / arPLS for a new preview."
        if self.method == "Smoothing":
            return "Smoothing: Processing → Smoothing → choose a built-in smoothing method for a new preview."
        if self.method == "Scientific result":
            return ("Scientific result: Tools → Scientific results to view the saved output "
                    "or use it as input to another approved method without installing the producer.")
        return "Deconvolution: Processing → Phase deconvolution → Peak shape → Gaussian."


def project_plugin_notices(project: VibrationalProjectState) -> tuple[ProjectPluginNotice, ...]:
    # Collect saved provenance only, never the sender's settings or plugin code.
    match_releases = set()
    shapes = set()
    numerical_methods = set()
    results = [project.working_references]
    for profile in project.profile_states.values():
        results.extend((profile.results, profile.selected_results, profile.residual_results))
        if profile.phase_fit is not None and (fit := profile.phase_fit.fit) is not None:
            shapes.add((fit.peak_shape_id, fit.peak_shape_version))
        for operation in profile.processing.operations:
            checkpoint = operation.materialized
            if checkpoint is not None and checkpoint.method.digest is not None:
                slot = BASELINE_SLOT if operation.materialized_background is not None else SMOOTHING_SLOT
                numerical_methods.add((slot, checkpoint.method))
    for result in chain.from_iterable(results):
        if result.match_rank is not None:
            match_releases.add(result.match_rank.release)

    notices = []
    if match_releases:
        try:
            available = {manifest.identity for manifest in local_match_rankers().available()}
        except (OSError, ValueError, RecursionError):
            available = set()
        for release in sorted(match_releases - available, key=lambda release: release.key):
            notices.append(ProjectPluginNotice("Match", f"{release.plugin_id} {release.version}", release.digest))
    shapes.discard((GAUSSIAN_ID, GAUSSIAN_VERSION))
    if shapes:
        registry = get_registry()
        for identifier, version in sorted(shapes):
            try:
                registry.resolve(PEAK_SHAPE, identifier, version=version)
            except KeyError:
                notices.append(ProjectPluginNotice("Peak shape", f"{identifier} {version}"))
    scientific_methods = {artifact.method for artifact in project.artifacts if artifact.method.digest is not None}
    if numerical_methods or scientific_methods:
        from vibrational_finder.plugin_host.background_releases import BackgroundReleases

        try:
            available_methods = {(spec.slot, spec.method) for spec in BackgroundReleases().available()}
        except (OSError, ValueError, RecursionError):
            available_methods = set()
        for slot, method in sorted(numerical_methods - available_methods, key=lambda item: (
            item[0], item[1].plugin_id, item[1].version, item[1].contribution_id, item[1].digest,
        )):
            notices.append(ProjectPluginNotice(
                "Background" if slot == BASELINE_SLOT else "Smoothing",
                f"{method.plugin_id} {method.version} ({method.contribution_id})",
                method.digest or "",
            ))
        described_methods = {method for _slot, method in numerical_methods}
        available_producers = {method for _slot, method in available_methods}
        for method in sorted(scientific_methods - described_methods - available_producers, key=lambda method: (
            method.plugin_id, method.version, method.contribution_id, method.digest,
        )):
            notices.append(ProjectPluginNotice(
                "Scientific result", f"{method.plugin_id} {method.version} ({method.contribution_id})", method.digest or "",
            ))
    return tuple(notices)
