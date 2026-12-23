"""Tests never call the real AI providers: extraction of scanned pages stays on Tesseract."""
import os

os.environ.setdefault("VISION_OCR_ASSIST", "false")
