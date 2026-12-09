"""Extract the figures (and the header text) from the cached drawing pages.

usage: uv run extract.py <category> [--only ID ...] [--debug]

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

Outputs (shared cache, re-runs skip what exists):
  data/cache/extract/<id>.json      header, figures (label, bbox), OCR lines
  data/cache/figures/<id>-fig<label>.png
  data/cache/debug/<id>.png         (--debug) page with the detected boxes drawn on it
"""

import argparse
import json
import re

import numpy as np
import pymupdf
from PIL import Image, ImageDraw
from scipy import ndimage

from config import CACHE, PDF, category

EXTRACT, FIGS, DEBUG = CACHE / "extract", CACHE / "figures", CACHE / "debug"

WORK_DPI = 150  # resolution for OCR and segmentation
INK = 160  # gray level below which a pixel is ink
MERGE_RADIUS = 14  # px at WORK_DPI: strokes closer than ~2.4 mm belong to the same figure
MIN_FIG_SIDE = 40  # px at WORK_DPI: smaller candidates are noise or stray letters

CAPTION = re.compile(r"^\s*f[il1]g[\s.:,;]*([0-9IlO]{1,2}|[A-Z])?\b", re.I)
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


def ocr(img: np.ndarray) -> list[dict]:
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


def fig_label(text: str) -> str | None:
    m = CAPTION.match(text)
    if not m:
        return None
    lab = (m.group(1) or "?").upper()
    return {"I": "1", "L": "1", "O": "0"}.get(lab, lab) if len(lab) == 1 else lab.replace("O", "0").replace("I", "1")


def classify(lines: list[dict], height: int) -> None:
    """Tag each OCR line with a 'kind' (header / caption / signature / label), in place."""
    for ln in lines:
        ln["kind"] = "label"
        if (lab := fig_label(ln["text"])) is not None:
            ln["kind"], ln["fig"] = "caption", lab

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
        if ln["kind"] in ("header", "caption", "signature"):
            x0, y0, x1, y1 = ln["bbox"]
            ink[max(y0 - 3, 0) : y1 + 3, max(x0 - 3, 0) : x1 + 3] = False
    if sig_top is not None:
        sig_x = [ln["bbox"] for ln in lines if ln["kind"] == "signature"]
        x0, x1 = min(b[0] for b in sig_x), max(b[2] for b in sig_x)
        ink[sig_top:, max(x0 - 20, 0) : x1 + 20] = False
    ink = remove_borders(ink)

    grown = ndimage.binary_dilation(ink, structure=disk(MERGE_RADIUS))
    lab, n = ndimage.label(grown)
    lab = lab * ink  # keep only the real ink pixels, tagged with their group
    cands = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        if sl is None:
            continue
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        if max(y1 - y0, x1 - x0) < MIN_FIG_SIDE:
            continue
        cands.append({"id": i, "bbox": [x0, y0, x1, y1], "ink": int((lab[sl] == i).sum())})
    return cands, lab


def rect_dist(a, b) -> float:
    dx = max(b[0] - a[2], a[0] - b[2], 0)
    dy = max(b[1] - a[3], a[1] - b[3], 0)
    return float(np.hypot(dx, dy))


def assign_captions(cands: list[dict], lines: list[dict]) -> None:
    for ln in lines:
        if ln["kind"] != "caption" or not cands:
            continue
        best = min(cands, key=lambda c: rect_dist(c["bbox"], ln["bbox"]))
        best.setdefault("captions", []).append(ln["fig"])


# ---------------------------------------------------------------- main

def process(pid: str, debug: bool = False) -> dict:
    page = pymupdf.open(PDF / f"{pid}.pdf")[0]
    img = render(page, WORK_DPI)
    lines = ocr(img)
    sig_top = classify(lines, img.shape[0])
    cands, lab = segment(img, lines, sig_top)
    assign_captions(cands, lines)

    hi_dpi = native_dpi(page)
    hi = render(page, hi_dpi)
    k = hi.shape[1] / img.shape[1]
    lab_hi = np.asarray(Image.fromarray(lab.astype(np.int32)).resize(hi.shape[::-1], Image.NEAREST))

    figures = []
    for n, c in enumerate(sorted(cands, key=lambda c: (c["bbox"][1], c["bbox"][0]))):
        caps = c.get("captions", [])
        label = "+".join(caps) if caps else f"x{n}"
        x0, y0, x1, y1 = (int(v * k) for v in c["bbox"])
        pad = int(6 * k)
        y0, x0 = max(y0 - pad, 0), max(x0 - pad, 0)
        y1, x1 = min(y1 + pad, hi.shape[0]), min(x1 + pad, hi.shape[1])
        crop = hi[y0:y1, x0:x1].copy()
        other = lab_hi[y0:y1, x0:x1]
        # erase the ink belonging to other figures (dilated a bit to catch antialiasing)
        foreign = ndimage.binary_dilation((other > 0) & (other != c["id"]), iterations=2)
        crop[foreign & (crop < 250)] = 255
        name = f"{pid}-fig{label}.png"
        Image.fromarray(crop).save(FIGS / name)
        figures.append({
            "label": label,
            "captioned": bool(caps),
            "merged": len(caps) > 1,  # several captions on one blob: probably 2 figures stuck together
            "bbox": c["bbox"],
            "file": name,
        })

    result = {"id": pid, "work_dpi": WORK_DPI, "size": list(img.shape[::-1]), "header": parse_header(lines),
              "figures": figures, "ocr": lines}
    (EXTRACT / f"{pid}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))
    if debug:
        draw_debug(pid, img, lines, figures)
    return result


COLORS = {"header": "blue", "caption": "green", "signature": "orange", "label": "purple"}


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
    args = ap.parse_args()

    cat = category(args.category)
    index = json.loads((cat["dir"] / "drawings.json").read_text())
    for d in (EXTRACT, FIGS, DEBUG):
        d.mkdir(parents=True, exist_ok=True)

    ids = args.only or list(index)
    for i, pid in enumerate(ids, 1):
        if not args.force and not args.only and (EXTRACT / f"{pid}.json").exists():
            continue
        r = process(pid, debug=args.debug)
        h = r["header"]
        figs = ", ".join(f["label"] + ("(merged)" if f["merged"] else "") for f in r["figures"])
        print(f"[{i}/{len(ids)}] {pid}: {h.get('inventor', '?')} | {h.get('title', '?')} | figs: {figs}")


if __name__ == "__main__":
    main()
