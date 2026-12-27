"""Display-only transforms. Never alter measurements or scientific inputs."""
from dataclasses import dataclass
from types import SimpleNamespace


EXPERIMENTAL_LAYERS = ("observed", "background", "amorphous")


@dataclass(frozen=True)
class PlotControls:
    normalize: str
    offset: str
    layers: str
    markers: str
    monochrome: str


@dataclass
class PlotOptions:
    def configure(self, values, workbench, changed=None):
        from .graph_settings import FLAGS, aspect_label
        self.style = SimpleNamespace(**values)
        if changed is None or {"aspect", "custom_aspect_width", "custom_aspect_height"} & changed:
            self.aspect = aspect_label(values, workbench)
        for key in FLAGS:
            if changed is None or key in changed:
                self.change(key, values[key])
        if changed is None:
            self.auto_sticks = not self.sticks

    def reference_plot(self, data, tr):
        """All contributions to a single pattern share its baseline, including the sum."""
        from .graph_settings import OPTIONS
        from .plot_legend import curve_legend
        result = dict(data, alignment=self.alignment, legend=self.legend)
        if "reference_layers" not in data:
            return result
        layers, entries, labels = [], [], []
        for layer in data["reference_layers"]:
            if layer.get("preview"):
                if not self.preview_sticks:
                    continue
            elif "y" not in layer:
                continue  # selected sticks are drawn from the common reflection list
            elif not (self.total if layer.get("total") else self.individual):
                continue
            name = tr(layer["name"]) if layer.get("total") else layer["name"]
            color = "#202124" if self.monochrome else layer["color"]
            if self.style:
                if layer.get("preview") and not self.monochrome:
                    color = self.style.reference_color
                elif layer.get("total") and not self.monochrome and self.style.calculated_color != OPTIONS["calculated_color"].default:
                    color = self.style.calculated_color
                elif "y" in layer and not layer.get("total") and self.style.phase_profile_scale != 1.:
                    layer = dict(layer, y=[v*self.style.phase_profile_scale for v in layer["y"]])
            layers.append(dict(layer, name=name, color=color, baseline=0.))
            if "y" in layer:
                entries.append(dict(label=name, color=color, layer="total" if layer.get("total") else "individual"))
        low = 0.
        for i, lines in enumerate(data.get("reference_lines", ())):
            color = "#202124" if self.monochrome else lines["color"]
            if self.sticks and (not self.auto_sticks or lines.get("as_sticks")):
                layers.append(dict(lines,color=color,baseline=0.))
            if self.ticks:
                gap = self.style.phase_tick_fraction*100 if self.style else 4.
                low = -gap*(i+1)
                layers.append(dict(lines,color=color,baseline=low,tick=True,intensities=[.625*gap]*len(lines["x"])))
            if self.hkl or self.peak_labels:
                for x,y,hkl in zip(lines["x"],lines["intensities"],lines["hkl"]):
                    if y < 10:
                        continue
                    words = []
                    if self.hkl and None not in hkl:
                        words.append("("+" ".join(map(str,hkl))+")")
                    if self.peak_labels:
                        words.append(f"{x:.3f}")
                    if words:
                        labels.append((x,y," ".join(words),color))
        x, (_, high) = data["plot_bounds"]
        result.update(reference_layers=layers, reference_labels=labels,
                      legend_entries=list(curve_legend(entries)) if self.legend else [],
                      plot_bounds=(x,(low-1 if low else 0.,high)))
        return result

    normalize: bool = False
    offset: int = 10
    layers: bool = True
    markers: bool = True
    monochrome: bool = False

    aspect: str = ""
    alignment: str = "R"
    zero: bool = False

    legend: bool = True
    observed: bool = True
    preview: bool = True
    preview_sticks: bool = True
    total: bool = True
    background: bool = True
    individual: bool = True
    difference: bool = True
    ticks: bool = False
    sticks: bool = False
    hkl: bool = False
    peak_labels: bool = False
    unknown: bool = False
    phase_mode: str = "common"
    auto_sticks: bool = True
    style: object = None
    raw_axis: str | None = None  # active scan during manual calibration preview

    def reference_selection(self, previous, current):
        # A phase action activates its layer. Search and zoom retain manual layer choices.
        if previous == current:
            return
        flags, total = current
        if previous[1] != total:
            self.change("total", total)
        if previous[0] != flags and (not any(flags) or any(
                flag and (i >= len(previous[0]) or not previous[0][i]) for i, flag in enumerate(flags))):
            self.change("individual", any(flags))
        self.auto_sticks = True
        self.sticks = bool(flags) and not total and not all(flags)


    def change(self, key, value):
        if key in ("show", "hide", "sticks"):
            self.auto_sticks = False
        if key in ("show", "hide"):
            value = key == "show"
            for name in ("preview", "preview_sticks", "total", "individual", "background", "difference",
                         "ticks", "sticks", "markers", "peak_labels", "unknown", "hkl"):
                setattr(self, name, value)
        else:
            setattr(self, key, value)
            if key == "preview_sticks":
                self.preview = value
        if key in ("total","individual","background","difference","show","hide"):
            self.layers = self.total or self.individual or self.background or self.difference


    def show_profiles(self, value):
        self.layers = self.total = self.background = self.difference = self.individual = value

    def transform(self, rows, visible=None):
        result = []
        offset = 0.
        for row in reversed(rows):
            if not row.get("y") or "z" in row:
                result.append(row)
                continue
            y = row["y"]
            maximum = max(y)
            scale = 100. / maximum if self.normalize and maximum > 0 else 1.

            def display(values):
                if scale == 1 and not offset:
                    return values
                return [v * scale + offset if v is not None else None for v in values]

            presentation = dict(row.get("presentation", {}))
            raw_x = row["x"]
            correct = presentation.get("correct_zero", self.zero) and (
                self.raw_axis is None or row["id"] != self.raw_axis)
            refined = presentation.get("zero", 0.) if correct else 0.
            visual = presentation.get("visual_zero", 0.) if correct else 0.
            shift = refined + visual
            x = raw_x
            if shift:
                x = [v-shift for v in raw_x]
                presentation["markers"] = [dict(group, x=[v-shift for v in group["x"]])
                                             for group in presentation.get("markers", ())]
                info = presentation.get("readout", {})
                if info.get("annotations"):
                    ann = info["annotations"]
                    presentation["readout"] = dict(info, annotations=dict(ann, x=[v-shift for v in ann["x"]]))
            presentation["show_observed"] = self.observed
            if presentation.get("discrete"):
                presentation["observed_baseline"] = offset
                presentation["observed_scale"] = scale
            presentation["legend"] = self.legend
            preview = presentation.get("candidate")
            source = presentation.get("curves", ())
            background = next((c["y"] for c in source if c.get("layer") == "background"), None)
            curves = [c for c in source if presentation.get("calibration")
                      or (self.layers and getattr(self, c.get("layer","total"), self.background))]
            if preview and self.preview and "y" in preview:
                curves.append(dict(label=preview["name"], y=preview["y"], color="#226fd3", layer="preview"))
            from .graph_settings import curve_style
            presentation["draw_curves"] = [
                dict(c, y=display(c["y"])) for c in curve_style(curves, y, self.style, background)]
            # The independent visual trim moves only experimental layers.
            # Share one calculated grid between the fit, phases and preview.
            if visual and curves:
                calculated_x = [v-refined for v in raw_x] if refined else raw_x
                for curve in presentation["draw_curves"]:
                    if curve.get("layer") not in EXPERIMENTAL_LAYERS:
                        curve["x"] = calculated_x
            segments, labels = [], []
            widths = []
            low, high = min(y), max(y)
            fitted = []
            if self.sticks and self.style and not presentation.get("calibration"):
                fitted = [c["y"] for c in source if c.get("layer") == "individual"]
            for i, group in enumerate(presentation.get("phase_lines", ())):
                if not (self.sticks or self.ticks or self.hkl):
                    break
                intensity = group["intensity"]
                norm = max(intensity,default=0) or 1.
                if i < len(fitted):
                    import numpy as np
                    # Interpolate on the common scan grid before translating the display.
                    positions = group["x"]
                    bases = np.interp(positions, raw_x, background) if background is not None else np.zeros(len(positions))
                    heights = np.interp(positions, raw_x, fitted[i]) * self.style.phase_profile_scale
                for j,v in enumerate(group["x"]):
                    if not raw_x[0] <= v <= raw_x[-1]:
                        continue
                    v -= refined
                    if self.sticks:
                        if i < len(fitted):
                            base, height = float(bases[j]), float(heights[j])
                        else:
                            base, height = low, (high-low)*intensity[j]/norm
                        if height > 0:
                            segments.append((v,base,base+height,group["color"]))
                            widths.append(self.style.stick_width if self.style else 1.6)
                    if self.ticks:
                        gap = self.style.phase_tick_fraction if self.style else .04
                        base = low-(high-low)*gap*(1+i)
                        segments.append((v,base,base+.625*gap*(high-low),group["color"]))
                        widths.append(self.style.reference_width if self.style else 1.2)
                    if self.hkl and j<len(group["hkl"]) and intensity[j]>=.1*norm:
                        labels.append((v,"("+" ".join(map(str,group["hkl"][j]))+")", group["color"]))
            if preview and self.preview_sticks:
                norm = max(preview["intensities"],default=0) or 1.
                tint = self.style.reference_color if self.style else "#226fd3"
                height = (high-low) * (self.style.preview_stick_fraction if self.style else 1.)
                segments.extend((v-refined,low,low+height*amp/norm,tint)
                                for v,amp in zip(preview["x"],preview["intensities"]) if raw_x[0]<=v<=raw_x[-1])
                widths.extend([self.style.reference_width if self.style else 1.2]*(len(segments)-len(widths)))
            presentation["stick_widths"] = widths
            presentation["sticks"] = [(v,a*scale+offset,b*scale+offset,color) for v,a,b,color in segments]
            hkl_count = len(labels)
            if self.peak_labels:
                if self.observed and presentation.get("discrete"):
                    labels.extend((v, f"{v:.4f}", presentation["observed"]) for v in x)
                angles = {}
                for group in presentation.get("markers", ()):
                    for v in group["x"]:
                        angles.setdefault(v, group["color"])
                labels.extend((v, f"{v:.3f}", color) for v, color in angles.items())
            presentation["labels"] = labels
            if labels:
                import numpy as np
                angles = [v + (refined if i < hkl_count else shift) for i, (v, _, _) in enumerate(labels)]
                presentation["label_heights"] = display(np.interp(angles, raw_x, y).tolist())
            presentation["alignment"] = self.alignment
            presentation["hidden"] = visible is not None and row["id"] not in visible
            if not self.markers:
                presentation["markers"] = []
            if self.unknown and presentation.get("unknown"):
                presentation["markers"] = [*presentation.get("markers",()),
                    dict(x=[v-shift for v in presentation["unknown"]], color="#6f6f6f", unknown=True)]
            if self.monochrome:
                presentation["overlay"] = "#202124"
            presentation["raw_y"] = y
            meta = row.get("metadata", {})
            if self.normalize:
                meta = dict(meta, y_label="I / Imax", y_unit="%")
            result.append(dict(row, metadata=meta, x=x, y=display(y), presentation=presentation))
            if not presentation["hidden"]:
                offset += (maximum-(0 if presentation.get("discrete") else min(y))) * scale * self.offset / 100
        return result[::-1]


def readout(spec, x, y):
    import math
    text = f"{spec['x']}  {x:.6g}     {spec['y']}  {y:.6g}"
    if spec.get("wavelength") and 0 < x <= 180:
        d = spec["wavelength"] / (2 * math.sin(math.radians(x / 2)))
        text += f"     d  {d:.5g} Å"
    annotations = spec.get("annotations")
    if annotations and annotations["x"]:
        from bisect import bisect_left
        positions = annotations["x"]
        i = bisect_left(positions, x)
        if i and (i == len(positions) or x - positions[i-1] < positions[i] - x):
            i -= 1
        if abs(x - positions[i]) <= annotations["radius"][i]:
            text += "     " + annotations["labels"][i]
    return text
