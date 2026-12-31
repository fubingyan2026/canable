"""CANable GUI plugin entry point for ENCOS joint motors (Manual V1.21EAP)."""
from __future__ import annotations

from cangui.plugin_host import Plugin

from .strings import PREFIX, STRINGS, tr
from .widget import EncosPanel


class EncosMotorPlugin(Plugin):
    name = "encos_motor"
    version = "1.0.0"

    def __init__(self):
        super().__init__()
        self._panel: EncosPanel | None = None

    def init(self, ctx) -> None:
        for key, (zh, en) in STRINGS.items():
            ctx.register_i18n(f"{PREFIX}{key}", zh, en)

    def display_title(self) -> str:
        return tr("Title")

    def build_widget(self, ctx):
        self._panel = EncosPanel(ctx)
        return self._panel

    def on_connect(self) -> None:
        if self._panel is not None:
            self._panel.on_connect()

    def on_disconnect(self) -> None:
        if self._panel is not None:
            self._panel.on_disconnect()

    def on_frames(self, frames) -> None:
        if self._panel is not None:
            self._panel.on_frames(frames)

    def on_deactivating(self) -> None:
        if self._panel is not None:
            self._panel.shutdown()

    def teardown_widget(self, widget) -> None:
        self._panel = None
        super().teardown_widget(widget)

    def refresh_language(self) -> None:
        if self._panel is not None:
            self._panel.refresh_language()

    def refresh_theme(self) -> None:
        if self._panel is not None:
            self._panel.refresh_theme()


def create_plugin() -> EncosMotorPlugin:
    return EncosMotorPlugin()
