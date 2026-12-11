"""
config.py
---------
Central place for theme colors/fonts and tunable DSP/OCR/TTS constants.
"""

import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CAPTURES_DIR = os.path.join(DATA_DIR, "captures")

os.makedirs(CAPTURES_DIR, exist_ok=True)

APP_NAME = "DocuVoice Reader"
APP_TAGLINE = "Accessible OCR + Text-to-Speech Document Reader for the Visually Impaired"


# ---------------------------------------------------------------------------
# High-contrast, large-text theme designed for low-vision users, not just
# "looks nice" — big hit targets, strong color contrast, no thin fonts.
# ---------------------------------------------------------------------------
class Theme:
    BG = "#000000"
    PANEL = "#111318"
    TEXT_AREA_BG = "#0A0A0A"
    ACCENT = "#FFD400"          # high-contrast yellow — good for low vision
    ACCENT_TEXT = "#000000"
    TEXT_PRIMARY = "#FFFFFF"
    TEXT_SECONDARY = "#CFCFCF"
    SUCCESS = "#4CD964"
    DANGER = "#FF453A"
    BORDER = "#3A3A3A"

    FONT_FAMILY = "Segoe UI"
    TITLE = (FONT_FAMILY, 20, "bold")
    SUBTITLE = (FONT_FAMILY, 12)
    LABEL = (FONT_FAMILY, 13, "bold")
    BUTTON = (FONT_FAMILY, 13, "bold")
    STATUS = (FONT_FAMILY, 11)

    # Default reading font size — deliberately large; user can scale further.
    DEFAULT_READING_FONT_SIZE = 20


# ---------------------------------------------------------------------------
# IMAGE DSP (OCR preprocessing) tuning
# ---------------------------------------------------------------------------
class ImageDSPConfig:
    # Gaussian blur kernel size (odd number) used for noise reduction before
    # thresholding. Larger = smoother/less noisy but can blur small text.
    BLUR_KERNEL_SIZE = 3
    BLUR_SIGMA = 0.8

    # Unsharp mask amount for edge/contrast sharpening after denoising.
    # 0 = no sharpening. Typical useful range: 0.3 - 1.0
    SHARPEN_AMOUNT = 0.6

    # If True, apply Otsu automatic binarization (black/white) as the final
    # step, which is what usually helps Tesseract the most on noisy photos.
    APPLY_BINARIZATION = True

    # Upscale factor applied to small images before OCR (Tesseract does much
    # better on higher-resolution text).
    MIN_DIMENSION_FOR_UPSCALE = 1000
    UPSCALE_FACTOR = 1.6


class TTSConfig:
    DEFAULT_RATE_WPM = 175
    MIN_RATE_WPM = 100
    MAX_RATE_WPM = 260
    VOLUME = 1.0


SUPPORTED_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif")
SUPPORTED_PDF_EXTS = (".pdf",)
