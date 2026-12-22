"""Liquify (forward warp) engine for the editor's base image.

The warp is kept as a backward displacement map: the output pixel at ``x``
shows the original pixel at ``x + disp[x]``.  Every brush step edits the map
only inside the brush box and the image is always resampled from the
untouched original, so repeated strokes do not blur and "restore" can bring
back the exact original pixels.
"""

from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QImage

MIN_BRUSH_SIZE = 10
MAX_BRUSH_SIZE = 600
DEFAULT_BRUSH_SIZE = 120
MIN_STRENGTH = 1
MAX_STRENGTH = 100
DEFAULT_STRENGTH = 50


def qimage_to_array(image: QImage) -> np.ndarray:
    """Copy a QImage into an (h, w, 4) uint8 array (ARGB32 byte order)."""
    img = image.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    rows = np.frombuffer(ptr, dtype=np.uint8).reshape(h, img.bytesPerLine())
    return rows[:, : w * 4].reshape(h, w, 4).copy()


def array_to_qimage(array: np.ndarray) -> QImage:
    """Detached ARGB32 QImage copy of an (h, w, 4) uint8 array."""
    arr = np.ascontiguousarray(array)
    h, w = arr.shape[:2]
    return QImage(arr.data, w, h, w * 4, QImage.Format.Format_ARGB32).copy()


def _bilinear(src: np.ndarray, xs: np.ndarray, ys: np.ndarray) -> np.ndarray:
    """Sample src (H, W, C) at float coordinates, clamping at the edges."""
    h, w = src.shape[:2]
    xs = np.clip(xs, 0.0, w - 1.0)
    ys = np.clip(ys, 0.0, h - 1.0)
    x0 = np.floor(xs).astype(np.intp)
    y0 = np.floor(ys).astype(np.intp)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = (xs - x0)[..., None].astype(np.float32)
    fy = (ys - y0)[..., None].astype(np.float32)
    top = src[y0, x0] * (1.0 - fx) + src[y0, x1] * fx
    bottom = src[y1, x0] * (1.0 - fx) + src[y1, x1] * fx
    return top * (1.0 - fy) + bottom * fy


class LiquifyEngine:
    def __init__(self, image: QImage):
        self.original = qimage_to_array(image)
        self.height, self.width = self.original.shape[:2]
        self.output = self.original.copy()
        self.disp = np.zeros((self.height, self.width, 2), dtype=np.float32)

    # -- helpers ---------------------------------------------------------
    def _box(self, cx: float, cy: float, radius: float) -> tuple[int, int, int, int] | None:
        x0 = max(0, int(math.floor(cx - radius)))
        y0 = max(0, int(math.floor(cy - radius)))
        x1 = min(self.width, int(math.ceil(cx + radius)) + 1)
        y1 = min(self.height, int(math.ceil(cy + radius)) + 1)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1, y1

    def _weights(self, box, cx: float, cy: float, radius: float, strength: float):
        x0, y0, x1, y1 = box
        ys, xs = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        d2 = ((xs - cx) ** 2 + (ys - cy) ** 2) / float(radius * radius)
        falloff = np.clip(1.0 - d2, 0.0, 1.0) ** 2
        return xs, ys, falloff * float(strength)

    def _render(self, box) -> None:
        x0, y0, x1, y1 = box
        ys, xs = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        d = self.disp[y0:y1, x0:x1]
        moved = np.any(d != 0.0, axis=2)
        patch = self.original[y0:y1, x0:x1].copy()
        if moved.any():
            sampled = _bilinear(self.original, xs + d[..., 0], ys + d[..., 1])
            patch[moved] = np.clip(np.rint(sampled[moved]), 0, 255).astype(np.uint8)
        self.output[y0:y1, x0:x1] = patch

    # -- brush steps -----------------------------------------------------
    def push(self, x0: float, y0: float, x1: float, y1: float, radius: float, strength: float) -> QRect:
        """Drag the pixels under the brush from (x0, y0) to (x1, y1).

        strength is 0..1: the share of the mouse movement the brush centre
        follows.  Returns the changed rectangle in image coordinates.
        """
        radius = max(1.0, float(radius))
        dx, dy = x1 - x0, y1 - y0
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return QRect()
        # Short sub-steps keep long, fast drags smooth.
        steps = max(1, int(math.ceil(dist / max(1.0, radius * 0.2))))
        sx, sy = dx / steps, dy / steps
        dirty = QRect()
        for i in range(1, steps + 1):
            cx, cy = x0 + sx * i, y0 + sy * i
            box = self._box(cx, cy, radius)
            if box is None:
                continue
            bx0, by0, bx1, by1 = box
            xs, ys, w = self._weights(box, cx, cy, radius, strength)
            # new_map(x) = old_map(x - w * step): sample the old map upstream.
            shifted = _bilinear(self.disp, xs - w * sx, ys - w * sy)
            shifted[..., 0] -= w * sx
            shifted[..., 1] -= w * sy
            inside = w > 0.0
            region = self.disp[by0:by1, bx0:bx1]
            region[inside] = shifted[inside]
            self._render(box)
            dirty = dirty.united(QRect(bx0, by0, bx1 - bx0, by1 - by0))
        return dirty

    def restore(self, cx: float, cy: float, radius: float, strength: float) -> QRect:
        """Fade the warp under the brush back toward the original image."""
        radius = max(1.0, float(radius))
        box = self._box(cx, cy, radius)
        if box is None:
            return QRect()
        bx0, by0, bx1, by1 = box
        _xs, _ys, w = self._weights(box, cx, cy, radius, strength)
        region = self.disp[by0:by1, bx0:bx1]
        region *= (1.0 - np.clip(w, 0.0, 1.0))[..., None]
        region[np.abs(region) < 0.02] = 0.0
        self._render(box)
        return QRect(bx0, by0, bx1 - bx0, by1 - by0)

    # -- undo support ----------------------------------------------------
    def snapshot(self, rect: QRect) -> np.ndarray:
        return self.disp[rect.top() : rect.bottom() + 1, rect.left() : rect.right() + 1].copy()

    def apply_snapshot(self, rect: QRect, data: np.ndarray) -> None:
        self.disp[rect.top() : rect.bottom() + 1, rect.left() : rect.right() + 1] = data
        self._render((rect.left(), rect.top(), rect.right() + 1, rect.bottom() + 1))

    def has_warp(self) -> bool:
        return bool(np.any(self.disp != 0.0))

    def reset(self) -> None:
        self.disp[:] = 0.0
        self.output[:] = self.original

    def output_image(self) -> QImage:
        return array_to_qimage(self.output)

    def patch_image(self, rect: QRect) -> QImage:
        return array_to_qimage(
            self.output[rect.top() : rect.bottom() + 1, rect.left() : rect.right() + 1]
        )
