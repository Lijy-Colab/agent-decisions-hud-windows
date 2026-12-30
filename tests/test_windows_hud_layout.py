from contextlib import ExitStack
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@unittest.skipUnless(sys.platform == "win32", "Windows desktop layout test")
class WindowsLayoutTests(unittest.TestCase):
    def make_hud(self):
        import ctypes
        import windows_hud

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        stack = ExitStack()
        self.addCleanup(stack.close)
        data_dir = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(mock.patch.object(windows_hud.collector, "DATA_DIR", data_dir))
        stack.enter_context(mock.patch.object(windows_hud, "TrayIcon"))
        stack.enter_context(mock.patch.object(windows_hud.HUD, "ensure_server"))
        stack.enter_context(mock.patch.object(windows_hud.HUD, "startup_enabled", return_value=False))
        instance = mock.Mock()
        instance.stop_requested.return_value = False
        hud = windows_hud.HUD(19877, instance)
        self.addCleanup(hud.close)
        return hud

    def stats(self, *, include_auto=True):
        day = "2026-12-30"
        stats = {
            "today": day,
            "updated_at": day + "T12:00:00+08:00",
            "today_summary": {"eff": 4, "by_agent": {"Codex": 4}},
            "daily": {day: {"Codex": [2, 1, 1, 0]}},
        }
        if include_auto:
            stats["autonomy"] = {
                "available": True,
                "coverage": ["Codex"],
                "today_summary": {"actions": 27, "human_inputs": 3, "runs": 2, "actions_per_input": 9.0},
                "daily": {day: {"actions": 27}},
            }
        return stats

    def test_controls_fit_windows_font_scaling(self):
        hud = self.make_hud()
        hud.root.tk.call("tk", "scaling", 2.5)
        hud.render_stats(self.stats())
        hud.set_position()
        hud.root.update()
        self.assertTrue(hud.refresh_button.winfo_ismapped())
        self.assertTrue(hud.chart_buttons["auto"].winfo_ismapped())
        bottom = (
            hud.refresh_button.winfo_rooty() - hud.root.winfo_rooty()
            + hud.refresh_button.winfo_height()
        )
        self.assertLessEqual(bottom, hud.root.winfo_height())
        self.assertGreaterEqual(hud.root.winfo_width(), hud.root.winfo_reqwidth())
        self.assertGreaterEqual(hud.root.winfo_height(), hud.root.winfo_reqheight())

    def test_auto_summary_and_chart_toggle(self):
        import windows_hud

        hud = self.make_hud()
        hud.render_stats(self.stats())
        self.assertEqual(hud.count.cget("text"), "4")
        self.assertEqual(hud.auto_count.cget("text"), "27")
        self.assertIn("3 inputs", hud.auto_details.cget("text"))
        self.assertIn("2 runs", hud.auto_details.cget("text"))
        hud.set_chart_mode("auto")
        hud.root.update()
        self.assertEqual(hud.chart_mode, "auto")
        colors = [hud.chart.itemcget(item, "fill") for item in hud.chart.find_all()]
        self.assertIn(windows_hud.AUTO_COLOR, colors)
        self.assertTrue(hud.auto_legend.winfo_ismapped())
        hud.set_chart_mode("human")
        hud.root.update()
        self.assertTrue(hud.human_legend.winfo_ismapped())
        colors = [hud.chart.itemcget(item, "fill") for item in hud.chart.find_all()]
        self.assertIn(windows_hud.COLORS[0], colors)

    def test_legacy_payload_shows_unavailable_auto_metrics(self):
        hud = self.make_hud()
        hud.render_stats(self.stats(include_auto=False))
        self.assertEqual(hud.count.cget("text"), "4")
        self.assertEqual(hud.auto_count.cget("text"), "—")
        self.assertEqual(hud.auto_details.cget("text"), "Codex auto metrics unavailable")
        hud.set_chart_mode("auto")
        text = [hud.chart.itemcget(item, "text") for item in hud.chart.find_all()]
        self.assertIn("Auto metrics unavailable", text)

    def test_auto_ratio_is_unavailable_without_human_inputs(self):
        hud = self.make_hud()
        stats = self.stats()
        stats["autonomy"]["today_summary"].update(human_inputs=0, actions_per_input=None)
        hud.render_stats(stats)
        self.assertIn("— actions/input", hud.auto_details.cget("text"))


if __name__ == "__main__":
    unittest.main()
