from __future__ import annotations

import os

from PySide6.QtCore import QSettings

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.metadata import APP_NAME


def configure_app_settings_storage() -> None:
    settings_root = app_data_root() / "settings" / "qt"
    settings_root.mkdir(parents=True, exist_ok=True)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(settings_root),
    )


def app_settings() -> QSettings:
    configure_app_settings_storage()
    return QSettings(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        APP_NAME if os.name == "nt" else "IRRamanPhaseFinder",
        "Standalone",
    )
