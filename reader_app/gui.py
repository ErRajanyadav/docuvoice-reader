"""
gui.py
------
High-contrast, large-text, keyboard-first Tkinter interface. Designed
around accessibility rather than pure aesthetics:

  - High color contrast (black background, white text, yellow accent)
  - Large hit targets and large fonts, with a font-size slider for the
    reading pane
  - Full keyboard control: every action has a shortcut, since a
    visually impaired user may not be able to rely on a mouse at all
  - Live status label announces what's happening ("Reading page 2 of 3...")
    so state is never conveyed by color/icon alone
  - A small "Processing Monitor" popup in the bottom-right corner mirrors
    the same status as a live pipeline graph (Capture -> OCR -> Save ->
    Ready) with per-stage timing, for users who want to see (not just
    hear) what the app is doing under the hood.
"""

import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from PIL import Image, ImageTk

from .config import Theme, APP_NAME, APP_TAGLINE, TTSConfig, SUPPORTED_IMAGE_EXTS, SUPPORTED_PDF_EXTS
from .ocr_engine import extract_text, OCRError
from .voice_engine import voice_engine
from . import database as db
from .camera_capture import CameraCaptureDialog
from .processing_monitor import ProcessingMonitor

THUMBNAIL_MAX_SIZE = (160, 160)


class LibraryDialog(tk.Toplevel):
    """Browse, search, reopen, or delete previously-read documents stored
    in the local SQLite database."""

    def __init__(self, parent, on_open):
        super().__init__(parent, bg=Theme.BG)
        self.on_open = on_open
        self.title(f"{APP_NAME} — Library")
        self.geometry("640x480")
        self.configure(bg=Theme.BG)
        self.grab_set()
        self._build()
        self._refresh_list()

    def _build(self):
        top = tk.Frame(self, bg=Theme.BG)
        top.pack(fill="x", padx=16, pady=(16, 8))
        tk.Label(top, text="Your saved documents", font=Theme.LABEL,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.BG).pack(anchor="w")

        search_row = tk.Frame(self, bg=Theme.BG)
        search_row.pack(fill="x", padx=16, pady=(0, 10))
        self.search_var = tk.StringVar()
        search_entry = tk.Entry(search_row, textvariable=self.search_var, font=Theme.STATUS,
                                 bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
                                 insertbackground=Theme.TEXT_PRIMARY, relief="flat")
        search_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        search_entry.bind("<KeyRelease>", lambda e: self._refresh_list())
        tk.Label(search_row, text="🔎 Search title or content", font=Theme.STATUS,
                 fg=Theme.TEXT_SECONDARY, bg=Theme.BG).pack(side="left")

        list_frame = tk.Frame(self, bg=Theme.BG)
        list_frame.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        self.listbox = tk.Listbox(
            list_frame, font=Theme.STATUS, bg=Theme.TEXT_AREA_BG, fg=Theme.TEXT_PRIMARY,
            selectbackground=Theme.ACCENT, selectforeground=Theme.ACCENT_TEXT,
            relief="flat", activestyle="none"
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar = tk.Scrollbar(list_frame, command=self.listbox.yview)
        scrollbar.pack(side="right", fill="y")
        self.listbox.configure(yscrollcommand=scrollbar.set)
        self.listbox.bind("<Double-Button-1>", lambda e: self._open_selected())

        btn_row = tk.Frame(self, bg=Theme.BG)
        btn_row.pack(fill="x", padx=16, pady=(0, 16))
        tk.Button(btn_row, text="Open Selected", command=self._open_selected,
                  font=Theme.BUTTON, bg=Theme.ACCENT, fg=Theme.ACCENT_TEXT,
                  relief="flat", padx=12, pady=8).pack(side="left")
        tk.Button(btn_row, text="Delete Selected", command=self._delete_selected,
                  font=Theme.BUTTON, bg=Theme.DANGER, fg=Theme.TEXT_PRIMARY,
                  relief="flat", padx=12, pady=8).pack(side="left", padx=8)
        tk.Button(btn_row, text="Close", command=self.destroy,
                  font=Theme.BUTTON, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
                  relief="flat", padx=12, pady=8).pack(side="right")

    def _refresh_list(self):
        query = self.search_var.get().strip()
        self._current_rows = db.search_documents(query) if query else db.get_all_documents()
        self.listbox.delete(0, "end")
        if not self._current_rows:
            self.listbox.insert("end", "  (No saved documents yet — open one to add it here.)")
            return
        for row in self._current_rows:
            label = f"  {row['filename']}   ·   {row['word_count']} words   ·   {row['updated_at']}"
            self.listbox.insert("end", label)

    def _selected_row(self):
        sel = self.listbox.curselection()
        if not sel or not getattr(self, "_current_rows", None):
            return None
        idx = sel[0]
        if idx >= len(self._current_rows):
            return None
        return self._current_rows[idx]

    def _open_selected(self):
        row = self._selected_row()
        if not row:
            return
        self.on_open(row["filepath"])
        self.destroy()

    def _delete_selected(self):
        row = self._selected_row()
        if not row:
            return
        if messagebox.askyesno(APP_NAME, f"Remove '{row['filename']}' from your library?\n"
                                          "(This does not delete the original file on disk.)"):
            db.delete_document(row["id"])
            self._refresh_list()


class DocuVoiceApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — {APP_TAGLINE}")
        self.geometry("1100x780")
        self.minsize(900, 600)
        self.configure(bg=Theme.BG)

        self.current_text = ""
        self.current_file = None

        db.init_db()

        self._build_ui()
        self._bind_shortcuts()

        # One reusable bottom-right popup that mirrors the status bar as a
        # live pipeline graph (stage list + per-stage timing bars) plus a
        # full activity log. Stays visible for the whole session unless the
        # user hides it; created after _build_ui/geometry so screen
        # positioning is correct.
        self.processing_monitor = ProcessingMonitor(self, start_visible=True)
        self.processing_monitor.set_visibility_callback(self._on_monitor_visibility_change)
        self.processing_monitor.log(f"{APP_NAME} started.", "info")

    # -- UI construction --------------------------------------------------
    def _build_ui(self):
        header = tk.Frame(self, bg=Theme.PANEL)
        header.pack(fill="x")
        inner = tk.Frame(header, bg=Theme.PANEL)
        inner.pack(fill="x", padx=20, pady=14)

        tk.Label(inner, text=f"📖 {APP_NAME}", font=Theme.TITLE,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.PANEL).pack(anchor="w")
        tk.Label(inner, text=APP_TAGLINE, font=Theme.SUBTITLE,
                 fg=Theme.TEXT_SECONDARY, bg=Theme.PANEL).pack(anchor="w")

        # Toolbar (two rows so no button is ever cut off on smaller windows)
        toolbar = tk.Frame(self, bg=Theme.BG)
        toolbar.pack(fill="x", padx=20, pady=(14, 6))
        row1 = tk.Frame(toolbar, bg=Theme.BG)
        row1.pack(fill="x", pady=(0, 8))
        row2 = tk.Frame(toolbar, bg=Theme.BG)
        row2.pack(fill="x")

        self._make_button(row1, "📂 Open Document (Ctrl+O)", self.open_file).pack(side="left", padx=(0, 8))
        self._make_button(row1, "📷 Camera Capture (Ctrl+K)", self.open_camera).pack(side="left", padx=8)
        self._make_button(row1, "📱 Capture from Phone (Ctrl+P)", self.open_phone_camera).pack(side="left", padx=8)
        self._make_button(row1, "📚 Library (Ctrl+L)", self.open_library).pack(side="left", padx=8)

        self.read_button = self._make_button(row2, "▶ Read Aloud (Space)", self.start_reading)
        self.read_button.pack(side="left", padx=(0, 8))
        self._make_button(row2, "⏸ Pause/Resume (P)", self.toggle_pause).pack(side="left", padx=8)
        self._make_button(row2, "⏹ Stop (Esc)", self.stop_reading).pack(side="left", padx=8)
        self.monitor_toggle_btn = self._make_button(
            row2, "📊 Hide Processing Monitor (Ctrl+M)", self._toggle_processing_monitor
        )
        self.monitor_toggle_btn.pack(side="left", padx=8)

        # Speed control
        speed_frame = tk.Frame(self, bg=Theme.BG)
        speed_frame.pack(fill="x", padx=20, pady=(0, 6))
        tk.Label(speed_frame, text="Reading speed (words/min):", font=Theme.LABEL,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.BG).pack(side="left")
        self.speed_var = tk.IntVar(value=TTSConfig.DEFAULT_RATE_WPM)
        speed_scale = tk.Scale(
            speed_frame, from_=TTSConfig.MIN_RATE_WPM, to=TTSConfig.MAX_RATE_WPM,
            orient="horizontal", variable=self.speed_var, command=self._on_speed_change,
            bg=Theme.BG, fg=Theme.TEXT_PRIMARY, troughcolor=Theme.PANEL,
            highlightthickness=0, activebackground=Theme.ACCENT, length=260
        )
        speed_scale.pack(side="left", padx=10)

        tk.Label(speed_frame, text="Text size:", font=Theme.LABEL,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.BG).pack(side="left", padx=(30, 0))
        self.font_size_var = tk.IntVar(value=Theme.DEFAULT_READING_FONT_SIZE)
        font_scale = tk.Scale(
            speed_frame, from_=12, to=40, orient="horizontal",
            variable=self.font_size_var, command=self._on_font_size_change,
            bg=Theme.BG, fg=Theme.TEXT_PRIMARY, troughcolor=Theme.PANEL,
            highlightthickness=0, activebackground=Theme.ACCENT, length=180
        )
        font_scale.pack(side="left", padx=10)

        self.auto_read_var = tk.BooleanVar(value=True)
        auto_read_check = tk.Checkbutton(
            speed_frame, text="Auto-read new documents", variable=self.auto_read_var,
            bg=Theme.BG, fg=Theme.TEXT_PRIMARY, selectcolor=Theme.PANEL,
            activebackground=Theme.BG, font=Theme.LABEL, highlightthickness=0
        )
        auto_read_check.pack(side="left", padx=(30, 0))

        # Language control
        lang_frame = tk.Frame(self, bg=Theme.BG)
        lang_frame.pack(fill="x", padx=20, pady=(0, 6))
        tk.Label(lang_frame, text="Reading voice language:", font=Theme.LABEL,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.BG).pack(side="left")

        # "Auto-detect" plus every language the voice engine supports —
        # captured text gets read back in whatever language it's actually
        # written in (Hindi, Gujarati, etc.) without the user having to
        # pick it manually.
        self._language_options = [("auto", "Auto-detect (all supported languages)")] + \
            voice_engine.get_supported_languages()
        self.language_var = tk.StringVar(value="auto")
        self._language_code_by_label = {label: code for code, label in self._language_options}
        self._language_label_by_code = {code: label for code, label in self._language_options}
        language_menu = tk.OptionMenu(
            lang_frame, self.language_var,
            *[label for _code, label in self._language_options],
            command=self._on_language_change
        )
        language_menu.configure(
            font=Theme.STATUS, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY,
            activebackground=Theme.ACCENT, activeforeground=Theme.ACCENT_TEXT,
            relief="flat", highlightthickness=0, padx=8, pady=4
        )
        language_menu["menu"].configure(
            font=Theme.STATUS, bg=Theme.PANEL, fg=Theme.TEXT_PRIMARY
        )
        language_menu.pack(side="left", padx=(10, 0))
        self.language_var.set(self._language_label_by_code["auto"])

        self.language_availability_label = tk.Label(
            lang_frame, text="", font=Theme.STATUS,
            fg=Theme.TEXT_SECONDARY, bg=Theme.BG
        )
        self.language_availability_label.pack(side="left", padx=(16, 0))
        self._refresh_language_availability_label()

        # Reading pane (thumbnail preview on the left, text on the right)
        text_frame = tk.Frame(self, bg=Theme.BG)
        text_frame.pack(fill="both", expand=True, padx=20, pady=(6, 6))

        self.thumbnail_frame = tk.Frame(text_frame, bg=Theme.BG, width=180)
        self.thumbnail_frame.pack(side="left", fill="y", padx=(0, 16))
        self.thumbnail_image_label = tk.Label(
            self.thumbnail_frame, bg=Theme.PANEL, text="No image\npreview yet",
            fg=Theme.TEXT_SECONDARY, font=Theme.STATUS, width=20, height=6
        )
        self.thumbnail_image_label.pack(pady=(0, 6))
        self.thumbnail_caption_label = tk.Label(
            self.thumbnail_frame, text="", font=Theme.STATUS,
            fg=Theme.TEXT_SECONDARY, bg=Theme.BG, wraplength=170, justify="center"
        )
        self.thumbnail_caption_label.pack()
        self._thumbnail_photo = None  # keep a strong reference

        content_frame = tk.Frame(text_frame, bg=Theme.BG)
        content_frame.pack(side="left", fill="both", expand=True)

        self.text_widget = tk.Text(
            content_frame, wrap="word", bg=Theme.TEXT_AREA_BG, fg=Theme.TEXT_PRIMARY,
            insertbackground=Theme.TEXT_PRIMARY,
            font=("Georgia", Theme.DEFAULT_READING_FONT_SIZE),
            relief="flat", padx=16, pady=16, undo=True, height=12
        )
        self.text_widget.pack(side="left", fill="both", expand=True)

        scrollbar = tk.Scrollbar(content_frame, command=self.text_widget.yview)
        scrollbar.pack(side="right", fill="y")
        self.text_widget.configure(yscrollcommand=scrollbar.set)

        # Highlight tag used to show which sentence/chunk is currently being read
        self.text_widget.tag_configure("reading_highlight", background=Theme.ACCENT,
                                        foreground=Theme.ACCENT_TEXT)

        # Status bar
        status_bar = tk.Frame(self, bg=Theme.PANEL)
        status_bar.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="Ready. Open a document to begin (Ctrl+O).")
        tk.Label(status_bar, textvariable=self.status_var, font=Theme.STATUS,
                 fg=Theme.TEXT_PRIMARY, bg=Theme.PANEL, anchor="w").pack(
            fill="x", padx=16, pady=8)

    def _make_button(self, parent, text, command):
        btn = tk.Button(
            parent, text=text, command=command, font=Theme.BUTTON,
            bg=Theme.ACCENT, fg=Theme.ACCENT_TEXT, activebackground=Theme.TEXT_PRIMARY,
            relief="flat", padx=14, pady=10, cursor="hand2"
        )
        return btn

    def _bind_shortcuts(self):
        self.bind("<Control-o>", lambda e: self.open_file())
        self.bind("<Control-k>", lambda e: self.open_camera())
        self.bind("<Control-p>", lambda e: self.open_phone_camera())
        self.bind("<Control-l>", lambda e: self.open_library())
        self.bind("<Control-m>", lambda e: self.show_processing_monitor())
        self.bind("<space>", lambda e: self._space_pressed())
        self.bind("<p>", lambda e: self.toggle_pause())
        self.bind("<P>", lambda e: self.toggle_pause())
        self.bind("<Escape>", lambda e: self.stop_reading())

    def _space_pressed(self):
        # Avoid hijacking space while the user is typing/editing in the text box.
        focused = self.focus_get()
        if focused is self.text_widget:
            return
        self.start_reading()

    # -- processing monitor -------------------------------------------------
    def _toggle_processing_monitor(self):
        """Toolbar/shortcut entry point: shows the panel if hidden, hides
        it if shown. The panel's own ✕ button and this toolbar button stay
        in sync via the visibility callback below."""
        self.processing_monitor.toggle()

    def _on_monitor_visibility_change(self, visible: bool):
        """Keeps the toolbar button's label correct even when the panel is
        hidden from its own ✕ button rather than from the toolbar."""
        label = "📊 Hide Processing Monitor (Ctrl+M)" if visible else "📊 Show Processing Monitor (Ctrl+M)"
        self.monitor_toggle_btn.configure(text=label)

    # -- file handling ------------------------------------------------------
    def open_file(self):
        filetypes = [
            ("Supported documents", " ".join(f"*{e}" for e in SUPPORTED_IMAGE_EXTS + SUPPORTED_PDF_EXTS)),
            ("Image files", " ".join(f"*{e}" for e in SUPPORTED_IMAGE_EXTS)),
            ("PDF files", "*.pdf"),
            ("All files", "*.*"),
        ]
        path = filedialog.askopenfilename(title="Open Document", filetypes=filetypes)
        if not path:
            return
        self._load_document(path)

    def open_camera(self):
        self.processing_monitor.reset("Camera capture")
        self.processing_monitor.start_stage("capture", "Waiting for photo")
        CameraCaptureDialog(self, on_capture=self._on_camera_captured)

    def open_phone_camera(self):
        """Jumps straight into phone-camera mode, pre-filling and
        auto-connecting to the last URL that worked (if any) so repeat use
        is a single click instead of re-selecting/retyping every time."""
        saved_url = db.get_setting("phone_camera_url", "")
        self.processing_monitor.reset("Phone camera capture")
        self.processing_monitor.start_stage("capture", "Waiting for photo")
        CameraCaptureDialog(
            self, on_capture=self._on_camera_captured,
            initial_source="phone", initial_phone_url=saved_url,
            on_connected=self._on_camera_source_connected,
        )

    def _on_camera_source_connected(self, source_type: str, value):
        if source_type == "phone":
            db.set_setting("phone_camera_url", str(value))

    def _on_camera_captured(self, path: str):
        self.processing_monitor.complete_stage("capture", os.path.basename(path))
        self._set_status(f"Photo captured — running OCR on '{os.path.basename(path)}'...")
        self._load_document(path)

    def _update_thumbnail(self, path: str):
        """Shows a preview of the source image (from a file or camera
        capture) beside the reading pane. PDFs and missing files show a
        neutral placeholder instead."""
        ext = os.path.splitext(path)[1].lower()
        if ext not in SUPPORTED_IMAGE_EXTS or not os.path.exists(path):
            self.thumbnail_image_label.configure(image="", text="No image\npreview\n(PDF document)")
            self._thumbnail_photo = None
            self.thumbnail_caption_label.configure(text="")
            return
        try:
            img = Image.open(path)
            img.thumbnail(THUMBNAIL_MAX_SIZE)
            self._thumbnail_photo = ImageTk.PhotoImage(img)
            self.thumbnail_image_label.configure(image=self._thumbnail_photo, text="")
            self.thumbnail_caption_label.configure(text=os.path.basename(path))
        except Exception as exc:
            print(f"[GUI] Could not build thumbnail for {path}: {exc}")
            self.thumbnail_image_label.configure(image="", text="Preview\nunavailable")
            self._thumbnail_photo = None

    def _load_document(self, path: str):
        """Loads a document by path — checks the local database first so a
        previously-opened file's text loads instantly without re-running
        OCR, and saves newly-extracted text to the database afterwards.

        Immediately stops any in-progress reading and clears/locks the text
        pane so the user can never accidentally hear or see the *previous*
        document's content while the new one is still loading.
        """
        voice_engine.stop()  # never keep reading the old document once a new one is opened
        self.text_widget.tag_remove("reading_highlight", "1.0", "end")

        self.current_file = path
        self.current_text = ""
        self.text_widget.delete("1.0", "end")
        self.text_widget.insert("1.0", f"Loading '{os.path.basename(path)}'...")
        self._set_read_button_enabled(False)
        self._update_thumbnail(path)

        # If this load didn't originate from the camera flow (which already
        # called reset()/start_stage("capture")), start a fresh monitor run
        # here so "Open Document" gets the same live graph.
        if not self.processing_monitor.has_stage("capture"):
            self.processing_monitor.reset(os.path.basename(path))

        cached = db.find_by_hash(path)
        if cached:
            self.processing_monitor.start_stage("lookup", "Checking library")
            self._set_status(f"Found '{cached['filename']}' in your library — loading saved text instantly...")
            threading.Thread(target=self._load_cached_job, args=(path, cached), daemon=True).start()
            return

        self.processing_monitor.start_stage("lookup", "Checking library")
        self.processing_monitor.complete_stage("lookup", "not found")
        self.processing_monitor.start_stage("ocr", "Running OCR")
        self._set_status(f"Reading document: {os.path.basename(path)} — running OCR...")
        threading.Thread(target=self._extract_text_job, args=(path,), daemon=True).start()

    def _load_cached_job(self, path, cached):
        # Tiny artificial delay-free path, but still routed through a thread
        # so the pattern (and stale-callback guard) stays consistent with
        # the OCR path.
        self.after(0, lambda: self.processing_monitor.complete_stage("lookup", "found in library"))
        self.after(0, lambda: self._on_extract_success(path, cached["extracted_text"], from_cache=True))

    def _extract_text_job(self, path):
        try:
            text = extract_text(path)
        except OCRError as exc:
            self.after(0, lambda: self.processing_monitor.error_stage("ocr", str(exc)))
            self.after(0, lambda: self._on_extract_error(path, str(exc)))
            return
        except Exception as exc:
            self.after(0, lambda: self.processing_monitor.error_stage("ocr", f"Unexpected error: {exc}"))
            self.after(0, lambda: self._on_extract_error(path, f"Unexpected error: {exc}"))
            return

        word_count = len(text.split())
        self.after(0, lambda: self.processing_monitor.complete_stage("ocr", f"{word_count} words"))

        # Persist to the local database so next time this exact file is
        # opened, OCR doesn't need to run again.
        self.after(0, lambda: self.processing_monitor.start_stage("database", "Saving to library"))
        try:
            ext = os.path.splitext(path)[1].lower().lstrip(".")
            db.save_document(os.path.basename(path), path, text, ext)
            self.after(0, lambda: self.processing_monitor.complete_stage("database", "saved"))
        except Exception as exc:
            print(f"[Database] Failed to save document: {exc}")
            self.after(0, lambda: self.processing_monitor.error_stage("database", "save failed (continuing)"))

        self.after(0, lambda: self._on_extract_success(path, text))

    def _on_extract_success(self, path, text, from_cache=False):
        # Guard against a stale callback from a previously opened file arriving
        # after the user has already opened a newer one.
        if path != self.current_file:
            return
        self.current_text = text
        self.text_widget.delete("1.0", "end")
        self.text_widget.insert("1.0", text if text.strip() else "(No text was detected in this document.)")
        self._set_read_button_enabled(True)
        word_count = len(text.split())
        source_note = "loaded from your library" if from_cache else "OCR complete"

        self.processing_monitor.start_stage("ready", "Ready to read")
        self.processing_monitor.complete_stage("ready", f"{word_count} words")
        self.processing_monitor.finish(f"{word_count} words ready")

        if self.auto_read_var.get() and text.strip():
            self._set_status(f"{os.path.basename(path)} — {word_count} words ({source_note}). "
                              f"Reading automatically now...")
            self.start_reading()
        else:
            self._set_status(f"{os.path.basename(path)} — {word_count} words ({source_note}). "
                              f"Press Space to read aloud.")

    def _on_extract_error(self, path, message):
        if path != self.current_file:
            return
        self.text_widget.delete("1.0", "end")
        self._set_read_button_enabled(False)
        messagebox.showerror(APP_NAME, message)
        self._set_status("Could not read that document. See error dialog for details.")

    def _set_read_button_enabled(self, enabled: bool):
        self.read_button.configure(
            state="normal" if enabled else "disabled",
            bg=Theme.ACCENT if enabled else Theme.BORDER,
        )

    # -- reading controls ------------------------------------------------------
    def start_reading(self):
        if str(self.read_button.cget("state")) == "disabled":
            self._set_status("Still loading the document — please wait a moment before reading.")
            return

        text = self.text_widget.get("1.0", "end").strip()
        if not text or not self.current_text.strip():
            self._set_status("Nothing to read yet — open a document first (Ctrl+O).")
            return

        self._set_status("Detecting language and reading aloud... (P to pause, Esc to stop)")
        self.processing_monitor.start_stage("voice", "Preparing speech")

        def on_language_detected(lang_code, display_name):
            self.after(0, lambda: self._set_status(
                f"Detected language: {display_name} — reading aloud... (P to pause, Esc to stop)"))
            self.after(0, lambda: self.processing_monitor.log(f"Detected language: {display_name}", "info"))

        def on_chunk_start(idx, total, chunk_text):
            self.after(0, lambda: self._highlight_chunk(chunk_text))
            self.after(0, lambda: self._set_status(
                f"Reading... section {idx + 1} of {total} (P to pause, Esc to stop)"))

        def on_finished():
            self.after(0, lambda: self._set_status("Finished reading. Press Space to read again."))
            self.after(0, lambda: self.text_widget.tag_remove("reading_highlight", "1.0", "end"))
            self.after(0, lambda: self.processing_monitor.complete_stage("voice", "done"))

        def on_error(message):
            self.after(0, lambda: self.processing_monitor.error_stage("voice", message))
            self.after(0, lambda: self._set_status(f"Reading error: {message}"))

        voice_engine.read_text(
            text, on_chunk_start=on_chunk_start, on_finished=on_finished,
            on_language_detected=on_language_detected, on_error=on_error,
        )

    def _highlight_chunk(self, chunk_text):
        self.text_widget.tag_remove("reading_highlight", "1.0", "end")
        start = self.text_widget.search(chunk_text[:40], "1.0", "end") if chunk_text else ""
        if start:
            end = f"{start}+{len(chunk_text)}c"
            self.text_widget.tag_add("reading_highlight", start, end)
            self.text_widget.see(start)

    def toggle_pause(self):
        if not voice_engine.is_playing:
            return
        if voice_engine.is_paused:
            voice_engine.resume()
            self._set_status("Resumed reading. (P to pause, Esc to stop)")
        else:
            voice_engine.pause()
            self._set_status("Paused. (P to resume, Esc to stop)")

    def stop_reading(self):
        voice_engine.stop()
        self.text_widget.tag_remove("reading_highlight", "1.0", "end")
        self._set_status("Stopped. Press Space to read from the top again.")

    # -- misc ----------------------------------------------------------------
    def open_library(self):
        LibraryDialog(self, on_open=self._load_document)

    def _on_speed_change(self, value):
        voice_engine.set_rate(int(float(value)))

    def _on_language_change(self, selected_label=None):
        code = self._language_code_by_label.get(self.language_var.get(), "auto")
        voice_engine.set_language_mode(code)
        self._refresh_language_availability_label()

    def _refresh_language_availability_label(self):
        availability = voice_engine.get_language_availability()
        ready = all(availability.values()) if availability else False
        if ready:
            self.language_availability_label.configure(
                text=f"✓ {len(availability)} languages ready (online voice service)"
            )
        else:
            self.language_availability_label.configure(
                text="⚠ Voice not set up — install edge-tts/langdetect/pygame"
            )

    def _on_font_size_change(self, value):
        size = int(float(value))
        self.text_widget.configure(font=("Georgia", size))

    def _set_status(self, message):
        self.status_var.set(message)

    def on_close(self):
        voice_engine.stop()
        self.destroy()


def run_app():
    app = DocuVoiceApp()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()