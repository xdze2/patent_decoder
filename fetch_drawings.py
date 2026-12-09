"""Download the first drawing page of each patent in data/<category>/search.json.

usage: uv run fetch_drawings.py <category> [-n N]
       (fetch at most N new patents; cached ones are skipped and not counted)

Shared cache, for all categories (everything is skipped if already present, so re-runs are free):
  data/cache/inquiry/<id>.json   OPS image inquiry (which pages exist); {} if the patent has no images
  data/cache/pdf/<id>.pdf        original drawing page, as downloaded (the only thing costing quota)
  data/cache/thumb/<id>.png      ~300px-wide thumbnail, rendered locally from the PDF
Per category:
  data/<category>/drawings.json  index: id -> drawing page, pages count, whether a DRAWINGS section is flagged
"""

import argparse
import json
from pathlib import Path

import httpx
import pymupdf

from config import INQ, PDF, THUMB, category
from ops import OpsClient, as_list

THUMB_WIDTH = 300


def inquiry(ops: OpsClient, p: dict) -> dict:
    """Cached image inquiry for a patent."""
    f = INQ / f"{p['id']}.json"
    if f.exists():
        return json.loads(f.read_text())
    r = ops.get(f"published-data/publication/docdb/{p['country']}.{p['number']}.{p['kind']}/images")
    data = {} if r.status_code == 404 else r.json()
    f.write_text(json.dumps(data))
    return data


def drawing_page(inq: dict) -> dict | None:
    """Pick the first drawing page from an inquiry result."""
    if not inq:
        return None
    instances = as_list(inq["ops:world-patent-data"]["ops:document-inquiry"]["ops:inquiry-result"]["ops:document-instance"])
    for inst in instances:
        if inst["@desc"] == "Drawing":
            return {"link": inst["@link"], "page": 1, "drawing_pages": int(inst["@number-of-pages"]), "flagged": True}
    for inst in instances:
        if inst["@desc"] == "FullDocument":
            n = int(inst["@number-of-pages"])
            for sec in as_list(inst.get("ops:document-section", [])):
                if sec["@name"] == "DRAWINGS":
                    start = int(sec["@start-page"])
                    return {"link": inst["@link"], "page": start, "drawing_pages": n - start + 1, "flagged": True}
            # no drawings section flagged (common on old DE/FR/GB): guess the last page
            return {"link": inst["@link"], "page": n, "drawing_pages": None, "flagged": False}
    return None


def make_thumb(pdf: Path, out: Path):
    page = pymupdf.open(pdf)[0]
    zoom = THUMB_WIDTH / page.rect.width
    page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY).save(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("category")
    ap.add_argument("-n", "--limit", type=int, default=None, help="max number of new PDFs to download")
    args = ap.parse_args()

    cat = category(args.category)
    search_file = cat["dir"] / "search.json"
    if not search_file.exists():
        raise SystemExit(f"{search_file} not found: run `uv run search.py {cat['slug']}` first")
    for d in (INQ, PDF, THUMB):
        d.mkdir(parents=True, exist_ok=True)
    patents = json.loads(search_file.read_text())
    ops = OpsClient(service="images")

    index, failed, downloaded, last = {}, [], 0, None
    for i, p in enumerate(patents, 1):
        pdf, thumb = PDF / f"{p['id']}.pdf", THUMB / f"{p['id']}.png"

        if not pdf.exists():
            if args.limit is not None and downloaded >= args.limit:
                break
            try:
                dp = drawing_page(inquiry(ops, p))
                if dp is None:
                    print(f"[{i}/{len(patents)}] {p['id']}: no images")
                    continue
                r = ops.get(dp["link"], params={"Range": dp["page"]}, headers={"Accept": "application/pdf"})
            except httpx.HTTPError as e:  # not cached, so retried on the next run
                print(f"[{i}/{len(patents)}] {p['id']}: FAILED ({e})")
                failed.append(p["id"])
                continue
            if r.status_code == 404:
                print(f"[{i}/{len(patents)}] {p['id']}: page not found")
                continue
            pdf.write_bytes(r.content)
            downloaded, last = downloaded + 1, r
            print(f"[{i}/{len(patents)}] {p['id']}: page {dp['page']}, {len(r.content) // 1024} KB, wait {ops.wait:.1f}s")

        if not thumb.exists():
            make_thumb(pdf, thumb)
        dp = drawing_page(json.loads((INQ / f"{p['id']}.json").read_text()))
        index[p["id"]] = {k: v for k, v in dp.items() if k != "link"}

    (cat["dir"] / "drawings.json").write_text(json.dumps(index, indent=1))
    print(f"downloaded {downloaded} new PDFs, {len(index)} patents with drawings indexed")
    if failed:
        print(f"{len(failed)} failed (re-run to retry): {' '.join(failed)}")
    if last is not None:
        print(f"weekly quota used: {ops.quota_used(last)}")


if __name__ == "__main__":
    main()
