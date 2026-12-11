"""
processing_monitor.py
----------------------
A small window pinned to the bottom-right corner of the screen that stays
open for the whole app session, showing the document pipeline (Capture ->
OCR -> Save -> Ready) running live: a per-stage status list, a bar graph
of how long each stage took, and a scrolling log of *everything* that has
happened so far (not just the current run — the log persists across
documents until the user clears it).

The user can hide it (✕ button, or the app's toolbar toggle) and bring it
back at any time; nothing about the pipeline depends on it being visible.
It can also be collapsed to just its header to save screen space while
still on-screen, and dragged to a different spot by its header if the
bottom-right corner is inconvenient.

This module is purely observational — it doesn't drive the pipeline,
callers just report progress into it:

    monitor.reset("my_photo.png")
    monitor.start_stage("ocr", "Running OCR")
    ...
    monitor.complete_stage("ocr", "312 words found")
    ...
    monitor.finish("Ready to read")

All public methods are safe to call from the Tk main thread only. If
you're updating from a background worker thread (as this app's OCR job
is), wrap calls in `app.after(0, lambda: monitor.start_stage(...))`,
exactly like the rest of this codebase already does for UI updates.
"""

import datetime
import time
import tkinter as tk

from .config import Theme

WIDTH = 380
MARGIN = 20
BAR_CHART_HEIGHT = 90
LOG_HEIGHT_LINES = 8
MAX_LOG_LINES = 500  # trim oldest lines beyond this so the log can't grow unbounded

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"

_ICONS = {
    STATUS_PENDING: "○",
    STATUS_RUNNING: "◐",
    STATUS_DONE: "✓",
    STATUS_ERROR: "✕",
}


class ProcessingMonitor(tk.Toplevel):
    """Always-available bottom-right panel that visualizes pipeline
    progress. One instance is created at app startup and reused for the
    whole session — call `reset()` each time a new document starts
    processing rather than creating a new window. Visibility is entirely
    user-controlled via `show()`/`hide()`/`toggle()`; the panel never
    hides itself."""

    def __init__(self, parent, start_visible: bool = True):
        super().__init__(parent)
        self._parent = parent
        self.overrideredirect(True)       # no OS title bar/borders — panel-style
        self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 0.97)
        except tk.TclError:
            pass  # not supported on some platforms; harmless to skip
        self.configure(bg=Theme.PANEL)

        self._stage_order = []             # keys, in the order they were started (current run)
        self._stage_state = {}             # key -> {"label", "status", "start", "elapsed", "detail"}
        self._collapsed = False
        self._visible = start_visible
        self._drag_offset = (0, 0)
        self._on_visibility_change = None  # optional callback(bool) so callers can sync a toggle button

        self._build_ui()
        if start_visible:
            self.show()
        else:
            self.withdraw()

    # -- layout -----------------------------------------------------------
    def _build_ui(self):
        header = tk.Frame(self, bg=Theme.PANEL, cursor="fleur")
        header.pack(fill="x")
        header_inner = tk.Frame(header, bg=Theme.PANEL)
        header_inner.pack(fill="x", padx=10, pady=(8, 4))

        self.title_var = tk.StringVar(value="Processing Monitor")
        title_lbl = tk.Label(
            header_inner, textvariable=self.title_var, font=Theme.LABEL,
            fg=Theme.TEXT_PRIMARY, bg=Theme.PANEL, anchor="w", cursor="fleur"
        )
        title_lbl.pack(side="left", fill="x", expand=True)

        self.collapse_btn = tk.Button(
            header_inner, text="▁", command=self.toggle_collapsed, font=Theme.STATUS,
            bg=Theme.PANEL, fg=Theme.TEXT_SECONDARY, relief="flat",
            bd=0, padx=4, cursor="hand2"
        )
        self.collapse_btn.pack(side="right")
        tk.Button(
            header_inner, text="✕", command=self.hide, font=Theme.STATUS,
            bg=Theme.PANEL, fg=Theme.TEXT_SECONDARY, relief="flat",
            bd=0, padx=4, cursor="hand2"
        ).pack(side="right")

        # Drag-to-move: since this is an undecorated always-on-top window,
        # its header doubles as a titlebar for repositioning.
        for widget in (header, header_inner, title_lbl):
            widget.bind("<ButtonPress-1>", self._on_drag_start)
            widget.bind("<B1-Motion>", self._on_drag_motion)

        self.subtitle_var = tk.StringVar(value="")
        tk.Label(
            self, textvariable=self.subtitle_var, font=Theme.STATUS,
            fg=Theme.TEXT_SECONDARY, bg=Theme.PANEL, anchor="w",
            wraplength=WIDTH - 20, justify="left"
        ).pack(fill="x", padx=10, pady=(0, 6))

        # Everything below the subtitle is what collapse hides/shows.
        self.body = tk.Frame(self, bg=Theme.PANEL)
        self.body.pack(fill="both", expand=True)

        self.stages_frame = tk.Frame(self.body, bg=Theme.PANEL)
        self.stages_frame.pack(fill="x", padx=10)
        self._stage_row_widgets = {}  # key -> (icon_label, text_label, time_label)

        self.canvas = tk.Canvas(
            self.body, width=WIDTH - 20, height=BAR_CHART_HEIGHT,
            bg=Theme.TEXT_AREA_BG, highlightthickness=0
        )
        self.canvas.pack(padx=10, pady=(8, 8))

        log_header = tk.Frame(self.body, bg=Theme.PANEL)
        log_header.pack(fill="x", padx=10)
        tk.Label(
            log_header, text="Activity log (everything)", font=Theme.STATUS,
            fg=Theme.TEXT_SECONDARY, bg=Theme.PANEL, anchor="w"
        ).pack(side="left")
        tk.Button(
            log_header, text="Clear", command=self.clear_log, font=Theme.STATUS,
            bg=Theme.PANEL, fg=Theme.TEXT_SECONDARY, relief="flat", bd=0,
            padx=4, cursor="hand2"
        ).pack(side="right")

        log_frame = tk.Frame(self.body, bg=Theme.PANEL)
        log_frame.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self.log_text = tk.Text(
            log_frame, height=LOG_HEIGHT_LINES, width=1, wrap="word",
            bg=Theme.TEXT_AREA_BG, fg=Theme.TEXT_PRIMARY, font=Theme.STATUS,
            relief="flat", padx=6, pady=6, state="disabled"
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll = tk.Scrollbar(log_frame, command=self.log_text.yview)
        log_scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.tag_configure("error", foreground=Theme.DANGER)
        self.log_text.tag_configure("done", foreground=Theme.TEXT_PRIMARY)
        self.log_text.tag_configure("info", foreground=Theme.TEXT_SECONDARY)

    def _position(self):
        """Anchors the panel to the bottom-right of the screen the first
        time it's shown. Once the user has dragged it, we stop
        re-anchoring so we don't fight their placement — only the initial
        show() (or a resize while collapsed/expanded) repositions it."""
        self.update_idletasks()
        height = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = sw - WIDTH - MARGIN
        y = sh - height - MARGIN - 40  # leave room for the taskbar
        self.geometry(f"{WIDTH}x{height}+{x}+{y}")

    def _resize_only(self):
        """Like _position but keeps the current top-left corner — used
        after collapse/expand and content changes so a user-dragged panel
        doesn't jump back to the corner every time a stage updates."""
        self.update_idletasks()
        height = self.winfo_reqheight()
        x = self.winfo_x()
        y = self.winfo_y()
        self.geometry(f"{WIDTH}x{height}+{x}+{y}")

    # -- dragging -----------------------------------------------------------
    def _on_drag_start(self, event):
        self._drag_offset = (event.x, event.y)

    def _on_drag_motion(self, event):
        dx, dy = self._drag_offset
        x = self.winfo_pointerx() - dx
        y = self.winfo_pointery() - dy
        self.geometry(f"+{x}+{y}")

    # -- visibility / collapse -----------------------------------------------
    def show(self):
        self._visible = True
        was_withdrawn = str(self.state()) == "withdrawn"
        self.deiconify()
        if was_withdrawn:
            self._position()  # only snap to the corner on first appearance
        else:
            self._resize_only()
        self._notify_visibility()

    def hide(self):
        self._visible = False
        self.withdraw()
        self._notify_visibility()

    def toggle(self) -> bool:
        """Shows if hidden, hides if shown. Returns the new visibility
        state so callers (e.g. a toolbar button) can update their label."""
        if self._visible:
            self.hide()
        else:
            self.show()
        return self._visible

    def is_visible(self) -> bool:
        return self._visible

    def set_visibility_callback(self, callback):
        """Registers `callback(bool)`, called whenever visibility changes
        (including via the panel's own ✕ button) so external UI — like a
        toolbar toggle button's label — can stay in sync even when the
        user hides the panel from the panel itself, not the toolbar."""
        self._on_visibility_change = callback

    def _notify_visibility(self):
        if self._on_visibility_change:
            self._on_visibility_change(self._visible)

    def toggle_collapsed(self):
        self._collapsed = not self._collapsed
        if self._collapsed:
            self.body.pack_forget()
            self.collapse_btn.configure(text="▔")
        else:
            self.body.pack(fill="both", expand=True)
            self.collapse_btn.configure(text="▁")
        self._resize_only()

    # -- logging -------------------------------------------------------------
    def log(self, message: str, level: str = "info"):
        """Appends a timestamped line to the persistent activity log.
        `level` is "info", "done", or "error" for coloring. The log is
        never cleared automatically — it survives across reset() calls so
        it really does show *everything* that happened this session."""
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] {message}\n", (level,))
        # Trim from the top if the log has grown past the cap.
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # -- public pipeline API --------------------------------------------------
    def reset(self, title: str):
        """Call at the start of processing a new document/photo. Clears
        the current stage list and chart (not the log — that persists)
        and makes sure the panel is showing."""
        self.title_var.set("Processing Monitor")
        self.subtitle_var.set(title)
        for widgets in self._stage_row_widgets.values():
            for w in widgets:
                w.destroy()
        self._stage_row_widgets.clear()
        self._stage_order.clear()
        self._stage_state.clear()
        self.canvas.delete("all")
        self._redraw_chart()
        self.log(f"── New run: {title} ──", "info")
        if not self._visible:
            self.show()
        else:
            self._resize_only()

    def has_stage(self, key: str) -> bool:
        """Whether `key` has already been started in the current run —
        lets callers avoid calling reset() and clobbering an in-progress
        run (e.g. GUI code deciding whether a document load originated
        from the camera flow, which already reset()/started 'capture')."""
        return key in self._stage_state

    def start_stage(self, key: str, label: str):
        """Marks a pipeline stage as in-progress, creating its row the
        first time it's seen. `key` is a short internal id (e.g. "ocr"),
        `label` is what the user reads (e.g. "Running OCR")."""
        if key not in self._stage_state:
            self._stage_order.append(key)
            self._stage_state[key] = {
                "label": label, "status": STATUS_PENDING,
                "start": None, "elapsed": None, "detail": "",
            }
            self._add_row(key)
        self._stage_state[key]["label"] = label
        self._stage_state[key]["status"] = STATUS_RUNNING
        self._stage_state[key]["start"] = time.monotonic()
        self._render_row(key)
        self.log(f"▶ {label}...", "info")
        if not self._visible:
            self.show()

    def complete_stage(self, key: str, detail: str = ""):
        """Marks a stage as done and records its elapsed time for the bar
        graph. `detail` is a short human note shown next to the row, e.g.
        '312 words found' or '1.2s'."""
        state = self._stage_state.get(key)
        if state is None:
            # complete_stage called without a matching start_stage — treat
            # it as an instantaneous stage rather than crashing the UI.
            self.start_stage(key, detail or key)
            state = self._stage_state[key]
        state["status"] = STATUS_DONE
        state["detail"] = detail
        if state["start"] is not None:
            state["elapsed"] = time.monotonic() - state["start"]
        self._render_row(key)
        self._redraw_chart()
        suffix = f" — {detail}" if detail else ""
        elapsed_note = f" ({state['elapsed']:.1f}s)" if state["elapsed"] is not None else ""
        self.log(f"✓ {state['label']}{suffix}{elapsed_note}", "done")

    def error_stage(self, key: str, message: str):
        """Marks a stage as failed. The panel stays visible so the user
        can actually read the error (this method never hides it)."""
        state = self._stage_state.get(key)
        if state is None:
            self.start_stage(key, key)
            state = self._stage_state[key]
        state["status"] = STATUS_ERROR
        state["detail"] = message
        if state["start"] is not None:
            state["elapsed"] = time.monotonic() - state["start"]
        self._render_row(key)
        self._redraw_chart()
        self.subtitle_var.set(f"⚠ {message}")
        self.log(f"✕ {state['label']} failed — {message}", "error")
        if not self._visible:
            self.show()
        else:
            self._resize_only()

    def finish(self, message: str = "Done"):
        """Call once the whole pipeline has finished successfully. Updates
        the header. The panel stays open — visibility is entirely up to
        the user now, there's no auto-hide."""
        self.title_var.set("✓ " + message)
        self.log(f"Finished: {message}", "done")
        self._resize_only()

    # -- rendering ------------------------------------------------------------
    def _add_row(self, key):
        row = tk.Frame(self.stages_frame, bg=Theme.PANEL)
        row.pack(fill="x", pady=1)
        icon = tk.Label(row, text=_ICONS[STATUS_PENDING], font=Theme.STATUS,
                         fg=Theme.TEXT_SECONDARY, bg=Theme.PANEL, width=2)
        icon.pack(side="left")
        text = tk.Label(row, text="", font=Theme.STATUS, fg=Theme.TEXT_PRIMARY,
                         bg=Theme.PANEL, anchor="w")
        text.pack(side="left", fill="x", expand=True)
        timelbl = tk.Label(row, text="", font=Theme.STATUS, fg=Theme.TEXT_SECONDARY,
                            bg=Theme.PANEL, anchor="e", width=8)
        timelbl.pack(side="right")
        self._stage_row_widgets[key] = (icon, text, timelbl)

    def _render_row(self, key):
        state = self._stage_state[key]
        icon, text, timelbl = self._stage_row_widgets[key]
        color = {
            STATUS_PENDING: Theme.TEXT_SECONDARY,
            STATUS_RUNNING: Theme.ACCENT,
            STATUS_DONE: Theme.TEXT_PRIMARY,
            STATUS_ERROR: Theme.DANGER,
        }[state["status"]]
        icon.configure(text=_ICONS[state["status"]], fg=color)
        label = state["label"]
        if state["detail"]:
            label = f"{label} — {state['detail']}"
        text.configure(text=label, fg=color)
        if state["elapsed"] is not None:
            timelbl.configure(text=f"{state['elapsed']:.1f}s")
        elif state["status"] == STATUS_RUNNING:
            timelbl.configure(text="…")
        else:
            timelbl.configure(text="")
        if not self._collapsed:
            self._resize_only()

    def _redraw_chart(self):
        """Horizontal bar per completed stage showing how long it took —
        a quick visual read on where time actually went (e.g. OCR taking
        far longer than saving to the database)."""
        self.canvas.delete("all")
        completed = [
            (key, self._stage_state[key]) for key in self._stage_order
            if self._stage_state[key]["elapsed"] is not None
        ]
        if not completed:
            self.canvas.create_text(
                (WIDTH - 20) // 2, BAR_CHART_HEIGHT // 2,
                text="Timing chart will appear here", fill=Theme.TEXT_SECONDARY,
                font=Theme.STATUS
            )
            return

        max_elapsed = max(s["elapsed"] for _, s in completed) or 1.0
        row_h = BAR_CHART_HEIGHT / max(len(completed), 1)
        label_w = 70
        chart_w = (WIDTH - 20) - label_w - 45

        for i, (key, state) in enumerate(completed):
            y0 = i * row_h + row_h * 0.15
            y1 = (i + 1) * row_h - row_h * 0.15
            bar_len = max(4, (state["elapsed"] / max_elapsed) * chart_w)
            color = Theme.DANGER if state["status"] == STATUS_ERROR else Theme.ACCENT

            self.canvas.create_text(
                4, (y0 + y1) / 2, anchor="w", text=state["label"][:11],
                fill=Theme.TEXT_SECONDARY, font=Theme.STATUS
            )
            self.canvas.create_rectangle(
                label_w, y0, label_w + bar_len, y1, fill=color, outline=""
            )
            self.canvas.create_text(
                label_w + bar_len + 6, (y0 + y1) / 2, anchor="w",
                text=f"{state['elapsed']:.1f}s", fill=Theme.TEXT_PRIMARY, font=Theme.STATUS
            )