"""Remove the scanner's marks from a figure crop: page-side lines, black bars, dirt specks.

The ink is dilated so that each drawing becomes one large shape, and whole shapes are judged, not
single dots: the dotted shading of a drawing is part of its shape, and stays. (A plain
morphological opening would break the thin lines and the hatching.)
"""

import numpy as np
from scipy import ndimage

EDGE = 0.035  # share of the page: what is closer to its side may be a mark of the scanner
LINE_EDGE = 0.12  # long lines farther from the side than this are part of a drawing
E8 = np.ones((3, 3))


def shapes(ink: np.ndarray, r: int):
    """Connected shapes of the ink dilated by r px: (slice, ink mask in it, [x0, y0, x1, y1], ink px)."""
    if not ink.any():
        return []
    near = ndimage.distance_transform_edt(~np.pad(ink, r + 1)) <= r
    lab = ndimage.label(near, E8)[0][r + 1 : -r - 1, r + 1 : -r - 1] * ink
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        if sl is not None:
            out.append((sl, lab[sl] == i, [sl[1].start, sl[0].start, sl[1].stop, sl[0].stop]))
    return [(sl, m, b, int(m.sum())) for sl, m, b in out]


def biggest_stroke(mask: np.ndarray) -> int:
    return int(np.bincount(ndimage.label(mask, E8)[0].ravel())[1:].max())


def clean(ink: np.ndarray, k: float, origin: tuple[int, int], texts: np.ndarray) -> tuple[np.ndarray, dict]:
    """The ink without the marks, and the ink removed by each rule.

    k: px of the crop per work px; origin: crop corner, work px; texts: mask of the OCR text, work px."""
    ink, removed = ink.copy(), {}
    s = k / 2  # the lengths below are for 300 dpi
    H, W = texts.shape

    def drop(why, sl, mask, n):
        ink[sl] &= ~mask
        removed[why] = removed.get(why, 0) + n

    def on_edge(b, margin=EDGE):
        x0, y0, x1, y1 = (origin[0] + b[0] / k, origin[1] + b[1] / k, origin[0] + b[2] / k, origin[1] + b[3] / k)
        return min(x0 / W, y0 / H, 1 - x1 / W, 1 - y1 / H) < margin

    def is_text(b):
        x0, y0, x1, y1 = (int(origin[0] + b[0] / k), int(origin[1] + b[1] / k),
                          int(origin[0] + b[2] / k) + 1, int(origin[1] + b[3] / k) + 1)
        box = texts[y0:y1, x0:x1]
        return box.size > 0 and box.mean() > 0.3

    # 1. long lines along the side of the page, and solid bars, standing alone
    for sl, mask, b, n in shapes(ink, max(round(4 * s), 1)):
        w, h = b[2] - b[0], b[3] - b[1]
        lo, hi = min(w, h), max(w, h)
        if hi > 700 * s and lo < 45 * s and hi > 20 * lo and on_edge(b, LINE_EDGE):
            drop("line", sl, mask, n)
        elif n > 2500 * s * s and n / (w * h) > 0.85 and hi > 3 * lo:
            drop("bar", sl, mask, n)

    # 2. small shapes next to the large ones: dirt, and page corners along the side of the sheet
    found = shapes(ink, max(round(14 * s), 1))
    main = max((n for *_, n in found), default=0)
    for sl, mask, b, n in found:
        if n == main:
            continue
        if n < max(150 * s * s, 0.02 * main) and biggest_stroke(mask) < 60 * s * s:
            drop("specks", sl, mask, n)
        elif n < 0.1 * main and on_edge(b) and not is_text(b):
            drop("edge", sl, mask, n)
    return ink, removed
