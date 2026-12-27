from __future__ import annotations

import os

APP_NAME = "Raman Phase Finder"
APP_VERSION = "1.1.2"
# These methods are unchanged. Keep 1.0.6 recipes and result references valid.
METHOD_VERSION = "1.0.6"
MIN_SHELL_HOST = "1.0.6"
MIN_MAC_HOST = "1.0.4"
MIN_CORE = "0.2.1b7"
PACKAGED_DIGEST = "5c62ded4b087d114e6ccbec853224f8be139077b898a9b493501051bbf85a7a7"
PACKAGED_SIZE = 588287
PACKAGED_CORE = MIN_CORE
# The native launcher, desktop packages and Sci environment share a stable release.
HOST_VERSION = os.environ.get("RAMAN_HOST_VERSION", "1.1.0")
AUTHOR = "Artem B. Kuznetsov"
INSTITUTE = "Institute of Geology and Mineralogy SB RAS"
COPYRIGHT = f"© 2026 {AUTHOR}"
LICENSE = "MIT License"
GITHUB_REPOSITORY = "ABKuznetsov/Raman_Phase_Finder"
GITHUB_URL = f"https://github.com/{GITHUB_REPOSITORY}"
PLUGIN_CATALOG = f"https://raw.githubusercontent.com/{GITHUB_REPOSITORY}/main/desktop_plugins/catalog.json"
UPDATE_MANIFEST_URL = (
    f"https://raw.githubusercontent.com/{GITHUB_REPOSITORY}/main/toolkit/updates/ir_raman_phase_finder.json"
)

APP_DESCRIPTION = (
    "Open-source software for preliminary phase identification from Raman "
    "spectra using open spectral databases, user reference "
    "libraries, peak/line indexing, and spectrum matching."
)


def about_plain_text() -> str:
    return (
        f"{APP_NAME}\n"
        f"Version {APP_VERSION}\n\n"
        f"{APP_DESCRIPTION}\n\n"
        f"{COPYRIGHT}\n"
        f"{INSTITUTE}\n\n"
        f"{LICENSE}\n"
        f"{GITHUB_URL}"
    )


def about_html() -> str:
    return f"""
    <div style="font-family: sans-serif;">
      <h2 style="margin-bottom: 4px;">{APP_NAME}</h2>
      <p style="margin-top: 0;"><b>Version {APP_VERSION}</b></p>
      <p>{APP_DESCRIPTION}</p>
      <p>
        {COPYRIGHT}<br>
        {INSTITUTE}
      </p>
      <p><b>{LICENSE}</b></p>
      <p>
        GitHub:<br>
        <a href="{GITHUB_URL}">{GITHUB_URL}</a>
      </p>
    </div>
    """
