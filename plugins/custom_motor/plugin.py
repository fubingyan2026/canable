"""Plugin entry point for CAN/CAN FD custom protocol 3."""

from cangui.plugin_host import Plugin

from .strings import STRINGS, tr
from .widget import MotorPanel


class CustomMotorPlugin(Plugin):
    name = 'custom_motor'
    version = '1.1.0'
    panel = None

    def init(self, ctx):
        for key, (zh, en) in STRINGS.items():
            ctx.register_i18n(f'CustomMotor.{key}', zh, en)

    def display_title(self):
        return tr('title')

    def build_widget(self, ctx):
        self.panel = MotorPanel(ctx)
        return self.panel

    def on_connect(self):
        self.panel.connection_changed()

    def on_disconnect(self):
        self.panel.connection_changed()

    def on_frames(self, frames):
        self.panel.on_frames(frames)

    def refresh_language(self):
        if self.panel is not None:
            self.panel.refresh_language()

    def on_deactivating(self):
        self.panel.shutdown()

    def teardown_widget(self, widget):
        widget.deleteLater()
        self.panel = None


def create_plugin():
    return CustomMotorPlugin()
