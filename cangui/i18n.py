"""Chinese / English translation module."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

class _Signal(QObject):
    lang_changed = Signal(str)

_signal = _Signal()
language_changed = _signal.lang_changed

_lang = "zh" 

_TR: dict[str, dict[str, str]] = {}


def _(key: str) -> str:
    entry = _TR.get(key)
    return entry.get(_lang, key) if entry else key


def set_language(lang: str):
    global _lang
    _lang = lang
    language_changed.emit(lang)


def get_language() -> str:
    return _lang


# ── register translations ────────────────────────────────────────────
_TR.update({
    "App.Title":             {"zh": "CANable 2.5", "en": "CANable 2.5"},
    "App.Transport":         {"zh": "USB · CAN / CAN FD", "en": "USB · CAN / CAN FD"},
    # Menus
    "Menu.File":             {"zh": "文件(&F)",  "en": "&File"},
    "Menu.Windows":          {"zh": "窗口(&W)",  "en": "&Windows"},
    "Menu.Tools":            {"zh": "工具(&T)",  "en": "&Tools"},
    "Menu.Help":             {"zh": "帮助(&H)",  "en": "&Help"},
    "Menu.Plugins":          {"zh": "插件(&P)",  "en": "&Plugins"},
    "Menu.Language":         {"zh": "语言",      "en": "Language"},
    "Menu.Theme":            {"zh": "主题",      "en": "Theme"},
    "Theme.Light":           {"zh": "浅色",      "en": "Light"},
    "Theme.Dark":            {"zh": "深色",      "en": "Dark"},
    "Plugin.ToggleSection": {"zh": "展开 / 收起", "en": "Expand / collapse"},

    # File menu items
    "File.OpenTrace":        {"zh": "打开 Trace(&O)…", "en": "&Open Trace…"},
    "File.SaveTrace":        {"zh": "保存 Trace(&S)…", "en": "&Save Trace…"},
    "File.Exit":             {"zh": "退出(&X)", "en": "E&xit"},

    # View / Windows menu items
    "Window.SendMessages":   {"zh": "发送消息", "en": "Send Messages"},
    "Window.Filters":        {"zh": "过滤器",  "en": "Filters"},

    # Tools menu items

    # Help menu items
    "Help.About":            {"zh": "关于 CANable 2.5", "en": "About CANable 2.5"},

    # Trace column headers
    "Trace.No":              {"zh": "序号",        "en": "No."},
    "Trace.Time":            {"zh": "时间(s)",     "en": "Time (s)"},
    "Trace.Ch":              {"zh": "通道",        "en": "Ch"},
    "Trace.ID":              {"zh": "ID",          "en": "ID"},
    "Trace.Type":            {"zh": "类型",        "en": "Type"},
    "Trace.DLC":             {"zh": "DLC",         "en": "DLC"},
    "Trace.Data":            {"zh": "数据(hex)",   "en": "Data (hex)"},
    "Trace.Delta":           {"zh": "间隔(ms)",     "en": "dt (ms)"},
    "Trace.Period":          {"zh": "周期(ms)",    "en": "Period (ms)"},
    "Trace.Count":           {"zh": "计数",        "en": "Count"},

    # Trace toolbar
    "Trace.Clear":           {"zh": "清空",        "en": "Clear"},
    "Trace.Pause":           {"zh": "暂停",        "en": "Pause"},
    "Trace.Resume":          {"zh": "继续",        "en": "Resume"},
    "Trace.AutoScroll":      {"zh": "自动滚动",    "en": "Auto scroll"},
    "Trace.Collapse":        {"zh": "折叠 ID",     "en": "Collapse"},
    "Trace.Received":        {"zh": "已接收:",     "en": "Received:"},
    "Trace.UniqueIDs":       {"zh": "唯一 ID:",    "en": "Unique IDs:"},


    # Send panel
    "Send.Add":              {"zh": "添加",        "en": "Add"},
    "Send.Edit":             {"zh": "编辑",        "en": "Edit"},
    "Send.Delete":           {"zh": "删除",        "en": "Delete"},
    "Send.SendOnce":         {"zh": "发送一次",    "en": "Send once"},
    "Send.Start":            {"zh": "启动",        "en": "Start"},
    "Send.Stop":             {"zh": "停止",        "en": "Stop"},
    "Send.StartAll":         {"zh": "已启动周期发送", "en": "Periodic send started"},
    "Send.StopAll":          {"zh": "已停止周期发送", "en": "Periodic send stopped"},
    "Send.DialogTitle":      {"zh": "编辑发送报文", "en": "Edit Send Message"},
    "Send.Ready":            {"zh": "就绪",        "en": "Ready"},

    # Send panel table headers
    "Send.HdrName":        {"zh": "名称",    "en": "Name"},
    "Send.HdrID":            {"zh": "ID",      "en": "ID"},
    "Send.HdrType":          {"zh": "类型",    "en": "Type"},
    "Send.HdrDLC":           {"zh": "DLC",     "en": "DLC"},
    "Send.HdrData":          {"zh": "数据",    "en": "Data"},
    "Send.HdrPeriod":        {"zh": "周期",    "en": "Period"},
    "Send.HdrSent":          {"zh": "已发",    "en": "Sent"},
    "Send.HdrOn":            {"zh": "开启",    "en": "On"},

    # Send dialog form labels
    "Send.DlgID":            {"zh": "CAN ID (hex):",   "en": "CAN ID (hex):"},
    "Send.DlgName":        {"zh": "名称:",           "en": "Name:"},
    "Send.DlgType":          {"zh": "类型:",           "en": "Type:"},
    "Send.DlgExt":           {"zh": "扩展帧 (29-bit)",  "en": "Extended (29-bit)"},
    "Send.DlgRTR":           {"zh": "RTR 远程帧",      "en": "RTR"},
    "Send.DlgFD":            {"zh": "CAN FD",          "en": "CAN FD"},
    "Send.DlgBRS":           {"zh": "BRS",             "en": "BRS"},
    "Send.DlgDLC":           {"zh": "DLC:",            "en": "DLC:"},
    "Send.DlgData":          {"zh": "数据:",            "en": "Data:"},
    "Send.DlgPeriod":        {"zh": "周期(ms):",       "en": "Period (ms):"},
    "Send.FdDlcHEX":         {"zh": "十六进制，空格分隔", "en": "Hex, space separated"},

    # Filter panel
    "Filter.Add":            {"zh": "添加",        "en": "Add"},
    "Filter.Edit":           {"zh": "编辑",        "en": "Edit"},
    "Filter.Delete":         {"zh": "删除",        "en": "Delete"},
    "Filter.Clear":          {"zh": "清空",        "en": "Clear"},

    # Left panel
    "Left.Bus":              {"zh": "总线",            "en": "Bus"},
    "Left.Bitrate":          {"zh": "标称比特率:",     "en": "Nominal Bitrate:"},
    "Left.CANFD":            {"zh": "CAN FD",           "en": "CAN FD"},
    "Left.CANMode":          {"zh": "CAN模式:",        "en": "CAN Mode:"},
    "Left.BPS":              {"zh": "bps",              "en": "bps"},
    "Left.DataBitrate":      {"zh": "数据比特率:",     "en": "Data Bitrate:"},
    "Left.SamplePoint":      {"zh": "标称采样点:",     "en": "Nominal Sample Point:"},
    "Left.DataSamplePoint":  {"zh": "数据段采样点:",   "en": "Data Sample Point:"},
    "Left.Sample87":         {"zh": "87.5% (默认)",    "en": "87.5% (default)"},
    "Left.Sample875":        {"zh": "87.5%",          "en": "87.5%"},
    "Left.Sample75":         {"zh": "75.0%",          "en": "75.0%"},
    "Left.Sample80":         {"zh": "80.0%",          "en": "80.0%"},
    "Left.Sample67":         {"zh": "66.7%",          "en": "66.7%"},
    "Left.Sample50":         {"zh": "50.0%",          "en": "50.0%"},
    "Left.Sample625":        {"zh": "62.5%",          "en": "62.5%"},
    "Left.Sample70":         {"zh": "70.0%",          "en": "70.0%"},
    "Left.Sample85":         {"zh": "85.0%",          "en": "85.0%"},
    "Left.Sample90":         {"zh": "90.0%",          "en": "90.0%"},
    "Left.Sample78125":      {"zh": "78.125%",        "en": "78.125%"},
    "Left.Sample8125":       {"zh": "81.25%",         "en": "81.25%"},
    "Left.Sample84375":      {"zh": "84.375%",        "en": "84.375%"},
    "Left.SampleTarget":     {"zh": "目标采样点。SDK 按固件位时序范围选取最接近的值。",
                              "en": "Target sample point. The SDK selects the closest value allowed by the firmware timing limits."},
    "Left.SampleActual":     {"zh": "实际配置：{sample:.3f}% · {bitrate:,.0f} bps",
                              "en": "Configured: {sample:.3f}% · {bitrate:,.0f} bps"},
    "Left.SampleAt8M":        {"zh": "8 Mbps 数据相使用 50% 采样点。",
                              "en": "The 8 Mbps data phase uses a 50% sample point."},
    "Left.Devices":          {"zh": "设备",            "en": "Devices"},
    "Left.Scan":             {"zh": "扫描设备",        "en": "Scan"},
    "Left.ConnectDevice":    {"zh": "连接设备",        "en": "Connect Device"},
    "Left.Disconnect":       {"zh": "断开",            "en": "Disconnect"},
    "Left.NoDeviceSelected": {"zh": "请先选择一个设备", "en": "Please select a device first"},
    "Left.NoDevice":         {"zh": "未发现 candleLight 设备", "en": "No candleLight device found"},

    # Status bar
    "Status.Connected":      {"zh": "已连接",          "en": "Connected"},
    "Status.Disconnected":   {"zh": "未连接",          "en": "Not connected"},
    "Status.FPS":            {"zh": "帧/秒",           "en": "fps"},
    "Status.Load":           {"zh": "负载",            "en": "Load"},
    "Status.TotalFrames":    {"zh": "总帧数",          "en": "Total frames"},
    "Status.NoAck":          {"zh": "NO-ACK — 无设备应答", "en": "NO-ACK — no responding nodes"},
    "Status.Errors":         {"zh": "错误",            "en": "Errors"},
    "Status.ErrTx":          {"zh": "发失败",          "en": "TX"},
    "Status.ErrRx":          {"zh": "收失败",          "en": "RX"},
    "Status.ErrBus":         {"zh": "总线",            "en": "Bus"},
    "Status.ErrTipHeader":   {"zh": "收发与总线错误统计", "en": "TX/RX & Bus Error Statistics"},
    "Status.ErrTipTx":       {"zh": "发送失败",        "en": "TX failures"},
    "Status.ErrTipRx":       {"zh": "接收失败",        "en": "RX failures"},
    "Status.ErrTipBus":      {"zh": "总线错误",        "en": "Bus errors"},
    "Status.ErrTipBreakdown":{"zh": "原因明细",        "en": "Breakdown"},
    "Status.ErrTipLast":     {"zh": "最近错误",        "en": "Last error"},
    "Status.ErrTipReset":    {"zh": "双击清零统计",    "en": "Double-click to reset"},
    "Status.ErrReasonTxFail":    {"zh": "TX 发送失败",     "en": "TX send failed"},
    "Status.ErrReasonRxFail":    {"zh": "RX 接收失败",     "en": "RX read failed"},
    "Status.ErrReasonQueueFull": {"zh": "TX 发送队列满",   "en": "TX queue full"},
    "Status.ErrReasonEchoReset": {"zh": "TX 回显耗尽重置", "en": "TX echo reset"},

    # Error messages
    "Trace.Frames":        {"zh": "帧",           "en": "frames"},
    "Trace.ModeAll":       {"zh": "全部",         "en": "all"},
    "Trace.ModeCollapsed": {"zh": "折叠",         "en": "collapsed"},
    "Error.ConnectFailed":   {"zh": "连接失败",          "en": "Connection failed"},
    "About.Desc":           {"zh": "CANable 2.5 USB-CAN 适配器 上位机", "en": "CANable 2.5 USB-CAN Adapter GUI"},
    "About.Tech":           {"zh": "基于 PySide6 / Qt 6 + canable_sdk 驱动", "en": "Built with PySide6 / Qt 6 + canable_sdk driver"},
    # Filter panel
    "Filter.Drop":          {"zh": "丢弃",        "en": "Drop"},
    "Filter.Pass":          {"zh": "放行",        "en": "Pass"},
    "Filter.HdrIndex":      {"zh": "序号",      "en": "Index"},
    "Filter.HdrRange":      {"zh": "ID 范围",    "en": "ID Range"},
    "Filter.HdrType":       {"zh": "类型",       "en": "Type"},
    "Filter.HdrAction":     {"zh": "动作",       "en": "Action"},
    "Filter.DlgTitle":      {"zh": "编辑过滤规则","en": "Edit Filter Rule"},
    "Filter.DlgIDMin":      {"zh": "CAN ID 起始 (hex):", "en": "CAN ID Min (hex):"},
    "Filter.DlgIDMax":      {"zh": "CAN ID 结束 (hex):", "en": "CAN ID Max (hex):"},
    "Filter.DlgExt":        {"zh": "仅作用于扩展帧 (29-bit)", "en": "Extended only (29-bit)"},
    "Filter.DlgDiscard":    {"zh": "丢弃区间内的帧", "en": "Discard matching frames"},
    # Statistics panel
    "Stat.BusStatus":       {"zh": "总线状态",    "en": "Bus Status"},
    "Stat.TotalFrames":     {"zh": "总帧数",      "en": "Total"},
    "Stat.FPS":             {"zh": "帧率",        "en": "FPS"},
    "Stat.BusLoad":         {"zh": "总线负载",    "en": "Bus Load"},
    "Stat.UniqueID":        {"zh": "唯一 ID",     "en": "Unique IDs"},
    "Stat.IDDetail":        {"zh": "ID 详细",     "en": "ID Details"},
    "Stat.HdrID":           {"zh": "ID",          "en": "ID"},
    "Stat.HdrType":         {"zh": "类型",        "en": "Type"},
    "Stat.HdrCount":        {"zh": "计数",        "en": "Count"},
    "Stat.HdrPeriod":       {"zh": "周期(ms)",    "en": "Period (ms)"},
    "Stat.HdrLastDelta":    {"zh": "最近间隔(ms)","en": "Last Δt (ms)"},
    # Main window misc
    "Scan.Failed":          {"zh": "扫描失败",    "en": "Scan failed"},
    "Scan.GenericDevice":   {"zh": "USB-CAN 适配器", "en": "USB-CAN adapter"},
    "Scan.BusAddr":         {"zh": "总线 {loc}",   "en": "Bus {loc}"},
    "Scan.Connected":       {"zh": "（已连接）",   "en": "(connected)"},
    "Scan.Firmware":        {"zh": "固件 {version}", "en": "Firmware {version}"},
    "Scan.FirmwareUnavailable": {"zh": "固件版本不可用", "en": "Firmware version unavailable"},
    "Scan.Board":           {"zh": "板卡 {name}", "en": "Board {name}"},
    "Scan.MCU":             {"zh": "微控制器 {name}", "en": "MCU {name}"},
    "Send.SelectRow":       {"zh": "请先选中一行", "en": "Please select a row first"},
    "Load.Failed":          {"zh": "加载失败",    "en": "Load failed"},

    # Worker errors
    "Error.FDNotSupported":     {"zh": "固件不支持 CAN FD，已回退到经典 CAN 模式，请取消勾选 CAN FD 选项", "en": "Firmware does not support CAN FD, reverted to Classic CAN. Uncheck CAN FD option"},
    "Error.CANErrorReg":        {"zh": "CAN 错误寄存器", "en": "CAN error register"},
    "Error.CANErrorRegHint":    {"zh": "非零表示物理层问题：检查 CANH/CANL 接线、120Ω 终端电阻、GND 共地", "en": "Non-zero means physical layer issue: check CANH/CANL wiring, 120Ω termination, GND"},
    "Status.ConnectedAt":       {"zh": "已连接 @", "en": "Connected @"},
    "Error.BitrateFailed":      {"zh": "设置波特率失败", "en": "Failed to set bitrate"},
    "Error.NotConnected":       {"zh": "未连接，无法发送", "en": "Not connected, cannot send"},
    "Error.SendFailedRecover":  {"zh": "发送失败: 控制器已自动恢复，请重试", "en": "Send failed: controller auto-recovered, please retry"},
    "Error.SendFailed":         {"zh": "发送失败", "en": "Send failed"},
    "Error.SendQueueFull":      {"zh": "CAN 发送队列已满，新帧未入队", "en": "CAN send queue full. New frames were rejected."},
    "Error.TxEchoExhausted":    {"zh": "CAN 发送回显标记已耗尽（疑似总线上存在未应答或被固件丢弃的帧）；已清除过期标记并保持连接", "en": "CAN TX echo markers exhausted (likely unacknowledged or firmware-dropped frames); cleared stale markers and kept USB connected."},
    "Error.USBDeviceLost":      {"zh": "USB 适配器已断开，请重新插入后连接", "en": "USB adapter disconnected. Reconnect the adapter to continue."},
    "Error.USBReceiveUnavailable": {"zh": "USB 接收持续失败，连接已断开，请检查适配器后重连", "en": "Disconnected after repeated USB receive failures. Check the adapter before reconnecting."},
    "Error.ReceiveError":       {"zh": "接收错误", "en": "Receive error"},
    "Error.BusOffRecover":      {"zh": "BUS-OFF, 已自动恢复控制器", "en": "BUS-OFF, controller auto-recovered"},
    "Status.Connecting":        {"zh": "正在连接…", "en": "Connecting…"},
    "Status.Disconnecting":     {"zh": "正在断开，请稍候…", "en": "Disconnecting, please wait…"},

    # File dialog titles
    "File.SaveTraceTitle":      {"zh": "保存 Trace", "en": "Save Trace"},
    "File.OpenTraceTitle":      {"zh": "加载 Trace", "en": "Open Trace"},
    "File.TraceSaved":          {"zh": "Trace 已保存到", "en": "Trace saved to"},

    # Trace misc
    "Trace.CollapseTooltip":    {"zh": "每个 CAN ID 仅显示最新帧", "en": "Show only latest frame per CAN ID"},
    "Trace.TabLabel":           {"zh": "跟踪", "en": "Trace"},

    # Send dialog
    "Send.NamePlaceholder":     {"zh": "名称 (可选)", "en": "Name (optional)"},

    # Firmware-grounded CAN bus error diagnostics
    "BusErr.BusOff":            {"zh": "BUS-OFF (总线关闭)", "en": "BUS-OFF"},
    "BusErr.BusOffDetail":      {"zh": "TEC 超过 248，控制器已进入 Bus-Off；固件正在中止待发帧并自动重启恢复，USB 保持连接", "en": "TEC exceeded 248 (Bus-Off); firmware aborts pending TX and auto-recovers FDCAN while keeping USB connected"},
    "BusErr.TxTimeout":         {"zh": "TX 超时 (500ms)", "en": "TX timeout (500ms)"},
    "BusErr.TxTimeoutDetail":   {"zh": "发送请求超过 500ms 未完成（多因无 ACK 或总线繁忙）；固件已取消待发帧并清空发送缓冲", "en": "TX pending >500ms (usually missing ACK or busy bus); firmware aborted pending TX and cleared its buffer"},
    "BusErr.TxOverflow":        {"zh": "TX 队列溢出", "en": "TX queue overflow"},
    "BusErr.TxOverflowDetail":  {"zh": "固件 64 帧 CAN 发送池已满，新下发帧被丢弃", "en": "Firmware 64-frame CAN TX queue is full; new outbound frames were dropped"},
    "BusErr.TxFail":            {"zh": "TX 发送被拒", "en": "TX rejected"},
    "BusErr.TxFailDetail":      {"zh": "固件拒绝发送（常见原因：静默模式、Bus-Off、无效帧或 FDCAN HAL 拒收）", "en": "Firmware rejected TX (silent mode, Bus-Off, invalid frame, or FDCAN HAL failure)"},
    "BusErr.RxFail":            {"zh": "RX 读取失败", "en": "RX HAL failure"},
    "BusErr.RxFailDetail":      {"zh": "固件从 FDCAN RX FIFO 读取报文失败", "en": "Firmware failed to read frame from FDCAN RX FIFO"},
    "BusErr.UsbInOverflow":     {"zh": "USB 上行缓冲溢出", "en": "USB IN buffer overflow"},
    "BusErr.UsbInOverflowDetail": {"zh": "固件 70 帧主机接收池已满，部分 RX/回显/错误帧被丢弃", "en": "Firmware 70-frame host pool is full; some RX, echo, or error frames were dropped"},
    "BusErr.NoAck":             {"zh": "NO-ACK (无应答)", "en": "NO-ACK"},
    "BusErr.NoAckDetail":       {"zh": "未收到其他节点的显性 ACK 位（检查接线、120Ω 终端电阻、波特率及对端节点）", "en": "No dominant ACK received from any node (check wiring, 120Ω termination, bitrate, and peer node)"},
    "BusErr.Crc":               {"zh": "CRC 错误", "en": "CRC error"},
    "BusErr.CrcDetail":         {"zh": "接收帧 CRC 校验不匹配（常见原因：信号反射、干扰或波特率/采样点不一致）", "en": "Received frame CRC mismatch (signal reflection, noise, or bitrate/sample-point mismatch)"},
    "BusErr.BitStuff":          {"zh": "位填充错误", "en": "Bit-stuffing error"},
    "BusErr.BitStuffDetail":    {"zh": "连续超过 5 个相同电平位（常见原因：波特率偏差、采样点异常或总线干扰）", "en": "More than 5 consecutive identical bits (bitrate mismatch, bad sample point, or noise)"},
    "BusErr.Form":              {"zh": "帧格式错误", "en": "Frame format error"},
    "BusErr.FormDetail":        {"zh": "固定格式位电平异常（常见原因：经典/FD 模式不匹配或总线干扰）", "en": "Fixed-form bit violation (Classic/FD mismatch or bus noise)"},
    "BusErr.Bit1":              {"zh": "BIT1 (隐性位失败)", "en": "BIT1 (recessive failed)"},
    "BusErr.Bit1Detail":        {"zh": "期望发送隐性位但总线上采样到显性位（检查 CANH/CANL 短路、收发器或对端冲突/BRS 采样）", "en": "Expected recessive bit but sampled dominant (check short, transceiver, contention, or BRS timing)"},
    "BusErr.Bit0":              {"zh": "BIT0 (显性位失败)", "en": "BIT0 (dominant failed)"},
    "BusErr.Bit0Detail":        {"zh": "期望发送显性位但总线上采样到隐性位（检查收发器供电/接线或 CANH/CANL 断开）", "en": "Expected dominant bit but sampled recessive (check transceiver power/wiring or open CANH/CANL)"},
    "BusErr.SingleBit":         {"zh": "位错误", "en": "Bit error"},
    "BusErr.BusOverload":       {"zh": "总线过载", "en": "Bus overload"},
    "BusErr.ArbLost":           {"zh": "仲裁丢失", "en": "Arbitration lost"},
    "BusErr.TxPassive":         {"zh": "TX 错误被动", "en": "TX error passive"},
    "BusErr.RxPassive":         {"zh": "RX 错误被动", "en": "RX error passive"},
    "BusErr.TxWarning":         {"zh": "TX 错误警告", "en": "TX error warning"},
    "BusErr.RxWarning":         {"zh": "RX 错误警告", "en": "RX error warning"},
    "BusErr.BackActive":        {"zh": "总线已恢复正常 (Active)", "en": "Bus recovered to Active"},
    "BusErr.CounterUpdate":     {"zh": "错误计数变化", "en": "Error counters changed"},
    "BusErr.CounterUpdateDetail": {"zh": "固件上报 TEC/REC 错误计数变化（无新增协议错误标志；可能正在计数累计或逐步回落）", "en": "Firmware reported TEC/REC counter change (no new protocol error flag; counters may be accumulating or decaying)"},
    "BusErr.Unknown":           {"zh": "CAN 总线错误", "en": "CAN bus error"},
    "BusErr.TxEchoReset":       {"zh": "TX 回显标记已重置", "en": "TX echo markers reset"},
    "BusErr.TxEchoResetDetail": {"zh": "255 个待回显标记已耗尽（多因无 ACK、超时或队列溢出导致固件未回显），已清除 {cleared} 个过期标记并清空待发队列，USB 保持连接", "en": "All 255 pending TX echo markers were exhausted (unacknowledged/timed-out/dropped frames without echo); cleared {cleared} stale markers and pending queue while keeping USB connected"},
    "BusErr.TxEchoLastCause":   {"zh": "最近固件原因: {cause}", "en": "Last firmware cause: {cause}"},
})
