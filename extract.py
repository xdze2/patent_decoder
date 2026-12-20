"""Extract the figures (and the header text) from the cached drawing pages.

usage: uv run extract.py <category> [--only ID ...] [--debug] [--force]
       uv run extract.py <category> --restat     clean and measure the saved crops again
                                                 (no OCR) after changing clean.py or junk()

Pipeline, per drawing page (CPU only):
  1. render the page in grayscale (work resolution: 150 dpi)
  2. OCR (RapidOCR, ONNX) -> text lines, classified as:
       header    : inventor / title / number / date, in the top part of the page
       caption   : "Fig. 1", "Fig: 2." ...
       signature : the "Witnesses" / "Inventor" block and everything below it
       label     : anything else (reference letters on the drawings)
  3. morphology: ink minus header/captions/signatures/scan borders, dilated so the
     strokes of one figure merge, then connected components = figure candidates
  4. each caption is given to the nearest candidate; candidates are cropped from a
     high-resolution render, with the ink of other candidates erased
  5. the scanner's marks are removed from each crop (see clean.py)
  6. each crop is measured (ink, biggest stroke, share of ink inside OCR text) and the
     empty ones are flagged "junk": specks, rules, stray "Fig. 1" captions, stamps...
     They stay in the cache; the site leaves them out.

Outputs (shared cache, re-runs skip what exists):
  data/cache/extract/<id>.json      header, figures (label, bbox), OCR lines
  data/cache/figures/<id>/fig<label>.png
  data/cache/clean/<id>/fig<label>.png   cleaned and cropped again, when there was something to remove
  data/cache/debug/<id>.png         (--debug) page with the detected boxes drawn on it
"""

import argparse
import json
import os
import re

import numpy as np
import pymupdf
from PIL import Image, ImageDraw
from scipy import ndimage

from clean import clean
from config import CACHE, PDF, category

EXTRACT, FIGS, DEBUG = CACHE / "extract", CACHE / "figures", CACHE / "debug"
CLEAN = CACHE / "clean"

WORK_DPI = 150  # resolution for OCR and segmentation
INK = 160  # gray level below which a pixel is ink
MERGE_RADIUS = 14  # px at WORK_DPI: strokes closer than ~2.4 mm belong to the same figure
MIN_FIG_SIDE = 40  # px at WORK_DPI: smaller candidates are noise or stray letters

# "Fig. 1", as OCR reads old engraved captions: Fig, Pig, Iig, F'ig, Fzg, BFig.1 ...
CAPTION = re.compile(r"[fpi1]['’]?[il1rz]?[gq]\W*(\d{1,2}|[a-z])\b", re.I)
SIGNATURE = re.compile(r"witness|inventor|attorney|attest", re.I)
NUMBER = re.compile(r"(?:N|IV|JV)\D{0,3}(\d{1,3}[,.]\d{3})")
DATE = re.compile(r"patent\w*\s+(.+)", re.I)


# ---------------------------------------------------------------- rendering

def render(page: pymupdf.Page, dpi: float) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w)


def native_dpi(page: pymupdf.Page) -> float:
    """DPI of the embedded scan, to crop the figures without losing detail."""
    imgs = page.get_images()
    return round(72 * imgs[0][2] / page.rect.width) if imgs else 300


# ---------------------------------------------------------------- OCR

_ocr = None


def _run_ocr(img: np.ndarray) -> list[dict]:
    global _ocr
    if _ocr is None:
        from rapidocr import RapidOCR  # slow import, only when needed

        _ocr = RapidOCR(params={"Global.log_level": "warning"})
    r = _ocr(np.stack([img] * 3, -1))
    if r.boxes is None:
        return []
    lines = []
    for box, txt, score in zip(r.boxes, r.txts, r.scores):
        x0, y0 = box.min(axis=0)
        x1, y1 = box.max(axis=0)
        lines.append({"text": txt, "score": round(float(score), 3), "bbox": [int(x0), int(y0), int(x1), int(y1)]})
    return lines


BARE_FIG = re.compile(r"^\W*[fpi1]['’]?[il1rz]?[gq]\W*$", re.I)


def complete_bare_captions(img: np.ndarray, lines: list[dict]) -> None:
    """OCR sometimes reads "Fig" and drops the number: re-read a wider box to get it."""
    h, w = img.shape
    for ln in lines:
        if not BARE_FIG.match(ln["text"]) or ln.get("rotated"):
            continue
        x0, y0, x1, y1 = ln["bbox"]
        bh = y1 - y0
        box = [max(x0 - bh // 2, 0), max(y0 - bh // 3, 0), min(x1 + 2 * bh, w), min(y1 + bh // 3, h)]
        pad = np.full((box[3] - box[1] + 2 * bh, box[2] - box[0] + 2 * bh), 255, np.uint8)
        pad[bh:-bh, bh:-bh] = img[box[1] : box[3], box[0] : box[2]]
        for r in _run_ocr(pad):
            if fig_label(r["text"]):
                ln.update(text=r["text"], bbox=box, completed=True)
                break


def ocr(img: np.ndarray) -> list[dict]:
    """OCR the page, plus passes on the page turned 90 deg both ways to catch the vertical
    "Fig. n" captions (only new captions are kept from those passes)."""
    lines = _run_ocr(img)
    h, w = img.shape
    for k in (-1, 1):  # -1: clockwise, 1: counter-clockwise
        for ln in _run_ocr(np.ascontiguousarray(np.rot90(img, k))):
            if fig_label(ln["text"]) is None:
                continue
            x0, y0, x1, y1 = ln["bbox"]
            # back to page coordinates. cw: x' = h-1-y, y' = x ; ccw: x' = y, y' = w-1-x
            box = [y0, h - 1 - x1, y1, h - 1 - x0] if k == -1 else [w - 1 - y1, x0, w - 1 - y0, x1]
            if any(rect_dist(box, o["bbox"]) == 0 and fig_label(o["text"]) for o in lines):
                continue
            # a rotated caption read as garbage by the normal pass: replace it
            lines = [o for o in lines if not (rect_dist(box, o["bbox"]) == 0 and len(o["text"]) <= 12)]
            lines.append(ln | {"bbox": box, "rotated": True})
    complete_bare_captions(img, lines)
    return lines


def fig_label(text: str) -> str | None:
    m = CAPTION.search(text) if len(text.strip()) <= 12 else None
    if not m:
        return None
    lab = m.group(1).upper()
    return {"I": "1", "L": "1", "O": "0"}.get(lab, lab) if len(lab) == 1 else lab.replace("O", "0").replace("I", "1")


def classify(lines: list[dict], height: int) -> None:
    """Tag each OCR line with a 'kind' (header / caption / signature / label), in place."""
    for ln in lines:
        ln["kind"] = "label"
        if (lab := fig_label(ln["text"])) is not None:
            ln["kind"], ln["fig"] = "caption", lab
            # erase the caption only if its box holds nothing else: no extra letters
            # ("BFig.1") and a box no bigger than its text (OCR boxes can span a drawing)
            x0, y0, x1, y1 = ln["bbox"]
            long_side, short_side = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0)
            extra = len(re.sub(r"\W", "", ln["text"])) - len(re.sub(r"\W", "", CAPTION.search(ln["text"]).group(0)))
            ln["erase"] = extra == 0 and long_side <= len(ln["text"]) * short_side * 0.9

    # signature block: from the first "Witnesses"/"Inventor" line down, in the lower half
    sig = [ln["bbox"][1] for ln in lines if SIGNATURE.search(ln["text"]) and ln["bbox"][1] > height / 2]
    sig_top = min(sig) - 10 if sig else None
    for ln in lines:
        if sig_top is not None and ln["bbox"][3] > sig_top and ln["kind"] != "caption":
            ln["kind"] = "signature"

    # header: the stack of text lines at the top of the page (stop at the first big vertical gap)
    top = sorted((ln for ln in lines if ln["kind"] == "label" and len(ln["text"].strip()) >= 4
                  and ln["bbox"][1] < height * 0.3), key=lambda ln: ln["bbox"][1])
    prev_bottom = None
    for ln in top:
        if prev_bottom is not None and ln["bbox"][1] - prev_bottom > 40:
            break
        ln["kind"] = "header"
        prev_bottom = max(prev_bottom or 0, ln["bbox"][3])

    # any other long line of text is handwriting, not drawing (signatures OCR missed, notes)
    for ln in lines:
        if ln["kind"] == "label" and sum(ch.isalnum() for ch in ln["text"]) >= 5:
            ln["kind"] = "text"
    return sig_top


def parse_header(lines: list[dict]) -> dict:
    head = [ln["text"].strip() for ln in sorted(lines, key=lambda ln: ln["bbox"][1]) if ln["kind"] == "header"]
    out, rest = {"lines": head}, []
    for t in head:
        if m := NUMBER.search(t):
            out["number"] = re.sub(r"\D", "", m.group(1))
        if m := DATE.search(t):
            out["date_text"] = m.group(1).strip(" .")
        if not NUMBER.search(t) and not DATE.search(t):
            rest.append(t)
    if rest:
        out["inventor"] = rest[0].strip(" .")
    if len(rest) > 1:
        out["title"] = rest[1].strip(" .")
    return out


# ---------------------------------------------------------------- segmentation

def disk(r: int) -> np.ndarray:
    y, x = np.ogrid[-r : r + 1, -r : r + 1]
    return x * x + y * y <= r * r


def remove_borders(ink: np.ndarray) -> np.ndarray:
    """Drop scan artefacts: long thin lines (page frame) and blobs touching the page edge."""
    lab, n = ndimage.label(ink)
    h, w = ink.shape
    drop = np.zeros(n + 1, bool)
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        bh, bw = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
        thin_long = (bw < 12 and bh > h * 0.25) or (bh < 12 and bw > w * 0.25)
        on_edge = sl[0].start <= 2 or sl[1].start <= 2 or sl[0].stop >= h - 2 or sl[1].stop >= w - 2
        drop[i] = thin_long or (on_edge and max(bh, bw) > 30)
    return ink & ~drop[lab]


def segment(img: np.ndarray, lines: list[dict], sig_top: int | None) -> list[dict]:
    """Figure candidates: [{bbox, mask_label}] at work resolution, plus the label image."""
    ink = img < INK
    # erase the text that is not part of a drawing
    for ln in lines:
        if ln["kind"] in ("header", "signature", "text") or (ln["kind"] == "caption" and ln["erase"]):
            x0, y0, x1, y1 = ln["bbox"]
            ink[max(y0 - 3, 0) : y1 + 3, max(x0 - 3, 0) : x1 + 3] = False
    if sig_top is not None:
        sig_x = [ln["bbox"] for ln in lines if ln["kind"] == "signature"]
        x0, x1 = min(b[0] for b in sig_x), max(b[2] for b in sig_x)
        ink[sig_top:, max(x0 - 20, 0) : x1 + 20] = False
    ink = remove_borders(ink)

    grown = ndimage.binary_dilation(ink, structure=disk(MERGE_RADIUS))
    lab, _ = ndimage.label(grown)
    lab = lab * ink  # keep only the real ink pixels, tagged with their group
    blobs = {}
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        if sl is None:
            continue
        sub = lab[sl]
        n_ink = int((sub == i).sum())
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        area = (y1 - y0) * (x1 - x0)
        if n_ink < 15 or (area > 1500 and n_ink / area > 0.6):  # specks, solid blots
            sub[sub == i] = 0
            continue
        blobs[i] = {"bbox": [x0, y0, x1, y1], "ink": n_ink}
    return blobs, lab


def rect_dist(a, b) -> float:
    dx = max(b[0] - a[2], a[0] - b[2], 0)
    dy = max(b[1] - a[3], a[1] - b[3], 0)
    return float(np.hypot(dx, dy))


def nearest_label(lab: np.ndarray, box, max_dist: float) -> int:
    """Label of the ink pixel closest to a box (0 if none within max_dist)."""
    x0, y0, x1, y1 = box
    m = int(max_dist)
    H, W = lab.shape
    wy0, wx0, wy1, wx1 = max(y0 - m, 0), max(x0 - m, 0), min(y1 + m, H), min(x1 + m, W)
    win = lab[wy0:wy1, wx0:wx1]
    if not win.any():
        return 0
    outside = np.ones(win.shape, bool)
    outside[max(y0 - wy0, 0) : y1 - wy0, max(x0 - wx0, 0) : x1 - wx0] = False  # distance from the box
    dist = ndimage.distance_transform_edt(outside)
    dist[win == 0] = np.inf
    j = np.unravel_index(np.argmin(dist), dist.shape)
    return int(win[j]) if dist[j] <= max_dist else 0


def build_figures(blobs: dict, lab: np.ndarray, lines: list[dict]) -> tuple[np.ndarray, list[dict]]:
    """Group the blobs into figures. Returns a figure-index image (0 = not a figure) and the figures."""
    fig_img = np.zeros(lab.shape, np.int32)
    figs = []  # {"label", "captioned"}

    def new_fig(mask, label, captioned):
        figs.append({"label": label, "captioned": captioned})
        fig_img[mask] = len(figs)

    # 1. each caption goes to the closest ink
    caps_of = {}
    for ln in lines:
        if ln["kind"] == "caption" and (b := nearest_label(lab, ln["bbox"], 250)):
            caps_of.setdefault(b, []).append(ln)

    for b, caps in caps_of.items():
        mask = lab == b
        if len(caps) == 1:
            new_fig(mask, caps[0]["fig"], True)
            continue
        # 2. several captions on one blob: figures stuck together (shared axis line...):
        #    split into finer parts and give each part to its closest caption
        parts, n = ndimage.label(ndimage.binary_dilation(mask, structure=disk(4)))
        parts = parts * mask
        owner = np.full(n + 1, -1)
        for i, sl in enumerate(ndimage.find_objects(parts), 1):
            if sl is not None:
                bb = [sl[1].start, sl[0].start, sl[1].stop, sl[0].stop]
                owner[i] = min(range(len(caps)), key=lambda c: rect_dist(bb, caps[c]["bbox"]))
        for c, ln in enumerate(caps):
            new_fig((owner[parts] == c) & mask, ln["fig"], True)

    text = np.zeros(lab.shape, bool)
    for ln in lines:
        if ln["kind"] != "caption":
            x0, y0, x1, y1 = ln["bbox"]
            text[y0:y1, x0:x1] = True

    # 3. uncaptioned blobs: small ones are stray letters / leader lines of a nearby figure,
    #    large ones are figures whose caption OCR missed
    for b, info in blobs.items():
        if b in caps_of:
            continue
        x0, y0, x1, y1 = info["bbox"]
        side = max(x1 - x0, y1 - y0)
        near = nearest_label(fig_img, info["bbox"], 60) if figs else 0
        if near and side < 120:
            fig_img[lab == b] = near
        elif side >= 80 and info["ink"] >= 400 and text[lab == b].mean() < 0.4 \
                and not (min(x1 - x0, y1 - y0) < 30 and side > 6 * min(x1 - x0, y1 - y0)):  # a line of print
            new_fig(lab == b, None, False)

    for i, f in enumerate(figs, 1):
        ys, xs = np.nonzero(fig_img == i)
        if not len(xs):  # a caption that got no part when splitting
            f["bbox"] = None
            continue
        f["bbox"] = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
    return fig_img, figs


# ---------------------------------------------------------------- junk figures

def text_mask(lines: list[dict], size) -> np.ndarray:
    w, h = size
    m = np.zeros((h, w), bool)
    for ln in lines:
        x0, y0, x1, y1 = ln["bbox"]
        m[max(y0 - 4, 0) : y1 + 4, max(x0 - 4, 0) : x1 + 4] = True
    return m


def figure_stats(crop: np.ndarray, k: float, origin: tuple[int, int], texts: np.ndarray) -> dict:
    """Measure a saved crop, back at WORK_DPI: ink pixels, ink of the biggest connected
    stroke, share of the ink inside OCR text boxes (origin: crop corner, work px),
    solid: ink share of the fullest line along the long side, edge: distance to the page edge (share of the page)."""
    im = Image.fromarray(crop)
    im = im.resize((max(round(im.width / k), 1), max(round(im.height / k), 1)))
    ink = np.asarray(im) < INK
    lab, n = ndimage.label(ink)
    ys, xs = np.nonzero(ink)
    h, w = texts.shape
    inside = texts[np.clip(ys + origin[1], 0, h - 1), np.clip(xs + origin[0], 0, w - 1)].mean() if len(xs) else 0
    ch, cw = ink.shape
    solid = ink.mean(axis=0 if ch > cw else 1).max()
    edge = min(origin[0] / w, origin[1] / h, 1 - (origin[0] + cw) / w, 1 - (origin[1] + ch) / h)
    return {"solid": round(float(solid), 2), "edge": round(edge, 3), "length": round(max(cw / w, ch / h), 2),
            "ink": int(len(xs)), "stroke": int(np.bincount(lab.ravel())[1:].max()) if n else 0,
            "text": round(float(inside), 2)}


def measure(f: dict, crop: np.ndarray, size, texts: np.ndarray) -> dict:
    """Clean a saved crop, measure what is left and flag the junk."""
    x0, y0, x1, y1 = f["bbox"]
    origin = (max(x0 - 6, 0), max(y0 - 6, 0))
    k = crop.shape[1] / (min(x1 + 6, size[0]) - origin[0])
    ink = crop < INK
    left, removed = clean(ink, k, origin, texts)
    src, dst = FIGS / f["file"], CLEAN / f["file"]
    f = {key: v for key, v in f.items() if key != "clean"}
    if removed and left.any():
        crop = np.where(ink & ~left, 255, crop).astype(np.uint8)
        ys, xs = np.nonzero(left)
        pad = int(6 * k)
        cx0, cy0 = max(int(xs.min()) - pad, 0), max(int(ys.min()) - pad, 0)
        cut = crop[cy0 : ys.max() + 1 + pad, cx0 : xs.max() + 1 + pad]
        dst.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(cut).save(dst)
        frame = [cx0, cy0, cx0 + cut.shape[1], cy0 + cut.shape[0]]  # of the new crop, in work px of the page
        f["clean"] = {"file": f["file"], "removed": removed,
                      "frame": [round(v / k + origin[i % 2], 1) for i, v in enumerate(frame)]}
    else:
        if removed:  # nothing but marks: the figure becomes junk
            crop = np.full_like(crop, 255)
        if dst.exists():  # cleaned by former rules: back to the original, which the site must copy again
            dst.unlink()
            os.utime(src)
    f |= figure_stats(crop, k, origin, texts)
    return f | {"junk": junk(f)}


def junk(f: dict) -> str | None:
    """Why a figure is not a drawing, or None. Tuned by eye on ~10k crops."""
    x0, y0, x1, y1 = f["bbox"]
    if f["ink"] < 300:
        return "empty"  # specks, a dash, a lone reference number
    if f["stroke"] < 100 or f["stroke"] < 150 and f["ink"] < 1000:
        return "dust"  # dot-matrix stamps, halftone smears, scattered numbers
    if min(x1 - x0, y1 - y0) < 12:
        return "rule"
    if f["text"] > 0.9 and f["ink"] < 2500:
        return "text"  # a caption or a word read by OCR, not a drawing
    w, h = x1 - x0, y1 - y0
    if (not f["captioned"] and f["solid"] >= 0.8 and f["edge"] < 0.05 and f["length"] > 0.35
            and max(w, h) >= 4 * min(w, h)):
        return "band"  # black strip along the side of the page, from the scanner
    return None


# ---------------------------------------------------------------- main

def process(pid: str, debug: bool = False) -> dict:
    page = pymupdf.open(PDF / f"{pid}.pdf")[0]
    img = render(page, WORK_DPI)
    lines = ocr(img)
    sig_top = classify(lines, img.shape[0])
    blobs, lab = segment(img, lines, sig_top)
    fig_img, figs = build_figures(blobs, lab, lines)

    hi = render(page, native_dpi(page))
    k = hi.shape[1] / img.shape[1]
    up = lambda a: np.asarray(Image.fromarray(a.astype(np.int32)).resize(hi.shape[::-1], Image.NEAREST))
    lab_hi, fig_hi = up(lab), up(fig_img)
    (FIGS / pid).mkdir(exist_ok=True)

    texts = text_mask(lines, img.shape[::-1])
    figures, n_unk, used = [], 0, set()
    kept = [(i, f) for i, f in enumerate(figs, 1) if f["bbox"]]
    for i, f in sorted(kept, key=lambda t: (t[1]["bbox"][1], t[1]["bbox"][0])):
        if f["label"] is None:
            n_unk += 1
            f["label"] = f"x{n_unk}"
        while f["label"] in used:  # the same caption read twice (often a misread number): 5, 5b, 5c...
            base, n = re.match(r"(.*?)([b-z]?)$", f["label"]).groups()
            f["label"] = f"{base}{chr(ord(n or 'a') + 1)}"
        used.add(f["label"])
        x0, y0, x1, y1 = (int(v * k) for v in f["bbox"])
        pad = int(6 * k)
        y0, x0 = max(y0 - pad, 0), max(x0 - pad, 0)
        y1, x1 = min(y1 + pad, hi.shape[0]), min(x1 + pad, hi.shape[1])
        crop = hi[y0:y1, x0:x1].copy()
        # erase whatever ink in the box is not part of this figure (neighbours, text, specks)
        mine = ndimage.binary_dilation(fig_hi[y0:y1, x0:x1] == i, iterations=int(2 * k))
        crop[~mine] = 255
        name = f"{pid}/fig{f['label']}.png"
        Image.fromarray(crop).save(FIGS / name)
        figures.append(measure(f | {"file": name}, crop, img.shape[::-1], texts))

    result = {"id": pid, "work_dpi": WORK_DPI, "size": list(img.shape[::-1]), "header": parse_header(lines),
              "figures": figures, "ocr": lines}
    (EXTRACT / f"{pid}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    if debug:
        draw_debug(pid, img, lines, figures)
    return result


COLORS = {"header": "blue", "caption": "green", "signature": "orange", "text": "orange", "label": "purple"}


def draw_debug(pid, img, lines, figures):
    im = Image.fromarray(img).convert("RGB")
    d = ImageDraw.Draw(im)
    for ln in lines:
        d.rectangle(ln["bbox"], outline=COLORS[ln["kind"]], width=2)
    for f in figures:
        d.rectangle(f["bbox"], outline="red" if f["captioned"] else "gray", width=3)
        d.text((f["bbox"][0] + 4, f["bbox"][1] + 2), f["label"], fill="red")
    im.save(DEBUG / f"{pid}.png")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("category")
    ap.add_argument("--only", nargs="*", help="patent ids to (re)process")
    ap.add_argument("--debug", action="store_true", help="write annotated pages to data/cache/debug/")
    ap.add_argument("--force", action="store_true", help="re-extract even if already done")
    ap.add_argument("--restat", action="store_true", help="only re-measure the saved figure crops")
    args = ap.parse_args()

    cat = category(args.category)
    index = json.loads((cat["dir"] / "drawings.json").read_text())
    for d in (EXTRACT, FIGS, DEBUG):
        d.mkdir(parents=True, exist_ok=True)

    ids = args.only or list(index)
    if args.restat:
        return restat([pid for pid in ids if (EXTRACT / f"{pid}.json").exists()])
    for i, pid in enumerate(ids, 1):
        if not args.force and not args.only and (EXTRACT / f"{pid}.json").exists():
            continue
        r = process(pid, debug=args.debug)
        h = r["header"]
        figs = ", ".join(f["label"] for f in r["figures"])
        print(f"[{i}/{len(ids)}] {pid}: {h.get('inventor', '?')} | {h.get('title', '?')} | figs: {figs}")


def remeasure(r: dict):
    texts = text_mask(r["ocr"], r["size"])
    r["figures"] = [measure(f, np.asarray(Image.open(FIGS / f["file"]).convert("L")), r["size"], texts)
                    for f in r["figures"]]


def restat(ids: list[str]):
    from collections import Counter
    reasons = Counter()
    for pid in ids:
        r = json.loads((EXTRACT / f"{pid}.json").read_text())
        remeasure(r)
        reasons.update(f["junk"] for f in r["figures"])
        (EXTRACT / f"{pid}.json").write_text(json.dumps(r, indent=1, ensure_ascii=False))
    print(f"{len(ids)} patents; figures: " + ", ".join(f"{k or 'ok'} {v}" for k, v in reasons.most_common()))


if __name__ == "__main__":
    main()
