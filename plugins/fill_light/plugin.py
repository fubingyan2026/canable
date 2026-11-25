"""Fill-light plugin entry point and translations."""
from cangui.i18n import _
from cangui.plugin_host import Plugin

from .widget import FillLightPanel

_I18N = {
    'FillLight.Title': ('补光灯控制', 'Fill Light'),
    'FillLight.Control': ('亮度控制', 'Brightness Control'),
    'FillLight.Hint': ('主界面请选择 1 Mbps。调光和查询共用 0x220，仅查询返回 0x221。经典 CAN 和 CAN FD 均使用标准 8 字节帧，CAN FD 关闭 BRS。',
                       'Select 1 Mbps. Set and query use 0x220. Only queries receive a 0x221 reply. Use standard 8-byte frames with BRS off for CAN FD.'),
    'FillLight.Target': ('目标亮度（PWM 占空比）', 'Target brightness (PWM duty cycle)'),
    'FillLight.Apply': ('应用亮度 / 重发', 'Apply / Resend'),
    'FillLight.On': ('开灯', 'Turn On'),
    'FillLight.Off': ('关灯', 'Turn Off'),
    'FillLight.Preset': ('{value}%', '{value}%'),
    'FillLight.Auto': ('调整后自动发送', 'Send automatically after adjustment'),
    'FillLight.Board': ('控制板状态', 'Controller Status'),
    'FillLight.Query': ('查询状态', 'Query Status'),
    'FillLight.Connection': ('回复状态', 'Reply status'),
    'FillLight.Accepted': ('板端目标亮度', 'Board target brightness'),
    'FillLight.Motor': ('电机汇总状态', 'Motor summary'),
    'FillLight.Uptime': ('MCU 运行时间', 'MCU uptime'),
    'FillLight.UptimeValue': ('{seconds:.3f} 秒', '{seconds:.3f} s'),
    'FillLight.NoData': ('—', '—'),
    'FillLight.Disconnected': ('CAN 未连接', 'CAN disconnected'),
    'FillLight.Unknown': ('尚未请求', 'No request sent'),
    'FillLight.Querying': ('等待控制板回复', 'Waiting for controller reply'),
    'FillLight.LastReply': ('最近回复在 {age:.1f} 秒前', 'Last reply {age:.1f} s ago'),
    'FillLight.QueryTimeout': ('回复超时（1.5 秒内未收到回复）', 'Reply timed out after 1.5 s'),
    'FillLight.Ready': ('设置亮度后点击应用；开灯、关灯和预设按钮立即发送。',
                        'Set brightness and click Apply; On, Off and preset buttons send immediately.'),
    'FillLight.SetQueued': ('已提交 {value:.1f}% 的调光命令。点击「查询状态」查看板端目标值。',
                            'Queued brightness command for {value:.1f}%. Click Query Status to read the board target.'),
    'FillLight.NeedBitrate': ('请使用 1 Mbps 仲裁速率连接控制板。', 'Connect using a 1 Mbps nominal bitrate.'),
    'FillLight.Note': ('板端亮度为已接受的目标 PWM，不是实测亮度。非零调光约 0.3 秒接近目标，关灯立即执行。断开连接或关闭插件后，控制板保持最后设置值；重新连接不会自动发送。',
                       'The board reports accepted target PWM, not measured light output. Nonzero changes approach the target in about 0.3 s; Off acts immediately. Disconnecting or closing the plugin leaves the last setting on the board; reconnecting sends nothing automatically.'),
    'FillLight.Motor.0': ('关闭', 'OFF'),
    'FillLight.Motor.1': ('未就绪 / 未全部使能', 'Not ready / not all enabled'),
    'FillLight.Motor.2': ('正常且已使能', 'Normal and enabled'),
    'FillLight.Motor.3': ('电机升级中', 'Motor upgrade in progress'),
    'FillLight.Motor.4': ('电机故障 / 反馈超时', 'Motor fault / feedback timeout'),
}


class FillLightPlugin(Plugin):
    name = 'fill_light'
    version = '0.2.0'

    def __init__(self):
        super().__init__()
        self._panel = None

    def init(self, ctx):
        for key, (zh, en) in _I18N.items():
            ctx.register_i18n(key, zh, en)

    def display_title(self):
        return _('FillLight.Title')

    def build_widget(self, ctx):
        self._panel = FillLightPanel(ctx)
        return self._panel

    def on_activated(self):
        if self._panel is not None:
            self._panel.on_activated()

    def on_deactivating(self):
        if self._panel is not None:
            self._panel.on_deactivating()

    def teardown_widget(self, widget):
        widget.deleteLater()
        self._panel = None

    def on_connect(self):
        if self._panel is not None:
            self._panel.on_connect()

    def on_disconnect(self):
        if self._panel is not None:
            self._panel.on_disconnect()

    def on_frames(self, frames):
        if self._panel is not None:
            self._panel.on_frames(frames)

    def refresh_language(self):
        if self._panel is not None:
            self._panel.refresh_language()


def create_plugin():
    return FillLightPlugin()
