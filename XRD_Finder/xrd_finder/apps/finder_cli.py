from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path

from xrd_finder.finder import FinderCandidateInput, FinderInput, FinderService
from xrd_finder.instrument.models import InstrumentProfile, RadiationProfile
from xrd_finder.instrument.profile_io import load_instrument_profile


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone XRD phase finder core runner")
    parser.add_argument("pattern", help="Observed XRD pattern file")
    parser.add_argument("--cif", action="append", default=[], help="Candidate CIF file. May be repeated.")
    instrument = parser.add_mutually_exclusive_group()
    instrument.add_argument("--wavelength", type=float, default=None, help="Monochromatic wavelength in angstrom")
    instrument.add_argument("--instrument-profile", help="Instrument profile JSON file (default: built-in Cu K-alpha)")
    parser.add_argument("--output", default="", help="Optional JSON result path")
    parser.add_argument("--raw", action="store_true",
                        help="Use legacy direct Finder settings without automatic preprocessing")
    args = parser.parse_args()

    for value in args.cif:
        path = Path(value)
        try:
            if not path.is_file():
                raise FileNotFoundError("CIF file does not exist or is not a regular file")
            with path.open('rb') as stream:
                stream.read(1)
        except OSError as exc:
            parser.error(f"Cannot read CIF '{path}': {exc}")

    try:
        if args.instrument_profile:
            profile = load_instrument_profile(args.instrument_profile)
        elif args.wavelength is not None:
            profile = InstrumentProfile(radiation=RadiationProfile.custom_monochromatic(args.wavelength))
        else:
            profile = InstrumentProfile.default_cu_kalpha()
        if any(not math.isfinite(component.wavelength_angstrom)
               or not math.isfinite(component.weight) for component in profile.radiation.components):
            raise ValueError("Radiation wavelengths and weights must be finite")
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        parser.error(f"Invalid instrument profile: {exc}")

    candidates = [
        FinderCandidateInput(cif_path=str(Path(path)), name=Path(path).stem, source="cli")
        for path in args.cif
    ]
    from xrd_finder.platform.core.action_steps import ActionSteps, incremental
    from xrd_finder.platform.core.task_runtime import run_core_task
    from xrd_finder.io.xy_loader import load_xy
    from xrd_finder.application.analysis import prepare_fit
    from xrd_finder.application.signal_quality import scan_quality, phase_quality
    import numpy as np

    def calculate():
        if args.raw:
            inputs = FinderInput(
                pattern_path=str(Path(args.pattern)), candidates=candidates,
                wavelength=profile.radiation.components[0].wavelength_angstrom,
                include_kalpha2=len(profile.radiation.components) > 1,
                instrument_profile=profile,
            )
        else:
            observed = load_xy(args.pattern)
            _, inputs = prepare_fit(observed[:, 0], observed[:, 1], candidates, profile)
        # One invocation owns one document. No file handles survive the task.
        from xrd_finder.io.finder_result_cache import cif_content_signature
        from xrd_finder import __version__
        key = [__version__, args.raw, cif_content_signature(args.pattern), profile.calculation_payload(),
               [(c.cif_path, cif_content_signature(c.cif_path)) for c in candidates]]
        result = incremental("xrd.cli_fit", key, lambda: FinderService().run(inputs))
        payload = asdict(result)
        payload["quality"] = scan_quality(result.pattern_y if args.raw else observed[:, 1])
        residual = np.asarray(result.pattern_y) - np.asarray(result.calculated_total)
        ratios = phase_quality(np.asarray(result.pattern_x), residual, result, key)
        for candidate, ratio in zip(payload["candidates"], ratios, strict=True):
            candidate["snr"] = ratio
        return payload

    def execute():
        steps = ActionSteps()
        try:
            with steps.scope():
                return calculate()
        finally:
            steps.clear()

    payload = run_core_task(execute)
    completed = {candidate["candidate_key"] for candidate in payload["candidates"]}
    skipped = [candidate.cif_path for candidate in candidates if candidate.cif_path not in completed]
    if skipped:
        parser.error("Could not calculate CIF candidates: " + ", ".join(skipped))
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
