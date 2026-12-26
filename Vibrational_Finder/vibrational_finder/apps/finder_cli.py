from __future__ import annotations

import argparse
import sys

from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.export import write_match_table
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.io.xy_loader import load_raman_spectrum
from vibrational_finder.matching import MatchingOptions, rank_candidates
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.services import UserLibrarySource


def _phase_search(library, query, observed, accepted_ids):
    from vibrational_finder.services.candidate_search_service import CandidateSearchOptions, CandidateSearchService
    from vibrational_finder.gain_work import GainEvidenceCache, configure_gain, run_gain, snapshot_gain
    from vibrational_finder.profile_state import SpectrumProfileState

    service = CandidateSearchService([library])
    profile = SpectrumProfileState(spectrum=observed)
    cache = GainEvidenceCache()

    def execute(options, bands):
        return service.search(query, observed, options, observed_bands=list(bands))

    for entry in [*accepted_ids, None]:
        options = CandidateSearchOptions(auto_match=True, primary_raman=not profile.selected_results)
        if profile.selected_results:
            work = snapshot_gain(profile)
            if work is None:
                raise ValueError("Cannot evaluate the accepted references.")
            configured = configure_gain(options, profile.selected_results)
            _, _, result = run_gain(work, cache.prepare(work), configured, execute)
        else:
            result = service.search(query, observed, options)
        if result.source_failures:
            raise ValueError(str(result.source_failures))
        if entry is None:
            return result.matches
        selected = [row for row in result.matches if row.candidate.entry_id == entry]
        if len(selected) != 1:
            raise ValueError(f"Expected a unique candidate in the current list for --accept {entry}")
        profile.selected_results.append(selected[0])


def run_single_kind(default_kind: SignalKind = SignalKind.RAMAN) -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--experiment", required=True, help="Experimental Raman spectrum")
    parser.add_argument("--kind", choices=["raman"], default=SignalKind.RAMAN.value)
    parser.add_argument("--library", required=True, help="CSV manifest with reference spectra")
    parser.add_argument("--query", default="", help="Optional text filter for the library")
    parser.add_argument("--phase-search", action="store_true", help="Use desktop Raman Match (default)")
    parser.add_argument("--accept", action="append", default=[], metavar="ENTRY",
                        help="Accept a listed entry and run Gain. Repeat in acceptance order.")
    parser.add_argument("--tolerance", type=float, help="Use legacy band comparison with this tolerance in cm-1")
    parser.add_argument("--export", default="", help="Optional CSV output path")
    args = parser.parse_args()

    if args.tolerance is not None and (args.phase_search or args.accept):
        parser.error("--tolerance applies to the legacy band comparison only")
    if args.tolerance is None:
        from vibrational_finder.plugins import prepare_desktop_plugins
        prepare_desktop_plugins()

    if default_kind not in {SignalKind.RAMAN, SignalKind.UNKNOWN}:
        parser.error("Only Raman spectra are supported.")

    def search():
        observed = load_raman_spectrum(
            args.experiment, on_warning=lambda message: print(f"{args.experiment}: {message}", file=sys.stderr),
        )
        library = UserLibrarySource(args.library)
        query = SourceQuery(text=args.query, kind=SignalKind.RAMAN)
        if args.tolerance is None:
            return _phase_search(library, query, observed, args.accept)
        candidates = library.load_candidates(query)
        return rank_candidates(observed, candidates, MatchingOptions(tolerance_cm1=args.tolerance))

    try:
        results = run_core_task(search)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    metric = "gain" if args.accept else "match"
    if args.accept:
        from vibrational_finder.apps.frontend_phases import NO_ADDITIONAL_PHASES
        from vibrational_finder.gain_work import automatic_gain
        if not any(map(automatic_gain, results)):
            print(NO_ADDITIONAL_PHASES, file=sys.stderr)
    rows = [
        {
            "source": result.candidate.source,
            "entry": result.candidate.entry_id,
            "formula": result.candidate.formula,
            "compound": result.candidate.name,
            "kind": result.candidate.kind.value,
            metric: f"{result.score.combined:.1f}",
            "position": f"{result.score.position:.1f}",
            "intensity": f"{result.score.intensity:.1f}",
            "correlation": f"{result.score.correlation:.1f}",
            "coverage": f"{result.score.coverage:.1f}",
            "x_shift_cm1": f"{result.score.x_shift:.1f}",
            "bands": f"{result.score.matched_features}/{result.score.total_features}",
        }
        for result in results
    ]
    if args.export:
        run_core_task(lambda: write_match_table(args.export, rows))
    for row in rows[:25]:
        print(
            f"{row[metric]:>5}%  {row['source']}:{row['entry']}  "
            f"{row['formula']:<12} {row['compound']}  "
            f"corr={row['correlation']} bands={row['bands']} shift={row['x_shift_cm1']}"
        )
    return 0


def main() -> int:
    return run_single_kind()


if __name__ == "__main__":
    raise SystemExit(main())
