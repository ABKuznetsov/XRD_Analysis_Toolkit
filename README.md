# XRD Phase Finder

**1.8.0 beta 1** · [Download the prerelease](https://github.com/ABKuznetsov/XRD_Analysis_Toolkit/releases/tag/v1.8.0b1) · [Stable 1.7.8](https://github.com/ABKuznetsov/XRD_Analysis_Toolkit/releases/tag/v1.7.8)

This preview uses CrIStMa 0.1.1b1 and Scientific Core 0.2.1b8. Use copies of your XPFF projects for testing. Save changes under a new name to preserve your 1.7.8 original.

**XRD Phase Finder** helps identify crystalline phases in powder X-ray diffraction patterns. Compare measured peaks with reference cards, inspect the residual after fitting, and save the analysis as an XPFF project. Match and Gain rank candidates. You decide which phases to keep.

![Calculated mixture of two reference phases in XRD Phase Finder](docs/screenshots/mixture.png)

## Desktop installers and updates

For Apple Silicon with macOS 14 or later, **Light** bundles Python 3.12, Tk, the CLI and the scientific libraries. **Full** also includes Qt and the plot export libraries. Both can run the included example offline. The local test packages are unsigned. The installer targets `/Applications/XRD Phase Finder.app`. Keep a separate copy of an earlier installation if you need both versions.

Qt is preselected. During first-run setup and on subsequent launches, Finder checks the Sci Manager binding for this release and client, then the canonical `Sci/env`. A compatible environment is reused. Only an absent `Sci/env` can be created. Finder never creates architecture or version siblings. If the existing environment is incompatible, check it in Sci Manager. Full includes Qt for offline setup. Light offers a Qt download when needed. Tk works offline.

After the workbench opens, **Help → Databases and search** offers the inorganic COD collection or access to local imports. The guide opens automatically only for an empty library. The database download starts when you choose Download.

The app continues to use the 1.7.x profile in `Sci/apps/xrd_phase_finder`. Imports and searches use the same local catalog. If an early 1.8 preview also has a database, the Library selector **platform** keeps it accessible without merging its cards. Back up your data before testing a preview and close the previous version before installing.

To repeat setup on macOS, run `"/Applications/XRD Phase Finder.app/Contents/MacOS/xrd-phase-finder" --setup`. The built-in Scientific Core 0.2.1b8 works offline. Use `--repair-core` to restore its verified wheel to your profile from PyPI, with GitHub Releases as a fallback.

Before upgrading, finish any running tasks and back up your projects and linked files. If tools or plugins use linked project actions or reserve disk resources in persistent queues, [Core b8](https://github.com/ABKuznetsov/Scientific-Core/releases/tag/v0.2.1b8) can upgrade their journals to format 2. Keep the original copies for use with b7.

Open **Settings → Updates** to check for a Finder release or manage the daily startup check. The app asks before installing an update. A compatible update is checked against the GitHub release manifest and tested in a temporary profile. Restart to switch versions. The same page offers rollback. When the launcher needs an upgrade, Finder downloads a compatible native package and opens the system installer for confirmation.

The CLI supports `--check-updates`, `--update`, `program-update --rollback` and `--bundled`. The last option starts the original bundled release for this launch. To add Qt to Light, run the installed executable with `--install-qt` while online.

## Working with a series

Choose **File → Series summary…** to search saved results, copy rows or export CSV. Empty values indicate missing results. An older XPFF record without a matching calculation snapshot is marked **Legacy summary (unverified)**. Opening the summary leaves the measurements unchanged. To export one series from the command line, run `python launch.py --project sample.xpff series-summary --series 1000C --csv summary.csv`.

Processing, alignment and calibration previews show curves before you commit a change. Save reusable parameter values in a named preset. Provide the reference CIF separately for each calibration.

```sh
python launch.py presets xrd.process --save Small --params '{"low":12,"high":50,"background":"off"}'
python launch.py --project sample.xpff run xrd.process --preset Small --preview
```

Click a series name to select its patterns together. In comparison mode, use the checkbox to show or hide the entire series. A partial check means that some patterns are visible. Drag a series or pattern to change its position, or use **Up** and **Down**. Each pattern is a leaf in the tree. Its accepted phases appear in **Selected phases**.

Right-click the comparison plot to toggle **Pattern names** independently of **Phase legend**. The common legend lists phase symbols once at the top. Individual legends place symbols beside each pattern.

The **Assignment markers** layer shows a shared peak as a circle divided into the colors of the assigned phases. Equal sectors indicate which phases share a peak. Use Quant to estimate their proportions.

**Correct zero** applies the refined shift to the displayed pattern and calculated profiles for the active measurement. Right-click it to adjust the visual offset of the measured trace. These settings are saved per pattern in XPFF and leave the recorded angles intact. If a proposed alignment requires confirmation and exceeds ±0.500°, accept or reject it for that pattern. Press Esc to decide later under **Instrument → Confirm peak alignment**.

## Storage

On Windows the program and shared plugin files live in `%ProgramFiles%\XRD Phase Finder`. On macOS the application in `/Applications` includes the bundled plugins. Additional shared archives go to `/Library/Application Support/XRD Phase Finder/plugins/packages`. The system can ask for administrator approval to copy the archive. Enabling a plugin and granting permissions are separate choices for each user.

The profile under `Sci/apps/xrd_phase_finder` is in `%LocalAppData%` on Windows and `~/Library/Application Support` on macOS. **Settings → Storage** previews downloaded installers, unused local releases, regenerable caches and old logs. Cleanup preserves databases, recovery files, active releases, rollback and shared plugins. Run `storage` from the CLI for a read-only report.

## Run from source

Use CPython 3.11 through 3.15. For Python 3.15, allow a source build of CrIStMa or provide a matching wheel. Use the environment selected by Sci Manager or activate your existing `Sci/env`. Only if neither exists, create `env` under the Sci data root. Install missing desktop dependencies there with `python -m pip install ".[qt]"` from the repository root. Run `python launch.py --frontend qt`.

For Tk or the command line, install with `python -m pip install .` in the activated environment. Tk requires a Python build with tkinter. Use `--frontend tk` or `--frontend cli info`. For subsequent launches, use `run_finder.command` on macOS or `run_finder.bat` on Windows.

## Labels and shortcuts

Open **⌨ Hotkeys** in the upper-right toolbar to edit shortcuts. Double-click a pattern in the tree or a phase in **Selected phases** to rename it. Use Alt+2 for ₂ and Alt+Shift+2 for ². On macOS use Option or Command with digits and signs. Use Option for letters such as ₓ. The equals/plus and minus keys support charges such as Fe³⁺ and SO₄²⁻. Formula fields store Unicode text in XPFF.

Series start collapsed. Finder remembers expanded groups per project. Drag the phase legend or a pattern name inside the plot. L/M/R restores automatic alignment. Finder reuses saved peak positions and assignments when opening XPFF. Missing candidate scores are previewed for the active pattern only. **Update Match and Gain** writes scores to the working project. Run Fit explicitly to refine the model. Missing local cards are marked **Unavailable**.

Select a series or pattern to edit its own **Notes** below the tree. A small icon marks each item with a note. Drag the divider to resize the editor or click its heading to collapse it. Edits enter the project history after a short pause or when switching items. Save the XPFF to keep the notes on disk. The project also stores plugin data separately by plugin ID.

From the CLI, write a note for the active pattern with `./run_finder.command --project demo.xpff run xrd.note --params '{"text":"First line\nSecond line"}' --save`. Include `"series":"900C"` in the parameters to target an existing series.

For a composition search, select the required elements and click **Exclude others**. **Search database** looks up cards, while **Identify phases** ranks candidates against the active pattern. The local index supports both existing storage layouts. No reindexing is required. Once the live preview finishes, **Update Match and Gain** can reuse its calculations when the data, instrument and database are unchanged.

## Online databases

Use **Database → Online search** to query COD, Materials Project, OQMD or AFLOW. Materials Project requires an API key in `MP_API_KEY`. Finder keeps recent results in memory for up to five minutes per document. Set **Refresh online results** to **yes** to query the provider again.

Right-click a candidate and choose **Download and prepare CIF** to calculate its reflections and keep it in the local library. For a range in the original result order, open **Database → Prepare online cards…** and enter a starting number and a count from 1 to 100. The default is one card. Retry a partially completed range to prepare only the missing or outdated cards. Double-click a candidate to add it to the working set. You can also prepare structures without opening an experimental scan.

The CLI exposes the same commands as `xrd.online` and `xrd.prepare_online`. Save the online search to an XPFF file with `--output`, then open it with `--project` in the next invocation.

## Try a pattern

Open **Pattern → Example** or import a measurement. Double-click a candidate to add it to **Selected phases**. Right-click a selected phase to explore analysis options.

Drag a rectangle with the left mouse button to zoom in. Scroll to zoom along 2θ at the pointer. Double-click to return to the full pattern. Dragging a label or legend moves it. **Settings → Graphs → Title and margins** controls the space around the data. Both horizontal margins default to 0%. Use the section selector to change axes, grid, layers, profile lines and markers.

Preview the language, theme, text, buttons and table sizes in **Settings → Interface**. Save to keep the changes or cancel to restore the previous view. Switching between Qt and Tk takes effect on the next launch.

In the instrument editor, use **Profiles…** to save a copy to your library or exchange a JSON file. Confirm with **OK** to apply the profile to measurements. The project keeps its own copy of the applied settings.

To preview a mixture without a measurement, add several reference cards and choose **Total profile** from the selected phases menu. Right-click the plot and toggle **Individual profiles** to inspect each contribution. This preview sums profiles at equal peak heights. The coefficients do not represent mass fractions.

In an activated environment, run a fit on the included example and save a new project.

```sh
xrd-finder run data.demo --output example.xpff
xrd-finder --project example.xpff run xrd.fit --output fitted.xpff
```

## Plugins

Open **Plugins → Manage plugins…** to switch languages, check for updates or add a GitHub repository. English is the default. Restart after switching languages or desktop clients. The [plugin catalog](desktop_plugins/catalog.json) lists the bundled Qt client and Russian translation. Only enable Python plugins from publishers you trust. They run with your account permissions.

Choose **Create your own plugin** to export a guide, a machine-readable contract and a working source example. To request just the phase search and diffraction sections, run the following command.

```sh
xrd-finder plugin-sdk --areas match,science --mode ai --output XRD-SDK.zip
```

[Scientific functions and plugin adapters](docs/SCIENTIFIC_SERVICES.md) · [MIT license](LICENSE) · [Third-party data sources](docs/THIRD_PARTY_DATA_SOURCES.md)
