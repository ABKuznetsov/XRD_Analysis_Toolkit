"""Conservative recovery of redundant full-cell rows beyond CIF written precision.

Native CRiStMa handles ordinary precision and standard uncertainties first.
The extra tolerance is only for an unambiguous bijection to a complete cell.
"""
from collections import Counter
from dataclasses import replace
import math

import numpy as np

MAX_DISTANCE_A = .01
MAX_FRACTIONAL = .001
MODEL = "full-cell-rounding-v1"
_ALLOWED = {"cif.map.symmetry_expanded_sites_collapsed", "cif.map.occupancy_defaulted"}


def _rows(site):
    meta = site.metadata
    return meta.get("symmetry_source_rows", (meta.get("source_row"),))


def _matches_formula(block, formula, counts):
    from xrd_finder.finder.composition_validation import formula_amounts
    amounts = formula_amounts(formula)
    if counts.keys() != amounts.keys():
        return False
    z = sum(counts.values()) / sum(amounts.values())
    reported = block.scalar("_cell_formula_units_Z")
    if reported and reported.value not in (".", "?"):
        z = float(reported.value)
    elif len(counts) == 1:
        return False
    return (math.isfinite(z) and z >= 1 and abs(z-round(z)) < 1e-6
            and all(abs(n-round(z)*amounts[s]) < 1e-6 for s,n in counts.items()))


def recover_full_cell(result):
    if not result.ok or len(result.structures) != 1 or len(getattr(result.document, "blocks", ())) != 1:
        return result
    crystal = result.structures[0]
    group = crystal.space_group
    if not crystal.formula or not group or len(group.operations) < 2:
        return result
    # A conventional asymmetric-unit file cannot be identified as a complete
    # expanded cell from proximity alone. Require native repetitions or Z.
    block = result.document.blocks[0]
    z = block.scalar("_cell_formula_units_Z")
    if not any(len(_rows(s)) > 1 for s in crystal.sites) and (not z or z.value in ("?", ".")):
        return result
    if any(d.severity.value != "info" and d.code not in _ALLOWED for d in result.diagnostics):
        return result
    loops = block.loops_with_tag("_atom_site_label")
    if len(loops) != 1 or block.loops_with_tag("_atom_site_aniso_label"):
        return result
    loop = loops[0]
    if sum(s.calculated_multiplicity or 0 for s in crystal.sites) <= len(loop.row_tokens):
        return result
    try:
        return _recover(result, crystal, block, loop)
    except (ValueError, ArithmeticError):
        # Unsupported formulas, missing coordinates or unresolved symmetry
        # must retain the original native model and all original diagnostics.
        return result


def _recover(result, crystal, block, loop):
    from cristma.core.values import parse_measured_value
    from cristma.io.cif.document import SourceEdit
    from cristma.io.cif.handler import CifFormatHandler
    from cristma.io.cif.writer import write_cif_document
    from cristma.io.diagnostics import Diagnostic, Severity
    from cristma.symmetry.orbit import expand_orbit

    rows = loop.row_tokens
    columns = [loop.column_index("_atom_site_fract_"+k) for k in "xyz"]
    if None in columns or len({site.label for site in crystal.sites}) != len(crystal.sites):
        return result
    owners = {}
    counts = Counter()
    native_counts = Counter()
    for site in crystal.sites:
        if (len(site.components) != 1 or site.disorder_group is not None or site.disorder_assembly is not None
                or not site.calculated_multiplicity or site.components[0].occupancy.value != 1.
                or site.reported_multiplicity not in (None, site.calculated_multiplicity)):
            return result
        element = site.components[0].species.require_element()
        native_counts[element] += site.calculated_multiplicity
        for index in _rows(site):
            if index is None or index in owners:
                return result
            owners[index] = site
            counts[element] += 1
    if set(owners) != set(range(len(rows))) or not _matches_formula(block, crystal.formula, counts):
        return result
    # When Z is unknown, two different cell sizes may satisfy the same
    # stoichiometry. Never replace an already consistent native model.
    if _matches_formula(block, crystal.formula, native_counts):
        return result
    xyz = np.asarray([[parse_measured_value(row[k].raw).value for k in columns] for row in rows], dtype=float)
    if not np.isfinite(xyz).all():
        return result
    edits, notes, used, expected = [], [], set(), {}
    for site in crystal.sites:
        if site.id in used:
            continue
        images = expand_orbit(site, crystal.space_group.operations, cell=crystal.cell)
        matched = {}
        for image in images:
            delta = xyz - image.fractional
            delta -= np.rint(delta)
            near = np.flatnonzero(np.max(np.abs(delta), axis=1) <= MAX_FRACTIONAL)
            distances = np.linalg.norm(delta[near] @ crystal.cell.matrix, axis=1)
            candidates = [(int(i), d) for i,d in zip(near, distances, strict=True) if d <= MAX_DISTANCE_A]
            # Reject split positions, duplicate images and incomplete orbits.
            if len(candidates) != 1:
                return result
            index, distance = candidates[0]
            other = owners[index]
            if (index in matched or other.id in used or site.components != other.components
                    or site.displacement != other.displacement or site.wyckoff != other.wyckoff
                    or site.calculated_multiplicity != other.calculated_multiplicity
                    or site.reported_multiplicity != other.reported_multiplicity):
                return result
            matched[index] = (xyz[index]-delta[index], distance)
        members = {owners[i].id for i in matched}
        if (site.id not in members or len(matched) != site.calculated_multiplicity
                or any(not set(_rows(owners[i])).issubset(matched) for i in matched)):
            return result
        used.update(members)
        expected[site.label] = set(matched)
        if len(members) == 1:
            continue
        # Keep the first native representative, without averaging coordinates.
        # Re-map a transient text so CRiStMa validates all component/ADP
        # constraints and records its own operation and source-row aliases.
        for i, (target, distance) in sorted(matched.items()):
            if owners[i].id == site.id:
                continue
            for col, value in zip(columns, target, strict=True):
                span = rows[i][col].span
                edits.append(SourceEdit(span.start.offset, span.end.offset, f"{value:.12f}"))
            label = rows[i][loop.column_index("_atom_site_label")].value
            notes.append(f"{label} → {site.label} ({distance:.6g} Å)")
    if not edits or len(used) != len(crystal.sites):
        return result
    text = write_cif_document(replace(result.document, edits=tuple(edits)))
    mapped = CifFormatHandler().read_text(text)
    if not mapped.ok or len(mapped.structures) != 1 or any(
            d.severity.value != "info" and d.code not in _ALLOWED for d in mapped.diagnostics):
        return result
    model = mapped.structures[0]
    if len(model.sites) != len(expected) or any(
            set(_rows(s)) != expected.get(s.label) or len(_rows(s)) != s.calculated_multiplicity
            for s in model.sites):
        return result
    from xrd_finder.finder.composition_validation import occupied_composition
    if occupied_composition(model) != counts:
        return result
    message = "CIF symmetry · " + ", ".join(notes)
    model = replace(model, metadata={**model.metadata, "symmetry_recovery": message,
                                     "source_representation": MODEL})
    note = Diagnostic(Severity.INFO, "xrd.cif.rounded_full_cell", message)
    return replace(result, structures=(model,), diagnostics=(*mapped.diagnostics, note))
