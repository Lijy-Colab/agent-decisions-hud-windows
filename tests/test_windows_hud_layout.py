from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


@unittest.skipUnless(sys.platform == "win32", "Windows desktop layout test")
class WindowsLayoutTests(unittest.TestCase):
    def test_controls_fit_windows_font_scaling(self):
        import ctypes
        import windows_hud

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        with tempfile.TemporaryDirectory() as data_dir, \
             mock.patch.object(windows_hud.collector, "DATA_DIR", data_dir), \
             mock.patch.object(windows_hud, "TrayIcon"), \
             mock.patch.object(windows_hud.HUD, "ensure_server"), \
             mock.patch.object(windows_hud.HUD, "startup_enabled", return_value=False):
            instance = mock.Mock()
            instance.stop_requested.return_value = False
            hud = windows_hud.HUD(19877, instance)
            try:
                hud.root.tk.call("tk", "scaling", 2.5)
                hud.set_position()
                hud.root.update()
                self.assertTrue(hud.refresh_button.winfo_ismapped())
                bottom = (
                    hud.refresh_button.winfo_rooty() - hud.root.winfo_rooty()
                    + hud.refresh_button.winfo_height()
                )
                self.assertLessEqual(bottom, hud.root.winfo_height())
                self.assertGreaterEqual(hud.root.winfo_width(), hud.root.winfo_reqwidth())
                self.assertGreaterEqual(hud.root.winfo_height(), hud.root.winfo_reqheight())
            finally:
                hud.close()


if __name__ == "__main__":
    unittest.main()
