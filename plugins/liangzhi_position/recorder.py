"""Time-windowed CSV recording using host receive timestamps."""
import csv
from datetime import datetime
import math
import time


class CsvRecorder:
    DELIVERY_DELAY = 0.25
    COMMANDS = (0x09, 0x14, 0x1C)

    def __init__(self, filename, frequency):
        self.frequency = frequency
        self.started_at = time.time()
        self._started_monotonic = time.monotonic()
        self.rows = 0
        self._windows = {}
        self._file = open(filename, "w", encoding="utf-8-sig", newline="")
        self._writer = csv.writer(self._file)
        fields = ["采样绝对时间"]
        for node in (1, 2):
            fields.extend(f"电机{node}{name}" for name in (
                "位置（°）", "速度（RPM）", "实测电流（A）", "实际扭矩（N·m）",
                "位置接收时间", "电流接收时间", "扭矩接收时间",
            ))
        fields.extend(("QJ886 Pitch（°）", "QJ886 Roll（°）", "QJ886 Yaw（°）", "QJ886接收时间"))
        try:
            self._writer.writerow(fields)
            self._file.flush()
        except Exception:
            self._file.close()
            raise

    def add(self, node, command, values, ratio, timestamp):
        if command == 0x09:
            values = values[0] * 360.0 / ratio, values[1] * 60.0 / ratio
        self._add_sample((node, command), values, timestamp)

    def add_angles(self, angles, timestamp):
        self._add_sample("angles", angles, timestamp)

    def _add_sample(self, key, values, timestamp):
        elapsed = timestamp - self.started_at
        if not math.isfinite(elapsed) or elapsed < 0:
            return
        window = math.floor(elapsed * self.frequency)
        if window < self.rows:
            return
        bucket = self._windows.setdefault(window, {})
        previous = bucket.get(key)
        if previous is None or elapsed >= previous[0]:
            bucket[key] = elapsed, values

    def flush(self, *, final=False):
        elapsed = time.monotonic() - self._started_monotonic
        cutoff = elapsed if final else max(0, elapsed - self.DELIVERY_DELAY)
        count = math.floor(cutoff * self.frequency)
        if final and self._windows:
            count = max(count, max(self._windows) + 1)
        changed = count > self.rows
        while self.rows < count:
            sample_time = self.rows / self.frequency
            row = [self._absolute_time(sample_time)]
            bucket = self._windows.get(self.rows, {})
            for node in (1, 2):
                position = bucket.get((node, 0x09))
                current = bucket.get((node, 0x14))
                torque = bucket.get((node, 0x1C))
                row.extend(position[1] if position else ("", ""))
                row.extend((current[1][1] if current else "", torque[1][1] if torque else ""))
                row.extend(self._absolute_time(value[0]) if value else ""
                           for value in (position, current, torque))
            angles = bucket.get("angles")
            row.extend((*angles[1], self._absolute_time(angles[0])) if angles else ("", "", "", ""))
            self._writer.writerow(row)
            self._windows.pop(self.rows, None)
            self.rows += 1
        if changed:
            self._file.flush()

    def _absolute_time(self, elapsed):
        return datetime.fromtimestamp(self.started_at + elapsed).astimezone().isoformat(
            timespec="microseconds")

    def close(self, *, finalize=True):
        try:
            if finalize:
                self.flush(final=True)
        finally:
            self._file.close()
