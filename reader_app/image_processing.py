"""
image_processing.py
--------------------
This module is the clearest, most literal "DSP" in the whole project: an
image is a 2D signal, and every function below is a classic digital signal
processing operation applied to that signal before handing it to the OCR
engine. Better-conditioned input pixels -> dramatically better OCR accuracy
on real-world photos of documents (uneven lighting, camera noise, low
contrast, small text).

Pipeline (see `preprocess_for_ocr`):
    1. Grayscale conversion         - reduce 3-channel color signal to 1-channel
    2. Upscaling (if small)         - interpolation to increase effective resolution
    3. Gaussian blur (convolution)  - suppress high-frequency sensor/JPEG noise
    4. Unsharp masking              - re-emphasize edges/text strokes after denoising
    5. Contrast stretching          - remap the histogram to use the full 0-255 range
    6. Otsu binarization            - automatic global threshold -> clean black/white text

Steps 3-6 are implemented directly with numpy (no OpenCV dependency), so the
DSP math is fully visible and inspectable in this file.
"""

import numpy as np
from PIL import Image

from .config import ImageDSPConfig


# ---------------------------------------------------------------------------
# 1. Grayscale
# ---------------------------------------------------------------------------
def to_grayscale(image: Image.Image) -> np.ndarray:
    """Convert a PIL image to a single-channel float64 numpy array (0-255)."""
    gray = image.convert("L")
    return np.asarray(gray, dtype=np.float64)


# ---------------------------------------------------------------------------
# 2. Upscaling
# ---------------------------------------------------------------------------
def upscale_if_small(image: Image.Image) -> Image.Image:
    """Tesseract accuracy drops sharply below ~1000px on the smaller side."""
    w, h = image.size
    if min(w, h) < ImageDSPConfig.MIN_DIMENSION_FOR_UPSCALE:
        factor = ImageDSPConfig.UPSCALE_FACTOR
        return image.resize((int(w * factor), int(h * factor)), Image.LANCZOS)
    return image


# ---------------------------------------------------------------------------
# 3. Gaussian blur via explicit 2D convolution (real DSP, not a library call)
# ---------------------------------------------------------------------------
def _gaussian_kernel_1d(size: int, sigma: float) -> np.ndarray:
    ax = np.arange(-(size // 2), size // 2 + 1, dtype=np.float64)
    kernel = np.exp(-(ax ** 2) / (2 * sigma ** 2))
    return kernel / kernel.sum()


def _convolve_2d_separable(signal: np.ndarray, kernel_1d: np.ndarray) -> np.ndarray:
    """
    Separable 2D convolution: convolve columns then rows with the same 1D
    kernel. This is exactly how Gaussian blur is implemented in real DSP/
    image-processing libraries (separability turns an O(k^2) 2D convolution
    into two much cheaper O(k) 1D convolutions).
    """
    signal = np.asarray(signal, dtype=np.float64)
    pad = len(kernel_1d) // 2
    padded = np.pad(signal, pad, mode="reflect")  # pads both H and W by `pad`

    # Horizontal pass: convolve along axis=1 (columns)
    temp = np.zeros_like(padded)
    for i, w in enumerate(kernel_1d):
        temp += w * np.roll(padded, i - pad, axis=1)
    temp = temp[:, pad:-pad]  # trim column padding -> shape (H+2pad, W)

    # Vertical pass: convolve along axis=0 (rows)
    out = np.zeros_like(temp)
    for i, w in enumerate(kernel_1d):
        out += w * np.roll(temp, i - pad, axis=0)
    out = out[pad:-pad, :]  # trim row padding -> shape (H, W)

    return out


def gaussian_blur(gray: np.ndarray, size: int = None, sigma: float = None) -> np.ndarray:
    size = size or ImageDSPConfig.BLUR_KERNEL_SIZE
    sigma = sigma or ImageDSPConfig.BLUR_SIGMA
    if size < 2:
        return gray
    kernel = _gaussian_kernel_1d(size, sigma)
    return _convolve_2d_separable(gray, kernel)


# ---------------------------------------------------------------------------
# 4. Unsharp masking (classic sharpening filter)
# ---------------------------------------------------------------------------
def unsharp_mask(gray: np.ndarray, blurred: np.ndarray, amount: float = None) -> np.ndarray:
    """
    sharpened = original + amount * (original - blurred)
    Re-adds high-frequency detail (edges/strokes) that survived the blur,
    boosted by `amount`, which crisps up thin text strokes.
    """
    amount = ImageDSPConfig.SHARPEN_AMOUNT if amount is None else amount
    if amount <= 0:
        return gray
    high_freq = gray - blurred
    sharpened = gray + amount * high_freq
    return np.clip(sharpened, 0, 255)


# ---------------------------------------------------------------------------
# 5. Contrast stretching (histogram remapping)
# ---------------------------------------------------------------------------
def contrast_stretch(gray: np.ndarray, low_pct: float = 2.0, high_pct: float = 98.0) -> np.ndarray:
    """
    Linearly remaps pixel intensities so the [low_pct, high_pct] percentile
    range of the histogram spans the full 0-255 range. This fixes washed-out
    or under-exposed photos of documents (uneven lighting/glare/shadow).
    """
    lo = np.percentile(gray, low_pct)
    hi = np.percentile(gray, high_pct)
    if hi - lo < 1e-6:
        return gray
    stretched = (gray - lo) * (255.0 / (hi - lo))
    return np.clip(stretched, 0, 255)


# ---------------------------------------------------------------------------
# 6. Otsu's method for automatic global binarization (implemented from scratch)
# ---------------------------------------------------------------------------
def otsu_threshold(gray: np.ndarray) -> float:
    """
    Otsu's algorithm picks the intensity threshold that minimizes
    within-class variance (equivalently maximizes between-class variance)
    between the "text" and "background" pixel populations, computed purely
    from the image's own histogram. This is the textbook DSP technique for
    turning a grayscale scan into clean black/white text.
    """
    hist, _ = np.histogram(gray.astype(np.uint8), bins=256, range=(0, 256))
    hist = hist.astype(np.float64)
    total = hist.sum()
    if total == 0:
        return 128.0

    sum_total = np.dot(np.arange(256), hist)
    sum_bg, weight_bg = 0.0, 0.0
    max_between_variance = -1.0
    best_threshold = 128

    for t in range(256):
        weight_bg += hist[t]
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break

        sum_bg += t * hist[t]
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_total - sum_bg) / weight_fg

        between_variance = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if between_variance > max_between_variance:
            max_between_variance = between_variance
            best_threshold = t

    return float(best_threshold)


def binarize(gray: np.ndarray) -> np.ndarray:
    threshold = otsu_threshold(gray)
    return np.where(gray >= threshold, 255, 0).astype(np.uint8)


# ---------------------------------------------------------------------------
# Full pipeline
# ---------------------------------------------------------------------------
def preprocess_for_ocr(image: Image.Image) -> Image.Image:
    """
    Runs the complete DSP preprocessing pipeline and returns a cleaned-up
    PIL image ready for OCR. Every step above is applied in sequence.
    """
    image = upscale_if_small(image)
    gray = to_grayscale(image)

    blurred = gaussian_blur(gray)
    sharpened = unsharp_mask(gray, blurred)
    stretched = contrast_stretch(sharpened)

    if ImageDSPConfig.APPLY_BINARIZATION:
        final = binarize(stretched)
    else:
        final = stretched.astype(np.uint8)

    return Image.fromarray(final)
