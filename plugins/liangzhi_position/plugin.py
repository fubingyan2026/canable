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
    "DriveSpeedLimit": ("全局限速 (RPM)", "Global speed limit (RPM)"),
    "DriveCurrentLimit": ("电流上限 (A)", "Current limit (A)"),
    "LimitUnset": ("未填写", "Unset"),
    "ApplyDriveLimits": ("下发限速限流", "Send drive limits"),
    "DriveLimitsHint": ("同时下发该轴的全局速度和电流限制。速度按输出轴 RPM 输入。请按电机和机构的允许范围填写。",
                        "Send both global speed and current limits to this drive. Enter output-shaft RPM and use limits appropriate for the motor and mechanism."),
    "DriveLimitsMissing": ("请填写大于 0 的全局限速和电流上限。", "Enter positive global speed and current limits."),
    "DriveLimitsQueued": ("已提交限速 {speed:g} RPM、限流 {current:g} A。请在驱动端核对后再运行。",
                          "Queued {speed:g} RPM and {current:g} A limits. Verify them on the drive before running."),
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
    "Waiting": ("等待心跳", "Waiting"),
    "AxisState": ("轴状态", "Axis state"),
    "AxisFault": ("故障码", "Fault code"),
    "StateIdle": ("空闲 (1)", "Idle (1)"),
    "StateClosed": ("闭环 (8)", "Closed loop (8)"),
    "PositionFeedback": ("输出轴位置 (°)", "Output position (°)"),
    "VelocityFeedback": ("速度 (RPM)", "Speed (RPM)"),
    "CurrentTarget": ("Iq 目标 (A)", "Iq target (A)"),
    "CurrentActual": ("Iq 实测 (A)", "Iq actual (A)"),
    "TorqueTarget": ("扭矩目标 (N·m)", "Torque target (N·m)"),
    "TorqueActual": ("扭矩实测 (N·m)", "Torque actual (N·m)"),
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
    "ImuTitle": ("QJ886 三轴倾角传感器（RS-485）", "QJ886 tilt sensor (RS-485)"),
    "ImuPort": ("串口", "Serial port"),
    "ImuSelectPort": ("选择串口", "Select port"),
    "ImuScan": ("刷新串口", "Refresh ports"),
    "ImuBaud": ("波特率", "Baud rate"),
    "ImuAddress": ("站号", "Device address"),
    "ImuFrequency": ("反馈频率", "Feedback rate"),
    "ImuFrequencyHint": ("QJ886 的查询频率。实际反馈频率受串口波特率和响应时间限制。",
                         "QJ886 request rate. Actual feedback depends on baud rate and response time."),
    "ImuOpen": ("连接传感器", "Connect sensor"),
    "ImuClose": ("断开传感器", "Disconnect sensor"),
    "ImuDisconnected": ("传感器未连接", "Sensor disconnected"),
    "ImuWaiting": ("等待传感器响应", "Waiting for sensor response"),
    "ImuReceiving": ("正在接收姿态数据", "Receiving angles"),
    "ImuTimeout": ("传感器响应超时，请检查接线、波特率和站号。", "Sensor response timed out. Check wiring, baud rate and address."),
    "ImuSerialError": ("传感器串口错误：{detail}", "Sensor serial port error: {detail}"),
    "ImuModbusError": ("传感器 Modbus 异常：{detail}", "Sensor Modbus exception: {detail}"),
    "ImuInvalidAngles": ("传感器返回的角度无效", "Sensor returned invalid angles"),
    "ImuLastSample": ("显示上次有效读数 · {status}", "Showing last valid reading · {status}"),
    "ImuPitch": ("Pitch Y (°)", "Pitch Y (°)"),
    "ImuRoll": ("Roll X (°)", "Roll X (°)"),
    "ImuYaw": ("Yaw Z (°)", "Yaw Z (°)"),
    "ImuZeroYaw": ("Yaw 标零", "Zero yaw"),
    "ImuZeroYawHint": ("将当前 Yaw 设为零点。本次连接的界面和后续 CSV 样本使用相对 Yaw。",
                       "Use the current yaw as zero for display and subsequent CSV samples during this connection."),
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
        widget.close_imu()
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
