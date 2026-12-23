# Raman Phase Finder

![Python 3.11 and 3.12](https://img.shields.io/badge/Python-3.11%20%7C%203.12-blue)
![Windows, macOS and Linux](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
[![MIT License](https://img.shields.io/badge/License-MIT-brightgreen)](LICENSE)

**Raman Phase Finder** is an open-source desktop program for identifying phases from Raman spectra. Compare measured spectra with reference profiles or published band tables, review what each candidate explains, and save the analysis as a portable project.

## Download

- [macOS 1.0.4 for Apple Silicon (unsigned PKG)](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.0.4/Raman_Phase_Finder_macOS_1.0.4.pkg)
- [Windows 1.0.5 for x64 (EXE)](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.0.5/Raman_Phase_Finder_Setup_1.0.5.exe)
- Linux: [run from source](#run-from-source) with Python 3.11 or 3.12.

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

[Download the Windows x64 installer for 1.0.5](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.0.5/Raman_Phase_Finder_Setup_1.0.5.exe). Run it on Windows 10 version 1809 or later or Windows 11 and approve the administrator prompt. Setup installs Raman in `%ProgramFiles%\Raman Phase Finder` and creates a Start menu shortcut.

- **Upgrading from 1.0.1 or 1.0.2** — Save your project, then choose **Help → Check for updates → Download and install**. Raman verifies the installer’s size and SHA-256 before launching it. After setup, open Raman Phase Finder from the Start menu.
- **Upgrading from 1.0.0** — Close Raman and run the [1.0.5 installer](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/download/v1.0.5/Raman_Phase_Finder_Setup_1.0.5.exe) manually.
- **Compatibility** — If your workflow requires OpenSpecy, Oulu CRD, WURM or measured phase subtraction, keep [version 1.0.2](https://github.com/ABKuznetsov/Raman_Phase_Finder/releases/tag/v1.0.2).

Setup includes Python, Tk, Scientific Core, the Qt interface plugin and the Russian translation. For offline use, select Tk and clear optional downloads. Raman reuses compatible Sci environments and stores user settings and data under `%LocalAppData%\Sci\apps\Raman Phase Finder`. Qt may need to download missing libraries.

### macOS

**Apple Silicon, version 1.0.4.** Close Raman, run the 1.0.4 PKG and open Raman Phase Finder from Applications. The package includes Python, Tcl/Tk and the Russian translation. For offline use, select Tk and clear the optional downloads. Qt requires a connection to install missing libraries. Subsequent shell updates are available under **Help → Check for updates**.

**Earlier versions**

Open the 1.0.0 package and follow the installer, then launch **Raman Phase Finder** from Applications. The launcher creates or reuses a per-user Sci environment on first run.

### Run from source

With Python 3.11 or 3.12 available, run `setup_env.bat` and `run_finder.bat` on Windows. On Linux:

```sh
bash setup_env.sh
bash run_finder.sh
```

## Project files

Portable `.rpff` projects store the spectra, analysis state, selected references and plot settings needed to reopen the work. Exported figures and the full external databases are separate. Older `.irff` projects are not directly compatible: open them with the original program or import the original Raman data into a new project.

## Architecture and Plugin SDK

![Raman Shell, the plugin layer and Scientific Core](docs/architecture.png)

**Raman Shell** manages the desktop interface and projects. **Scientific Core** runs calculations and manages computing resources. The **Plugin SDK** lets you extend both from a single plugin.

For example, you can add a toolbar button that runs a calculation on a saved spectrum and displays the result in a custom panel.

- **Extend the interface.** Add menu commands, panels, plot layers or workspaces.
- **Use existing calculations.** Discover methods with `runtime.catalog()`, submit a request with `runtime.invoke()` and receive the result in `resume()`. Users grant access to data and operations.
- **Add your own methods.** Implement an algorithm or combine methods into a reusable workflow.

Open **Plugin center → Save plugin SDK (.txt)…** to export the full API reference or a shorter guide for your type of plugin.

## Author and license

Developed by Artem B. Kuznetsov, Institute of Geology and Mineralogy SB RAS. For powder diffraction, see the companion [XRD Phase Finder](https://github.com/ABKuznetsov/XRD_Analysis_Toolkit).

The source code is licensed under the [MIT License](LICENSE).
