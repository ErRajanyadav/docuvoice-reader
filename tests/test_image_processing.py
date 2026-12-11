import numpy as np
from PIL import Image

from reader_app.image_processing import (
    binarize,
    gaussian_blur,
    otsu_threshold,
    preprocess_for_ocr,
    to_grayscale,
)


def test_grayscale_shape():
    img = Image.new("RGB", (50, 30), "white")
    gray = to_grayscale(img)
    assert gray.shape == (30, 50)


def test_blur_keeps_shape_and_range():
    gray = np.random.default_rng(0).integers(0, 256, (40, 40), dtype=np.uint8)
    blurred = gaussian_blur(gray)
    assert blurred.shape == gray.shape
    assert blurred.min() >= 0 and blurred.max() <= 255


def test_otsu_separates_black_and_white():
    gray = np.array([[0, 0, 255, 255]] * 4, dtype=np.uint8)
    threshold = otsu_threshold(gray)
    assert 0 <= threshold < 255
    out = binarize(gray)
    assert set(np.unique(out)).issubset({0, 255})


def test_preprocess_returns_grayscale_image():
    img = Image.new("RGB", (400, 200), "white")
    out = preprocess_for_ocr(img)
    assert out.mode == "L"
    assert out.size[0] >= 400
