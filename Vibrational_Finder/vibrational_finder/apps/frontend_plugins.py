"""Published plugin contributions and display results for a frontend session."""

from dataclasses import dataclass

from vibrational_finder.interface_model.plugin_presentation import HOST_VIEWS, PluginCatalog, plugin_catalog
from vibrational_finder.plugin_api.frontend import FrontendLayer, PluginDisplayEvent
from vibrational_finder.plugin_api.ui import OpenPanel, ShowArtifact, ShowPlotLayer, ShowPanelTable, UIContext
from vibrational_finder.plugin_host.presentation_dispatch import PresentationDispatcher
from vibrational_finder.plugin_host.presentation_work import MAX_PLUGIN_LAYERS, PluginLayerOrigin, selected_band_views
from vibrational_finder.plugins.permissions import SELECTED_BANDS_READ


@dataclass(frozen=True, slots=True)
class PluginLayer:
    layer: FrontendLayer
    origin: PluginLayerOrigin


class FrontendPlugins:
    def __init__(self, store, registry=None):
        self.store = store
        self.dispatcher = PresentationDispatcher(
            registry=registry, store=store, host_views=frozenset(HOST_VIEWS),
        ) if registry is not None else None
        self.layers = {}
        self.display = None
        self._catalog_key = None
        self._catalog = PluginCatalog()

    def load(self, progress=None, *, maintain=False):
        from vibrational_finder.plugins import PluginRegistry
        from vibrational_finder.plugins.installed_loader import load_installed_plugins
        from vibrational_finder.plugins.package_store import ANALYSIS_LIVE_SLOTS, PRESENTATION_LIVE_SLOTS

        registry = PluginRegistry()
        load_installed_plugins(self.store, registry, only_slots=PRESENTATION_LIVE_SLOTS | ANALYSIS_LIVE_SLOTS,
                               progress=progress)
        if maintain:
            self.store.finish_retirements(registry)
        return PresentationDispatcher(registry=registry, store=self.store, host_views=frozenset(HOST_VIEWS))

    def replace_dispatcher(self, dispatcher):
        self.dispatcher = dispatcher
        self._catalog_key = None
        self.clear()

    def clear(self):
        self.layers.clear()
        self.display = None

    def catalog(self, document, active, spectrum, bands):
        if self.dispatcher is None:
            return PluginCatalog()
        key = (document._generation, document.revision, active.id if active else None) if document else (None,)
        if key != self._catalog_key:
            artifacts = tuple(item.ref for item in document.state.artifacts) if document is not None else ()
            context = UIContext(document is not None, spectrum, bands, artifacts)
            self._catalog = plugin_catalog(self.dispatcher, context)
            self._catalog_key = key
        return self._catalog

    def apply_display(self, run, result, job, document):
        layers = {
            item.layer_id: PluginLayer(FrontendLayer(item.layer_id, item.data), PluginLayerOrigin.from_run(run))
            for item in result.intents if isinstance(item, ShowPlotLayer)
        }
        if len(self.layers.keys() | layers.keys()) > MAX_PLUGIN_LAYERS:
            raise ValueError("Too many plugin overlays. Clear them from the Plugins menu and try again.")
        panels = tuple(dict.fromkeys(item.panel_id for item in result.intents if isinstance(item, OpenPanel)))
        artifacts = tuple(dict.fromkeys(item.artifact for item in result.intents if isinstance(item, ShowArtifact)))
        run.commit_storage(document)
        self.layers.update(layers)
        tables = tuple(item for item in result.intents if isinstance(item, ShowPanelTable))
        self.display = PluginDisplayEvent(job, panels, artifacts, tables) if panels or artifacts or tables else None

    def visible_layers(self, document, active, *, native):
        for key, layer in tuple(self.layers.items()):
            run = layer.origin
            if run.generation is not getattr(document, "_generation", None) or active is not run.spectrum:
                del self.layers[key]
                continue
            try:
                self.dispatcher.require_layer(run.authorization, key)
                if active is not None and run.authorization.allows(SELECTED_BANDS_READ):
                    saved = document.state.sample_bands.get(active.id)
                    bands = selected_band_views(saved) if saved is not None else None
                    if bands != run.bands:
                        del self.layers[key]
            except (OSError, ValueError, RecursionError):
                del self.layers[key]
        return tuple(item.layer for item in self.layers.values()) if native else ()
