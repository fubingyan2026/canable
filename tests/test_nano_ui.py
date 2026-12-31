"""Smoke tests for the standalone Nano desktop UI (PySide6)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from nano.main_window import NanoWindow
    from nano.pages.shop import PLANS, compute_pricing
except ImportError:  # pragma: no cover - PySide6 optional
    QApplication = None


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class NanoUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.win = NanoWindow()
        self.win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.win.show()
        QTest.qWait(30)

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        QTest.qWait(10)

    def test_shell_dimensions_and_navigation(self):
        self.assertEqual(self.win.size().width(), 1000)
        self.assertEqual(self.win.size().height(), 640)
        self.assertEqual(self.win.sidebar.width(), 230)
        self.assertEqual(self.win.stack.count(), 3)

        self.win.sidebar.nav_buttons[1].click()
        self.assertEqual(self.win.stack.currentIndex(), 1)
        self.win.sidebar.nav_buttons[2].click()
        self.assertEqual(self.win.stack.currentIndex(), 2)
        self.win.sidebar.nav_buttons[0].click()
        self.assertEqual(self.win.stack.currentIndex(), 0)

    def test_home_connect_switch(self):
        home = self.win.home_page
        self.assertFalse(home.switch.isChecked())
        self.assertIn("未连接", home.status_pill._text)

        home.switch.click()
        QTest.qWait(40)
        self.assertTrue(home.switch.isChecked())
        self.assertIn("已连接", home.status_pill._text)
        self.assertEqual(home.hero_title.text(), "连接已开启")
        self.assertTrue(home._stats_timer.isActive())
        self.assertNotEqual(home.card_down._value.text(), "0.0")

        home.switch.click()
        QTest.qWait(40)
        self.assertFalse(home.switch.isChecked())
        self.assertEqual(home.card_down._value.text(), "0.0")
        self.assertEqual(home.card_ping._value.text(), "--")
        self.assertFalse(home._stats_timer.isActive())

    def test_shop_pricing_selection_and_cta(self):
        shop = self.win.shop_page
        # default: 专业版 Pro + 年付
        self.assertTrue(shop.cards[2].isChecked())
        self.assertEqual(shop.cards[2]._price_main, "20.3")
        self.assertIn("244", shop.cards[2]._price_note)
        self.assertEqual(shop.detail.header.price_lbl.text(), "¥244")

        # switch to monthly
        shop.segment._buttons["month"].click()
        QTest.qWait(20)
        self.assertEqual(shop.cards[2]._price_main, "29")
        self.assertIn("按月计费", shop.cards[2]._price_note)

        # select 轻量版 Lite
        shop.cards[0].click()
        QTest.qWait(20)
        self.assertIn("轻量版", shop.detail.header.title_lbl.text())
        self.assertEqual(shop.detail.header.price_lbl.text(), "¥9.9")

        # keyboard navigation moves selection on the 2×2 grid
        shop.cards[0].navRequested.emit(1, 0)
        QTest.qWait(20)
        self.assertTrue(shop.cards[1].isChecked())

        # CTA produces inline order feedback
        shop.detail.buy_btn.click()
        QTest.qWait(20)
        self.assertIn("订单已创建", shop.detail.feedback.text())

    def test_shop_price_math(self):
        pro = next(p for p in PLANS if p["key"] == "pro")
        year = compute_pricing(pro, "year")
        self.assertEqual(year["card_main"], "20.3")
        self.assertEqual(year["total_text"], "244")
        self.assertIn("30%", year["sub_text"])

        quarter = compute_pricing(pro, "quarter")
        self.assertEqual(quarter["total_text"], "78")
        self.assertEqual(quarter["unit"], "/季")

        month = compute_pricing(pro, "month")
        self.assertEqual(month["total_text"], "29")
        self.assertEqual(month["unit"], "/月")

    def test_settings_toggles_and_update_check(self):
        page = self.win.settings_page
        self.assertTrue(page.row_autoconnect.isChecked())
        self.assertFalse(page.row_autostart.isChecked())
        page.row_autostart.trigger()
        self.assertTrue(page.row_autostart.isChecked())

        page.row_update.clicked.emit()
        QTest.qWait(20)
        self.assertEqual(page.row_update._value_label.text(), "正在检查…")
        page._finish_check_update()
        self.assertEqual(page.row_update._value_label.text(), "已是最新")


if __name__ == "__main__":
    unittest.main()
