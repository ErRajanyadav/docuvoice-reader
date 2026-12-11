# DocuVoice Reader — Accessible OCR + Text-to-Speech Document Reader

A desktop application for visually impaired users: point it at a photo, scan, or PDF of a
document, and it reads the text aloud. High-contrast large-text GUI, full keyboard control,
adjustable reading speed, and real pause/resume.

## Preview

![Main window](docs/screenshots/main-window.png)

![Library](docs/screenshots/library.png)

![Processing monitor](docs/screenshots/processing-monitor.png)

![Camera capture](docs/screenshots/camera-capture.png)

![Phone capture](docs/screenshots/phone-capture.png)

![DSP before and after](docs/screenshots/dsp-before-after.png)

## Where DSP shows up

The image DSP pipeline in `reader_app/image_processing.py` runs before OCR. It is implemented
from scratch with NumPy (no OpenCV filters):

1. **Grayscale conversion** — 3-channel color signal reduced to 1 channel
2. **Gaussian blur** — a real 2D convolution (separable kernel) that suppresses camera noise
3. **Unsharp masking** — `sharpened = original + amount × (original − blurred)`
4. **Contrast stretching** — histogram remapping so poorly exposed scans use the full range
5. **Otsu's method** — automatic thresholding, implemented from scratch, separating text
   pixels from background before Tesseract runs

See it working:

```python
from PIL import Image
from reader_app.image_processing import preprocess_for_ocr

cleaned = preprocess_for_ocr(Image.open("your_photo.jpg"))
cleaned.save("cleaned_preview.png")
```

## Features

- High-contrast, large-text GUI built for low-vision users
- Full keyboard control: `Ctrl+O` open, `Space` read, `P` pause/resume, `Esc` stop,
  `Ctrl+L` library, `Ctrl+K` camera, `Ctrl+P` phone camera, `Ctrl+M` processing monitor
- Adjustable reading speed (100–260 words/minute) and text size (12–40pt)
- Images (PNG/JPG/BMP/TIFF) and PDFs — text PDFs extract instantly, scanned PDFs fall
  back to OCR page by page
- Auto-read on open (toggleable); opening a new document stops the old reading first
- Local SQLite document library — reopening the same file loads saved text instantly
  instead of re-running OCR; browse, search, and delete from the Library
- True pause/resume, with live highlighting of the section being read
- Multi-language reading — language is auto-detected (`langdetect`) and read with a
  matching neural voice (English, Hindi, Gujarati, and more), with manual override
- Live camera capture from a webcam or a phone camera over WiFi (IP Webcam / DroidCam URL)

## Honest limitations

- **Reading aloud needs internet.** Speech uses Microsoft's free edge-tts online service.
  OCR and the document library work fully offline; only the voice needs a connection.
- OCR quality depends on photo quality and on Tesseract language packs being installed
  (Hindi OCR needs the `hin` pack).
- This is a reading aid, not a replacement for a full screen reader (NVDA, JAWS, VoiceOver).

## Installation

System binaries are needed in addition to Python packages: Tesseract OCR and Poppler.

**One command:**

```bash
bash install.sh        # Linux / macOS
install.bat            # Windows
```

**Manual (Ubuntu/Debian):**

```bash
sudo apt-get install -y python3-tk tesseract-ocr tesseract-ocr-hin poppler-utils
pip install -r requirements.txt
```

**Manual (Windows):** install Tesseract OCR (check "Hindi" in language data) and Poppler,
add both to PATH, then `pip install -r requirements.txt`.

## Run

```bash
python main.py
```

## Project structure

```
DocuVoice-Reader/
├── main.py                      # Entry point
├── install.sh / install.bat     # One-command setup
├── requirements.txt
├── data/                        # Created at runtime: documents.db, captures/
└── reader_app/
    ├── config.py                # Theme + DSP/OCR/TTS tuning constants
    ├── image_processing.py      # IMAGE DSP: blur, sharpen, contrast, Otsu threshold
    ├── ocr_engine.py            # Routes images/PDFs to OCR or direct text extraction
    ├── voice_engine.py          # Language detection + edge-tts speech + playback control
    ├── database.py              # SQLite storage: save/search/reopen past documents
    ├── camera_capture.py        # Webcam / phone-camera capture dialog
    ├── processing_monitor.py    # Live stage-by-stage processing log window
    └── gui.py                   # Accessible Tkinter interface + Library browser
```

Your documents, captures, and database stay on your machine and are excluded from version
control via `.gitignore` — never commit the `data/` folder.

## Tests

```bash
python -m pytest tests/
```

## Keywords

OCR text to speech python, accessible document reader, visually impaired software,
tesseract ocr python, image preprocessing DSP, tkinter GUI app, document scanner reader.
