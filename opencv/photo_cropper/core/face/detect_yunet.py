#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""YuNet (FaceDetectorYN) face detection backend.

Single responsibility: run a pre-loaded YuNet detector over an image and
return face rectangles with eye landmarks. Model downloading and detector
creation live in :mod:`.model_store`; orchestration lives in
:mod:`.detector`.

YuNet is the OpenCV 5-era replacement for the removed Caffe SSD importer:
it ships with OpenCV's main modules (``cv2.FaceDetectorYN_create``), needs
only a ~230KB ONNX file, and reports five facial landmarks (two of them
eyes) that feed rotation alignment without a Haar eye cascade.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List

from .types import EyeRect, FaceRect

if TYPE_CHECKING:
    import numpy as np

_EYE_BOX = 12


def _eye_at(x: float, y: float, width: int, height: int) -> EyeRect:
    half = _EYE_BOX // 2
    ex = int(max(0, min(x - half, width - 1)))
    ey = int(max(0, min(y - half, height - 1)))
    return EyeRect(x=ex, y=ey, width=_EYE_BOX, height=_EYE_BOX)


def detect_faces_yunet(
    image: np.ndarray,
    yunet: Any,
    *,
    min_face_size: int = 30,
    confidence_threshold: float = 0.55,
) -> List[FaceRect]:
    """Detect faces using a loaded YuNet (FaceDetectorYN) detector."""
    if yunet is None:
        return []
    if image is None or image.size == 0:
        return []

    h, w = image.shape[:2]
    if h < 2 or w < 2:
        return []

    yunet.setInputSize((int(w), int(h)))
    _, detections = yunet.detect(image)
    if detections is None or len(detections) == 0:
        return []

    faces: List[FaceRect] = []
    for entry in detections:
        values = [float(v) for v in list(entry)]
        if len(values) < 15:
            continue
        confidence = values[14]
        if confidence < confidence_threshold:
            continue
        x = int(values[0])
        y = int(values[1])
        bw = int(values[2])
        bh = int(values[3])
        if bw < min_face_size or bh < min_face_size:
            continue
        x = max(0, min(x, w - 1))
        y = max(0, min(y, h - 1))
        bw = max(0, min(bw, w - x))
        bh = max(0, min(bh, h - y))
        if bw < min_face_size or bh < min_face_size:
            continue

        # Landmarks: right eye, left eye, nose, mouth corners.
        # Rotation alignment sorts by x itself, so order does not matter.
        eye_points = sorted(
            [(values[0 + 4], values[1 + 4]), (values[2 + 4], values[3 + 4])],
            key=lambda point: point[0],
        )
        eyes = [_eye_at(ex, ey, w, h) for ex, ey in eye_points]
        faces.append(
            FaceRect(
                x=x,
                y=y,
                width=bw,
                height=bh,
                confidence=confidence,
                eyes=eyes,
            )
        )
    return faces


__all__ = ["detect_faces_yunet"]
