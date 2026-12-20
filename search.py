"""Search EPO OPS for the patents of a category and save the list to data/<category>/search.json.

usage: uv run search.py <category>            full search (split into date ranges past 2000 results)
       uv run search.py <category> --count    only print the number of results (1 cheap request)
       uv run search.py --list                show the categories from categories.toml
"""

import argparse
import json
from datetime import date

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
    applicants = as_list(bib.get("parties", {}).get("applicants", {}).get("applicant", []))
    appl = [a["applicant-name"]["name"]["$"] for a in applicants if a.get("@data-format") == "original"]
    appl = appl or [a["applicant-name"]["name"]["$"] for a in applicants]

    cites = []  # patents this one cites (rare before the 1940s), as docdb ids like US1234567A
    for c in as_list(bib.get("references-cited", {}).get("citation", [])):
        for d in as_list(c.get("patcit", {}).get("document-id", [])):
            if d.get("@document-id-type") == "docdb":
                cid = d["country"]["$"] + d["doc-number"]["$"] + d.get("kind", {}).get("$", "")
                cites += [cid] if cid not in cites else []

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
        "applicants": [a for a in appl if a not in names],  # often the inventors again: only the others
        "cites": cites,
        "cpc": cpc,
        "uspc": uspc,
    }


def count(ops: OpsClient, query: str) -> int:
    r = ops.get("published-data/search", params={"q": query}, headers={"X-OPS-Range": "1-1"})
    return 0 if r.status_code == 404 else int(r.json()["ops:world-patent-data"]["ops:biblio-search"]["@total-result-count"])


MAX_RESULTS = 2000  # OPS returns at most the first 2000 results of a query


def fetch_all(ops: OpsClient, query: str) -> list[dict]:
    """All results of a query that has at most MAX_RESULTS of them, 100 per request."""
    results, start, total = [], 1, None
    while total is None or start <= min(total, MAX_RESULTS):
        r = ops.get("published-data/search/biblio", params={"q": query}, headers={"X-OPS-Range": f"{start}-{start + 99}"})
        if r.status_code == 404:
            return []
        sr = r.json()["ops:world-patent-data"]["ops:biblio-search"]
        total = int(sr["@total-result-count"])
        for d in as_list(sr["ops:search-result"]["exchange-documents"]):
            results.append(parse(d["exchange-document"]))
        print(f"  fetched {len(results)}/{total}")
        start += 100
    if total > MAX_RESULTS:
        print(f"WARNING: {total} results for {query}, OPS only returns the first {MAX_RESULTS}")
    return results


def search(ops: OpsClient, query: str, lo: int = 1700, hi: int = date.today().year) -> list[dict]:
    """All results, splitting the query into publication-year ranges while it has too many.

    (Ranges are written `pd within "lo hi"`: OPS answers `pd>=lo and pd<hi` with HTTP 413.)
    """
    q = f'({query}) and pd within "{lo} {hi}"'
    n = count(ops, q)
    print(f"{lo}-{hi}: {n} results")
    if n == 0:
        return []
    if n > MAX_RESULTS and hi > lo:
        mid = (lo + hi) // 2
        return search(ops, query, lo, mid) + search(ops, query, mid + 1, hi)
    return fetch_all(ops, q)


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

    total = count(ops, cat["query"])
    print(f"{total} results for {cat['query']}")
    if total <= MAX_RESULTS:
        results = fetch_all(ops, cat["query"])
    else:
        results = search(ops, cat["query"])
    results = sorted({p["id"]: p for p in results}.values(), key=lambda p: p["date"])
    cat["dir"].mkdir(parents=True, exist_ok=True)
    out = cat["dir"] / "search.json"
    out.write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print(f"saved {len(results)} patents to {out}")


if __name__ == "__main__":
    main()
