"""Download, for each patent in data/<category>/search.json, its first drawing page and its text.

usage: uv run fetch.py <category> [-n N] [--random N] [--only ID ...] [--since YEAR] [--until YEAR] [--skip-text US,DE]
       -n N         fetch at most N patents that need a download (cached ones are not counted)
       --random N   fetch N patents picked at random (after the --since/--until filter): a sample
                    to judge a category before downloading all of it; --seed S to repeat a pick
       --only ID    only these patents (still indexed with the others in drawings.json)
       --since/--until  only patents published in these years (inclusive)
       --skip-text  countries whose text is not asked for (default: US, OPS has no text for
                    old US patents)

Drawings: the image inquiry says which pages exist; the first drawing page is downloaded
(the only thing costing much quota) and a thumbnail rendered locally.
Text: abstract, claims and description from the OPS full-text service. Coverage depends on
the country: abridgments for GB, description + claims for many GB/FR/CH/AT and late CA ones,
nothing for old US and DE. It is the EPO's OCR of the original documents: expect noise.

Shared cache, for all categories (everything is skipped if already present, so re-runs are free):
  data/cache/inquiry/<id>.json   OPS image inquiry (which pages exist); {} if the patent has no images
  data/cache/pdf/<id>.pdf        original drawing page, as downloaded
  data/cache/thumb/<id>.png      ~300px-wide thumbnail, rendered from the PDF
  data/cache/text/<id>.json      {"abstract"|"claims"|"description": {"lang", "text"} | null}
Per category:
  data/<category>/drawings.json  index: id -> drawing page, pages count, whether a DRAWINGS section is flagged
"""

import argparse
import json
import random
import re
from pathlib import Path

import httpx
import pymupdf

from config import INQ, PDF, TEXT, THUMB, category
from ops import OpsClient, QuotaExceeded, as_list

THUMB_WIDTH = 300


# ---------------------------------------------------------------- drawings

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


def fetch_drawing(ops: OpsClient, p: dict) -> str:
    """Download the drawing page into the cache; returns a short status for the log."""
    dp = drawing_page(inquiry(ops, p))
    if dp is None:
        return "no images"
    r = ops.get(dp["link"], params={"Range": dp["page"]}, headers={"Accept": "application/pdf"})
    if r.status_code == 404:
        return "page not found"
    (PDF / f"{p['id']}.pdf").write_bytes(r.content)
    return f"drawing p.{dp['page']} {len(r.content) // 1024} KB"


# ---------------------------------------------------------------- text

def strings(x) -> list[str]:
    """Every "$" text value inside an OPS JSON fragment, in document order."""
    if isinstance(x, dict):
        return [s for k, v in x.items() if not k.startswith("@") for s in strings(v)] if "$" not in x else [x["$"]]
    if isinstance(x, list):
        return [s for v in x for s in strings(v)]
    return []


def clean(parts: list[str]) -> str:
    parts = [p for p in parts if not re.fullmatch(r"<Desc/Clms Page number \d+>", p.strip())]
    return "\n".join(re.sub(r"[ \t]+", " ", p).strip() for p in parts).strip()


def section(node) -> dict | None:
    """{"lang", "text"} from an abstract/claims/description node (a list when several languages)."""
    if node is None:
        return None
    nodes = node if isinstance(node, list) else [node]
    best = next((n for n in nodes if n.get("@lang", "").lower() == "en"), nodes[0])
    text = clean(strings({k: v for k, v in best.items() if not k.startswith("@")}))
    return {"lang": best.get("@lang", "").lower(), "text": text} if text else None


def fetch_text(ops: OpsClient, p: dict) -> str:
    """Download the abstract / claims / description into the cache; returns a short status."""
    ref = f"published-data/publication/docdb/{p['country']}.{p['number']}.{p['kind']}"
    out = {"abstract": None, "claims": None, "description": None}

    r = ops.get(f"{ref}/abstract")
    if r.status_code == 200:
        doc = r.json()["ops:world-patent-data"]["exchange-documents"]["exchange-document"]
        out["abstract"] = section(doc.get("abstract"))

    r = ops.get(f"{ref}/fulltext")  # tells which full-text parts exist
    if r.status_code == 200:
        for part in ("claims", "description"):
            if f'"{part}"' in r.text:
                rp = ops.get(f"{ref}/{part}")
                if rp.status_code == 200:
                    doc = rp.json()["ops:world-patent-data"]["ftxt:fulltext-documents"]["ftxt:fulltext-document"]
                    out[part] = section(doc.get(part))

    (TEXT / f"{p['id']}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return "text: " + (", ".join(f"{k} {v['lang']} {len(v['text'])}" for k, v in out.items() if v) or "none")


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("category")
    ap.add_argument("-n", "--limit", type=int, default=None, help="max number of patents to download")
    ap.add_argument("--only", nargs="+", default=None, help="only fetch these patent ids")
    ap.add_argument("--random", type=int, default=None, metavar="N", help="fetch N patents picked at random")
    ap.add_argument("--seed", type=int, default=None, help="random seed for --random")
    ap.add_argument("--since", type=int, default=None, help="only patents published this year or later")
    ap.add_argument("--until", type=int, default=None, help="only patents published this year or earlier")
    ap.add_argument("--skip-text", default="US", help="comma-separated countries whose text is not fetched ('' for none)")
    args = ap.parse_args()
    skip_text = {c.strip().upper() for c in args.skip_text.split(",") if c.strip()}

    cat = category(args.category)
    search_file = cat["dir"] / "search.json"
    if not search_file.exists():
        raise SystemExit(f"{search_file} not found: run `uv run search.py {cat['slug']}` first")
    for d in (INQ, PDF, THUMB, TEXT):
        d.mkdir(parents=True, exist_ok=True)
    patents = json.loads(search_file.read_text())
    if args.random is not None:
        def in_years(p):
            year = int(p["date"][:4]) if p["date"] else None
            return not (args.since and (year is None or year < args.since)
                        or args.until and (year is None or year > args.until))
        pool = [p["id"] for p in patents if in_years(p) and (args.only is None or p["id"] in args.only)]
        args.only = random.Random(args.seed).sample(pool, min(args.random, len(pool)))
        print(f"random pick of {len(args.only)} among {len(pool)} patents")
    ops_img, ops_txt = OpsClient(service="images"), OpsClient(service="retrieval")

    index, failed, fetched = {}, [], 0
    for i, p in enumerate(patents, 1):
        pdf, thumb = PDF / f"{p['id']}.pdf", THUMB / f"{p['id']}.png"
        inq = INQ / f"{p['id']}.json"
        known_empty = inq.exists() and inq.read_text() == "{}"  # inquiry said: no images
        need_drawing = not pdf.exists() and not known_empty
        need_text = p["country"] not in skip_text and not (TEXT / f"{p['id']}.json").exists()

        year = int(p["date"][:4]) if p["date"] else None
        if (args.only is not None and p["id"] not in args.only
                or args.since and (year is None or year < args.since)
                or args.until and (year is None or year > args.until)):
            need_drawing = need_text = False
        if args.limit is not None and fetched >= args.limit:
            need_drawing = need_text = False  # keep going: cached patents are still indexed
        if need_drawing or need_text:
            status = []
            try:
                if need_drawing:
                    status.append(fetch_drawing(ops_img, p))
                if need_text:
                    status.append(fetch_text(ops_txt, p))
            except QuotaExceeded as e:
                print(f"quota exceeded, stopping downloads: {e}")
                args.limit = fetched
            except httpx.HTTPError as e:  # not cached, so retried on the next run
                status.append(f"FAILED ({e})")
                failed.append(p["id"])
            fetched += 1
            print(f"[{i}/{len(patents)}] {p['id']}: {'; '.join(status)}")

        if pdf.exists():
            if not thumb.exists():
                make_thumb(pdf, thumb)
            dp = drawing_page(json.loads((INQ / f"{p['id']}.json").read_text()))
            index[p["id"]] = {k: v for k, v in dp.items() if k != "link"}

    (cat["dir"] / "drawings.json").write_text(json.dumps(index, indent=1))
    texts = [json.loads(f.read_text()) for p in patents if (f := TEXT / f"{p['id']}.json").exists()]
    print(f"fetched {fetched} patents; {len(index)} with drawings, {len(texts)} with text cached ("
          + ", ".join(f"{k}: {sum(1 for t in texts if t[k])}" for k in ("abstract", "claims", "description")) + ")")
    if failed:
        print(f"{len(failed)} failed (re-run to retry): {' '.join(failed)}")
    if ops_img.last_response is not None:
        print(f"weekly quota used: {ops_img.quota_used(ops_img.last_response)}")


if __name__ == "__main__":
    main()
