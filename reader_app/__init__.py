"""
DocuVoice Reader
================
An accessible desktop document reader for visually impaired users.
Combines OCR (Optical Character Recognition) with Text-to-Speech.

Image DSP is applied before OCR: the scanned page/photo is filtered
(denoise, sharpen, contrast stretch, Otsu binarization) so text
recognition is far more accurate on real-world photos and scans.
Speech is synthesized with the online edge-tts service, so reading
aloud needs an internet connection.
"""

__version__ = "1.1.0"
