"""Windows desktop HUD for the local Agent Decisions dashboard."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import date, timedelta
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont, messagebox
import urllib.error
import urllib.request
import webbrowser

import collector
import server


VERSION = "1.1.0-windows"
APP_TITLE = "Agent Decisions HUD"
BG = "#111820"
CARD = "#18222e"
FG = "#edf2f8"
MUTED = "#9aaec4"
COLORS = ("#1A73E8", "#8AB4F8", "#DADCE0")
AUTO_COLOR = "#71d5b5"
LOG = logging.getLogger("agent_decisions_hud")


def configure_logging():
    data_dir = Path(collector.DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        data_dir / "hud.log", maxBytes=256_000, backupCount=1, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.setLevel(logging.INFO)
    LOG.addHandler(handler)


def read_json(url, *, refresh=False):
    request = urllib.request.Request(url, method="POST" if refresh else "GET")
    # The service is loopback-only. Ignore system proxies for these requests.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=60 if refresh else 5) as response:
        return json.load(response)


class WindowsInstance:
    """Keep one HUD per port and provide a graceful installer stop signal."""

    def __init__(self, port):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateEventW.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.mutex = self.kernel.CreateMutexW(None, False, f"Local\\AgentDecisionsHUD-{port}")
        if not self.mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        self.already_running = ctypes.get_last_error() == 183
        self.stop_event = None
        if not self.already_running:
            self.stop_event = self.kernel.CreateEventW(
                None, True, False, f"Local\\AgentDecisionsHUD-stop-{port}"
            )
            if not self.stop_event:
                self.close()
                raise ctypes.WinError(ctypes.get_last_error())

    def stop_requested(self):
        return self.stop_event and self.kernel.WaitForSingleObject(self.stop_event, 0) == 0

    def close(self):
        for handle in (self.stop_event, self.mutex):
            if handle:
                self.kernel.CloseHandle(handle)
        self.stop_event = self.mutex = None


def signal_quit(port):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenEventW(0x0002, False, f"Local\\AgentDecisionsHUD-stop-{port}")
    if handle:
        try:
            kernel.SetEvent(handle)
        finally:
            kernel.CloseHandle(handle)


class TrayIcon:
    """A notification-area icon attached to Tk's native window."""

    class NotificationData(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]

    def __init__(self, root, events):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.events = events
        self.original_proc = None
        self.hwnd = None
        self.data = None
        self.active = False
        self.callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )
        self.user32.GetParent.argtypes = [wintypes.HWND]
        self.user32.GetParent.restype = wintypes.HWND
        self.user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        self.user32.LoadIconW.restype = wintypes.HICON
        self.user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        self.user32.RegisterWindowMessageW.restype = wintypes.UINT
        self.shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(self.NotificationData)]
        self.shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        self.set_proc = getattr(self.user32, "SetWindowLongPtrW", self.user32.SetWindowLongW)
        self.set_proc.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        self.set_proc.restype = ctypes.c_ssize_t
        self.user32.CallWindowProcW.argtypes = [
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        self.user32.CallWindowProcW.restype = ctypes.c_ssize_t
        self.taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")
        root.update_idletasks()
        self.hwnd = self.user32.GetParent(root.winfo_id()) or root.winfo_id()
        self.callback = self.callback_type(self.window_proc)
        self.original_proc = self.set_proc(self.hwnd, -4, ctypes.cast(self.callback, ctypes.c_void_p).value)
        if not self.original_proc:
            raise ctypes.WinError(ctypes.get_last_error())
        self.data = self.NotificationData()
        self.data.cbSize = ctypes.sizeof(self.data)
        self.data.hWnd = self.hwnd
        self.data.uID = 1
        self.data.uFlags = 0x01 | 0x02 | 0x04
        self.data.uCallbackMessage = 0x8001
        self.data.hIcon = self.user32.LoadIconW(None, ctypes.c_void_p(32512))
        self.data.szTip = APP_TITLE
        self.active = bool(self.shell32.Shell_NotifyIconW(0, ctypes.byref(self.data)))
        if not self.active:
            self.close()
            raise OSError("Windows notification area rejected the HUD icon")

    def window_proc(self, hwnd, message, wparam, lparam):
        if message == 0x8001:
            if lparam in (0x0202, 0x0203):
                self.events.put(("show", None))
            elif lparam == 0x0205:
                self.events.put(("tray_menu", None))
            return 0
        if message == self.taskbar_created:
            self.events.put(("restore_tray", None))
        return self.user32.CallWindowProcW(self.original_proc, hwnd, message, wparam, lparam)

    def update(self, count):
        self.data.szTip = f"{APP_TITLE} — {count:,} decisions today"[:127]
        self.shell32.Shell_NotifyIconW(1, ctypes.byref(self.data))

    def restore(self):
        self.active = bool(self.shell32.Shell_NotifyIconW(0, ctypes.byref(self.data)))

    def close(self):
        if self.active and self.data:
            self.shell32.Shell_NotifyIconW(2, ctypes.byref(self.data))
        self.active = False
        if self.original_proc and self.hwnd:
            self.set_proc(self.hwnd, -4, self.original_proc)
            self.original_proc = None


class HUD:
    def __init__(self, port, instance, *, smoke_test=False):
        self.port = port
        self.instance = instance
        self.base_url = f"http://127.0.0.1:{port}"
        self.httpd = None
        self.events = queue.Queue()
        self.closed = False
        self.busy = False
        self.tray = None
        self.last_stats = None
        self.chart_mode = "human"
        self.event_timer = None
        self.refresh_timer = None
        self.smoke_timer = None
        self.settings_path = Path(collector.DATA_DIR) / "hud-settings.json"
        self.settings = self.load_settings()
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.report_callback_exception = self.callback_error
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        saved_pin = self.settings.get("always_on_top", True)
        self.pinned = tk.BooleanVar(value=saved_pin if isinstance(saved_pin, bool) else True)
        self.autostart = tk.BooleanVar(value=self.startup_enabled())
        self.root.attributes("-topmost", self.pinned.get())
        self.build_ui()
        self.set_position()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Button-3>", self.popup_menu)
        try:
            self.tray = TrayIcon(self.root, self.events)
        except (OSError, AttributeError):
            LOG.exception("Could not create system tray icon")
            self.hide_button.configure(state=tk.DISABLED)
        self.event_timer = self.root.after(100, self.process_events)
        self.refresh_timer = self.root.after(30_000, self.periodic_refresh)
        self.ensure_server()
        if smoke_test:
            self.smoke_timer = self.root.after(5_000, self.close)

    def callback_error(self, exc_type, exc_value, traceback):
        LOG.error("HUD callback failed", exc_info=(exc_type, exc_value, traceback))
        self.status.configure(text="See hud.log for details", fg="#f3b07b")

    def load_settings(self):
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_settings(self):
        settings = {
            "always_on_top": bool(self.pinned.get()),
            "x": self.root.winfo_x(), "y": self.root.winfo_y(),
        }
        try:
            temporary = self.settings_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(settings), encoding="utf-8")
            os.replace(temporary, self.settings_path)
        except OSError:
            LOG.exception("Could not save HUD position")

    def set_position(self):
        self.root.update_idletasks()
        rect = wintypes.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            rect.right = self.root.winfo_screenwidth()
            rect.bottom = self.root.winfo_screenheight()
        # Tk's point-sized fonts follow Windows DPI. Let the requested layout
        # grow with those fonts so the footer stays reachable at higher scales.
        width = min(rect.right - rect.left, max(390, self.root.winfo_reqwidth()))
        height = min(rect.bottom - rect.top, max(334, self.root.winfo_reqheight()))
        x = self.settings.get("x", rect.right - width - 24)
        y = self.settings.get("y", rect.top + 32)
        if not isinstance(x, int) or not isinstance(y, int):
            x, y = rect.right - width - 24, rect.top + 32
        x = max(rect.left, min(x, rect.right - width))
        y = max(rect.top, min(y, rect.bottom - height))
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def button(self, parent, text, command, *, color=FG):
        return tk.Button(
            parent, text=text, command=command, bg=BG, fg=color,
            activebackground=CARD, activeforeground=FG, relief="flat", bd=0,
            highlightthickness=0, cursor="hand2", font=("Segoe UI", 10), padx=7, pady=4,
        )

    def build_ui(self):
        frame = tk.Frame(self.root, bg=BG, highlightbackground="#334454", highlightthickness=1)
        frame.pack(fill="both", expand=True)
        header = tk.Frame(frame, bg=BG)
        header.pack(fill="x", padx=16, pady=(10, 0))
        title = tk.Label(header, text="AGENT DECISIONS", bg=BG, fg=MUTED,
                         font=("Segoe UI", 9, "bold"), anchor="w")
        title.pack(side="left", fill="x", expand=True)
        for widget in (header, title):
            widget.bind("<ButtonPress-1>", self.start_drag)
            widget.bind("<B1-Motion>", self.drag)
            widget.bind("<ButtonRelease-1>", lambda event: self.save_settings())
        self.pin_button = self.button(header, "●" if self.pinned.get() else "○", self.toggle_pin, color="#8AB4F8")
        self.pin_button.pack(side="left")
        self.hide_button = self.button(header, "−", self.hide)
        self.hide_button.pack(side="left")
        self.button(header, "×", self.close).pack(side="left")

        summary = tk.Frame(frame, bg=BG)
        summary.pack(fill="x", padx=20, pady=(1, 0))
        summary.columnconfigure((0, 1), weight=1)
        human_summary = tk.Frame(summary, bg=BG)
        human_summary.grid(row=0, column=0, sticky="ew")
        auto_summary = tk.Frame(summary, bg=BG)
        auto_summary.grid(row=0, column=1, sticky="ew", padx=(16, 0))
        tk.Label(human_summary, text="Human decisions · all agents today", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(5, 0))
        self.count = tk.Label(human_summary, text="—", font=("Segoe UI", 32, "bold"), bg=BG, fg=FG, anchor="w")
        self.count.pack(fill="x")
        tk.Label(auto_summary, text="Auto actions · Codex today", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8), anchor="w").pack(fill="x", pady=(5, 0))
        self.auto_count = tk.Label(auto_summary, text="—", font=("Segoe UI", 32, "bold"), bg=BG,
                                   fg=AUTO_COLOR, anchor="w")
        self.auto_count.pack(fill="x")
        self.auto_details = tk.Label(frame, text="Codex auto metrics unavailable", bg=BG, fg=MUTED,
                                     font=("Segoe UI", 8), anchor="w")
        self.auto_details.pack(fill="x", padx=20, pady=(0, 4))

        chart_controls = tk.Frame(frame, bg=BG)
        chart_controls.pack(fill="x", padx=14)
        self.chart_buttons = {}
        for mode, label in (("human", "Human"), ("auto", "Auto")):
            button = self.button(chart_controls, label, lambda value=mode: self.set_chart_mode(value))
            button.pack(side="left")
            self.chart_buttons[mode] = button
        self.chart_buttons["human"].configure(fg=COLORS[1])
        tk.Label(chart_controls, text="Last 14 days", bg=BG, fg=MUTED,
                 font=("Segoe UI", 8)).pack(side="right", padx=6)

        self.chart_font = tkfont.Font(root=self.root, family="Segoe UI", size=8)
        chart_height = 76 + self.chart_font.metrics("linespace")
        self.chart = tk.Canvas(frame, bg=BG, height=chart_height, highlightthickness=0)
        self.chart.pack(fill="x", padx=20, pady=(2, 0))
        legend = tk.Frame(frame, bg=BG)
        legend.pack(fill="x", padx=20, pady=(2, 8))
        self.human_legend = tk.Frame(legend, bg=BG)
        self.human_legend.pack(fill="x")
        for color, label in zip(COLORS, ("Independent", "Against", "Agreed")):
            tk.Label(self.human_legend, text="●", font=("Segoe UI", 9), bg=BG, fg=color).pack(side="left")
            tk.Label(self.human_legend, text=label, font=("Segoe UI", 8), bg=BG, fg=MUTED).pack(side="left", padx=(2, 12))
        self.auto_legend = tk.Frame(legend, bg=BG)
        tk.Label(self.auto_legend, text="●", font=("Segoe UI", 9), bg=BG, fg=AUTO_COLOR).pack(side="left")
        tk.Label(self.auto_legend, text="Codex actions", font=("Segoe UI", 8), bg=BG,
                 fg=MUTED).pack(side="left", padx=(2, 0))

        agents_frame = tk.Frame(frame, bg=CARD)
        agents_frame.pack(fill="x", padx=16)
        self.agent_counts = {}
        for index, name in enumerate(server.AGENTS):
            row, col = divmod(index, 2)
            label = tk.Label(agents_frame, text=f"{name}  —", anchor="w", bg=CARD, fg=FG,
                             font=("Segoe UI", 9), padx=10, pady=7)
            label.grid(row=row, column=col, sticky="ew")
            self.agent_counts[name] = label
        agents_frame.columnconfigure((0, 1), weight=1)

        footer = tk.Frame(frame, bg=BG)
        footer.pack(fill="x", padx=15, pady=(6, 0))
        self.status = tk.Label(footer, text="Reading local history…", bg=BG, fg=MUTED,
                               font=("Segoe UI", 8), anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.refresh_button = self.button(footer, "↻", lambda: self.fetch_stats(refresh=True), color=MUTED)
        self.refresh_button.pack(side="left")
        self.button(footer, "Dashboard ↗", self.open_dashboard, color="#8AB4F8").pack(side="left")

        self.menu = tk.Menu(self.root, tearoff=False)
        self.menu.add_command(label="Show HUD", command=self.show)
        self.menu.add_command(label="Hide to tray", command=self.hide)
        self.menu.add_command(label="Open dashboard", command=self.open_dashboard)
        self.menu.add_command(label="Refresh history", command=lambda: self.fetch_stats(refresh=True))
        self.menu.add_separator()
        self.menu.add_checkbutton(label="Always on top", variable=self.pinned, command=self.apply_pin)
        self.menu.add_checkbutton(label="Start with Windows", variable=self.autostart, command=self.toggle_startup)
        self.menu.add_separator()
        self.menu.add_command(label="Quit", command=self.close)

    def start_drag(self, event):
        self.drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def drag(self, event):
        x, y = self.drag_offset
        self.root.geometry(f"+{event.x_root - x}+{event.y_root - y}")

    def toggle_pin(self):
        self.pinned.set(not self.pinned.get())
        self.apply_pin()

    def apply_pin(self):
        self.root.attributes("-topmost", self.pinned.get())
        self.pin_button.configure(text="●" if self.pinned.get() else "○")
        self.save_settings()

    def popup_menu(self, event=None):
        x = event.x_root if event else self.root.winfo_pointerx()
        y = event.y_root if event else self.root.winfo_pointery()
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    def show(self):
        self.root.deiconify()
        self.root.lift()

    def hide(self):
        if self.tray and self.tray.active:
            self.save_settings()
            self.root.withdraw()

    def open_dashboard(self):
        webbrowser.open(self.base_url)

    def startup_enabled(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                winreg.QueryValueEx(key, "AgentDecisionsHUD")
            return True
        except OSError:
            return False

    def toggle_startup(self):
        import winreg
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                if self.autostart.get():
                    pythonw = Path(sys.executable).with_name("pythonw.exe")
                    command = subprocess.list2cmdline([
                        str(pythonw if pythonw.exists() else Path(sys.executable)),
                        str(Path(__file__).resolve()), "--port", str(self.port),
                    ])
                    winreg.SetValueEx(key, "AgentDecisionsHUD", 0, winreg.REG_SZ, command)
                else:
                    try:
                        winreg.DeleteValue(key, "AgentDecisionsHUD")
                    except FileNotFoundError:
                        pass
        except OSError as error:
            self.autostart.set(self.startup_enabled())
            messagebox.showerror(APP_TITLE, f"Could not update startup setting.\n{error}", parent=self.root)

    def ensure_server(self):
        try:
            self.httpd = server.start_server(self.port)
        except OSError:
            try:
                health = read_json(self.base_url + "/health")
                if health.get("app") != "agent-decisions-hud":
                    raise OSError("Port is in use by a different application")
            except (OSError, ValueError) as error:
                LOG.exception("Could not start local dashboard server")
                messagebox.showerror(APP_TITLE, f"Cannot use port {self.port}.\n{error}", parent=self.root)
                self.root.after(0, self.close)
                return
        if self.httpd:
            threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.fetch_stats()

    def fetch_stats(self, *, refresh=False):
        if self.busy or self.closed:
            return
        self.busy = True
        self.refresh_button.configure(state=tk.DISABLED)
        if refresh:
            self.status.configure(text="Refreshing local history…", fg=MUTED)

        def fetch():
            try:
                stats = read_json(self.base_url + ("/api/refresh" if refresh else "/api/stats"), refresh=refresh)
                self.events.put(("stats", stats))
            except (OSError, ValueError):
                LOG.exception("Could not read dashboard statistics")
                self.events.put(("error", None))

        threading.Thread(target=fetch, daemon=True).start()

    def periodic_refresh(self):
        self.fetch_stats()
        self.refresh_timer = self.root.after(30_000, self.periodic_refresh)

    def render_stats(self, stats):
        self.last_stats = stats
        summary = stats["today_summary"]
        count = int(summary["eff"])
        self.count.configure(text=f"{count:,}")
        autonomy = stats.get("autonomy") or {}
        if autonomy.get("available"):
            auto = autonomy.get("today_summary") or {}
            actions = int(auto.get("actions", 0))
            inputs = int(auto.get("human_inputs", 0))
            ratio = f"{float(auto.get('actions_per_input') or actions / inputs):.1f}" if inputs else "—"
            self.auto_count.configure(text=f"{actions:,}")
            self.auto_details.configure(text=(
                f"Codex · {inputs:,} inputs"
                f" · {int(auto.get('runs', 0)):,} runs"
                f" · {ratio} actions/input"
            ))
        else:
            self.auto_count.configure(text="—")
            self.auto_details.configure(text="Codex auto metrics unavailable")
        for name, label in self.agent_counts.items():
            label.configure(text=f"{name}   {summary['by_agent'].get(name, 0):,}")
        self.draw_chart(stats)
        self.status.configure(text="Local history · updated " + stats["updated_at"][11:16], fg=MUTED)
        if self.tray:
            self.tray.update(count)

    def set_chart_mode(self, mode):
        if mode not in ("human", "auto"):
            return
        self.chart_mode = mode
        for value, button in self.chart_buttons.items():
            button.configure(fg=COLORS[1] if value == mode else MUTED)
        self.human_legend.pack_forget()
        self.auto_legend.pack_forget()
        legend = self.auto_legend if mode == "auto" else self.human_legend
        legend.pack(fill="x")
        if self.last_stats is not None:
            self.draw_chart(self.last_stats)

    def draw_chart(self, stats):
        self.chart.delete("all")
        today = date.fromisoformat(stats["today"])
        days = [(today - timedelta(days=13 - i)).isoformat() for i in range(14)]
        self.chart.update_idletasks()
        width = max(300, self.chart.winfo_width())
        autonomy = stats.get("autonomy") or {}
        if self.chart_mode == "auto" and not autonomy.get("available"):
            self.chart.create_text(width / 2, 36, text="Auto metrics unavailable", fill=MUTED,
                                   font=self.chart_font)
            return
        values = []
        for day in days:
            if self.chart_mode == "auto":
                values.append([int(autonomy.get("daily", {}).get(day, {}).get("actions", 0))])
            else:
                counts = stats.get("daily", {}).get(day, {}).values()
                values.append([sum(int(row[index]) for row in counts) for index in range(3)])
        maximum = max(1, max(sum(row) for row in values))
        colors = (AUTO_COLOR,) if self.chart_mode == "auto" else COLORS
        step = width / 14
        for index, row in enumerate(values):
            x = index * step + 2
            bottom = 64
            for value, color in zip(row, colors):
                height = value / maximum * 52
                if height:
                    self.chart.create_rectangle(x, bottom - height, x + step - 6, bottom, fill=color, outline="")
                    bottom -= height
            if sum(row) == 0:
                self.chart.create_rectangle(x, 62, x + step - 6, 64, fill="#2b3a4a", outline="")
        for x, anchor, label in (
            (0, "nw", days[0][5:]),
            (6.5 * step, "n", days[6][5:]),
            (width, "ne", "Today"),
        ):
            self.chart.create_text(x, 72, anchor=anchor, text=label, fill=MUTED, font=self.chart_font)

    def process_events(self):
        if self.instance.stop_requested():
            self.close()
            return
        try:
            while True:
                action, payload = self.events.get_nowait()
                if action in ("stats", "error"):
                    self.busy = False
                    self.refresh_button.configure(state=tk.NORMAL)
                if action == "stats":
                    self.render_stats(payload)
                elif action == "error":
                    self.status.configure(text="History unavailable · retry ↻", fg="#f3b07b")
                elif action == "show":
                    self.show()
                elif action == "tray_menu":
                    self.popup_menu()
                elif action == "restore_tray" and self.tray:
                    self.tray.restore()
        except queue.Empty:
            pass
        if not self.closed:
            self.event_timer = self.root.after(150, self.process_events)

    def close(self):
        if self.closed:
            return
        self.closed = True
        for timer in (self.event_timer, self.refresh_timer, self.smoke_timer):
            if timer is not None:
                self.root.after_cancel(timer)
        self.save_settings()
        if self.tray:
            self.tray.close()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.root.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_TITLE + " for Windows")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AGENT_HUD_PORT", "8790")))
    parser.add_argument("--smoke-test", action="store_true", help="Open the HUD and exit after five seconds")
    parser.add_argument("--quit", action="store_true", help="Gracefully stop the HUD on this port")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("The floating HUD requires Windows. Run server.py for the web dashboard.")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    if args.quit:
        signal_quit(args.port)
        return 0
    instance = None
    try:
        configure_logging()
        instance = WindowsInstance(args.port)
        if instance.already_running:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
            user32.FindWindowW.restype = wintypes.HWND
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            hwnd = user32.FindWindowW(None, APP_TITLE)
            if hwnd:
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
            return 0
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (OSError, AttributeError):
            ctypes.windll.user32.SetProcessDPIAware()
        hud = HUD(args.port, instance, smoke_test=args.smoke_test)
        try:
            hud.root.mainloop()
        finally:
            hud.close()
        return 0
    except Exception:
        LOG.exception("Could not start Windows HUD")
        ctypes.windll.user32.MessageBoxW(None, "Could not start Agent Decisions HUD. See hud.log in the app's data folder.", APP_TITLE, 0x10)
        return 1
    finally:
        if instance:
            instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
