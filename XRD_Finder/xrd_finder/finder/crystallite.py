"""Phase-local Scherrer broadening, in addition to the calibrated instrument."""
import math

import numpy as np
from scipy.optimize import minimize_scalar, nnls


def effective_tch(instrument, size_nm, strain):
    """Effective GSAS CW profile for Le Bail (primary wavelength)."""
    from cristma.diffraction import TchProfile
    from xrd_finder.instrument.resolution import cristma_tch_profile
    from xrd_finder.instrument.models import ResolutionProfile
    r = instrument.resolution
    if r.model == "constant_fwhm":
        r = ResolutionProfile.tch(u=0., v=0., w=r.constant_fwhm_deg**2, x=0., y=0.)
    native = cristma_tch_profile(r)
    wavelength = instrument.radiation.components[0].wavelength_angstrom
    size_term = math.degrees(.9*wavelength/(10*size_nm)) if size_nm else 0.
    strain_term = math.degrees(4*strain)
    return TchProfile(u=native.u+(100*strain_term)**2/(8*math.log(2)), v=native.v,
                      w=native.w, x=native.x+100*size_term, y=native.y)


def refine_sizes(matrix, target, weights, factories, info):
    """Variable projection. Re-solve ALL scales for each single-column change.

    Keep the infinite-size reference when the reduction is negligible. Never
    trade a free strain or an instrument width against a Scherrer width.
    """
    weighted = matrix*weights[:, None]
    rhs = target*weights
    floor = 1.e-10*float(rhs@rhs)

    def loss():
        norms = np.linalg.norm(weighted, axis=0)
        if not np.all(norms > 0):
            return math.inf
        return nnls(weighted/norms, rhs)[1]**2

    cache = {i: {None: matrix[:, i].copy()} for i in factories}
    for sweep in range(2 if len(factories)>1 else 1):
        for i, render in factories.items():
            curves = cache[i]
            def trial(size):
                if size not in curves:
                    curves[size] = render(size)
                weighted[:, i] = curves[size]*weights
                return loss()

            reference = trial(None)
            choices = [(reference, None)]
            guess = info[i]["crystallite_size_nm"]
            if guess:
                choices.append((trial(guess), guess))
            if not sweep:
                for size in (5., 10., 20., 40., 80., 160., 320., 640., 1280.):
                    choices.append((trial(size), size))
            _, seed = min(choices, key=lambda a:a[0])
            if seed:
                opt = minimize_scalar(lambda d: trial(math.exp(d)), method="bounded",
                                      bounds=(math.log(max(2., seed/2)), math.log(min(1.e5, seed*2))),
                                      options={"xatol":.01, "maxiter":12})
                choices.append((opt.fun, math.exp(opt.x)))
            error, size = min(choices, key=lambda a:a[0])
            # A broad envelope driven to the smallest trial size is not a
            # resolved crystallite size. Do not let it set the Gain width.
            if size is not None and (size<=2.55 or size>=2550. or reference-error <= max(floor,.0001*reference)):
                size = None
            matrix[:, i] = curves[size]
            weighted[:, i] = matrix[:, i]*weights
            info[i].update(crystallite_size_nm=size, status="refined" if size else "unresolved")
