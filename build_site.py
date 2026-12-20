"""Build the static viewer into docs/ (served by GitHub Pages): the images and JSON data read by the JS pages of site_src/.

usage: uv run build_site.py            all categories that have downloaded drawings
       uv run build_site.py peeler     only some categories (the index lists all of them)

Then serve the folder (the pages fetch JSON, which browsers refuse from file://):
       python -m http.server -d docs     ->  http://localhost:8000

Output:
  docs/*.html, app.js, style.css    copied from site_src/ (edit them there: no rebuild needed for
                                    a change, just re-run this script or copy the file)
  docs/data/index.json              the categories, for the index page
  docs/data/<category>.json         one category: query box data + the list of its patents
  docs/data/patent/<id>.json        one patent: figures, legends, parts, marks, text
  docs/img/<id>/                    figures at scan resolution and sheet at half of it (lossless WebP),
                                    and the small thumbnail of the category page

Sources: data/<category>/search.json + drawings.json, data/cache/extract/<id>.json,
data/cache/pdf/<id>.pdf, data/cache/text/<id>.json (OPS full text: see patent_text.py).
Images are only regenerated when their source is newer.
"""

import argparse
import shutil
import json
import os
import re
import urllib.parse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

import cpc
import patent_text as ptext
from pathlib import Path

import pymupdf
from PIL import Image

from config import CACHE, PDF, TEXT, load_categories

SITE, SRC = Path("docs"), Path("site_src")
IMG, DATA = SITE / "img", SITE / "data"
EXTRACT, FIGS, CLEAN = CACHE / "extract", CACHE / "figures", CACHE / "clean"
SHEET_MIN = 1800  # px, sheets narrower than this are not halved
THUMB_MAX = 300  # px, longest side of a thumbnail of the category page
# on the patent page the figures keep their relative sizes (as on the sheet): common scale, capped
DETAIL_SCALE, DETAIL_MAX_H = 0.3, 420

# ---------------------------------------------------------------- data

def fmt_date(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d


def clean_title(t: str) -> str:
    t = t.strip().rstrip(".,;: ")
    return t.capitalize() if t.isupper() else t


def clean_name(n: str) -> str:
    n = n.strip().rstrip(",.;: ")
    return n.title() if n.isupper() else n


def fig_sort_key(label: str):
    if label.startswith("x"):  # uncaptioned figures last
        return (2, int(label[1:] or 0), "")
    m = re.match(r"(\d+)", label)
    return (0, int(m.group(1)), label) if m else (1, 0, label)


def newer(src: Path, dst: Path) -> bool:
    return not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime


def save_bilevel(im: Image.Image, dst: Path):
    """The scans are black and white: without grays, lossless WebP is lighter than a downsized gray image."""
    im.convert("L").convert("1", dither=Image.Dither.NONE).convert("RGB").save(dst, lossless=True)


def export_figure(src: Path, dst: Path):
    if newer(src, dst):
        with Image.open(src) as im:
            save_bilevel(im, dst)


def sheet_name(figs: list[dict]) -> str:
    """The sheet is halved when the figures are there in full; otherwise it is the only image, kept whole."""
    return "sheet-half" if figs else "sheet"


def export_sheet(pid: str, dst: Path, half: bool):
    """The drawing sheet, at the scan's own resolution or half of it (still black and white: grays weigh more)."""
    src = PDF / f"{pid}.pdf"
    if newer(src, dst):
        page = pymupdf.open(src)[0]
        imgs = page.get_images()
        dpi = min(round(72 * imgs[0][2] / page.rect.width) if imgs else 300, 400)
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        if half and im.width >= SHEET_MIN:
            im = im.resize((im.width // 2, im.height // 2), Image.Resampling.LANCZOS)
        save_bilevel(im, dst)


def export_thumb(src: Path, dst: Path):
    if newer(src, dst):
        with Image.open(src) as im:
            im = im.convert("L")
            im.thumbnail((THUMB_MAX, THUMB_MAX), Image.Resampling.LANCZOS)
            im.save(dst, quality=70)


def load_extract(pid: str) -> dict:
    f = EXTRACT / f"{pid}.json"
    return json.loads(f.read_text()) if f.exists() else {}


def fig_source(f: dict) -> Path:
    """The crop to show: cleaned by extract.py (scanner marks removed, cropped again) when it could be."""
    return CLEAN / f["clean"]["file"] if f.get("clean") else FIGS / f["file"]


def fig_frame(f: dict, size) -> list[float]:
    """Where the crop shown lies on the page, in work px (extract.py crops the bbox + 6 px)."""
    if f.get("clean"):
        return f["clean"]["frame"]
    x0, y0, x1, y1 = f["bbox"]
    return [max(x0 - 6, 0), max(y0 - 6, 0), min(x1 + 6, size[0]), min(y1 + 6, size[1])]


def kept_figures(ext: dict) -> list[dict]:
    """The extracted figures to show; extract.py flags specks, rules and stray captions as junk."""
    real = [f for f in ext.get("figures", []) if not f.get("junk") and fig_source(f).exists()]
    return sorted(real, key=lambda f: fig_sort_key(f["label"]))


def thumb_source(figs: list[dict]) -> str:
    """Image shown in the lists: Fig. 1, unless it is a small detail next to the main drawing."""
    top = max((f.get("ink", 0) for f in figs), default=0)
    return next((f"fig{f['label']}" for f in figs if f.get("ink", 0) >= 0.25 * top), "sheet")


def export_images(pid: str):
    """All the images of one patent, in docs/img/<id>/."""
    out = IMG / pid
    out.mkdir(parents=True, exist_ok=True)
    figs = kept_figures(load_extract(pid))
    for f in figs:
        export_figure(fig_source(f), out / f"fig{f['label']}.webp")
    sheet = sheet_name(figs)
    export_sheet(pid, out / f"{sheet}.webp", half=bool(figs))
    main = thumb_source(figs)
    export_thumb(out / f"{main}.webp", out / f"thumb-{main}.webp")
    keep = {f"fig{f['label']}.webp" for f in figs} | {f"{sheet}.webp", f"thumb-{main}.webp"}
    for old in out.iterdir():
        if old.name not in keep:  # e.g. a figure now flagged as junk
            old.unlink()


def patent_record(p: dict) -> dict | None:
    pid = p["id"]
    if not (PDF / f"{pid}.pdf").exists():
        return None
    ext = load_extract(pid)
    header = ext.get("header", {})

    # OPS bibliographic data first; the OCR'd header fills the gaps (old US patents)
    title, title_ocr = clean_title(p.get("title", "")), False
    if not title and header.get("title"):
        title, title_ocr = clean_title(header["title"]), True
    inventor, inventor_ocr = ", ".join(clean_name(n) for n in p.get("inventors", [])), False
    if not inventor and header.get("inventor"):
        inventor, inventor_ocr = clean_name(header["inventor"]), True

    figures = []
    kept = kept_figures(ext)
    for f in kept:
        with Image.open(fig_source(f)) as im:
            ow, oh = im.size
        kd = min(DETAIL_SCALE, DETAIL_MAX_H / oh)
        figures.append({"label": f["label"], "captioned": f["captioned"], "src": f"img/{pid}/fig{f['label']}.webp",
                        "w": ow, "h": oh, "dw": round(ow * kd), "dh": round(oh * kd)})
    sheet = f"img/{pid}/{sheet_name(kept)}.webp"
    with Image.open(SITE / sheet) as im:
        sw, sh = im.size
    text = text_record(pid, ext, figures)
    return {
        "id": pid,
        "country": p["country"],
        "number": p["number"],
        "date": fmt_date(p["date"]),
        "year": int(p["date"][:4]) if p["date"] else None,
        "title": title or "Untitled",
        "title_ocr": title_ocr,
        "inventor": inventor or "Unknown inventor",
        "inventor_ocr": inventor_ocr,
        "applicant": ", ".join(clean_name(n) for n in p.get("applicants", [])),
        "cites": p.get("cites", []),
        "figures": figures,
        "thumb": f"img/{pid}/thumb-{thumb_source(kept)}.webp",
        "sheet": {"src": sheet, "w": sw, "h": sh},
        "extracted": bool(ext),
        "cpc": p.get("cpc", []),
        "uspc": p.get("uspc", []),
        "classes": [{"code": c, "chain": [n["title"] for n in cpc_chain(c) if n["title"]]} for c in p.get("cpc", [])],
        "text": text,
    }


SIGN = re.compile(r"\d{1,3}[a-z]?|\b[A-HJ-Z]\b")


def text_record(pid: str, ext: dict, figures: list[dict]) -> dict | None:
    """OPS text, figure legends, parts list, and where each part's sign is read on the drawing."""
    f = TEXT / f"{pid}.json"
    t = json.loads(f.read_text()) if f.exists() else {}
    if not any(t.values()):
        return None
    signs = [(x, ln["bbox"]) for ln in ext.get("ocr", []) if ln["kind"] == "label"
             for x in SIGN.findall(ln["text"].strip(" -.,'%"))]
    parts = ptext.parts([v["text"] for v in t.values() if v], {x for x, _ in signs})
    legends = ptext.legends(t["description"]["text"]) if t.get("description") else {}
    for fig in figures:
        fig["legend"] = legends.get(fig["label"], "") if fig["captioned"] else ""

    # marks, in % of the sheet and of the figure crop (bbox + 6 px, as extract.py crops)
    W, H = ext.get("size", (1, 1))
    # where each figure's crop lies on the page (cleaned crops are smaller than the bbox)
    boxes = {fg["label"]: fig_frame(fg, (W, H)) for fg in ext.get("figures", []) if fg.get("bbox") and not fg.get("junk")}
    for fig in figures:
        fig["marks"] = []
    byl = {fg["label"]: fg for fg in figures}
    sheet_marks = []
    for x, (x0, y0, x1, y1) in signs:
        if x not in parts:
            continue
        sheet_marks.append({"ref": x, "box": pct((x0, y0, x1, y1), (0, 0, W, H))})
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        inside = [(lab, b) for lab, b in boxes.items() if b[0] <= cx <= b[2] and b[1] <= cy <= b[3] and lab in byl]
        if inside:
            lab, b = min(inside, key=lambda lb: (lb[1][2] - lb[1][0]) * (lb[1][3] - lb[1][1]))
            byl[lab]["marks"].append({"ref": x, "box": pct((x0, y0, x1, y1), b)})

    labels = {fg["label"] for fg in figures}

    def sec(k):
        if not t.get(k):
            return None
        pars = [{"h": x} if ptext.is_heading(x) else {"p": ptext.markup(x, labels, parts)}
                for x in ptext.paragraphs(t[k]["text"])]
        return {"lang": t[k]["lang"], "pars": pars}

    abridg = None
    if t.get("abstract"):
        a = ptext.abridgment(t["abstract"]["text"])
        if a["text"]:
            abridg = {"subject": a["subject"], "html": ptext.markup(a["text"], labels, parts)}
    desc, claims = (t.get(k, {}) or {} for k in ("description", "claims"))
    return {"abridgment": abridg, "purpose": ptext.purpose(desc.get("text"), claims.get("text")), "claims": sec("claims"), "description": sec("description"),
            "parts": [{"ref": r, "name": n, "seen": any(x == r for x, _ in signs)} for r, n in parts.items()],
            "sheet_marks": sheet_marks}


def pct(b, frame) -> list[float]:
    """[left, top, width, height] of box b inside frame, in %."""
    fx0, fy0, fx1, fy1 = frame
    fw, fh = fx1 - fx0, fy1 - fy0
    pad = 4  # px, a little room around the sign
    x0, y0, x1, y1 = b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad
    return [round((x0 - fx0) / fw * 100, 2), round((y0 - fy0) / fh * 100, 2),
            round((x1 - x0) / fw * 100, 2), round((y1 - y0) / fh * 100, 2)]


def cpc_chain(code: str) -> list[dict]:
    """Nodes from the main group down to `code` (main group first)."""
    nodes = cpc.scheme(code)
    chain = []
    while code in nodes:
        chain.append(nodes[code])
        if code.endswith("/00"):  # main group: stop there
            break
        code = nodes[code]["parent"]
    return chain[::-1]


def short_title(t: str, cap: int = 48) -> str:
    """'Coffee-making apparatus with rising pipes, e.g. ...' -> 'Coffee-making apparatus with rising pipes'"""
    t = re.split(r",|;| i\.e\.| e\.g\.| \(", t)[0].strip()
    return t if len(t) <= cap else t[:cap].rsplit(" ", 1)[0] + "…"


def brief(p: dict, shown: set[str]) -> dict:
    """A patent of search.json, for the timeline's 'earliest' lists."""
    return {"id": p["id"], "year": int(p["date"][:4]), "country": p["country"],
            "title": clean_title(p.get("title", "")) or "Untitled",
            "who": ", ".join(clean_name(n) for n in (p.get("applicants") or p.get("inventors") or [])[:2]),
            "shown": p["id"] in shown}


def lanes(cat: dict, search: list[dict], roots: list[str], shown: set[str]) -> list[dict]:
    """The timeline rows: one per branch of the query's CPC codes (the children of the code when
    there is only one, else the codes themselves), plus the patents found by title only.

    Each lane: {sub, name, title, n, years: {year: n}, first: [a few earliest patents]}.
    A patent with codes in several branches is in each of them. `sub` is the CPC code the
    category page filters on (the lane and everything below it).
    """
    names = cat.get("lanes", {})
    tops = {}  # lane code -> its CPC node
    for r in roots:
        nodes = cpc.scheme(r)
        kids = nodes[r]["children"] if len(roots) == 1 else []
        for k in [r, *kids]:
            tops[k] = nodes[k]
    owner = {}  # any code in the scheme -> its lane
    for r in roots:
        nodes = cpc.scheme(r)
        for c in nodes:
            a = c
            while a and a not in tops:
                a = nodes[a]["parent"]
            if a:
                owner[c] = a

    members = {k: [] for k in tops} | {"none": []}
    for p in search:
        if not p.get("date"):
            continue
        ls = {owner[c] for c in p.get("cpc", []) if c in owner} or {"none"}
        for lane in ls:
            members[lane].append(p)

    out = []
    for k, ps in members.items():
        if not ps:
            continue
        ps.sort(key=lambda p: p["date"])
        title = tops[k]["title"] if k in tops else "No code in this group: found by its title"
        name = names.get(k) or ("found by title" if k == "none" else short_title(title))
        if k in tops and len(roots) == 1 and k == roots[0]:
            name = names.get(k) or "classified in the group itself"
        out.append({"sub": k, "name": name, "title": title, "n": len(ps),
                    "years": Counter(int(p["date"][:4]) for p in ps),
                    "first": [brief(p, shown) for p in ps[:3]]})
    out.sort(key=lambda lane: (lane["sub"] == "none", min(lane["years"])))
    return out


def load_category(slug: str, cat: dict) -> dict | None:
    d = Path("data") / slug
    if not (d / "drawings.json").exists():
        return None
    search = json.loads((d / "search.json").read_text())
    drawings = json.loads((d / "drawings.json").read_text())
    ids = {p["id"] for p in search if p["id"] in drawings and (PDF / f"{p['id']}.pdf").exists()}
    with ProcessPoolExecutor(max((os.cpu_count() or 2) // 2, 1)) as pool:
        list(pool.map(export_images, sorted(ids), chunksize=4))
    patents = [r for p in search if p["id"] in drawings and (r := patent_record(p))]
    patents.sort(key=lambda r: r["date"])
    roots = cpc.query_codes(cat["query"])
    in_scheme = {c for r in roots for c in cpc.scheme(r)}
    codes = Counter(c for p in search for c in set(p.get("cpc", [])) if c in in_scheme)
    return {"slug": slug, "name": cat["name"], "roots": roots, "codes": codes,
            "unclassified": sum(1 for p in search if not in_scheme & set(p.get("cpc", []))), "notes": cat.get("notes", ""), "query": cat["query"],
            "total": len(search), "patents": patents,
            "lanes": lanes(cat, search, roots, {p["id"] for p in patents}),
            "countries": Counter(p["country"] for p in search)}


# ---------------------------------------------------------------- json for the JS pages

def light(p: dict) -> dict:
    """What the category page needs about a patent."""
    keys = ("id", "country", "date", "year", "title", "title_ocr", "inventor", "inventor_ocr", "applicant", "thumb")
    return {k: p[k] for k in keys} | {"has_text": bool(p["text"]), "cpc": p["cpc"]}


def query_box(cat: dict) -> dict:
    """The search query explained: CPC codes with their place in the scheme, title words, dates; results."""
    q = cat["query"]
    roots = []
    for r in cat["roots"]:
        nodes = cpc.scheme(r)
        anc, a = [], nodes[r]["parent"]
        while a:
            if nodes[a]["title"]:
                anc.append({"symbol": nodes[a]["symbol"], "title": nodes[a]["title"]})
            a = nodes[a]["parent"]
        rows = []

        def walk(sym, depth):
            rows.append({"symbol": sym, "title": nodes[sym]["title"], "depth": depth, "n": cat["codes"].get(sym, 0)})
            for c in nodes[sym]["children"]:
                walk(c, depth + 1)
        walk(r, 0)
        roots.append({"symbol": r, "title": nodes[r]["title"], "path": anc[::-1], "rows": rows})
    return {
        "raw": q,
        "espacenet": "https://worldwide.espacenet.com/patent/search?q=" + urllib.parse.quote(q),
        "roots": roots,
        "words": [w.strip('"') for w in re.findall(r'ti\s*=\s*("[^"]+"|[^\s)]+)', q)],
        "dates": [("before " if op == "<" else "after " if op == ">" else "") + d
                  for op, d in re.findall(r"pd\s*([<>]?=?)\s*(\d+)", q)],
        "unclassified": cat["unclassified"],
        "countries": dict(sorted(cat["countries"].items(), key=lambda kv: -kv[1])),
    }


def category_json(cat: dict) -> dict:
    return {"slug": cat["slug"], "name": cat["name"], "notes": cat["notes"], "total": cat["total"],
            "n_figures": sum(len(p["figures"]) for p in cat["patents"]),
            "query": query_box(cat), "lanes": cat["lanes"], "patents": [light(p) for p in cat["patents"]]}


def card(slug: str, c: dict, built: dict | None) -> dict:
    """An entry of the index page."""
    out = {"slug": slug, "name": c["name"], "notes": c.get("notes", ""), "status": c.get("status", ""),
           "cpc": [{"symbol": r, "title": cpc.scheme(r)[r]["title"]} for r in cpc.query_codes(c["query"])]}
    if built and built["patents"]:
        pats = built["patents"]
        withfig = [p for p in pats if p["figures"]] or pats
        out |= {"n": len(pats), "total": built["total"], "from": pats[0]["year"], "to": pats[-1]["year"],
                "thumbs": [light(p)["thumb"] for p in withfig[:: max(len(withfig) // 5, 1)][:5]]}
    return out


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=sorted))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("categories", nargs="*")
    args = ap.parse_args()
    cats = load_categories()
    IMG.mkdir(parents=True, exist_ok=True)

    # the pages: static files, copied as they are
    shutil.copytree(SRC, SITE, dirs_exist_ok=True)
    # ?v=<mtime> on app.js / style.css, so browsers reload them after a change instead of using their cache
    for page in SRC.glob("*.html"):
        html = page.read_text()
        for asset in ("app.js", "style.css"):
            html = html.replace(f'"{asset}"', f'"{asset}?v={int((SRC / asset).stat().st_mtime)}"')
        (SITE / page.name).write_text(html)
    (SITE / ".nojekyll").touch()  # GitHub Pages: serve the files as they are

    built = {}
    for slug, c in cats.items():
        if args.categories and slug not in args.categories:
            continue
        if (b := load_category(slug, c)) is None:
            continue
        built[slug] = card(slug, c, b)
        write_json(DATA / f"{slug}.json", category_json(b))
        for p in b["patents"]:
            write_json(DATA / "patent" / f"{p['id']}.json", p)
        print(f"{slug}: {len(b['patents'])} patents, {sum(len(p['figures']) for p in b['patents'])} figures")

    # categories not rebuilt this time keep their entry in the index
    old = {}
    if (DATA / "index.json").exists():
        old = {e["slug"]: e for e in json.loads((DATA / "index.json").read_text())}
    write_json(DATA / "index.json", [built.get(slug) or old.get(slug) or card(slug, c, None) for slug, c in cats.items()])
    print("serve with: python -m http.server -d docs   ->  http://localhost:8000")


if __name__ == "__main__":
    main()
