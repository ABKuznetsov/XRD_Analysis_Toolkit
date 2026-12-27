# Scientific functions and plugin adapters

Qt, Tk and the CLI share the interface model. The application session resolves the selected measurement, obtains its data, schedules work with Scientific Core and commits accepted results to XPFF. An adapter converts the result to a table, a plot or a project edit.

## Calling a function directly

The Fit score accepts two background-corrected intensity arrays sampled at the same angles. The return value is a percentage. The same function is used for Fit, alignment and Gain.

```python
import numpy as np
from xrd_finder.services.profile_quality import corrected_profile_fit_quality

observed = np.array([0., 1., 5., 1., 0.])
calculated = observed * 0.5
assert corrected_profile_fit_quality(observed, calculated) == 75.0
```

For signal processing, `services.signal_sampling.pattern_window` selects an inclusive angle interval. Use `peak_envelope` only for drawing a reduced curve. Feed the original data to numerical methods.

## Adding a method

1. Define inputs as arrays, scalars or records with explicit units. Treat incoming arrays as read-only. Return values or a result record. Keep the function callable in a fresh Python process.
2. Resolve selection, assets, translations and result publication in the application or plugin adapter. Pass only the scientific inputs to the method. The plugin SDK provides progress and cancellation callbacks for long tasks.
3. Keep document revisions and cache ownership in the host. A function wrapped in `core.memoization.memoized` runs directly when the host supplies no memo store. Include all scientific inputs in the key and reuse only immutable results.
4. Compare a direct call with the adapter result. Exercise cancelled work, a changed input and a repeat of identical inputs. The Finder test suite checks fresh-process imports for numerical code.

The source imports above are examples for contributors. For an external plugin use the method contracts exported from **Plugins → Create your own plugin** and put version-specific conversions in its adapter.
