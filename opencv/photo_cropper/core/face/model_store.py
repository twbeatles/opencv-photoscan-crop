#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DNN model acquisition for face detection.

Single responsibility: locate, download (with checksum), and cache the
YuNet face-detector model file. No detection logic here.
"""

import hashlib
import logging
import os
import platform
import tempfile
import urllib.request
from typing import Optional

logger = logging.getLogger(__name__)


# Shared DNN confidence threshold (YuNet score cutoff).
DNN_CONFIDENCE_THRESHOLD = 0.55

DNN_BACKEND_YUNET = "yunet"
DNN_BACKEND_HAAR = "haar"

# YuNet face detector (opencv_zoo, ~230KB ONNX). SHA-256 verified
# 2026-11-29 against the upstream file.
YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_MODEL_SHA256 = (
    "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
)
YUNET_MODEL_FILENAME = "face_detection_yunet_2023mar.onnx"


def get_model_cache_dir() -> str:
    """Get OS-specific model cache directory."""
    system = platform.system()
    home = os.path.expanduser("~")
    if system == "Windows":
        base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA") or home
    elif system == "Darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")

    model_dir = os.path.join(base, "PhotoCropper", "models")
    os.makedirs(model_dir, exist_ok=True)
    return model_dir


def _sha256_file(path: str) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().lower()
    except Exception:
        return None


def is_valid_model_file(path: str, expected_sha256: str) -> bool:
    if not path or not os.path.exists(path):
        return False
    actual = _sha256_file(path)
    return actual == expected_sha256.lower()


def download_file_atomic(
    url: str,
    dest_path: str,
    expected_sha256: str,
    timeout: int = 20,
) -> None:
    """Download and atomically replace target file after checksum validation."""
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=os.path.basename(dest_path) + ".",
        suffix=".tmp",
        dir=os.path.dirname(dest_path),
    )
    os.close(fd)
    try:
        hasher = hashlib.sha256()
        with (
            urllib.request.urlopen(url, timeout=timeout) as response,
            open(tmp_path, "wb") as out,
        ):
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)

        digest = hasher.hexdigest().lower()
        if digest != expected_sha256.lower():
            raise ValueError(
                f"Checksum mismatch for {os.path.basename(dest_path)}: {digest}"
            )

        os.replace(tmp_path, dest_path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def ensure_model_file(
    dest_path: str,
    url: str,
    expected_sha256: str,
) -> str:
    """Ensure model file exists and checksum is valid."""
    if is_valid_model_file(dest_path, expected_sha256):
        return dest_path

    if os.path.exists(dest_path):
        try:
            os.remove(dest_path)
        except Exception:
            pass

    download_file_atomic(url, dest_path, expected_sha256)
    return dest_path


def is_yunet_available() -> bool:
    """Whether the YuNet detector API exists in this OpenCV build."""
    try:
        import cv2
    except Exception:
        return False
    return getattr(cv2, "FaceDetectorYN_create", None) is not None


def ensure_yunet_model() -> str:
    """Ensure the YuNet ONNX model file exists locally (verified)."""
    offline = os.environ.get("PHOTOCROPPER_OFFLINE", "").strip().lower()
    if offline in {"1", "true", "yes", "on"}:
        raise RuntimeError("offline mode: YuNet model download disabled")

    model_dir = get_model_cache_dir()
    model_path = os.path.join(model_dir, YUNET_MODEL_FILENAME)
    return ensure_model_file(model_path, YUNET_MODEL_URL, YUNET_MODEL_SHA256)


__all__ = [
    "DNN_CONFIDENCE_THRESHOLD",
    "get_model_cache_dir",
    "is_valid_model_file",
    "download_file_atomic",
    "ensure_model_file",
    "is_yunet_available",
    "ensure_yunet_model",
    "DNN_BACKEND_YUNET",
    "DNN_BACKEND_HAAR",
    "YUNET_MODEL_URL",
    "YUNET_MODEL_SHA256",
    "YUNET_MODEL_FILENAME",
]
