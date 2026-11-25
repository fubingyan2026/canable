"""Dual-axis position plugin and translations."""
from cangui.plugin_host import Plugin

from .widget import PositionPanel, tr


_TEXT = {
    "Title": ("良志双电机位置控制", "Liangzhi Dual Motor Position"),
    "Motor": ("电机 {node}", "Motor {node}"),
    "GearRatio": ("减速比（转子:输出轴）", "Gear ratio (rotor/output)"),
    "Transport": ("帧格式", "Frame format"),
    "Classic": ("Classic CAN", "Classic CAN"),
    "Fd": ("CAN FD", "CAN FD"),
    "Brs": ("CAN FD + BRS", "CAN FD + BRS"),
    "Mode": ("位置输入方式", "Position input mode"),
    "Filtered": ("位置滤波", "Position filter"),
    "Direct": ("直接输入", "Direct"),
    "Trapezoidal": ("梯形轨迹", "Trapezoidal trajectory"),
    "SetMode": ("设置位置模式", "Set position mode"),
    "ClosedLoop": ("进入闭环", "Enter closed loop"),
    "Idle": ("退出闭环 / 空闲", "Request idle"),
    "Clear": ("清除故障", "Clear faults"),
    "ClearPositionWaiting": ("已提交清错，等待新的实际位置以同步目标。CAN FD 模式请开启位置周期反馈。",
                             "Fault clear queued. Waiting for fresh position to synchronize the target. Enable cyclic position feedback in CAN FD mode."),
    "ClearPositionTimeout": ("清错后尚未收到新位置，请检查位置反馈或重试清错，再进入闭环。",
                             "No fresh position after fault clear. Check feedback or retry clearing before entering closed loop."),
    "ClearPositionSynced": ("清错后的目标已提交为当前位置 {position:.6f} °，速度和力矩前馈已归零。请核对心跳故障状态。",
                            "Post-clear target queued at current position {position:.6f} ° with zero feedforward. Check heartbeat faults."),
    "Estop": ("急停", "Emergency stop"),
    "Target": ("输出轴目标 (°)", "Output target (°)"),
    "Velocity": ("输出轴速度前馈 (RPM)", "Output velocity FF (RPM)"),
    "Torque": ("驱动力矩前馈 (Nm)", "Drive torque FF (Nm)"),
    "SendTarget": ("发送目标位置", "Send target position"),
    "TrajectorySpeed": ("轨迹限速 (RPM)", "Speed limit (RPM)"),
    "SetSpeed": ("设置轨迹限速", "Set trajectory limit"),
    "JogStep": ("点动步长 (°)", "Jog step (°)"),
    "JogMinus": ("负向点动", "Jog −"),
    "JogPlus": ("正向点动", "Jog +"),
    "SliderRange": ("滑块范围 (°)", "Slider range (°)"),
    "Slider": ("拖动发送位置", "Drag to send position"),
    "Reciprocal": ("往复运动", "Reciprocating motion"),
    "ReciprocalSpeed": ("往复速度 (RPM)", "Reciprocating speed (RPM)"),
    "ReciprocalStopped": ("往复运动调度已停止。", "Reciprocating motion scheduling stopped."),
    "ReciprocalRunning": ("正在往复运动，当前端点目标 {position:g} °。", "Reciprocating, current endpoint target {position:g} °."),
    "ReciprocalNeedsFeedback": ("请先进入无故障闭环，并确认近期的位置和心跳反馈。", "Enter fault-free closed loop and confirm recent position and heartbeat feedback first."),
    "ReciprocalOutsideRange": ("当前位置在滑块范围外，请先定位到范围内。", "Current position is outside the slider range. Move inside the range first."),
    "ReciprocalFeedbackLost": ("往复运动因故障、退出闭环或反馈超时停止，已请求空闲。", "Reciprocating motion stopped due to a fault, leaving closed loop or feedback timeout. Idle requested."),
    "Waiting": ("等待轴状态心跳", "Waiting for the axis heartbeat"),
    "AxisState": ("轴状态 {state} · 故障 0x{error:08X}", "Axis state {state} · Fault 0x{error:08X}"),
    "StateIdle": ("空闲 (1)", "Idle (1)"),
    "StateClosed": ("闭环 (8)", "Closed loop (8)"),
    "Feedback": ("输出轴位置 {position:.4f} ° · 速度 {velocity:.4f} RPM",
                 "Output position {position:.4f} ° · Velocity {velocity:.4f} RPM"),
    "CurrentFeedback": ("Iq 电流目标 {target} A · 实测 {actual} A",
                        "Iq current target {target} A · Measured {actual} A"),
    "TorqueFeedback": ("驱动力矩目标 {target} N·m · 当前 {actual} N·m",
                       "Drive torque target {target} N·m · Current {actual} N·m"),
    "ReadFeedback": ("读取电流 / 扭矩", "Read current / torque"),
    "FeedbackRequested": ("已提交电流和扭矩查询，等待驱动反馈。",
                          "Current and torque queries queued. Waiting for drive feedback."),
    "FeedbackNeedsClassic": ("主动查询使用 Classic CAN 远程帧。CAN FD 模式请启用驱动的周期反馈。",
                             "Queries use Classic CAN remote frames. Enable drive cyclic feedback in CAN FD mode."),
    "SamplingFrequency": ("读取 / 采样频率", "Read / sample frequency"),
    "EnablePolling": ("周期读取", "Periodic reads"),
    "PollingStarted": ("正在周期读取两轴的位置、速度、电流和扭矩。",
                       "Periodically reading position, velocity, current and torque for both motors."),
    "PollingStopped": ("周期读取已停止。", "Periodic reads stopped."),
    "StartRecording": ("开始 CSV 记录", "Start CSV recording"),
    "StopRecording": ("停止 CSV 记录", "Stop CSV recording"),
    "RecordingStarted": ("正在记录到 {path}。缺失反馈留空，采样频率和减速比在本次记录中固定。",
                         "Recording to {path}. Missing feedback stays blank. Sample rate and ratios are fixed for this recording."),
    "RecordingStartedFd": ("正在记录到 {path}。请在驱动端开启位置、电流和扭矩周期反馈，缺失数据留空。",
                           "Recording to {path}. Enable cyclic position, current and torque feedback on the drives. Missing data stays blank."),
    "RecordingSaved": ("已保存 {rows} 行数据到 {path}。", "Saved {rows} rows to {path}."),
    "RecordingError": ("CSV 记录失败：{error}", "CSV recording failed: {error}"),
    "Queued": ("已提交 0x{can_id:03X}", "Queued 0x{can_id:03X}"),
    "PositionQueued": ("已提交位置 {position:g} ° · 0x{can_id:03X}", "Queued position {position:g} ° · 0x{can_id:03X}"),
    "Disconnected": ("CAN 未连接", "CAN disconnected"),
    "NeedFd": ("请先在主界面启用 CAN FD。", "Enable CAN FD in the main window first."),
    "InvalidRange": ("滑块下限须小于上限。", "The slider minimum must be below its maximum."),
    "JogNeedsPosition": ("点动需要位置反馈或已下发的目标位置。", "Jogging requires position feedback or a previously sent target."),
    "InvalidTarget": ("目标超出可设置范围。", "The target is outside the supported range."),
    "InvalidVelocity": ("速度前馈超出当前减速比下的范围（{low:.3f} 至 {high:.3f} RPM）。",
                        "Velocity feedforward is outside the range at this ratio ({low:.3f} to {high:.3f} RPM)."),
    "Zero": ("标零当前位置", "Zero current position"),
    "ZeroHint": ("先退回空闲，将输出轴放到需要的零位。标零发送固定 Classic CAN 报文 00 96 01 00 00 00 00 00。",
                 "Request idle and place the output shaft at zero. Sends fixed Classic CAN payload 00 96 01 00 00 00 00 00."),
    "ZeroQueued": ("已提交标零 0x{can_id:03X}。请查看位置反馈。", "Queued zero command 0x{can_id:03X}. Check position feedback."),
    "SaveSettings": ("保存界面设置", "Save UI settings"),
    "SettingsSaved": ("两轴界面设置已保存。", "UI settings for both axes saved."),
}


class PositionPlugin(Plugin):
    name = "liangzhi_position"
    version = "1.0.0"

    def init(self, ctx):
        for key, (zh, en) in _TEXT.items():
            ctx.register_i18n(f"LiangzhiPosition.{key}", zh, en)

    def display_title(self):
        return tr("Title")

    def build_widget(self, ctx):
        return PositionPanel(ctx)

    def teardown_widget(self, widget):
        widget.reset_feedback()
        super().teardown_widget(widget)

    def on_connect(self):
        self._widget.reset_feedback()
        self._widget.resume_polling()

    def on_disconnect(self):
        self._widget.reset_feedback()

    def on_frames(self, frames):
        self._widget.on_frames(frames)

    def refresh_language(self):
        if self._widget is not None:
            self._widget.refresh_language()


def create_plugin():
    return PositionPlugin()
