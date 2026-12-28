# Raman Phase Finder

![Python 3.11 and 3.12](https://img.shields.io/badge/Python-3.11%20%7C%203.12-blue)
![Windows, macOS and Linux](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
[![MIT License](https://img.shields.io/badge/License-MIT-brightgreen)](LICENSE)

**Raman Phase Finder** is an open-source desktop program for identifying phases from Raman spectra. Compare measured spectra with reference profiles or published band tables, review what each candidate explains, and save the analysis as a portable project.

## Download

### Full — recommended for beginners

**Choose Full if you’re unsure.** It includes Python, the Qt interface and the scientific libraries, so you can install them offline without setting up a Python environment yourself.

- [macOS Full for Apple Silicon](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.3/Raman_Phase_Finder_macOS_1.1.3_Full.pkg) · 345 MiB · macOS 14+
- [Windows x64 · 1.1.4 Full](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.4/Raman_Phase_Finder_Setup_1.1.4_Full.exe) · 287 MiB

**Already on Windows 1.1.4?** If startup or phase search fails, close Raman and run the updated Full installer above. Keep `Sci\env`. The app checks the selected libraries on launch and can restore missing packages. A shell update alone cannot repair the Windows launcher.

### Light — for experienced users

Choose Light for a smaller download if you already have a compatible Sci environment or prefer to install only the packages you need. You can use Tk offline. Missing Qt and scientific libraries may require an internet connection.

- [macOS Light for Apple Silicon](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.3/Raman_Phase_Finder_macOS_1.1.3_Light.pkg) · 30 MiB · macOS 11+
- [Windows x64 · 1.1.4 Light](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.4/Raman_Phase_Finder_Setup_1.1.4_Light.exe) · 30 MiB

### Linux

[Run from source](#run-from-source) with Python 3.11 or 3.12.

### Updates and plugins

**[Shell 1.1.4](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/tag/v1.1.4)** keeps plugin permissions during updates in Qt and Tk. Back up your projects. On Windows, update Scientific Core to 0.2.1b9, restart Raman, then install the shell update and restart again. Existing b8 installations remain compatible.

- [DFT → Raman 0.1.4 for the updated shell (plugin ZIP)](https://raw.githubusercontent.com/ABKuznetsov/Raman_Phase_Finder/main/desktop_plugins/raman-publication/plugin.zip) · Earlier Windows installers may include an older plugin. Update the shell first.
- [Deconvolution 0.1.1 (plugin ZIP)](https://raw.githubusercontent.com/ABKuznetsov/Raman_Phase_Finder/main/desktop_plugins/raman-deconvolution/plugin.zip) · Requires NumPy and SciPy.

See [all releases and release notes](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases).

## Main window

![Raman Phase Finder with two stacked spectra and eight color-coded workspace areas, labeled A to H](docs/screenshots/raman-phase-finder-overview.svg)

| Label | Frame colour | Workspace area |
| --- | --- | --- |
| **A** | Purple | **Project tree:** choose the active spectrum for search, check spectra to display, and organize them into series. |
| **B** | Blue | **Main toolbar:** import spectra, add reference cards, identify compounds, search bands, and open settings. |
| **C** | Green | **Spectrum plot:** compare individual or stacked spectra with reference profiles, peak lines, shift ticks, and mode labels. |
| **D** | Orange | **Elements and search:** left-click to require an element, right-click to exclude it, or broaden the search with **Allow others**. |
| **E** | Red | **Accepted results:** control overlay visibility and colour, remove individual references, or clear the list. |
| **F** | Turquoise | **Candidate list:** click once to preview a reference; double-click to accept it. **Match** ranks the initial candidates; **Gain** ranks candidates for the remaining bands. |
| **G** | Pink | **Compound details:** inspect sample and reference metadata, band assignments, and matches. |
| **H** | Yellow | **Contextual Help:** turn it on to inspect a control without running its command. |

## Helper

Turn on **Help** in the toolbar (**H**) and click a control to see what it does and how to use it. Press **Esc** or click **Help** again to return to normal operation. The **Help** menu also opens a short overview and lets you check for updates.

## Main features

- Import one or more Raman spectra and compare them individually or in vertically offset stacks.
- Prepare spectra with smoothing, baseline subtraction, despiking, normalization, or Raman shift calibration.
- Search reference libraries by spectrum or selected bands, and narrow results by chemical composition.
- Save instrument profiles in the **Instrument** tab and give nearby laser wavelengths preference without changing Match or Gain values.
- Compare **Match**, **Gain**, and unassigned bands as phases are accepted.
- Fit overlapping Raman bands for multiple phases, with independent peak widths and intensities. Unresolved overlaps stay in the residual.
- Control reference profiles, peak lines, lower shift ticks, and mode labels independently. Leader lines connect labels to their peaks, including in SVG export.
- Create searchable reference cards from published band tables without a full measured profile.
- Save portable `.rpff` projects and export figures as PNG, JPG, layered SVG, or PDF.

**Match** and **Gain** help prioritize references for inspection. They are not probabilities or quantitative phase fractions.

## Typical workflow

1. **Import and prepare.** Load one or more Raman spectra in TXT, XY, CSV, JCAMP-DX or XLSX. Use smoothing, background subtraction, despiking or normalization where appropriate. Some instrument formats, including SPC and WDF, use the optional format readers.
2. **Search.** Run **Identify compounds** against the enabled reference libraries. Narrow results with the element table, or use **Band search** to review and edit the positions used for matching.
3. **Review.** Compare the experimental bands with the reference positions and assignments before accepting a candidate. In automatic search, **Gain** ranks candidates for the remaining bands after a candidate is accepted.
4. **Save or export.** Save the work as an `.rpff` project, or export the current figure as PNG, JPG, layered SVG or PDF.

## Reference cards from the literature

A published band table is enough to build a searchable reference. **A full spectrum is optional.** Use **Add reference** to enter band positions and any reported intensities, vibrational assignments, or symmetry labels. Record the DOI, the source table or figure, and the measurement conditions when known. Keep reported, estimated, and inferred assignments distinct.

- Start with the [JSON reference template](reference_template.json), or edit a card directly in the application.
- Use **Add reference → Load / attach → Load RREF / JSON** to open a shared card and save it to the user library.
- Export selected cards as `.rref` or JSON from the reference table context menu. You can also compare several references in one plot and save the comparison without importing a measured spectrum.

## Reference data sources

**Version 1.0.4.** The built-in online libraries are RRUFF and ROD. The OpenSpecy, Oulu CRD and WURM connectors described below are available in 1.0.2 and are not bundled with 1.0.4.

Use **Manage databases** to download or index external libraries and choose which ones to include in a search.

| Source | Reference data |
| --- | --- |
| [RRUFF](https://www.rruff.net/about/download-data/) | Raman reference spectra for minerals. |
| [Raman Open Database (ROD)](https://solsa.crystallography.net/rod/) | A public collection of experimental and calculated Raman spectra. |
| [OpenSpecy](https://www.openspecy.org/) | Raman libraries that include polymers and other materials. |
| [Oulu CRD](https://archive.materialscloud.org/records/0m9r0-g3486) | Computational Raman spectra. |
| [WURM](https://www.wurm.info/index.php?id=2) | Calculated mineral Raman modes, symmetries and relative powder activities. Fetched from the official catalogue; unchanged records are reused on update. [CC BY-NC-SA 3.0](https://www.wurm.info/index.php?id=6). |
| User library | Your measurements and band lists from publications. |

Third-party databases are loaded separately from the application code. WURM is downloaded and updated directly from its official site. It provides per-record XML, not a bulk archive; Finder downloads compressed records concurrently and only rebuilds the index when needed. Follow each provider's terms and citation guidance. Downloaded and indexed libraries can be searched without an internet connection. Set `IR_RAMAN_OFFLINE=1` to skip release checks.

## Install and run

### Windows

Choose [Full](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.4/Raman_Phase_Finder_Setup_1.1.4_Full.exe) to install Qt and the scientific libraries offline. [Light](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.4/Raman_Phase_Finder_Setup_1.1.4_Light.exe) includes Python, Tk and Scientific Core. Light reuses compatible libraries in the Sci environment and can download missing Qt and analysis packages on first launch. Both installers include the Qt interface plugin, Russian translation and DFT → Raman.

On Windows 10 version 1809 or later or Windows 11, run the x64 installer and approve the administrator prompt. **Standard installation** uses `%ProgramFiles%\Raman Phase Finder` for the program and plugins and `%LocalAppData%\Sci` for the environment. Updates keep existing paths.

**Custom installation** has two folder fields. Choose the same private, writable folder in both fields (for example `D:\Raman`) or select separate locations.

| Field | Contents |
| --- | --- |
| Program | Launcher, application and `plugins` |
| Environment | Python and packages in `env`, databases, preferences, downloads and temporary projects in `apps\Raman Phase Finder` |

Use the parent folder, without adding `env`. Setup registers `SCI_MANAGER_ROOT` and the selected folder's `bin` in your Windows account. Sci Manager and applications that read this variable will use the new root. In a new terminal, `where.exe sci` locates the command and `sci` prints the root. Python stays out of the system PATH.

When changing folders you can copy the Raman profile into an empty location. The originals stay intact. Raman checks or creates the Python environment on first launch. Other applications' profiles and the previous Python environment stay where they were. To move the installed program itself, uninstall it first and keep personal data.

**Updating an existing installation**

- **Shell updates from 1.0.6 through 1.1.3** — Save your project, choose **Help → Check for updates**, update Scientific Core to 0.2.1b8 or later, restart, then install the shell update and restart Raman. This keeps your current Python environment and installed plugins.
- **Earlier Windows versions** — Run the [Windows installer](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.1.4/Raman_Phase_Finder_Setup_1.1.4_Light.exe) to upgrade directly to 1.1.4. Version 1.0.0 requires a manual installation.
- **Plugin permissions** — Check the source before confirming an update. For a recognized build, the Plugin Center keeps your choices for unchanged commands and asks about added permissions. Unchecked requests stay off. Cancel to keep your current version. If Raman cannot verify the previous build, review the full list. Python plugins can access your files and network.
- **Missing DFT panel after an earlier update** — In the Plugin Center, select DFT → Raman 0.1.4 and open **Permissions**. If the old permissions can be recovered, Raman preselects them. Review the panel, plot layer and command permissions, then choose **Save**.
- **DFT → Raman** — After a shell update, open the Plugin Center and check for plugin updates. You can also install [plugin.zip](https://raw.githubusercontent.com/ABKuznetsov/Raman_Phase_Finder/main/desktop_plugins/raman-publication/plugin.zip) from a file. Enable the plugin and review its permissions. In the DFT → Raman tab, open published results to view the modes, compare a profile with a measurement and save a reference to your library or an RREF file. Bond-model intensities are estimates.
- **Additional libraries** — WURM, Oulu CRD and OpenSpecy are available through the additional libraries plugin.

### macOS

Both unsigned packages include Python 3.12, Tk, Scientific Core 0.2.1b8, Russian translations, the Qt interface and DFT → Raman 0.1.4. Deconvolution 0.1.1 is also included as a separate ZIP. Enable optional plugins in the Plugin Center and review their permissions.

Close Raman, run the PKG and open Raman Phase Finder from Applications. Full includes offline libraries for the bundled Python 3.12. For other Python versions, missing libraries may need a download. With Light, select Tk and clear optional downloads for offline use.

In Raman 1.0.4 on macOS, save your work and check for shell and Scientific Core updates. Restart after each update. If the earlier 1.1.0 updater is already selected and Raman still shows 1.0.4, use the PKG above.

**Earlier versions**

Open the 1.0.0 package and follow the installer, then launch **Raman Phase Finder** from Applications. The launcher creates or reuses a per-user Sci environment on first run.

### Run from source

With Python 3.11 or 3.12 available, run `setup_env.bat` and `run_finder.bat` on Windows. On Linux:

```sh
bash setup_env.sh
bash run_finder.sh
```

## Project files

Portable `.rpff` projects store spectra, analysis state, selected references and plot settings. Exported figures and the full external databases are separate.

RPFF v3 can also carry plugin data in an optional `plugin_data` section. The SDK requires plugins to publish standard results through `request.storage.publish()` and calibrated Raman cubes through `publish_map()`. Calculated spectra remain editable alongside the original result. Only plugin-specific data, such as a quantum chemistry solver checkpoint, belongs in `plugin_data`. Copy the saved project to another machine and open its standard spectra and maps as usual. Raman preserves the embedded data on save even when the plugin is absent. Install a compatible plugin to interpret its records. Plugin software is distributed separately. Older builds may discard the section on save, so keep the original file when working with them.

Raman 1.0.6 writes RPFF v3 as one SQLite file through Scientific Core. Open the file in place while working. The desktop loads the active spectrum first and reads other measurements as needed. Save commits changed blocks together. After an interrupted save, reopen the project to recover the last committed version. Keep any temporary SQLite rollback journal beside the file until recovery completes.

- Use **File → Open project version…** to browse the most recent 100 saves. Save an earlier version to make it current while keeping later work in the history.
- History may contain removed spectra and metadata. Use **File → Save project as…** to share a new file containing only the current state. Close the project before copying or moving its file.
- ZIP-based RPFF v2 projects open for import. Save them under a new name. Older releases cannot open v3. For older `.irff` files, use the original program or import the original Raman data.

### Scientific Core files

Choose **Save project as…** and enter a filename ending in `.scp` to store a Raman project in Scientific Core. Use `.rpff` for standard spectra in Raman 1.0.5. Keep a separate 1.0.6 copy with maps and plugin data. Both formats support saved versions. Undo and redo operate on the selected spectrum during editing. A new edit replaces the redo branch.

For a calibrated volume, run `raman-finder volume cube.npy axes.npz --roi 0 0 2 0 2 --export-scp cube.scp`. The axes archive contains `z_um`, `y_um`, `x_um` and `shift_cm1`. Reopen a slice with `raman-finder volume cube.scp --roi 0 0 2 0 2`. These standalone volumes use the volume command or the host SDK. The desktop opens Raman project files.

### Raman maps (2D)

In 1.0.6, choose **File → Raman maps (2D)…** in either Qt or Tk. Import an NPY 1.0 or 2.0 array with dimensions **Y × X × channels** in C order. Use finite little-endian float32 or float64 values. Import requires NumPy. Tk can reopen saved maps and calculate new selections without NumPy.

1. Enter the first Raman shift and the channel step in cm⁻¹, or select a UTF-8 text file with one strictly increasing or decreasing shift per channel. For rectangular pixels, enter both X and Y steps in µm. Leave both blank for pixel coordinates.
2. Set the band limits and choose **Update map**. Color represents the arithmetic mean of the sampled intensities in the closed interval. The initial image covers all channels. The color scale spans the current image.
3. Click one pixel, drag a rectangle or use **Coordinates…**. Indices start at zero in the upper left corner. X increases to the right and Y increases downwards. Both corners are included. The graph shows the full spectrum averaged over all selected pixels. Physical coordinates refer to the selection center with the first pixel center at the origin.
4. Choose **Keep maps** to apply the changes or **Add spectrum to project** to also create an independent measurement with the map revision and coordinates in its metadata. Save the project normally. The file contains the measured blocks, calibration, current band image and selection. Reopen the map from the same File menu, even if the original NPY has moved.

Each map supports up to 4,194,304 pixels, 8 GiB of sample data and 131,072 row-local blocks. One spectrum must fit within 1 MiB. Unsaved imports use temporary disk space. Changes to a selection reuse the stored measurements.

**Whole map** computes the mean of every pixel. Raman keeps recent region spectra and band images in a bounded Scientific Core cache. Returning to the same region or the same measured channels can skip reading the cube. Changing the file or reopening the project invalidates that cache.

### Exporting figures

In 1.0.6, Qt and Tk share figure export settings and remember the last options used. Export the current plot as layered SVG, vector PDF, PNG or JPG. Set the physical width and the height follows the plot's aspect ratio. For PNG and JPG, set the resolution. JPG also has a quality setting. SVG can keep labels editable or convert them to paths.

On Windows, Tk exports all four formats offline with the base Python and Tk runtime. On macOS and Linux, editable SVG works in Tk without additional packages. Install the `figure-export` extra in the Raman environment for PDF, PNG, JPG and SVG with text converted to paths (`python -m pip install ".[figure-export]"` from the source directory).

### Plot settings

In Tk and Qt, **View → Plot settings** controls the four axes, title, grid, colors and layer visibility. The project stores these settings and figure exports use them. **Save as default** applies the current settings to new projects in either shell. For a Raman spectrum in cm⁻¹, wavelength labels use the measured laser wavelength saved with the spectrum.

In both shells, the wheel zooms around the pointer on both axes. Drag with the left button to zoom into a rectangle. A narrow horizontal or vertical strip zooms just that axis. Shift-drag to pan. On macOS use two-finger scrolling or pinch in Qt. A horizontal scroll moves the X axis. Double-click the plot or choose **View → Fit plot** to show the full spectrum.

Hold **Shift** and move over the active spectrum to measure between two samples. The dotted line marks the first sample. The readout shows the signed differences Δx and ΔI using the displayed trace before screen downsampling. On a wavelength axis, Δx is in nm. Move without Shift to clear the measurement. The guides are excluded from figure export.

### Accepted phases

Use the accepted-results table to change a phase color, toggle its visibility or clear the current list. Select several rows with Ctrl or Shift and use the context menu to export them to a folder. Export writes the original reference profiles and bands as RREF, JSON or an enabled reference codec. Batch exports use numbered filenames when a name is already taken.

### Reusing calculations

Raman 1.0.6 shares the built-in **Processing** forms across Qt and Tk. In Tk select a panel, adjust its controls, preview the result and apply or cancel it. Double-click a measured band cell to edit it. Phase deconvolution requires an accepted phase. Numerical processing needs NumPy and SciPy. You can edit measured bands manually in offline Tk without either package.

Use **Calibrate** below the spectrum or open **Axis calibration** in **Processing**. Enter a positive or negative offset in the spectrum's X-axis unit, preview the corrected range and apply the displayed result. Undo processing to restore the previous axis. Tk can preview and apply calibration without NumPy or SciPy.

Qt and Tk use the same parameter descriptions for approved smoothing, background and band detection plugins. Use **Refresh methods** in Tk after a plugin change. In **Phase deconvolution**, choose a peak model and version, then control profiles, individual components, markers and labels for each phase. Display changes leave the fit intact. **Save spectrum** adds the residual to the project and keeps the original measurement. Saved curves remain viewable without the model plugin.

Scientific Core can reuse arPLS, built-in smoothing and fixed SciPy band detection within the open project. For example, changing the detection threshold keeps the background and smoothed spectrum. Sample values, units, numerical settings, upstream results and solver versions determine reuse. The project file records the requested workflow outputs and their provenance. Temporary caches stay in memory. External workers and database ranking still run on each request.

### Running a project without a desktop

The project command accepts a saved RPFF and writes a separate file. It prints a JSON report with the selected spectrum and output identifiers. With no recipe it records the intensity maximum and extrema table. A workflow JSON must have one spectrum input and its methods must be available and approved.

~~~sh
raman-finder project input.rpff --output summary.rpff
raman-finder project input.rpff --map 1 --pixels "12 8 24 19" --output region.rpff
raman-finder project input.rpff --workflow processing.json --output processed.rpff
~~~

Map numbers start at 1. Omit the pixel coordinates to average the whole map. In a source checkout on Windows, use `run_finder.bat --core-only -- project input.rpff --output summary.rpff`.

### Project notes and processing history

Select a project, series or spectrum to edit its note below the tree in Qt or Tk. The editor follows the selection. Notes stay attached when you rename an item or move a spectrum between series. Changes enter the project history automatically. Save the RPFF before sharing it. The CLI action `raman.project.note` accepts one tree target and a `text` parameter. An empty string clears the note.

New processing steps retain their output in the RPFF. Undo and redo can restore the associated band labels and phase results after reopening. Applying a different step after undo replaces the redo branch.

### Working with Scientific Core

Source builds include Scientific Core 0.2.1b9. The 1.1.4 shell remains compatible with b8 for rollback. On Windows, when the shared resource journal is temporarily busy, an admitted calculation can continue sequentially within its existing allocation. New jobs still require admission. Use a copy of your project when comparing with 1.1.2. Older Core versions may not read journals written by b8.

Run `raman-finder verify-summary project.rpff OUTPUT_ID` to check a saved native intensity summary against its saved input. Use the maximum or extrema ID reported by `raman-finder project`. The command also accepts SCP files. It reads the result index and the referenced payloads without opening the whole project or changing it.

In the measurement tree use ⌘F on macOS or Ctrl+F on Windows and Linux to find a series or spectrum by name. Repeat the search to select the next match. The CLI equivalent is `raman-finder commands project.rpff --find quartz`.

Use `raman-finder permissions` to inspect installed plugin permissions without running plugin code. Use `raman-finder update --component core` to check Scientific Core or `raman-finder update --component shell` to check the application shell. Add `--install` to apply the selected update.

### Previous release

Release 1.1.2 uses Core 0.2.1b7. Keep a copy of b6 projects before editing. A b7 journal with linked action history may be unreadable by b6. Do not compact it with an older Core.

Use **Edit → Undo** and **Redo** for project changes. A map preview leaves the document unchanged until you apply it. After an abrupt exit, launch without a file to open the last completed unsaved snapshot as a separate project in the Raman data folder under `Recovered`. An unfinished calculation is not a saved edit.

While a recovery copy is pending, the status area shows **Saving recovery copy…**. If the disk write fails, free up space and select **Recovery copy failed. Retry**. This saves the current state without adding an undo step. Use Save As to keep a separate file before closing if recovery is unavailable.

* `raman-finder commands sample.rpff` lists available local actions, the project tree, processing panels and scientific result IDs. Supply one or more JSON steps to edit a copy. Each step runs against the latest view and waits for its job to finish. A rejected step stops the batch before publication.
* `raman-finder series sample.rpff --work run1 --max-steps 10` computes intensity extrema for up to ten spectra. Repeat without the step limit to resume. Use a separate working directory for a changed series.
* `raman-finder trace sample.scp --map 1 0 0 3` inspects the first map at row 0, column 0, channel 3. For a volume use `raman-finder trace volume.scp Z Y X CHANNEL`. Array indices start at zero. Full provenance tracing can require temporary storage for the project.
* `raman-finder sdk --output raman-sdk.json` generates an offline catalog of shell and project actions, schemas, registered summary contracts and a method template. The file must be new. Trusted Python integrations can use `map_plan` for incremental 2D virtual image updates and `volume_surface` to build a 3D mesh from a calibrated slice in `vibrational_finder.plugin_host.scientific_sdk`.

For example, preview a calibration shift, apply it and write a new project.

```sh
raman-finder commands sample.rpff \
  --step '{"action_id":"raman.processing.preview","parameters":{"section":"calibration","offset":2.125}}' \
  --step '{"action_id":"raman.processing.apply","targets":["preview"]}' \
  --output calibrated.scp
```

A target may be a `{"kind":"spectrum","id":"…"}` object or a current handle such as `active`, `project`, `preview` or `selected-result`. The output path must be unused. Desktop dialogs, update management and arbitrary plugin routes remain outside this batch interface.

## Architecture and Plugin SDK

![Raman Shell, the plugin layer and Scientific Core](docs/architecture.png)

**Raman Shell** manages the desktop interface and projects. **Scientific Core** runs calculations and manages computing resources. The **Plugin SDK** lets you extend both from a single plugin.

The Core project session owns the current revision, undo and redo branches, and immutable blocks for spectra, results, metadata and display settings. Map cubes and deferred axes keep their verified storage references. The desktop session handles selection and UI requests separately. Raman materializes a working view for scientific code and plugin compatibility. An explicit save synchronizes remaining direct changes before exporting the selected revision. The asynchronous recovery file is independent of undo and redo.

The shared map screen declares the controls and their placement in `interface_model/map_screen.py`. The host dispatches actions, checks availability and sends changes to the renderer. A frontend can declare its capabilities and use a numerical summary without a canvas. See the Frontend profile in the Plugin Author SDK for the rendering and state update contracts.

The [Plugin Author SDK](Vibrational_Finder/vibrational_finder/resources/plugin-author-guide.txt) describes the permissions and storage methods for standard results and plugin-specific records.

For example, you can add a toolbar button that runs a calculation on a saved spectrum and displays the result in a custom panel.

- **Extend the interface.** Add menu commands, panels, plot layers or workspaces.
- **Use existing calculations.** Discover methods with `runtime.catalog()`, submit a request with `runtime.invoke()` and receive the result in `resume()`. Users grant access to data and operations.
- **Add your own methods.** Implement an algorithm or combine methods into a reusable workflow.

Open **Plugin center → Save plugin SDK (.txt)…** to export the full API reference or a shorter guide for your type of plugin.

### Instrument integrations

Trusted host code can use `vibrational_finder.plugin_host.scientific_sdk.instrument_project` with a dedicated local directory. Use `create=True` once. The session provides `action_catalog()`, `subscribe()`, `preview_queue()` and `command_receipt()`. Poll a task returned by `start()` and commit only a ready result. Call `confirm()` after the user accepts a preview. On reopening, `recover_confirmed()` reconciles saved confirmations. Ordinary desktop previews are temporary.

For trusted host integrations, `receipt(command_id)` returns a journal receipt and an optional run ID. A plain edit may have no run. Use `frame_pool(frame_bytes, count=2)` as a context manager for acquisition buffers. Release snapshots before reusing a slot. Check `resources.memory_status()` for available memory.

Use `run_external(argv, memory_bytes=..., timeout=...)` for a trusted local executable with file-based input in the instrument directory. Supply an open file for stdout if needed. Validate outputs before publishing them with `session.publish_result()` using the original journal position, revision and an authorization callback. This is not a sandbox and is unavailable to ordinary plugin workers.

Use `recording()` for instrument packets and `plan()` for a resumable adaptive workflow. The module also provides `export_grid()`, `read_grid()` and `trace_value()`. A grid window includes coordinate vectors and optional missing and uncertainty masks. Value tracing follows declared dependencies and requires an authorization callback. External plugin workers continue to use the scoped plugin API.

## Author and license

Developed by Artem B. Kuznetsov, Institute of Geology and Mineralogy SB RAS. For powder diffraction, see the companion [XRD Phase Finder](https://github.com/ABKuznetsov/XRD_Analysis_Toolkit).

The source code is licensed under the [MIT License](LICENSE).
