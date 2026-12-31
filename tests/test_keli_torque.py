"""Display units and plugin titles for the torque sensor panels."""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from canable_sdk import CANFrame
from cangui.i18n import get_language, set_language
from plugins.keli_torque import protocol as KeliProtocol
from plugins.keli_torque.plugin import create_plugin as create_keli_plugin
from plugins.torque_sensor.plugin import create_plugin as create_torque_plugin


class FakeContext:
    def __init__(self):
        self.settings = {}

    def register_i18n(self, key, zh, en):
        from cangui.i18n import _TR
        _TR[key] = {'zh': zh, 'en': en}

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def is_connected(self):
        return False


class TorquePluginDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.previous_language = get_language()
        set_language('zh')

    def tearDown(self):
        set_language(self.previous_language)

    def test_plugin_titles_use_sensor_names(self):
        ctx = FakeContext()
        keli = create_keli_plugin()
        torque = create_torque_plugin()
        keli.init(ctx)
        torque.init(ctx)

        self.assertEqual(keli.display_title(), '柯力扭矩传感器')
        self.assertEqual(torque.display_title(), '鑫精诚扭矩传感器')

    def test_keli_values_and_scope_show_torque_unit(self):
        ctx = FakeContext()
        plugin = create_keli_plugin()
        plugin.init(ctx)
        panel = plugin.build_widget(ctx)
        try:
            panel._handle(
                KeliProtocol.Parsed(KeliProtocol.K_FORCE, value=1.25),
                CANFrame(0x522, bytes.fromhex('44 02 3F A0 00 00')),
            )

            self.assertEqual(panel._big_unit.text(), 'N.m')
            self.assertEqual(panel._big_value.text(), '+1.250')
            self.assertEqual(panel._fields['raw'].text(), '+1.250')
            self.assertEqual(panel._scope._unit, 'N.m')
        finally:
            panel._scope.stop()
            plugin.teardown_widget(panel)
