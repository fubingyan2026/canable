"""捷电机控制插件入口。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import QWidget

from cangui.plugin_host import Plugin, PluginContext
from cangui.i18n import _

from .widget import JuxieMotorPanel

_I18N_KEYS = {
    "Juxie.Single.Title": ("单执行器控制（3.1）", "Single Actuator (3.1)"),
    "Juxie.Single.Hint": ("仅控制顶部设备 ID 指定的电机，不发送镜像。选择模式不会发帧；点击发送后，模式、使能、抱闸和目标一起生效。", "Controls only the device ID above, without mirroring. Selecting a mode sends nothing; Send applies the mode, enable, brake and target together."),
    "Juxie.Single.Mode": ("控制模式", "Control mode"),
    "Juxie.Single.Address": ("本页 StdID：0x{can_id:03X}，DLC=7", "This page: StdID 0x{can_id:03X}, DLC=7"),
    "Juxie.Single.Target": ("目标参数 1", "Target 1"),
    "Juxie.Single.Position": ("输出端目标位置（°）", "Output target position (°)"),
    "Juxie.Single.Speed": ("电机端目标速度（RPM）", "Motor target speed (RPM)"),
    "Juxie.Single.Current": ("目标 Iq 电流（mA）", "Target Iq current (mA)"),
    "Juxie.Single.Torque": ("目标力矩（Nm）", "Target torque (Nm)"),
    "Juxie.Single.ModeTorque": ("力矩传感器闭环模式（0x07）", "Torque Sensor Loop (0x07)"),
    "Juxie.Single.Accel": ("轮廓加减速（RPM/s）", "Profile acceleration (RPM/s)"),
    "Juxie.Single.Velocity": ("输出端轮廓速度（RPM）", "Output profile velocity (RPM)"),
    "Juxie.Single.Enable": ("上使能（取消为下使能）", "Enable (unchecked: disable)"),
    "Juxie.Single.Brake": ("抱闸释放（取消为吸合）", "Release brake (unchecked: engage)"),
    "Juxie.Single.Clear": ("本帧复位错误", "Reset errors in this frame"),
    "Juxie.Single.Send": ("发送控制 / 切换模式", "Send Control / Switch Mode"),
    "Juxie.Single.Sent": ("已提交单执行器控制帧，设备是否执行请查看反馈。", "Single actuator control frame queued; check feedback for device execution."),
    "Juxie.Title":              ("巨蟹电机控制",          "Juxie Motor Control"),
    "Juxie.DevConfig":          ("设备配置",            "Device Config"),
    "Juxie.DevID":              ("设备 ID",             "Device ID"),
    "Juxie.Mirror":             ("镜像",                "Mirror"),
    "Juxie.MirrorID":           ("镜像 ID",             "Mirror ID"),
    "Juxie.TargetMin":          ("角度下限",            "Min Angle"),
    "Juxie.TargetMax":          ("角度上限",            "Max Angle"),
    "Juxie.Primary":            ("主电机",              "Primary"),
    "Juxie.MirrorTag":          ("镜像电机",            "Mirror"),
    "Juxie.MITControl":         ("MIT 控制",            "MIT Control"),
    "Juxie.Tuning":             ("量程与增益",          "Limits & gains"),
    "Juxie.Enable":             ("上使能",              "Enable"),
    "Juxie.Brake":              ("抱闸释放",            "Brake Release"),
    "Juxie.ClearError":         ("清除故障",            "Clear Fault"),
    "Juxie.ClearSent":          ("已发送清除故障指令…",  "Clear-fault command sent…"),
    "Juxie.ClearOk":            ("故障已清除",           "Fault cleared"),
    "Juxie.ClearFailed":        ("仍报错 {code}，请检查使能状态与故障源",
                                 "Still faulted {code}; check enable state and fault source"),
    "Juxie.ClearNoFeedback":    ("已发送清除指令，但未收到反馈",
                                 "Clear sent but no feedback received"),
    "Juxie.Zero":               ("标零",                 "Set Zero"),
    "Juxie.ZeroConfirm":        ("确认将两台电机当前位置设为零点？\n\n"
                                 "请在电机处于目标机械位置、且已停止运动时执行；"
                                 "标零会改变位置参考，可能导致后续目标位置跳变。",
                                 "Set both motors' current position as zero?\n\n"
                                 "Only do this at the desired mechanical position with the "
                                 "motors at rest; zeroing changes the position reference and "
                                 "may cause subsequent target jumps."),
    "Juxie.ZeroSent":           ("已发送标零命令（两台电机，SDO 0x2531=1）",
                                 "Zero command sent to both motors (SDO 0x2531=1)"),
    "Juxie.AutoSend":           ("滑动自动发送",        "Auto-send on slide"),
    "Juxie.PosMax":             ("位置最大",            "Max Position"),
    "Juxie.VelMax":             ("速度最大",            "Max Speed"),
    "Juxie.TorqueMax":          ("力矩最大",            "Max Torque"),
    "Juxie.TargetPos":          ("目标位置",            "Target Position"),
    "Juxie.TargetVel":          ("目标速度",            "Target Speed"),
    "Juxie.Kp":                 ("位置增益 Kp",         "Kp"),
    "Juxie.Kd":                 ("速度增益 Kd",         "Kd"),
    "Juxie.TargetTorque":       ("目标力矩",            "Target Torque"),
    "Juxie.ScaleReset":         ("「力矩最大」异常过小({v:g} Nm)，已恢复为默认 {d:g} Nm",
                                 "Torque Max was implausibly small ({v:g} Nm); "
                                 "restored to the default {d:g} Nm"),
    "Juxie.SendMIT":            ("发送 MIT 指令",       "Send MIT Command"),
    "Juxie.Sdo":                ("SDO 电流 / 力矩控制",  "SDO Current / Torque"),
    "Juxie.SdoCurrent":         ("电流",                "Current"),
    "Juxie.SdoTorque":          ("力矩",                "Torque"),
    "Juxie.SdoApplyCurrent":    ("进入电流环并下发",    "Enter Current Mode"),
    "Juxie.SdoApplyTorque":     ("进入力矩环并下发",    "Enter Torque Mode"),
    "Juxie.SdoZero":            ("目标置 0",            "Target = 0"),
    "Juxie.SdoHint":            ("切换模式会停止 MIT 连续发送 / 往复 / 周期清错；"
                                 "力矩按 0.1 N·m 分辨率下发（6071h）",
                                 "Switching stops continuous MIT / wave / auto-clear; "
                                 "torque is sent at 0.1 N·m resolution (6071h)"),
    "Juxie.SdoIdle":            ("待命",                "Idle"),
    "Juxie.SdoSending":         ("正在下发：{what}",    "Sending: {what}"),
    "Juxie.SdoSent":            ("已下发：{what}",      "Sent: {what}"),
    "Juxie.SdoWhatCurrent":     ("电流 {ma} mA",        "current {ma} mA"),
    "Juxie.SdoWhatTorque":      ("力矩 {nm:.1f} N·m",   "torque {nm:.1f} N·m"),
    "Juxie.SdoWhatZero":        ("目标 0",              "target 0"),
    "Juxie.SdoVerify":          ("已下发：{what}，校验 6060h…",
                                 "Sent: {what}, verifying 6060h…"),
    "Juxie.SdoModeOk":          ("模式已生效（6060h={mode}）",
                                 "Mode active (6060h={mode})"),
    "Juxie.SdoModeMismatch":    ("驱动器读回 6060h={mode}，未进入目标模式",
                                 "Drive reports 6060h={mode}, target mode not active"),
    "Juxie.SdoModeAbort":       ("驱动器拒绝写入模式（SDO 中止）",
                                 "Drive rejected the mode write (SDO abort)"),
    "Juxie.SdoNoReply":         ("未收到 6060h 读回，无法确认模式",
                                 "No 6060h readback, mode unconfirmed"),
    "Juxie.SdoRetry":           ("按标准顺序重试（先写模式后使能）",
                                 "Retrying in standard order (mode before enable)"),
    "Juxie.FrameTip":           ("最后一帧的原始 12bit 字段。tq=2048 表示前馈为 0 Nm；"
                                 "tq 到 0 或 4095 表示已饱和到满力矩（请检查「力矩最大」是否等于电机 T_Max）",
                                 "Raw 12-bit fields of the last frame. tq=2048 means 0 Nm "
                                 "feedforward; tq=0/4095 means saturated to full torque "
                                 "(check whether Torque Max equals the motor's T_Max)"),
    "Juxie.TorqueRaw":          ("力矩直发(raw)",       "Raw torque"),
    "Juxie.TorqueRawTip":       ("勾选后目标力矩改为直接下发 12bit 原始值 0~4095（不走 Nm 换算）。"
                                 "双极性映射下 2048≈0 Nm；若发现 0 才是零力矩，说明该电机用的是"
                                 "有符号/单极性映射，需要改换算。",
                                 "When checked, the torque field sends a raw 12-bit value "
                                 "(0-4095) directly. Under the bipolar mapping 2048 is ~0 Nm; "
                                 "if 0 turns out to be zero torque, the motor uses a "
                                 "signed/unipolar mapping and the conversion must change."),
    "Juxie.TorqueZero":         ("力矩零点",            "Torque Zero"),
    "Juxie.TorqueZeroOffset":   ("居中 2048=0",         "Offset 2048=0"),
    "Juxie.TorqueZeroSigned":   ("有符号 0=0",          "Signed 0=0"),
    "Juxie.TorqueZeroTip":      ("力矩字段的零点约定：居中=raw 2048 为零；"
                                 "有符号=12bit 二的补码，raw 0 为零。用「力矩直发」发 0 与 2048 各试一次，"
                                 "哪个让电机不出力就用哪个。",
                                 "Zero convention of the torque field: Offset = raw 2048 is "
                                 "zero; Signed = 12-bit two's complement with raw 0 as zero. "
                                 "Send 0 and 2048 via Raw torque to see which one frees the motor."),
    "Juxie.RequestFeedback":    ("请求反馈",            "Request Feedback"),
    "Juxie.AutoRequest":        ("定时请求",            "Auto Request"),
    "Juxie.ReqInterval":        ("间隔",                "Interval"),
    "Juxie.Continuous":         ("连续发送 MIT",        "Continuous MIT"),
    "Juxie.MitInterval":        ("周期",                "Period"),
    "Juxie.SlewRate":           ("斜坡",                "Slew"),
    "Juxie.SlewTip":            ("MIT 先读取当前位置，再按此速度跟随目标角度。",
                                "MIT reads the current position first, then ramps to the target at this rate."),
    "Juxie.MitReading":         ("正在读取电机当前位置…", "Reading current motor position…"),
    "Juxie.MitReadTimeout":     ("等待电机位置反馈超时，请检查电机连接和 ID 后重试。",
                                "Motor position request timed out. Check the connection and motor IDs, then retry."),
    "Juxie.MitPositionOutOfRange": ("反馈位置超出 MIT 位置量程，请核对「位置最大」设置。",
                                   "Reported position is outside the MIT range. Check Max Position."),
    "Juxie.MitAddressConflict": ("主电机和镜像电机的 MIT 控制报文 ID 冲突，请检查设备 ID。",
                                 "Primary and mirror motors share an MIT command ID. Check the device IDs."),
    "Juxie.AutoClear":          ("周期清错",            "Auto Clear Fault"),
    "Juxie.ClearInterval":      ("清错周期",            "Clear Period"),
    "Juxie.Wave":               ("周期往复",            "Reciprocating"),
    "Juxie.WaveMin":            ("下限角",              "Lower Angle"),
    "Juxie.WaveAmp":            ("上限角",              "Upper Angle"),
    "Juxie.WavePeriod":         ("运动周期",            "Move Period"),
    "Juxie.WaveHoldHi":         ("上限保持",            "Hold@Max"),
    "Juxie.WaveHoldLo":         ("下限保持",            "Hold at Min"),
    "Juxie.WaveInterval":       ("发送周期",            "Send Period"),
    "Juxie.WaveLog":            ("记录上限中点",        "Log Hold Midpoint"),
    "Juxie.WaveOpenCsv":        ("打开CSV",             "Open CSV"),
    "Juxie.WaveLogNone":        ("未记录（未启动或未勾选）",
                                 "No log (not started or disabled)"),
    "Juxie.WaveLogFail":        ("创建记录文件失败",    "Failed to create log file"),
    "Juxie.WaveLogFile":        ("记录文件",            "Log file"),
    "Juxie.LastUpdate":         ("更新",                "Updated"),
    "Juxie.MaxFollowErr":       ("最大偏差",            "Max Lead"),
    "Juxie.MaxFollowErrTip":    ("命令位置相对实时反馈位置的最大允许超前角，防止电机堵转或落后时输出过大扭矩。",
                                 "Maximum allowed lead of commanded position ahead of live feedback, preventing excessive torque spikes."),
    "Juxie.SyncTarget":         ("跟随当前位置",        "Sync Pos"),
    "Juxie.SyncTargetTip":      ("实时读取电机当前位置并同步目标滑块（不产生位移冲击）。",
                                 "Read current motor position and sync the target slider without moving."),
    "Juxie.TargetSynced":       ("目标位置已同步至当前位置 {pos:+.1f}°",
                                 "Target synced to current position {pos:+.1f}°"),
    "Juxie.WaveReading":        ("往复启动中：正在读取电机当前位置…",
                                 "Starting wave: reading current motor position…"),
    "Juxie.WaveApproaching":    ("往复启动中：平滑跟随至起始角 {start:g}°…",
                                 "Starting wave: smoothly approaching {start:g}°…"),
    "Juxie.WaveReturning":      ("正在平滑回退至下限角 {start:g}°（再次点击立即停止）…",
                                 "Smoothly returning to {start:g}° (click again to stop now)…"),
    "Juxie.WavePaused":         ("已暂停（电机失联），等待重连后重新读取位置继续…",
                                 "Paused (motor offline); waiting to reconnect and re-read position…"),
    "Juxie.WavePausedUsb":      ("已暂停（连接已断开），重连后将重新读取位置继续…",
                                 "Paused (disconnected); will re-read position and resume on reconnect…"),
    "Juxie.WaveResumed":        ("电机已重连，已重新读取位置并平滑恢复往复。",
                                 "Motor reconnected; re-read position and smoothly resuming wave."),
    "Juxie.MitPaused":          ("电机反馈中断，已暂停连续 MIT，等待重连后重新读取位置继续…",
                                 "Feedback lost; continuous MIT paused until motor reconnects and position is re-read…"),
    "Juxie.MitResumed":         ("电机已重连，已同步当前位置并恢复连续 MIT。",
                                 "Motor reconnected; synced position and resumed continuous MIT."),
    "Juxie.FeedbackStaleHold":  ("位置反馈超时，已暂停推进等待重新同步…",
                                 "Position feedback stale; holding command until resynced…"),
    "Juxie.FeedbackLostStop":   ("电机位置反馈中断，已安全停止控制。",
                                 "Motor position feedback lost; control stopped safely."),
    "Juxie.SingleSync":         ("同步当前位置",        "Sync Current Pos"),
    "Juxie.SingleCspRamping":   ("CSP 模式：正在从当前位置平滑跟随至 {target:+.1f}°…",
                                 "CSP mode: smoothly ramping from current position to {target:+.1f}°…"),
    "Juxie.SingleProfileGuard": ("轮廓速度或加速度为 0 且目标偏差超过 {err:g}°，为防止过大扭矩已拦截；请设置轮廓速度/加速度或先同步位置。",
                                 "Profile velocity/acceleration is 0 and target deviates by >{err:g}°; blocked to avoid torque surge. Set velocity/acceleration or sync position first."),
    "Juxie.OvertempLimit":      ("过温保护",            "Overtemp Stop"),
    "Juxie.OvertempTip":        ("线圈温度达到此阈值时自动安全停止控制（0 表示关闭保护）。",
                                 "Auto-stop control safely if coil temperature reaches this threshold (0 disables protection)."),
    "Juxie.OvertempStop":       ("电机 ID={dev_id} 线圈温度 {temp:.1f}℃ 达到过温保护阈值 {limit:.1f}℃，已安全停止控制。",
                                 "Motor ID={dev_id} coil temp {temp:.1f}°C hit overtemp limit {limit:.1f}°C; control stopped safely."),
    "Juxie.MotorFaultStop":     ("电机 ID={dev_id} 报错 0x{code:04X}，已安全停止控制。",
                                 "Motor ID={dev_id} faulted 0x{code:04X}; control stopped safely."),
    "Juxie.MotorFaultPersistStop": ("电机 ID={dev_id} 持续报错 0x{code:04X} 超过 {sec:g}s 未清除，已安全停止控制。",
                                    "Motor ID={dev_id} fault 0x{code:04X} persisted >{sec:g}s; control stopped safely."),
    "Juxie.WaveStats":          ("已运行 {elapsed} · 周期 {cycles} · 最大偏差 {peak_err:.1f}° · 最高温 {peak_temp:.1f}℃",
                                 "Run {elapsed} · {cycles} cyc · peak err {peak_err:.1f}° · peak {peak_temp:.1f}°C"),
    "Juxie.WaveLogErr":         ("写入失败 {n} 次（文件可能被占用）",
                                 "{n} write error(s) (file may be locked)"),
    "Juxie.WaveStart":          ("启动往复",            "Start Wave"),
    "Juxie.WaveStop":           ("停止往复",            "Stop Wave"),
    "Juxie.WaveRandStart":      ("启动随机往复",        "Start Random"),
    "Juxie.WaveRandStop":       ("停止随机往复",        "Stop Random"),
    "Juxie.WaveCurAmp":         ("本周期上限 {amp:.1f}°", "This cycle: {amp:.1f}°"),
    "Juxie.WaveRandRunning":    ("随机往复运行中：{start:g}° ↔ {end:.1f}°，运动 {period:g}s，上限保持 {hi:g}s，下限保持 {lo:g}s，整周期 {total:g}s",
                                 "Random running: {start:g}° ↔ {end:.1f}°, move {period:g}s, hold at max {hi:g}s, hold at min {lo:g}s, cycle {total:g}s"),
    "Juxie.WaveIdle":           ("待启动：{start:g}° ↔ {end:g}°，运动 {period:g}s，上限保持 {hi:g}s，下限保持 {lo:g}s，整周期 {total:g}s",
                                 "Idle: {start:g}° ↔ {end:g}°, move {period:g}s, hold at max {hi:g}s, hold at min {lo:g}s, cycle {total:g}s"),
    "Juxie.WaveRunning":        ("运行中：{start:g}° ↔ {end:g}°，运动 {period:g}s，上限保持 {hi:g}s，下限保持 {lo:g}s，整周期 {total:g}s",
                                 "Running: {start:g}° ↔ {end:g}°, move {period:g}s, hold at max {hi:g}s, hold at min {lo:g}s, cycle {total:g}s"),
    "Juxie.Feedback":           ("反馈显示",            "Feedback"),
    "Juxie.Position":           ("位置",                "Position"),
    "Juxie.Speed":              ("速度",                "Speed"),
    "Juxie.Current":            ("电流",                "Current"),
    "Juxie.Temperature":        ("温度",                "Temperature"),
    "Juxie.Torque":             ("力矩",                "Torque"),
    "Juxie.ErrorCode":          ("错误码",              "Error Code"),
    "Juxie.ModeFeedback":       ("模式反馈",            "Mode Feedback"),
    "Juxie.Status":             ("状态",                "Status"),
    "Juxie.Offline":            ("离线",                "Offline"),
    "Juxie.NoData":             ("—",                   "—"),
    "Juxie.Mode.ProfilePos":    ("轮廓位置模式",        "Profile Position"),
    "Juxie.Mode.ProfileVel":    ("轮廓速度模式",        "Profile Velocity"),
    "Juxie.Mode.CSP":          ("CSP 位置模式",        "CSP Position"),
    "Juxie.Mode.CSV":          ("CSV 速度模式",        "CSV Velocity"),
    "Juxie.Mode.Current":       ("电流环模式",          "Current Loop"),
    "Juxie.Mode.Torque":        ("力矩环模式",          "Torque Loop"),
    "Juxie.Mode.MIT":          ("MIT 模式",            "MIT Mode"),
    "Juxie.Status.Enabled":     ("已使能",              "Enabled"),
    "Juxie.Status.Disabled":    ("下使能",              "Disabled"),
    "Juxie.Status.BrakeOn":     ("抱闸吸合",            "Brake On"),
    "Juxie.Status.BrakeOff":    ("抱闸释放",            "Brake Off"),
    "Juxie.Status.Error":       ("报错",                "Error"),
    "Juxie.Status.Normal":      ("正常",                "Normal"),
    "Juxie.Status.InPosition":  ("到位",                "In Position"),
    "Juxie.Status.Running":     ("运行中",              "Running"),
    "Juxie.Unit.Deg":          ("°",                   "°"),
    "Juxie.Unit.RPM":          ("RPM",                 "RPM"),
    "Juxie.Unit.mA":           ("mA",                  "mA"),
    "Juxie.Unit.Nm":           ("Nm",                  "Nm"),
    "Juxie.Unit.Celsius":      ("℃",                   "℃"),
    "Juxie.Unit.Ms":           ("ms", "ms"),
    "Juxie.Unit.S":            ("s", "s"),
    "Juxie.Unit.DegS":         ("°/s", "°/s"),
    "Juxie.Err.NotConnected":  ("CAN 未连接",          "CAN not connected"),
    "Juxie.Err.NeedFd":        ("需在主界面启用 CAN FD（MIT 帧为 9 字节）",
                                "Enable CAN FD in the main window (MIT frame is 9 bytes)"),
}


class JuxieMotorPlugin(Plugin):
    name = "juxie_motor"
    version = "0.1.0"

    def __init__(self):
        super().__init__()
        self._panel: Optional[JuxieMotorPanel] = None

    def init(self, ctx: PluginContext) -> None:
        for key, (zh, en) in _I18N_KEYS.items():
            ctx.register_i18n(key, zh, en)

    def display_title(self) -> str:
        return _("Juxie.Title")

    def build_widget(self, ctx: PluginContext) -> QWidget:
        self._panel = JuxieMotorPanel(ctx)
        return self._panel

    def on_activated(self) -> None:
        if self._panel is not None:
            self._panel.on_activated()

    def on_deactivating(self) -> None:
        if self._panel is not None:
            self._panel.on_deactivating()

    def teardown_widget(self, widget: QWidget) -> None:
        widget.deleteLater()
        self._panel = None

    def on_connect(self) -> None:
        if self._panel is not None:
            self._panel.on_connect()

    def on_disconnect(self) -> None:
        if self._panel is not None:
            self._panel.on_disconnect()

    def on_frames(self, frames) -> None:
        if self._panel is not None:
            self._panel.on_frames(frames)

    def refresh_language(self) -> None:
        if self._panel is not None:
            self._panel.refresh_language()


def create_plugin() -> JuxieMotorPlugin:
    return JuxieMotorPlugin()
