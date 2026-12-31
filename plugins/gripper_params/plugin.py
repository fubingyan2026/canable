"""G0 gripper parameter storage plugin entry point."""
from cangui.i18n import _
from cangui.plugin_host import Plugin

from .widget import GripperParamsPanel


_I18N = {
    'GripperParams.Title': ('夹爪参数 G0-0001', 'Gripper Parameters G0-0001'),
    'GripperParams.Read': ('读取参数', 'Read Parameters'),
    'GripperParams.Write': ('写入参数', 'Write Parameters'),
    'GripperParams.Restore': ('恢复出厂参数', 'Restore Defaults'),
    'GripperParams.Wipe': ('清除参数区并恢复', 'Wipe & Restore'),
    'GripperParams.Metadata': ('参数元数据', 'Parameter Metadata'),
    'GripperParams.Points': ('标定点（1～75）', 'Calibration Points (1–75)'),
    'GripperParams.Info': ('请连接 CAN并选择 1 Mbps / CAN FD，数据相位也使用 1 Mbps。', 'Connect CAN with 1 Mbps nominal and 1 Mbps data phase.'),
}


class GripperParamsPlugin(Plugin):
    name = 'gripper_params'
    version = '1.0.0'

    def __init__(self):
        super().__init__()
        self._panel = None

    def init(self, ctx):
        for key, (zh, en) in _I18N.items():
            ctx.register_i18n(key, zh, en)

    def display_title(self):
        return _('GripperParams.Title')

    def build_widget(self, ctx):
        self._panel = GripperParamsPanel(ctx)
        return self._panel

    def on_activated(self):
        if self._panel:
            self._panel.on_activated()

    def on_deactivating(self):
        if self._panel:
            self._panel.on_deactivating()

    def on_connect(self):
        if self._panel:
            self._panel.on_connect()

    def on_disconnect(self):
        if self._panel:
            self._panel.on_disconnect()

    def on_frames(self, frames):
        if self._panel:
            self._panel.on_frames(frames)

    def teardown_widget(self, widget):
        widget.deleteLater()
        self._panel = None

    def refresh_language(self):
        if self._panel:
            self._panel.refresh_language()


def create_plugin():
    return GripperParamsPlugin()
