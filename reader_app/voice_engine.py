"""
voice_engine.py
----------------
Text-to-speech engine with automatic language detection, so a captured
photo/document gets read back in whatever language it was actually
written in — no manual language switch needed. Backed by Microsoft's free
edge-tts online service, which gives reliable neural voices for 17+
languages (including Hindi and Gujarati) without requiring those voices
to be installed on the user's machine.

Requires:
    pip install edge-tts langdetect pygame

Design:
  - langdetect looks at the extracted text and returns an ISO 639-1
    language code (e.g. "hi", "gu", "en").
  - That code is mapped to a specific edge-tts neural voice in
    LANGUAGE_VOICES below.
  - Text is split into speech-sized chunks (roughly sentence-by-sentence)
    so the reading pane can highlight along as it goes, exactly like the
    original single-language engine did.
  - Each chunk is synthesized to a temp MP3 (one network call per chunk)
    and played with pygame's mixer, which gives real pause/resume/stop
    control mid-sentence.

Needs internet access — if a synthesis call fails (offline, DNS issue,
service hiccup), reading stops cleanly and reports the error rather than
silently hanging.
"""

import asyncio
import os
import re
import tempfile
import threading
import time

try:
    import edge_tts
    _HAVE_EDGE_TTS = True
except ImportError:  # pragma: no cover
    _HAVE_EDGE_TTS = False

try:
    from langdetect import detect as _langdetect_detect
    from langdetect import DetectorFactory
    DetectorFactory.seed = 0  # deterministic detection results
    _HAVE_LANGDETECT = True
except ImportError:  # pragma: no cover
    _HAVE_LANGDETECT = False

try:
    import pygame
    _HAVE_PYGAME = True
except ImportError:  # pragma: no cover
    _HAVE_PYGAME = False


class VoiceEngineError(Exception):
    pass


# langdetect code -> (display name, edge-tts voice).
#
# NOTE ON VOICE NAMES: edge-tts voice availability/names can change over
# time and this list wasn't verified against a live service call. Before
# shipping, confirm/refresh these with:
#     edge-tts --list-voices | grep -i <language>
# and swap in whatever's current for any that no longer resolve.
LANGUAGE_VOICES = {
    "en":    ("English",     "en-US-AriaNeural"),
    "hi":    ("Hindi",       "hi-IN-SwaraNeural"),
    "gu":    ("Gujarati",    "gu-IN-DhwaniNeural"),
    "mr":    ("Marathi",     "mr-IN-AarohiNeural"),
    "bn":    ("Bengali",     "bn-IN-TanishaaNeural"),
    "ta":    ("Tamil",       "ta-IN-PallaviNeural"),
    "te":    ("Telugu",      "te-IN-ShrutiNeural"),
    "kn":    ("Kannada",     "kn-IN-SapnaNeural"),
    "ml":    ("Malayalam",   "ml-IN-SobhanaNeural"),
    "pa":    ("Punjabi",     "pa-IN-OjasNeural"),
    "ur":    ("Urdu",        "ur-IN-GulNeural"),
    "ne":    ("Nepali",      "ne-NP-HemkalaNeural"),
    "fr":    ("French",      "fr-FR-DeniseNeural"),
    "es":    ("Spanish",     "es-ES-ElviraNeural"),
    "de":    ("German",      "de-DE-KatjaNeural"),
    "pt":    ("Portuguese",  "pt-BR-FranciscaNeural"),
    "ru":    ("Russian",     "ru-RU-SvetlanaNeural"),
    "ar":    ("Arabic",      "ar-SA-ZariyahNeural"),
    "zh-cn": ("Chinese",     "zh-CN-XiaoxiaoNeural"),
    "ja":    ("Japanese",    "ja-JP-NanamiNeural"),
    "ko":    ("Korean",      "ko-KR-SunHiNeural"),
}
# 21 languages mapped, comfortably covering the "17+" requirement.

DEFAULT_LANGUAGE = "en"
DEFAULT_RATE_WPM = 170
_RATE_BASELINE_WPM = 170  # wpm considered "0% adjustment" for edge-tts's rate param

# Roughly how long a chunk can get before we force a split, so a single
# network call/synthesis doesn't take too long and highlighting still
# updates at a reasonable cadence.
MAX_CHUNK_CHARS = 260

_SENTENCE_SPLIT_RE = re.compile(
    r'(?<=[\.\!\?।॥])\s+|(?<=[\u0964\u0965])\s+|\n\s*\n'
    # ASCII . ! ? , Devanagari danda/double-danda (also used for Gujarati),
    # and paragraph breaks.
)


def detect_language(text: str) -> str:
    """Returns a langdetect language code for `text`, defaulting to
    DEFAULT_LANGUAGE if detection isn't possible (empty text, langdetect
    missing, or the text is too short/ambiguous to classify)."""
    sample = text.strip()
    if not sample:
        return DEFAULT_LANGUAGE
    if not _HAVE_LANGDETECT:
        return DEFAULT_LANGUAGE
    try:
        code = _langdetect_detect(sample[:1000])
    except Exception:
        return DEFAULT_LANGUAGE
    return code if code in LANGUAGE_VOICES else DEFAULT_LANGUAGE


def language_display_name(code: str) -> str:
    return LANGUAGE_VOICES.get(code, (code, None))[0]


def _split_into_chunks(text: str):
    """Splits text into speech-sized pieces, preferring sentence
    boundaries (including Devanagari/Gujarati danda punctuation) and
    falling back to a hard character-count split for runs of text with no
    punctuation at all."""
    paragraphs = [p for p in _SENTENCE_SPLIT_RE.split(text) if p and p.strip()]
    chunks = []
    for piece in paragraphs:
        piece = piece.strip()
        while len(piece) > MAX_CHUNK_CHARS:
            cut = piece.rfind(" ", 0, MAX_CHUNK_CHARS)
            if cut <= 0:
                cut = MAX_CHUNK_CHARS
            chunks.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if piece:
            chunks.append(piece)
    return chunks or ([text.strip()] if text.strip() else [])


def _rate_to_edge_percent(wpm: int) -> str:
    pct = round(((wpm - _RATE_BASELINE_WPM) / _RATE_BASELINE_WPM) * 100)
    pct = max(-50, min(100, pct))
    return f"{'+' if pct >= 0 else ''}{pct}%"


class MultilingualVoiceEngine:
    """Drop-in TTS engine: detects the language of whatever text it's
    given and reads it aloud in that language via edge-tts, or reads in a
    fixed language if the caller pins one with set_language_mode().

    Interface matches what gui.py expects from the previous single-
    language engine (is_playing, is_paused, pause/resume/stop, set_rate,
    read_text), plus a few additions for multilingual support:
    set_language_mode("auto"/<lang code>), get_language_availability(),
    get_supported_languages().
    """

    def __init__(self):
        self._language_mode = "auto"   # "auto" or a fixed LANGUAGE_VOICES key
        self._rate_wpm = DEFAULT_RATE_WPM
        self.is_playing = False
        self.is_paused = False
        self._stop_requested = False
        self._lock = threading.Lock()
        self._temp_dir = tempfile.mkdtemp(prefix="docuvoice_tts_")
        self._mixer_ready = False

        if _HAVE_PYGAME:
            try:
                pygame.mixer.init()
                self._mixer_ready = True
            except Exception as exc:
                print(f"[VoiceEngine] Could not initialize audio mixer: {exc}")

    # -- configuration ----------------------------------------------------
    def set_rate(self, wpm: int):
        self._rate_wpm = wpm

    def set_language_mode(self, mode: str):
        """`mode` is "auto" to detect per-document, or a language code
        from LANGUAGE_VOICES (e.g. "hi", "gu") to always read in that
        language regardless of what's detected."""
        self._language_mode = mode

    def get_language_availability(self) -> dict:
        """All mapped languages are available whenever the online service
        is reachable — there's nothing to "install" locally. Returns True
        for every supported code as long as the required packages are
        present; the caller can still hit a network error at read time if
        offline, which is reported through the read_text error path."""
        ok = _HAVE_EDGE_TTS and _HAVE_LANGDETECT and self._mixer_ready
        return {code: ok for code in LANGUAGE_VOICES}

    def get_supported_languages(self):
        """Returns [(code, display_name), ...] for building a language
        picker in the UI."""
        return [(code, name) for code, (name, _voice) in sorted(
            LANGUAGE_VOICES.items(), key=lambda kv: kv[1][0]
        )]

    # -- playback control ---------------------------------------------------
    def pause(self):
        if self.is_playing and not self.is_paused and self._mixer_ready:
            pygame.mixer.music.pause()
            self.is_paused = True

    def resume(self):
        if self.is_playing and self.is_paused and self._mixer_ready:
            pygame.mixer.music.unpause()
            self.is_paused = False

    def stop(self):
        with self._lock:
            self._stop_requested = True
        if self._mixer_ready:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
        self.is_playing = False
        self.is_paused = False

    # -- reading --------------------------------------------------------------
    def read_text(self, text: str, on_chunk_start=None, on_finished=None,
                  on_language_detected=None, on_error=None):
        """Reads `text` aloud. Runs entirely in a background thread — all
        callbacks fire from that thread, so callers updating Tkinter
        widgets must marshal back to the main thread themselves (as this
        app already does elsewhere with `self.after(0, ...)`).

        on_chunk_start(idx, total, chunk_text): called just before each
            chunk starts playing.
        on_finished(): called once after the last chunk finishes, or
            immediately if there was nothing to read / an error occurred.
        on_language_detected(code, display_name): called once, right after
            language detection, before the first chunk is synthesized.
        on_error(message): called if synthesis or playback fails partway
            through (e.g. lost internet connection). Reading stops after
            this fires; on_finished still fires afterward.
        """
        if not text.strip():
            if on_finished:
                on_finished()
            return

        missing = []
        if not _HAVE_EDGE_TTS:
            missing.append("edge-tts")
        if not _HAVE_PYGAME or not self._mixer_ready:
            missing.append("pygame (audio playback)")
        if missing:
            message = f"Missing/unavailable: {', '.join(missing)}. Run: pip install {' '.join(m.split()[0] for m in missing)}"
            if on_error:
                on_error(message)
            if on_finished:
                on_finished()
            return

        with self._lock:
            self._stop_requested = False
        self.is_playing = True
        self.is_paused = False

        thread = threading.Thread(
            target=self._read_job,
            args=(text, on_chunk_start, on_finished, on_language_detected, on_error),
            daemon=True,
        )
        thread.start()

    def _read_job(self, text, on_chunk_start, on_finished, on_language_detected, on_error):
        try:
            if self._language_mode == "auto":
                lang_code = detect_language(text)
            else:
                lang_code = self._language_mode if self._language_mode in LANGUAGE_VOICES else DEFAULT_LANGUAGE

            display_name, voice = LANGUAGE_VOICES[lang_code]
            if on_language_detected:
                on_language_detected(lang_code, display_name)

            chunks = _split_into_chunks(text)
            total = len(chunks)
            rate_str = _rate_to_edge_percent(self._rate_wpm)

            for idx, chunk in enumerate(chunks):
                if self._stop_requested:
                    break

                try:
                    audio_path = self._synthesize(chunk, voice, rate_str, idx)
                except Exception as exc:
                    if on_error:
                        on_error(f"Couldn't generate speech ({display_name}): {exc}")
                    break

                if self._stop_requested:
                    self._cleanup_file(audio_path)
                    break

                if on_chunk_start:
                    on_chunk_start(idx, total, chunk)

                self._play_and_wait(audio_path)
                self._cleanup_file(audio_path)

                if self._stop_requested:
                    break
        finally:
            self.is_playing = False
            self.is_paused = False
            if on_finished:
                on_finished()

    def _synthesize(self, chunk_text: str, voice: str, rate_str: str, idx: int) -> str:
        out_path = os.path.join(self._temp_dir, f"chunk_{idx}_{int(time.time() * 1000)}.mp3")

        async def _run():
            communicator = edge_tts.Communicate(chunk_text, voice, rate=rate_str)
            await communicator.save(out_path)

        asyncio.run(_run())
        return out_path

    def _play_and_wait(self, audio_path: str):
        pygame.mixer.music.load(audio_path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy() or self.is_paused:
            if self._stop_requested:
                pygame.mixer.music.stop()
                break
            time.sleep(0.05)

    def _cleanup_file(self, path):
        try:
            os.remove(path)
        except OSError:
            pass


# Module-level singleton, matching how the rest of the app imports and
# uses `voice_engine` as a ready-to-use object rather than a class.
voice_engine = MultilingualVoiceEngine()