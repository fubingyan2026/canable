# Repository Instructions

## Project Layout

This is a monorepo containing:

- `cangui/`: PySide6 GUI application.
- `canable_sdk/`: pyusb-based Classic CAN/CAN FD driver and CLI.
- `plugins/`: loadable GUI plugins.
- `tests/`: `unittest` regression and offscreen Qt tests.
- `CANable-2.5-firmware-Slcan-and-Candlelight-main/`: STM32G431 firmware source and build files.
- `CANable2.5.spec`: PyInstaller specification shared by Windows and Linux packaging.

The GUI entry points are `python cangui.py` and `python -m cangui`. The SDK CLI is `python -m canable_sdk`; add `--fd` for CAN FD mode.

## Build, Test, and Packaging

Install GUI/SDK dependencies with:

```powershell
pip install -r requirements.txt
```

There is no pytest or lint configuration. Tests use the Python standard-library `unittest` runner:

```powershell
# Full suite
python -B -m unittest discover -s tests -v

# One test file
python -B -m unittest tests.test_canable_sdk -v

# One test case or method
python -B -m unittest tests.test_canable_sdk.DriverTests.test_rejected_start_does_not_claim_running -v
```

GUI tests set `QT_QPA_PLATFORM=offscreen` where needed. When a test is run outside that setup, set it explicitly:

```powershell
$env:QT_QPA_PLATFORM="offscreen"; python -B -m unittest tests.test_gui_theme -v
```

Packaging:

```powershell
# Windows wrapper
.\build_exe.bat

# Linux wrapper
bash build_exe.sh

# Reuse an existing build environment without pip installs
python build_exe.py --skip-install

# Use the active Python environment
python build_exe.py --current-env --skip-install

# Manual PyInstaller build
pyinstaller --clean --noconfirm CANable2.5.spec
```

The normal packaging wrappers produce `dist/windows/CANable2.5.exe` or `dist/linux/CANable2.5`. Windows packaging requires `libusb-1.0.dll` in the repository root; Linux requires `libusb-1.0.so.0`.

The firmware is built separately under `CANable-2.5-firmware-Slcan-and-Candlelight-main/`. On Linux/Git Bash:

```bash
./CANable-2.5-firmware-Slcan-and-Candlelight-main/build_Candlelight.sh
./CANable-2.5-firmware-Slcan-and-Candlelight-main/build_slcan.sh
```

Direct make targets include `Make_G431_Candle_MksMakerbase`, `Make_G431_Candle_Openlightlabs`, `Make_G431_Slcan_MksMakerbase`, and `Make_G431_Slcan_Openlightlabs`. The Windows `.cmd` wrappers build the firmware variants, but require the ARM toolchain and STM32 Cube CLT.

## Architecture

### GUI and USB Threading

`MainWindow` owns the Qt event loop and dispatches USB work to `CANWorker` in a `QThread`. `CANWorker` opens and controls `ZDTCanable`, receives frames, applies `CANFilter` rules, manages the TX queue, and runs upgrade tasks.

- The main thread renders UI and polls `CANWorker.take_batch()` every 100 ms.
- RX frames are buffered in `_frame_buffer` with a 10,000-frame limit.
- TX frames use `_send_queue`; plugin periodic sends use `send_latest()` for queue coalescing.
- Worker state and filters are protected; plugins must not create or operate their own `ZDTCanable` instance.
- `PluginContext.start_upgrade(task)` schedules exclusive worker-mode work. The task implements `run(bus)` and normal send/receive is suspended while it runs.

Keep blocking USB operations and long protocol state machines out of Qt widget callbacks. Put CAN I/O and upgrade logic in the worker/protocol/plugin task paths.

### SDK Protocol

`ZDTCanable` in `canable_sdk/driver.py` wraps pyusb enumeration and ElmueSoft control messages. `CANFrame` in `canable_sdk/frame.py` serializes both ElmueSoft variable-length packets and legacy-compatible frame representations.

- Set FD mode before `start()`.
- Query firmware FD timing capabilities before selecting data-phase timing.
- Preserve TX payload validation and DLC padding in `CANFrame.tx_payload()` rather than padding or validating ad hoc at call sites.
- USB pipe, STALL, timeout, recovery, and echo behavior belong in the SDK/worker; do not duplicate it in plugins.

### Main Window and Plugins

`MainWindow` builds the native `QMainWindow`, center tabs, send/filter docks, settings, and worker lifecycle. `PluginHost` discovers plugin packages and owns activation/deactivation.

A plugin package lives in `plugins/<name>/` and must contain `__init__.py` and `plugin.py`. `plugin.py` must export `create_plugin() -> Plugin`. The implementation contract and lifecycle are documented in `plugins/PLUGIN_DEV_GUIDE.md`.

Required plugin hooks: `name`, `display_title()`, and `build_widget(ctx)`. Common hooks include `init`, `activate/deactivate`, `on_connect/on_disconnect`, `on_frames`, `refresh_language`, `refresh_theme`, and `confirm_close`.

Only active plugins receive frame and connection callbacks. Tabs are reversible: closing one should stop timers and release widget resources.

## Repository Conventions

### Internationalization

Use `_("Area.Key")` for user-visible GUI text. Core keys are registered in `cangui/i18n.py`; plugin keys should be registered from `Plugin.init()` through `PluginContext.register_i18n()`.

When adding core UI text:

1. Add the key to `_TR`.
2. Use `_()` when constructing widgets.
3. Refresh dynamic widget text in `refresh_language()` and connect to `language_changed` where appropriate.

For plugins, use plugin-prefixed keys and implement `refresh_language()` so language changes do not require reopening the tab.

### Theme and Styling

The application has an active light/dark theme implemented in `cangui/style.py`. Use `apply_style()`, the palette constants, and `set_text_color()` or existing property selectors rather than introducing fixed inline color strings.

Plugins that provide custom drawing or widgets should implement `refresh_theme()` and update cached brushes/pens and SVG/icon colors. Changing a property-driven QSS state requires `style().unpolish(widget)` followed by `style().polish(widget)`.

Do not restore or reintroduce a custom frameless window/title bar; `cangui/title_bar.py` is legacy compatibility code.

### Settings

Core settings use `MainWindow._get()`/`MainWindow._set()` and are debounced for 2 seconds into `settings.json`. Plugin settings use `PluginContext.get_setting()`/`set_setting()` and are automatically namespaced under `plugin.<plugin_name>.<field>`.

Restore settings through UI-only paths and block command-producing signals during restoration. Restoration must not start CAN transmission, motion, timers, or device writes; those require a later explicit user action.

### Logging

Logging is configured before GUI modules are imported in `cangui/__main__.py`. The terminal receives INFO and the timestamped file in `logs/` receives DEBUG.

Use module loggers such as `logging.getLogger("cangui.worker")` or `logging.getLogger("canable_sdk.driver")`. Log connection transitions, configuration changes, start/stop operations, and recoverable errors. Do not log every RX/TX frame or raw USB payload.

### CAN Frame Handling

Classic CAN IDs are 11-bit; extended IDs are 29-bit. Preserve `CANFrame.extended`, `fd`, `brs`, `esi`, `rtr`, and `is_tx` semantics. CAN FD frames may carry 64 bytes and use DLC-aligned wire padding.

When changing protocol code, update or add `unittest` vectors that exercise wire bytes and protocol result parsing. Hardware-dependent behavior should be represented with fake devices/endpoints in tests where possible.

### Adding a Plugin

New plugins are discovered automatically, but a packaged plugin must also be represented in `CANable2.5.spec`:

- Add dynamic submodules to `hiddenimports`.
- Add binary assets or protocol documents to `datas` or `Tree(...)` when required.
- Keep plugin data and protocol parsing separable from Qt widgets where practical.
- Add focused `unittest` coverage under `tests/`.
