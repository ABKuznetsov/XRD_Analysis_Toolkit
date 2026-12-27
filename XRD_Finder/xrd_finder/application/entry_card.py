"""On-demand candidate inspection, separate from the accepted working set."""
from hashlib import sha256

from xrd_finder.platform.core.action_steps import incremental
from xrd_finder import __version__
from xrd_finder.io.cif_loader import create_phase_from_cif
from xrd_finder.services.source_registry import is_structure_source

from . import library
from .presentation import candidate_rows
from .typography import canonical_display_formula, typeset_space_group


def structure_text(path):
    phase, structure = create_phase_from_cif(path)
    cell = structure.cell
    lines = [typeset_space_group(phase.space_group), "CIF cell   (Å, °, Å³)",
             "   ".join(f"{key}={value:.6g}" for key in ("a","b","c","alpha","beta","gamma","volume")
                        if (value := getattr(cell, key, None)) is not None)]
    if structure.metadata.get("symmetry_recovery"):
        lines += ["", structure.metadata["symmetry_recovery"]]
    if structure.metadata.get("publication"):
        lines += ["", structure.metadata["publication"]]
    if structure.atoms:
        lines += ["", "Atoms   x   y   z   Occ   B"]
        lines += ["  ".join(str(v) if v is not None else "—" for v in
                  (a.label, a.x, a.y, a.z, a.occupancy, a.biso)) for a in structure.atoms]
    return "\n".join(lines)


def inspect(state, params):
    row, card = library.candidate(state, params)
    key = row["id"]
    cards, display = candidate_rows(row, state)
    shown = display[params["number"]-1]
    lines = ["   ".join(filter(None, shown[:3])), "   ".join(filter(None, shown[3:6])),
             f"Match  {shown[6]}     Gain  {shown[7]}     I/Ic  {shown[8]}"]
    formula = canonical_display_formula(card[2])
    if formula:
        alternatives = [f"{i}.  {c[0]}  {c[1]}   {v[4]}   {v[5]}" for i, (c, v) in
                        enumerate(zip(cards, display, strict=True), 1)
                        if c[:2] != card[:2] and canonical_display_formula(c[2]) == formula]
        if alternatives:
            lines += ["", "Same formula in this list", *alternatives]
    state.get("overlays", {}).pop(key, None)
    if card[0] == "PDF2":
        from .powder import card_data
        peaks, details = card_data(state, row, card)
        lines += ["", str(details.get("space_group") or ""), "Reference lines   d (Å)   I   h k l"]
        lines.extend(f"{p.d_spacing:.6g}   {p.intensity:.5g}   " +
                     " ".join(str(v) if v is not None else "—" for v in (p.h,p.k,p.l)) for p in peaks)
    elif is_structure_source(card[0]):
        try:
            with library.candidate_file(state, row, card) as path:
                digest = sha256(path.read_bytes()).hexdigest()
                lines += ["", incremental("xrd.card", [__version__, digest], lambda: structure_text(path))]
                if not row["metadata"].get("peak_list"):
                    overlay = library.calculate_overlay(row, card, path, digest)
                    state.setdefault("overlays", {})[key] = overlay
                    lines += ["", "Single-phase overlay   2θ (°)   I   h k l"]
                    lines += [f"{angle:.4f}   {intensity:.5g}   {h} {k} {l}"
                              for angle, intensity, h, k, l in zip(*(overlay[k] for k in
                              ("x","intensities","h","k","l")), strict=True)]
        except library.MissingStructure:
            lines += ["", "CIF is missing locally. Enable download or add a CIF file."]
    else:
        lines += ["", "No CIF structure for a reference pattern."]
    state.setdefault("entry_cards", {})[key] = "\n".join(lines)
