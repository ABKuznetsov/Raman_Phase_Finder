"""Offline Raman lessons. IDs are stable across locales and shells."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Chapter:
    id: str
    title: str
    why: str


@dataclass(frozen=True)
class Step:
    id: str
    chapter: str
    target: str
    check: str
    title: str
    task: str
    detail: str


CHAPTERS = {
    "overview": Chapter("overview", "Meet Raman", "Locate the controls before you start interpreting a spectrum."),
    "project": Chapter("project", "Project and data", "Keep measurements, processing and results together."),
    "instrument": Chapter("instrument", "Instrument and acquisition", "Acquisition conditions help you compare spectra correctly."),
    "library": Chapter("library", "Reference library", "Check the origin of references before phase identification."),
    "author": Chapter("author", "Creating references", "Document the underlying evidence so that others can check it."),
    "process": Chapter("process", "Spectrum processing", "Compare the processed trace to the original and monitor changes in band shape."),
    "bands": Chapter("bands", "Bands and peaks", "Inspect peak detection before comparing with references."),
    "search": Chapter("search", "Phase identification", "Use scores to shortlist hypotheses and inspect them against the spectrum."),
    "phases": Chapter("phases", "Accepted phases and Gain", "Inspect which bands each additional phase explains."),
    "compare": Chapter("compare", "Compare samples", "Separate signal processing from display changes."),
    "figure": Chapter("figure", "Graph and export", "Check units and legibility in the finished figure."),
    "finish": Chapter("finish", "Finish your work", "Save your results and check where your files are stored."),
}

STEPS = {
    "workspace": Step("workspace", "overview", "tree", "", "Workspace", "Locate the tree, the plot and the sidebar.", "Samples are on the left, spectra and candidates in the center, and analysis tools on the right."),
    "help": Step("help", "overview", "help", "", "Context help", "Turn on Help and click a control. Press Esc to exit.", "The question cursor explains controls and blocks their commands."),
    "sidebar": Step("sidebar", "overview", "elements", "elements", "Analysis panel", "Open the Elements tab.", "Tabs separate chemical filters, processing and sample information."),
    "layout": Step("layout", "overview", "layout", "", "Layout", "Enable Edit layout, drag a divider and switch editing off again.", "Layout editing changes panel and column sizes."),
    "settings": Step("settings", "overview", "settings", "", "Settings", "Open Settings and search for grid.", "Program settings cover the interface, plots, instruments, exports and storage."),
    "plugins": Step("plugins", "overview", "plugins", "", "Plugin center", "Review installed versions and permissions.", "Plugins can add formats, methods and panels. Grant access only to trusted extensions."),
    "new": Step("new", "project", "new", "", "New project", "Save the previous project before starting another one if needed.", "A project holds measurements, settings and results and can include several files."),
    "open": Step("open", "project", "open", "", "Open a project", "Choose a saved RPFF file or continue if one is already open.", "A project restores the analysis state. Use Import data for individual spectra."),
    "import": Step("import", "project", "import", "sample", "Import a spectrum", "Click Import data and choose a measured spectrum.", "The first column usually holds the coordinate and the second the intensity. Check column order and units."),
    "active": Step("active", "project", "tree", "", "Active sample", "Select a spectrum in the project tree.", "Selection identifies the sample to process and search. Check marks control joint display."),
    "series": Step("series", "project", "series", "series", "Measurement series", "Add a series for related measurements.", "A series groups spectra from the same run or batch."),
    "rename": Step("rename", "project", "tree", "", "Sample names", "Use the tree row menu to rename a measurement.", "Project names distinguish repeat measurements without changing the original files."),
    "device": Step("device", "instrument", "settings", "", "Instruments", "Open Settings and select Instruments.", "Presets supply names and excitation wavelengths for future imports."),
    "preset": Step("preset", "instrument", "settings", "preset", "Instrument preset", "Enter the model and laser wavelength and save settings.", "Presets speed up repeated entries. Older measurements keep their values."),
    "details": Step("details", "instrument", "details", "details", "Sample information", "Open the details tab and check the sample.", "This tab shows measurement details and reference information."),
    "laser": Step("laser", "instrument", "details", "", "Excitation laser", "Check the measurement wavelength. Enter it only if known from the instrument.", "Converting a Raman shift to a wavelength requires the laser used for this measurement."),
    "units": Step("units", "instrument", "plot", "", "Axis units", "Check axis labels against the source file.", "Raman shift in cm⁻¹ and wavelength in nm are different coordinates. Incorrect units misalign spectra."),
    "calibrate": Step("calibrate", "instrument", "calibrate", "", "Axis calibration", "Open calibration and preview the correction using a known standard.", "Base the correction on an independent standard measurement. Avoid fitting the axis to an unknown phase."),
    "sources": Step("sources", "library", "database", "", "Data sources", "Open Manage databases and inspect the enabled sources.", "Identification compares against available references. Empty sources supply no candidates."),
    "library": Step("library", "library", "database", "library", "Prepare a library", "Connect a local database or add at least one reference to your library.", "A search needs available entries. The demo provides local references."),
    "query": Step("query", "library", "query", "query", "Reference query", "Enter a name or formula on the Elements tab.", "Text search retrieves records independently of their similarity to the measurement."),
    "find": Step("find", "library", "find", "candidates", "Search a database", "Run Search database and wait for rows to appear.", "Browse a library before scoring candidates. Check filters if no rows appear."),
    "source": Step("source", "library", "source", "", "Reference source", "Inspect the source of the selected record.", "The same material may have different acquisition conditions across libraries."),
    "reference_laser": Step("reference_laser", "library", "reference_laser", "", "Reference laser", "Compare the reference laser with your measurement.", "Excitation conditions help explain intensity differences. A dash indicates missing data."),
    "reference": Step("reference", "author", "reference", "", "Sample card", "Choose Add reference and select a method.", "The guide supports manual entry and review of article data prepared in an AI chat."),
    "manual": Step("manual", "author", "reference", "", "Manual entry", "Enter a name or formula, then the source and acquisition settings.", "The name and formula help locate the sample. Leave unknown parameters blank."),
    "article": Step("article", "author", "reference", "", "Article template", "Save JSON or TXT and share it with the article in your chosen chat only if permitted.", "Raman does not send the article. You separately choose the AI chat for this workflow."),
    "reply": Step("reply", "author", "reference", "", "Review the AI reply", "Open a file or paste JSON. Verify shifts, units and sources against the article.", "Valid JSON alone does not establish scientific accuracy."),
    "trace": Step("trace", "author", "reference", "", "Reference profile", "Attach a measured spectrum or enter band positions.", "A card can include multiple profiles with different conditions. Leave missing intensities unknown."),
    "card": Step("card", "author", "reference", "user_library", "Save a reference", "Review the graph on the final step and save to your library.", "Saved references can be searched later. The check detects entries in the personal library."),
    "processing": Step("processing", "process", "processing", "processing", "Processing", "Open Processing in the sidebar.", "The panel applies operations to the active spectrum. The source file remains available."),
    "crop": Step("crop", "process", "crop", "", "Range", "Select a working interval and check that it contains the bands of interest.", "Cropping excludes measurement edges. A narrow interval can hide diagnostic bands."),
    "despike": Step("despike", "process", "despike", "", "Spike removal", "Compare sharp spikes with a repeat measurement before removing them.", "An isolated spike can be an artifact. A narrow band can also be real."),
    "baseline": Step("baseline", "process", "baseline", "", "Baseline correction", "Open baseline correction. Inspect the background under broad bands.", "An overly flexible baseline can remove real signal."),
    "smooth": Step("smooth", "process", "smooth", "", "Smoothing", "Use a small window and compare the widths of nearby peaks.", "Smoothing reduces noise and can merge neighboring peaks."),
    "reset": Step("reset", "process", "reset", "", "Reset processing", "Undo a single edit or reset processing if needed.", "A reset restores the imported trace. Save useful work first."),
    "bands": Step("bands", "bands", "bands", "", "Band search", "Open band search for the active sample.", "A band list holds peak positions and additional properties."),
    "detect": Step("detect", "bands", "peak_editor", "", "Automatic detection", "Open the band editor in Processing and preview detection.", "Threshold and minimum distance affect the number of detected maxima."),
    "peaks": Step("peaks", "bands", "plot", "bands", "Band markers", "Review the proposed peaks and apply them if appropriate.", "Markers show detected or manually added bands on the plot."),
    "peak_card": Step("peak_card", "bands", "plot", "band_selected", "Band card", "Click a marker and inspect the local profile.", "The card shows one band in the context of its neighbors."),
    "assign": Step("assign", "bands", "peak_editor", "", "Vibration assignments", "Verify the mode and assignment against a source. Leave unknown entries blank.", "A coordinate match alone does not uniquely identify a vibration."),
    "labels": Step("labels", "bands", "settings", "", "Band labels", "Enable band labels in Graphs and save.", "This display setting affects labels for existing bands."),
    "elements": Step("elements", "search", "elements", "", "Element filter", "Mark required or excluded elements only when independently known.", "The filter restricts candidate compositions. An incorrect exclusion can hide a useful reference."),
    "clear": Step("clear", "search", "clear", "clear", "Clear filters", "Clear the filters for an unrestricted search.", "When few results appear, review both the query and the element restrictions."),
    "search_options": Step("search_options", "search", "match_settings", "", "Search settings", "Review the comparison mode next to the identification button.", "Settings affect ranking. Keep the same conditions for repeat comparisons."),
    "match": Step("match", "search", "match", "scored", "Identify compounds", "Run Identify compounds and wait for scored candidates.", "This compares the active spectrum with available references. Some methods need scientific libraries."),
    "candidates": Step("candidates", "search", "candidates", "", "Candidates", "Review names, formulas and sources below the plot.", "Search results remain hypotheses until you accept them."),
    "score": Step("score", "search", "score", "", "Match", "Compare several scores and inspect the corresponding profiles.", "Match combines similarity measures on a 0–100 scale. It is neither a probability nor an abundance."),
    "preview": Step("preview", "phases", "candidates", "preview", "Reference preview", "Select a candidate row and compare profiles on the plot.", "Preview reveals missing bands and extra peaks before a phase is accepted."),
    "accept": Step("accept", "phases", "candidates", "accepted", "Accept a phase", "Check diagnostic bands and double-click a suitable row.", "The phase is stored for this sample. The coach detects the entry but cannot judge the identification."),
    "accepted": Step("accepted", "phases", "accepted", "", "Accepted phases", "Find the accepted entry in the sidebar.", "This list retains chosen phases across searches."),
    "visibility": Step("visibility", "phases", "accepted", "", "Color and visibility", "Use the accepted phase menu to inspect its visibility or color.", "Visibility affects the plot. Removal drops the entry from the sample."),
    "residual": Step("residual", "phases", "residual", "", "Next component", "After accepting a phase, search for the next component.", "The search focuses on evidence still unexplained by the accepted references."),
    "gain": Step("gain", "phases", "gain", "gain", "Gain", "After accepting a phase, inspect Gain and compare new matches with the remaining bands.", "Gain evaluates remaining bands explained by a candidate. Automatic ranking uses position agreement and coverage of both band sets. It is not a phase fraction."),
    "second": Step("second", "compare", "import", "multiple", "Second measurement", "Add a second spectrum for comparison.", "A comparison needs at least two measurements in the project."),
    "checked": Step("checked", "compare", "tree", "checked", "Visible spectra", "Check two or more spectra in the tree.", "Check marks determine which curves appear together."),
    "overlay": Step("overlay", "compare", "mode", "overlay", "Overlay", "Switch to all selected spectra under the graph.", "The shared view plots checked measurements on the same axes."),
    "normalize": Step("normalize", "compare", "normalize", "normalized", "Display normalization", "Enable normalization below the plot and compare curve shapes.", "Only the displayed intensity scale changes. Original samples are preserved."),
    "offset": Step("offset", "compare", "offset", "offset", "Vertical offset", "Separate traces with the offset slider.", "Offset improves readability. Read heights relative to each curve’s local baseline."),
    "black": Step("black", "compare", "black", "black", "Black lines", "Enable black lines and check that traces remain distinguishable.", "A monochrome view helps prepare figures for printing."),
    "plot": Step("plot", "figure", "plot", "", "Spectrum plot", "Drag to zoom, Shift-drag to pan. Double-click to fit the full spectrum.", "Navigation changes the viewing range without shifting measured data."),
    "fit": Step("fit", "figure", "fit", "", "Fit plot", "Use Fit plot or double-click empty plot space.", "Fitting restores the full visible range after zooming."),
    "aspect": Step("aspect", "figure", "aspect", "", "Aspect ratio", "Choose an aspect ratio under the graph and check the axis labels.", "The ratio controls the shape of the plotting area."),
    "grid": Step("grid", "figure", "settings", "grid", "Grid", "Enable the grid in Graphs and save.", "Grid lines help compare peak positions across measurements."),
    "legend": Step("legend", "figure", "settings", "", "Legend", "Enable the legend and check for overlap with peaks.", "Graph settings offer common or separate phase legends."),
    "export": Step("export", "figure", "export", "", "Export a figure", "Use the File menu to export the figure. Choose its format and size.", "SVG and PDF support vector output. Check the output resolution for PNG and JPG."),
    "save": Step("save", "finish", "save", "saved", "Save project", "Save an RPFF project and check its location.", "A project includes measurements, processing and results. A figure alone cannot restore the analysis."),
    "results": Step("results", "finish", "accepted", "", "Review results", "Return to the sample and review its accepted phases.", "Each sample has its own set of results."),
    "shortcuts": Step("shortcuts", "finish", "settings", "", "Shortcuts", "Open Keyboard shortcuts in Settings and find a command.", "Shortcuts speed up repeated operations across a series."),
    "storage": Step("storage", "finish", "settings", "", "Storage", "Inspect disk usage under Storage.", "Review the categories before cleaning. Back up your projects and personal libraries separately."),
    "offline": Step("offline", "finish", "plugins", "", "Security and offline use", "Review plugin permissions and update settings.", "Built-in lessons run locally. Package installation, remote sources and updates may contact the network."),
}
