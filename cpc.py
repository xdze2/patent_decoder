"""CPC scheme titles, from the OPS classification service, cached in data/cache/cpc/.

    uv run cpc.py B43L23            print the subtree under a group, with its ancestors
    uv run cpc.py pencil_sharpener  same, for every cpc= code of a category query

Each node: {"symbol", "title", "refs", "level", "parent", "children"}.
`title` is the official English text; `refs` the "see also" explanations (other classes).
"""

import json
import re
import sys
import xml.etree.ElementTree as ET

from config import CACHE, load_categories
from ops import OpsClient

DIR = CACHE / "cpc"
NS = {"cpc": "http://www.epo.org/cpcexport"}
_ops = None


def normalize(symbol: str) -> str:
    """'B43L23' -> 'B43L23/00' (the API wants a full group symbol below subclass level)."""
    s = symbol.replace(" ", "").upper()
    return s + "/00" if re.fullmatch(r"[A-H]\d\d[A-Z]\d+", s) else s


def _text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def _title(item) -> tuple[str, str]:
    titles, refs = [], []
    for part in item.findall("cpc:class-title/cpc:title-part", NS):
        # text and comment pieces in sequence ("...UPON; <comment>WRITING AIDS;</comment> ACCESSORIES...")
        pieces = [_text(e) for e in part if not e.tag.endswith("explanation")]
        titles.append(re.sub(r"\s*;\s*$", "", " ".join(p for p in pieces if p)))
        refs += [_text(e) for e in part.findall("cpc:explanation", NS)]
    return "; ".join(t for t in titles if t), "; ".join(refs)


def _fetch(symbol: str, **params) -> ET.Element:
    global _ops
    _ops = _ops or OpsClient()
    r = _ops.get(f"classification/cpc/{symbol}", params=params, headers={"Accept": "application/cpc+xml"})
    r.raise_for_status()
    return ET.fromstring(r.content)


def scheme(symbol: str) -> dict[str, dict]:
    """All nodes from the section down to the leaves under `symbol`, keyed by symbol."""
    symbol = normalize(symbol)
    path = DIR / (symbol.replace("/", "_") + ".json")
    if path.exists():
        return json.loads(path.read_text())

    nodes = {}

    def walk(item, parent):
        sym = item.find("cpc:classification-symbol", NS).text
        title, refs = _title(item)
        node = nodes.setdefault(sym, {"symbol": sym, "title": title, "refs": refs,
                                      "level": int(item.get("level")), "parent": parent, "children": []})
        if parent and sym not in nodes[parent]["children"]:
            nodes[parent]["children"].append(sym)
        for child in item.findall("cpc:classification-item", NS):
            walk(child, sym)

    for root in (_fetch(symbol, ancestors="true"), _fetch(symbol, depth="all")):
        top = root.find(".//cpc:class-scheme/cpc:classification-item", NS)
        walk(top, None)
    DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(nodes, indent=1, ensure_ascii=False))
    return nodes


def query_codes(query: str) -> list[str]:
    return [normalize(m) for m in re.findall(r"cpc\s*=\s*([A-H][\w/]+)", query, re.I)]


def lookup(code: str, roots: list[str]) -> dict | None:
    """Node for a patent's code in the roots' schemes, else its main group, else None."""
    for r in roots:
        nodes = scheme(r)
        for c in (code, code.split("/")[0] + "/00"):
            if c in nodes:
                return nodes[c]
    return None


def show(symbol: str):
    nodes = scheme(symbol)
    sym = normalize(symbol)
    chain = []
    while sym:
        chain.append(sym)
        sym = nodes[sym]["parent"]
    for d, s in enumerate(reversed(chain)):
        if nodes[s]["title"]:  # some hierarchy nodes (A47J9/00) are untitled placeholders
            print("  " * d + f"{s:12} {nodes[s]['title']}")

    def down(s, d):
        for c in nodes[s]["children"]:
            print("  " * d + f"{c:12} {nodes[c]['title']}")
            down(c, d + 1)
    down(chain[0], len(chain))


if __name__ == "__main__":
    arg = sys.argv[1]
    cats = load_categories()
    for code in (query_codes(cats[arg]["query"]) if arg in cats else [arg]):
        show(code)
        print()
