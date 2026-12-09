"""Search EPO OPS for the patents of a category and save the list to data/<category>/search.json.

usage: uv run search.py <category>            full search (max 2000 results)
       uv run search.py <category> --count    only print the number of results (1 cheap request)
       uv run search.py --list                show the categories from categories.toml
"""

import argparse
import json

from config import category, load_categories
from ops import OpsClient, as_list


def parse(doc: dict) -> dict:
    """Pull the few fields we need out of an OPS exchange-document."""
    bib = doc["bibliographic-data"]
    ref = bib["publication-reference"]["document-id"]
    docdb = next(d for d in as_list(ref) if d["@document-id-type"] == "docdb")

    titles = as_list(bib.get("invention-title", []))
    title = next((t["$"] for t in titles if t.get("@lang") == "en"), titles[0]["$"] if titles else "")

    inventors = as_list(bib.get("parties", {}).get("inventors", {}).get("inventor", []))
    names = [i["inventor-name"]["name"]["$"] for i in inventors if i.get("@data-format") == "original"]
    names = names or [i["inventor-name"]["name"]["$"] for i in inventors]

    cpc, uspc = [], []
    for c in as_list(bib.get("patent-classifications", {}).get("patent-classification", [])):
        scheme = c["classification-scheme"]["@scheme"]
        if scheme.startswith("CPC"):
            code = "".join(c[k]["$"] for k in ("section", "class", "subclass", "main-group")) + "/" + c["subgroup"]["$"]
            cpc += [code] if code not in cpc else []
        elif scheme == "UC":  # old US classification, assigned by the USPTO
            uspc.append(c["classification-symbol"]["$"])

    return {
        "id": f'{docdb["country"]["$"]}{docdb["doc-number"]["$"]}{docdb["kind"]["$"]}',
        "country": docdb["country"]["$"],
        "number": docdb["doc-number"]["$"],
        "kind": docdb["kind"]["$"],
        "date": docdb.get("date", {}).get("$", ""),
        "title": title,
        "inventors": names,
        "cpc": cpc,
        "uspc": uspc,
    }


def count(ops: OpsClient, query: str) -> int:
    r = ops.get("published-data/search", params={"q": query}, headers={"X-OPS-Range": "1-1"})
    return 0 if r.status_code == 404 else int(r.json()["ops:world-patent-data"]["ops:biblio-search"]["@total-result-count"])


def search(ops: OpsClient, query: str) -> list[dict]:
    results, start, total = [], 1, None
    while total is None or start <= min(total, 2000):
        r = ops.get("published-data/search/biblio", params={"q": query}, headers={"X-OPS-Range": f"{start}-{start + 99}"})
        if r.status_code == 404:
            return []
        sr = r.json()["ops:world-patent-data"]["ops:biblio-search"]
        total = int(sr["@total-result-count"])
        for d in as_list(sr["ops:search-result"]["exchange-documents"]):
            results.append(parse(d["exchange-document"]))
        print(f"fetched {len(results)}/{total}")
        start += 100
    if total > 2000:
        print(f"WARNING: {total} results, OPS only returns the first 2000: narrow the query")
    return sorted(results, key=lambda p: p["date"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("category", nargs="?")
    ap.add_argument("--count", action="store_true", help="only count results")
    ap.add_argument("--list", action="store_true", help="list categories")
    args = ap.parse_args()

    if args.list or not args.category:
        for slug, c in load_categories().items():
            print(f"{slug:18s} {c.get('status', ''):12s} {c['query']}")
        return

    cat = category(args.category)
    ops = OpsClient(service="search")
    if args.count:
        print(f"{cat['slug']}: {count(ops, cat['query'])} results for {cat['query']}")
        return

    results = search(ops, cat["query"])
    cat["dir"].mkdir(parents=True, exist_ok=True)
    out = cat["dir"] / "search.json"
    out.write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print(f"saved {len(results)} patents to {out}")


if __name__ == "__main__":
    main()
