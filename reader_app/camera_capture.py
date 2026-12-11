"""
camera_capture.py
------------------
A live camera preview window for photographing a physical document/page,
which then flows through the exact same OCR -> DSP -> database -> voice
pipeline as any uploaded file. This module only handles the camera
plumbing; once a photo is captured, the rest of the app treats it exactly
like an opened image file.

Supports two camera sources:
  - "local"  — this computer's built-in/USB webcam (device index, usually 0)
  - "phone"  — a phone running an IP-camera app (e.g. "IP Webcam" on
    Android, DroidCam, EpocCam on iOS), streamed over the network to a URL
    like http://192.168.1.23:8080/video. OpenCV's VideoCapture accepts a
    URL exactly like it accepts a local device index, so this needs no
    extra libraries — just pointing VideoCapture at a different source.

Fails gracefully (clear message, no crash) if no camera is present, a
phone URL is unreachable, or OpenCV isn't installed — important since this
feature depends on hardware/network conditions the app can't control.
"""

import datetime
import os
import threading
import time

import tkinter as tk
from tkinter import messagebox
from PIL import Image, ImageTk

from .config import Theme, CAPTURES_DIR, APP_NAME

try:
    import cv2
    _HAVE_CV2 = True
except ImportError:  # pragma: no cover
    _HAVE_CV2 = False

PREVIEW_WIDTH = 480
PREVIEW_HEIGHT = 360
FRAME_INTERVAL_MS = 33  # ~30 fps preview

# How many consecutive failed grabFrame() calls we tolerate before treating
# the camera as dead and showing an error. A handful of early failures
# right after opening is normal (driver warm-up); a long streak means the
# backend genuinely can't talk to the device (see MSMF note below).
MAX_CONSECUTIVE_READ_FAILURES = 30

# Default gap between auto-captures in "Continuous Capture" mode, in
# milliseconds. Exposed as a constructor arg (continuous_interval_ms) so
# callers can tune it per use case (e.g. slower for flipping physical
# pages, faster for scanning objects moving past the camera).
DEFAULT_CONTINUOUS_INTERVAL_MS = 2000


class CameraCaptureDialog(tk.Toplevel):
    """Shows a live camera feed with a 'Capture' button, plus a source
    picker to use either this computer's webcam or a phone's camera over
    the network. On successful capture, saves the frame as a PNG and hands
    its path to `on_capture`."""

    def __init__(self, parent, on_capture, local_camera_index: int = 0,
                 initial_source: str = "local", initial_phone_url: str = "",
                 on_connected=None, continuous_interval_ms: int = DEFAULT_CONTINUOUS_INTERVAL_MS):
        """
        initial_source: "local" or "phone" — which source to select and
            connect to as soon as the dialog opens.
        initial_phone_url: pre-fills the phone URL field (e.g. with a
            previously-remembered URL) so the user doesn't have to retype it.
        on_connected(source: str, value): called after a successful
            connection with "local"/`local_camera_index`, or "phone"/URL —
            used by the caller to remember the last-working phone URL.
        continuous_interval_ms: gap between auto-captures when the user
            enables "Continuous Capture" mode (see _toggle_continuous).
        """
        super().__init__(parent, bg=Theme.BG)
        self.on_capture = on_capture
        self.on_connected = on_connected
        self.local_camera_index = local_camera_index
        self.continuous_interval_ms = continuous_interval_ms
        self.title(f"{APP_NAME} — Camera Capture")
        self.geometry(f"{PREVIEW_WIDTH + 40}x{PREVIEW_HEIGHT + 290}")
        self.configure(bg=Theme.BG)
        self.resizable(False, False)

        self._cap = None
        self._latest_frame = None      # most recent raw BGR frame from the camera
        self._preview_photo = None     # keep a strong reference (tkinter needs this)
        self._running = False
        self._lock = threading.Lock()
        self._connect_generation = 0   # invalidates a stale/slow connect attempt
        self._consecutive_read_failures = 0

        # Continuous-capture state: when on, the dialog stays open and
        # automatically saves + forwards a frame to on_capture every
        # `continuous_interval_ms`, instead of closing after one shot.
        # Useful for feeding a steady stream of objects/pages into the
        # OCR -> DSP -> database -> voice pipeline without re-opening the
        # camera dialog for each one.
        self._continuous_mode = False
        self._continuous_after_id = None
        self._continuous_count = 0

        self._build_ui(initial_source=initial_source, initial_phone_url=initial_phone_url)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        if initial_source == "phone" and initial_phone_url.strip():
            # We already know a phone URL that worked before — connect
            # immediately instead of making the user click Connect again.
            self._connect_source(initial_phone_url.strip(), label=f"phone camera at {initial_phone_url.strip()}")
        elif initial_source == "phone":
            self._show_camera_error("Enter your phone's camera URL above, then click Connect.")
        else:
            self._connect_local()

    # -- UI --------------------------------------------------------------
    def _build_ui(self, initial_source: str = "local", initial_phone_url: str = ""):
        source_frame = tk.Frame(self, bg=Theme.BG)
        source_frame.pack(fill="x", padx=16, pady=(16, 8))

        self.source_var = tk.StringVar(value=initial_source)
        tk.Radiobutton(
            source_frame, text="This computer's webcam", value="local",
            variable=self.source_var, command=self._on_source_change,
            bg=Theme.BG, fg=Theme.TEXT_PRIMARY, selectcolor=Theme.PANEL,
            activebackground=Theme.BG, font=Theme.STATUS, highlightthickness=0
        ).pack(anchor="w")
        tk.Radiobutton(
            source_frame, text="Phone camera (network URL)", value="phone",
            variable=self.source_var, command=self._on_source_change,
            bg=Theme.BG, fg=Theme.TEXT_PRIMARY, selectcolor=Theme.PANEL,
            activebackground=Theme.BG, font=Theme.STATUS, highlightthickness=0
        ).pack(anchor="w")

        url_row = tk.Frame(self, bg=Theme.BG)
        url_row.pack(fill="x", padx=16, pady=(0, 8))
        default_url = initial_phone_url.strip() or "http://192.168.1.100:8080/video"
        self.url_var = tk.StringVar(value=default_url)
        is_phone = initial_source == "phone"
        self.url_entry = tk.Entry(
            url_row, textvariable=self.url_var, font=Theme.STATUS,
            bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY, insertbackground=Theme.TEXT_PRIMARY,
            relief="flat", state="normal" if is_phone else "disabled"
        )
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))
        self.connect_btn = tk.Button(
            url_row, text="Connect", command=self._on_connect_phone_clicked,
            font=Theme.STATUS, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
            relief="flat", padx=10, state="normal" if is_phone else "disabled"
        )
        self.connect_btn.pack(side="left")

        tk.Label(
            self,
            text="Phone setup: install an IP-camera app (e.g. 'IP Webcam' on Android, or "
                 "'DroidCam'), start it, and enter the video URL it shows (both devices must be "
                 "on the same WiFi network) — e.g. http://192.168.1.23:8080/video",
            font=Theme.STATUS, fg=Theme.TEXT_SECONDARY, bg=Theme.BG,
            wraplength=PREVIEW_WIDTH, justify="left"
        ).pack(padx=16, pady=(0, 10))

        self.preview_label = tk.Label(
            self, bg=Theme.TEXT_AREA_BG, text="Starting camera...",
            fg=Theme.TEXT_SECONDARY, font=Theme.STATUS,
            width=PREVIEW_WIDTH, height=PREVIEW_HEIGHT
        )
        self.preview_label.pack(padx=16, pady=(0, 8))

        btn_row = tk.Frame(self, bg=Theme.BG)
        btn_row.pack(pady=(0, 8))
        self.capture_btn = tk.Button(
            btn_row, text="📸 Capture Photo", command=self._capture,
            font=Theme.BUTTON, bg=Theme.ACCENT, fg=Theme.ACCENT_TEXT,
            relief="flat", padx=16, pady=10, state="disabled"
        )
        self.capture_btn.pack(side="left", padx=6)
        self.continuous_btn = tk.Button(
            btn_row, text="🔄 Start Continuous Capture", command=self._toggle_continuous,
            font=Theme.BUTTON, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
            relief="flat", padx=16, pady=10, state="disabled"
        )
        self.continuous_btn.pack(side="left", padx=6)
        tk.Button(
            btn_row, text="Cancel", command=self._on_close,
            font=Theme.BUTTON, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
            relief="flat", padx=16, pady=10
        ).pack(side="left", padx=6)

        self.continuous_status_label = tk.Label(
            self, text="", font=Theme.STATUS, fg=Theme.TEXT_SECONDARY, bg=Theme.BG
        )
        self.continuous_status_label.pack(pady=(0, 16))

    def _on_source_change(self):
        self._stop_continuous()
        if self.source_var.get() == "phone":
            self.url_entry.configure(state="normal")
            self.connect_btn.configure(state="normal")
            self._release_camera()
            self._show_camera_error("Enter your phone's camera URL above, then click Connect.")
        else:
            self.url_entry.configure(state="disabled")
            self.connect_btn.configure(state="disabled")
            self._connect_local()

    def _on_connect_phone_clicked(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning(APP_NAME, "Please enter your phone camera's URL first.")
            return
        self._connect_source(url, label=f"phone camera at {url}")

    # -- camera lifecycle --------------------------------------------------
    def _connect_local(self):
        self._connect_source(self.local_camera_index, label="local webcam")

    def _open_capture(self, source):
        """Open a cv2.VideoCapture for `source`, picking a backend that
        actually delivers frames.

        On Windows, OpenCV's default backend for local device indices is
        MSMF (Media Foundation). MSMF has a well-known failure mode with
        many webcams: cap.isOpened() returns True immediately, but every
        subsequent cap.read()/grabFrame() call fails with
        "can't grab frame. Error: -2147467263" (E_UNEXPECTED-ish HRESULT).
        This usually means MSMF successfully negotiated a device handle
        but can't actually start the stream — often because another app
        (Teams/Zoom/Camera app/browser) has a lock on the camera, or
        because the device's MSMF driver path is flaky.

        The fix is to force the older DirectShow (CAP_DSHOW) backend for
        local devices, which is far more reliable in practice. We still
        fall back to the default backend if DSHOW can't open the device
        at all (e.g. non-Windows or a camera that only exposes MSMF).
        """
        if isinstance(source, int) and os.name == "nt":
            cap = cv2.VideoCapture(source, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(source)  # fall back to default backend
            return cap
        return cv2.VideoCapture(source)

    def _connect_source(self, source, label: str):
        if not _HAVE_CV2:
            self._show_camera_error(
                "OpenCV (opencv-python-headless) isn't installed.\n"
                "Run: pip install opencv-python-headless"
            )
            return

        self._release_camera()
        self.capture_btn.configure(state="disabled")
        self._show_camera_error(f"Connecting to {label}...")

        with self._lock:
            self._connect_generation += 1
            my_generation = self._connect_generation

        def _open():
            cap = self._open_capture(source)
            opened = cap.isOpened()
            # Stale connect attempt (user switched source again while this
            # one was still connecting) -> discard silently.
            if my_generation != self._connect_generation:
                if opened:
                    cap.release()
                return

            if not opened:
                self.after(0, lambda: self._show_camera_error(
                    f"Couldn't connect to {label}.\n"
                    "Local webcam: check it's plugged in and not used by another app.\n"
                    "Phone camera: check the URL, that the camera app is running, and that "
                    "both devices are on the same WiFi network."
                ))
                return

            # Warm-up: some webcams report isOpened()==True before the
            # stream has actually started, so the first handful of read()
            # calls fail. Retry briefly here (in the background thread,
            # off the UI) before handing the capture to the preview loop —
            # this avoids flashing an error for what is actually a normal
            # ~100-300ms startup delay.
            warm_ret = False
            for _ in range(10):
                warm_ret, _frame = cap.read()
                if warm_ret:
                    break
                time.sleep(0.05)

            if my_generation != self._connect_generation:
                cap.release()
                return

            if not warm_ret:
                cap.release()
                self.after(0, lambda: self._show_camera_error(
                    f"Connected to {label}, but it isn't sending frames.\n"
                    "This is usually the Windows MSMF/DirectShow backend failing to grab "
                    "frames even though the device opened. Try:\n"
                    "  • Closing other apps that might be using the camera (Zoom, Teams, "
                    "the Windows Camera app, browser tabs)\n"
                    "  • Unplugging/replugging a USB webcam\n"
                    "  • Restarting this app\n"
                    "  • Updating your webcam driver"
                ))
                return

            with self._lock:
                self._cap = cap
                self._running = True
                self._consecutive_read_failures = 0
            self.after(0, self._enable_capture_button)
            self.after(0, self._update_preview_loop)
            if self.on_connected:
                source_type = "phone" if isinstance(source, str) else "local"
                self.after(0, lambda: self.on_connected(source_type, source))

        threading.Thread(target=_open, daemon=True).start()

    def _enable_capture_button(self):
        self.capture_btn.configure(state="normal")
        self.continuous_btn.configure(state="normal")

    def _show_camera_error(self, message: str):
        self._stop_continuous()
        self.preview_label.configure(text=message, image="")
        self.capture_btn.configure(state="disabled")
        self.continuous_btn.configure(state="disabled")

    def _update_preview_loop(self):
        if not self._running or self._cap is None:
            return
        ret, frame = self._cap.read()
        if ret:
            self._consecutive_read_failures = 0
            with self._lock:
                self._latest_frame = frame
            self._render_frame(frame)
        else:
            # A stray failed grab now and then is normal on some backends;
            # only give up (and tell the user) after a real streak of
            # failures, which indicates the camera has genuinely dropped
            # out (unplugged, app that grabbed exclusive access, etc.).
            self._consecutive_read_failures += 1
            if self._consecutive_read_failures >= MAX_CONSECUTIVE_READ_FAILURES:
                self._running = False
                self._release_camera()
                self._show_camera_error(
                    "Lost connection to the camera (frames stopped arriving).\n"
                    "Check it's still plugged in / not been claimed by another app, "
                    "then reselect the source above to reconnect."
                )
                return
        if self._running:
            self.after(FRAME_INTERVAL_MS, self._update_preview_loop)

    def _render_frame(self, frame):
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = Image.fromarray(rgb).resize((PREVIEW_WIDTH, PREVIEW_HEIGHT))
        self._preview_photo = ImageTk.PhotoImage(image)
        self.preview_label.configure(image=self._preview_photo, text="")

    # -- capture ------------------------------------------------------------
    def _save_frame(self, frame) -> str:
        """Saves a raw BGR frame to CAPTURES_DIR as a PNG and returns the
        path. Filename includes a sub-second-safe counter suffix so rapid
        continuous captures never collide on the same timestamp."""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self._continuous_count += 1
        suffix = f"_{self._continuous_count:04d}" if self._continuous_mode else ""
        out_path = os.path.join(CAPTURES_DIR, f"capture_{timestamp}{suffix}.png")
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        Image.fromarray(rgb).save(out_path)
        return out_path

    def _capture(self):
        """Single-shot capture: grabs the current frame, closes the dialog,
        and hands the image straight to the pipeline via on_capture."""
        with self._lock:
            frame = self._latest_frame
        if frame is None:
            messagebox.showwarning(APP_NAME, "No camera frame available yet — try again in a moment.")
            return

        self._running = False  # stop the preview loop; we have our shot
        out_path = self._save_frame(frame)

        self._release_camera()
        self.destroy()
        self.on_capture(out_path)

    # -- continuous capture ---------------------------------------------
    def _toggle_continuous(self):
        if self._continuous_mode:
            self._stop_continuous()
        else:
            self._start_continuous()

    def _start_continuous(self):
        self._continuous_mode = True
        self._continuous_count = 0
        # Manual single-shot capture closes the dialog, which would kill
        # continuous mode mid-stream, so disable it while continuous is on.
        self.capture_btn.configure(state="disabled")
        self.continuous_btn.configure(text="⏹ Stop Continuous Capture", bg=Theme.ACCENT, fg=Theme.ACCENT_TEXT)
        self.continuous_status_label.configure(text="Continuous capture running — 0 captured")
        self._continuous_tick()

    def _stop_continuous(self):
        if self._continuous_after_id is not None:
            try:
                self.after_cancel(self._continuous_after_id)
            except Exception:
                pass
            self._continuous_after_id = None
        if not self._continuous_mode:
            return
        self._continuous_mode = False
        self.continuous_btn.configure(text="🔄 Start Continuous Capture", bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY)
        self.continuous_status_label.configure(text=f"Stopped — {self._continuous_count} captured this session")
        if self._cap is not None:
            self.capture_btn.configure(state="normal")

    def _continuous_tick(self):
        """Fires every `continuous_interval_ms` while continuous mode is
        on: saves whatever frame is currently on screen and forwards it to
        the pipeline immediately (on_capture is called once per tick,
        exactly as it is for a manual single capture), without closing the
        dialog, so the next object/page can be captured right after."""
        if not self._continuous_mode:
            return
        with self._lock:
            frame = self._latest_frame
        if frame is not None:
            out_path = self._save_frame(frame)
            self.continuous_status_label.configure(
                text=f"Continuous capture running — {self._continuous_count} captured"
            )
            # Forward to the same pipeline entry point a manual capture
            # uses, so continuous frames get identical OCR/DSP/DB/voice
            # processing. The dialog stays open for the next capture.
            self.on_capture(out_path)
        self._continuous_after_id = self.after(self.continuous_interval_ms, self._continuous_tick)

    def _release_camera(self):
        self._stop_continuous()
        with self._lock:
            self._running = False
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:
                    pass
                self._cap = None

    def _on_close(self):
        with self._lock:
            self._connect_generation += 1  # invalidate any in-flight connect attempt
        self._release_camera()
        self.destroy()