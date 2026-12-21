from vibrational_finder import _plugin_root, _source_plugins

if _source_plugins and (_plugin_root / "qt/apps/finder_gui_next.py").is_file():
    __path__.append(str(_plugin_root / "qt/apps"))
