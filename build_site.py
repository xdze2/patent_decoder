"""Build the static viewer into site/: one timeline page per category, plus an index.

Same look as the v1 Flask site: per category, a list of square thumbnails grouped by
year; per patent, a page with the figures and the drawing sheet in the side panel.

usage: uv run build_site.py            all categories that have downloaded drawings
       uv run build_site.py peeler     only some categories (the index lists all of them)

Then open site/index.html in a browser (no server needed), or serve the folder:
       python -m http.server -d site

Sources: data/<category>/search.json + drawings.json, data/cache/extract/<id>.json,
data/cache/pdf/<id>.pdf. Images are copied (downsized) into site/img/<id>/ so the folder
is self-contained; they are only regenerated when the source is newer.
"""

import argparse
import html
import json
import re
import urllib.parse
from collections import Counter

import cpc
from pathlib import Path

import pymupdf
from PIL import Image

from config import CACHE, PDF, load_categories

SITE = Path("site")
IMG = SITE / "img"
EXTRACT, FIGS = CACHE / "extract", CACHE / "figures"
FIG_MAX = 900  # px, longest side of a figure image in the site
SHEET_DPI = 110  # resolution of the full drawing sheet shown in the detail view
# on the patent page the figures keep their relative sizes (as on the sheet): common scale, capped
DETAIL_SCALE, DETAIL_MAX_H = 0.3, 420

esc = html.escape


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


def export_figure(src: Path, dst: Path) -> tuple[int, int]:
    if newer(src, dst):
        im = Image.open(src).convert("L")
        im.thumbnail((FIG_MAX, FIG_MAX))
        im.save(dst, optimize=True)
    with Image.open(dst) as im:
        return im.size


def export_sheet(pid: str, dst: Path) -> tuple[int, int]:
    src = PDF / f"{pid}.pdf"
    if newer(src, dst):
        pix = pymupdf.open(src)[0].get_pixmap(dpi=SHEET_DPI, colorspace=pymupdf.csGRAY)
        pix.save(dst)
    with Image.open(dst) as im:
        return im.size


def patent_record(p: dict) -> dict | None:
    pid = p["id"]
    if not (PDF / f"{pid}.pdf").exists():
        return None
    out_dir = IMG / pid
    out_dir.mkdir(parents=True, exist_ok=True)

    ext_file = EXTRACT / f"{pid}.json"
    ext = json.loads(ext_file.read_text()) if ext_file.exists() else {}
    header = ext.get("header", {})

    # OPS bibliographic data first; the OCR'd header fills the gaps (old US patents)
    title, title_ocr = clean_title(p.get("title", "")), False
    if not title and header.get("title"):
        title, title_ocr = clean_title(header["title"]), True
    inventor, inventor_ocr = ", ".join(clean_name(n) for n in p.get("inventors", [])), False
    if not inventor and header.get("inventor"):
        inventor, inventor_ocr = clean_name(header["inventor"]), True

    figures = []
    for f in sorted(ext.get("figures", []), key=lambda f: fig_sort_key(f["label"])):
        src = FIGS / f["file"]
        if not src.exists():
            continue
        name = f"fig{f['label']}.png"
        export_figure(src, out_dir / name)
        with Image.open(src) as im:
            ow, oh = im.size
        kd = min(DETAIL_SCALE, DETAIL_MAX_H / oh)
        figures.append({"label": f["label"], "captioned": f["captioned"], "src": f"img/{pid}/{name}",
                        "dw": round(ow * kd), "dh": round(oh * kd)})

    sw, sh = export_sheet(pid, out_dir / "sheet.png")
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
        "figures": figures,
        "sheet": {"src": f"img/{pid}/sheet.png", "w": sw, "h": sh},
        "extracted": bool(ext),
        "cpc": p.get("cpc", []),
        "uspc": p.get("uspc", []),
    }


def load_category(slug: str, cat: dict) -> dict | None:
    d = Path("data") / slug
    if not (d / "drawings.json").exists():
        return None
    search = json.loads((d / "search.json").read_text())
    drawings = json.loads((d / "drawings.json").read_text())
    patents = [r for p in search if p["id"] in drawings and (r := patent_record(p))]
    patents.sort(key=lambda r: r["date"])
    roots = cpc.query_codes(cat["query"])
    in_scheme = {c for r in roots for c in cpc.scheme(r)}
    codes = Counter(c for p in search for c in set(p.get("cpc", [])) if c in in_scheme)
    return {"slug": slug, "name": cat["name"], "roots": roots, "codes": codes,
            "unclassified": sum(1 for p in search if not in_scheme & set(p.get("cpc", []))), "notes": cat.get("notes", ""), "query": cat["query"],
            "total": len(search), "patents": patents,
            "countries": Counter(p["country"] for p in search)}


# ---------------------------------------------------------------- html (same look as v1)

CSS = """
/* look of patent_decoder v1 (web/static/style.css, style_list.css) */
body { margin: 30px; margin-top: 15px; margin-bottom: 5em; color: #2a2424; font-family: serif; box-sizing: border-box; }
h1, h2, h3, h4, h5, h6 { margin: 0; padding: 0; }
.error { font-weight: normal; font-family: sans-serif; font-size: 90%; color: #d6d6df; }
.error .unicodeicon { font-size: 190%; display: block; }
.back { display: inline-block; margin-bottom: .6em; text-decoration: none; color: #2a2424; opacity: .4;
  font-family: sans-serif; font-size: .9em; font-weight: bold; }
.back:hover { color: #ec4141; opacity: 1; }

/* --- list --- */
.pagehead { margin-bottom: 1.2em; }
.pagehead h1 { font-size: 2.2em; line-height: 98%; }
.pagehead .sub { font-family: sans-serif; font-size: 80%; color: #979aaa; margin-top: .3em; }
.encart { display: flex; flex-wrap: wrap; gap: 1.2em 3em; border: 1px solid #2a2424;
  padding: 1em 1.3em; margin-bottom: 2em; max-width: 84em; font-family: serif; font-size: 95%; color: #2a2424; }
.encart section { flex: 1 1 24em; }
.encart section.wide { flex-basis: 100%; }
.encart h4 { font-family: courier, monospace; font-size: 85%; text-transform: uppercase; letter-spacing: .08em; color: #5a5a66; margin-bottom: .6em; }
.encart dl { display: grid; grid-template-columns: max-content 1fr; gap: .35em 1em; margin: 0; }
.encart dt { color: #5a5a66; }
.encart dd { margin: 0; }
.encart .sym { font-family: courier, monospace; font-weight: bold; margin-right: .4em; }
.encart .path { color: #5a5a66; font-size: 90%; margin-top: .2em; }
.encart .path span { font-family: courier, monospace; cursor: help; border-bottom: 1px dotted #979aaa; }
.encart .kw { font-style: italic; }
.encart code { font-family: courier, monospace; color: #5a5a66; word-break: break-word; }
.encart a { color: #5a5a66; white-space: nowrap; }
.encart a:hover { color: #ec4141; }
.encart .note { color: #5a5a66; font-size: 85%; margin: .4em 0 0; }
.cpctree { border-collapse: collapse; }
.cpctree td { padding: .15em .4em; vertical-align: top; border-bottom: 1px solid #f0f0f3; }
.cpctree td.sym { color: #5a5a66; white-space: nowrap; }
.cpctree td.n { text-align: right; font-weight: bold; font-variant-numeric: tabular-nums; padding-left: 1.5em; }
.cpctree tr.other td { color: #5a5a66; font-style: italic; }
.yeargroup { clear: both; }
.square { display: inline-block; width: 6em; height: 6em; }
.square_year { float: left; margin-right: 0.3em; margin-bottom: 0.9em; text-align: center; }
.yeargroup h2 { display: inline-block; font-size: 1.3rem; font-family: serif; margin-top: 30%; opacity: 0.9; }
.linkanchor { position: relative; margin-bottom: 0.9em; margin-right: 0.3em; vertical-align: top; }
a.linkbox { margin: 1px; text-decoration: none; color: #2a2424; }
a.linkbox:hover .infowrapper { display: block; position: absolute; bottom: -1.0em; left: 0em; z-index: 60; }
a.linkbox:hover img { transform: scale(1.2, 1.2); }
a.linkbox:visited .isvisited { color: #b7b7b7; }
.isvisited { color: white; font-size: 80%; opacity: 0.9; position: absolute; bottom: 0; left: 0; }
.imgwrapper { float: left; position: relative; }
.imgwrapper img { margin: auto; position: absolute; top: 0; bottom: 0; left: 0; right: 0;
  max-width: 100%; max-height: 100%; z-index: -1; }
.infowrapper { display: none; width: 18em; }
.infowrapper h5 { margin: 0; padding: 0; font-weight: normal; background-color: rgba(255, 255, 255, 0.6); }
.infowrapper .inventor { font-size: 90%; background-color: rgba(255, 255, 255, 0.6); }

/* --- category index: cards, 2-3 columns --- */
.cats { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 24em), 1fr)); gap: 1.6em;
  max-width: 84em; }
.cat { display: flex; flex-direction: column; border: 1px solid #e4e4ea; padding: 1em 1.2em; text-decoration: none;
  color: #2a2424; background: white; }
a.cat:hover { border-color: #b7b7b7; }
a.cat:hover h2 { color: #ec4141; }
.cat .thumbs { display: flex; gap: .6em; align-items: flex-end; height: 7em; overflow: hidden; margin-bottom: .8em; }
.cat .thumbs img { max-height: 7em; max-width: 7em; width: auto; height: auto; }
.cat h2 { font-size: 1.4em; line-height: 1.1; }
.cat .cpc { font-family: sans-serif; font-size: 80%; color: #5a5a66; margin: .5em 0 0; }
.cat .cpc .sym { font-family: courier, monospace; font-weight: bold; color: #979aaa; margin-right: .4em; }
.cat .notes { font-size: 95%; margin: .4em 0; }
.cat .sub { font-family: sans-serif; font-size: 80%; color: #979aaa; margin-top: auto; }
.cat.todo { opacity: .45; }

/* --- patent view --- */
.boite_info { margin-bottom: 0.9em; }
.boite_info h1 { margin: 0; font-size: 2.2em; max-width: 90%; line-height: 98%; }
.boite_info .patentnumber { font-family: courier, monospace, monospace; font-size: 110%; font-weight: bold;
  color: #bbb; margin-right: 2em; }
.boite_info .code_cpc { font-family: sans-serif; font-size: 80%; font-weight: normal; color: #979aaa;
  margin: .5em 0 0 2px; }
.code_cpc .sym, .cpctree .sym { font-family: courier, monospace; font-weight: bold; margin-right: .5em; }
.boite_info h1 { margin-top: .1em; }
.boite_info .date_line { display: flex; align-items: baseline; gap: 1em; margin-top: .35em; margin-left: 2px; }
.boite_info .date { font-size: 120%; }
.boite_info .inventor { font-size: 105%; font-style: italic; color: #5a5252; }
.boite_view { display: flex; align-items: flex-start; }
.figures { max-width: 44em; text-align: center; flex: 1 1 auto; }
.figures figure { display: inline-block; margin: .6em .8em; vertical-align: middle; max-width: 100%; }
.figures img { vertical-align: middle; max-width: 100%; height: auto; }
.figures figcaption { font-family: serif; font-style: italic; font-size: 95%; color: #8b8589; margin-top: .2em; }
.legende { position: sticky; top: 1em; max-height: 95vh; overflow: auto; min-width: 16em; flex: 0 1 26em;
  padding: 0.6em; margin: 0.4em; background-color: #f1f1f3; }
.legende h4 { font-size: 0.8em; margin-bottom: .4em; }
.legende img { width: 100%; height: auto; mix-blend-mode: multiply; }
.navlinks { position: absolute; top: -0.5em; right: 0.5em; text-align: right; }
.navlinks a { text-decoration: none; color: #2a2424; display: block; font-weight: bold; font-size: 0.9em;
  font-family: sans-serif; opacity: 0.4; padding: 0.15em; }
.navlinks a:hover { color: #ec4141; opacity: 1; }
"""


def page(title: str, body: str, css: str = "style.css") -> str:
    return f"""<!doctype html>
<html>
<head>
<meta charset="UTF-8">
<link rel="stylesheet" type="text/css" href="{css}">
<title>{esc(title)}</title>
</head>
<body>
{body}
</body>
</html>
"""


def ocr_span(text: str, flag: bool) -> str:
    return f'<span class="ocr" title="read from the drawing by OCR">{esc(text)}</span>' if flag else esc(text)


def thumb(p: dict) -> str:
    """v1 used the first figure as the patent's thumbnail; the whole sheet if there is none."""
    return p["figures"][0]["src"] if p["figures"] else p["sheet"]["src"]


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


def cpc_lines(p: dict) -> str:
    lines = []
    for code in p["cpc"]:
        chain = [n["title"] for n in cpc_chain(code) if n["title"]]
        lines.append(f"<div><span class='sym'>{esc(code)}</span> {esc(' › '.join(chain))}</div>")
    lines += [f"<div><span class='sym'>US {esc(c)}</span> old US classification</div>" for c in p["uspc"]]
    return f"<div class='code_cpc'>{''.join(lines)}</div>" if lines else ""


def query_box(cat: dict) -> str:
    """Encart above the list: 1. the query (CPC code + title keywords), 2. results, 3. per subgroup."""
    q = cat["query"]
    link = "https://worldwide.espacenet.com/patent/search?q=" + urllib.parse.quote(q)

    # 1. the query, split into its parts
    query = []
    for r in cat["roots"]:
        nodes = cpc.scheme(r)
        anc, a = [], nodes[r]["parent"]
        while a:
            if nodes[a]["title"]:
                anc.append(nodes[a])
            a = nodes[a]["parent"]
        path = " › ".join(f"<span title='{esc(n['title'])}'>{esc(n['symbol'])}</span>" for n in reversed(anc))
        query.append(f"<dt>CPC code</dt><dd><span class='sym'>{esc(r)}</span> {esc(nodes[r]['title'])}"
                     f"<div class='path'>in {path}</div></dd>")
    words = [w.strip('"') for w in re.findall(r'ti\s*=\s*("[^"]+"|[^\s)]+)', q)]
    if words:
        query.append(f"<dt>{'or ' if query else ''}title has</dt><dd>"
                     + ", ".join(f"<span class='kw'>{esc(w)}</span>" for w in words) + "</dd>")
    dates = [("before " if op == "<" else "after " if op == ">" else "") + d
             for op, d in re.findall(r"pd\s*([<>]?=?)\s*(\d+)", q)]
    if dates:
        query.append(f"<dt>published</dt><dd>{esc(', '.join(dates))}</dd>")
    query.append(f"<dt>raw</dt><dd><code>{esc(q)}</code> <a href=\"{link}\">espacenet 🔗</a></dd>")

    # 2. results
    ctry = " · ".join(f"{c}&nbsp;{n}" for c, n in sorted(cat["countries"].items(), key=lambda kv: -kv[1]))
    n_figs = sum(len(p["figures"]) for p in cat["patents"])
    results = (f"<dt>found</dt><dd><b>{cat['total']}</b> patents</dd>"
               f"<dt>by country</dt><dd>{ctry}</dd>"
               f"<dt>shown below</dt><dd><b>{len(cat['patents'])}</b> downloaded, {n_figs} figures</dd>")

    # 3. per subgroup
    rows = []
    for root in cat["roots"]:
        nodes = cpc.scheme(root)

        def walk(sym, depth):
            k = cat["codes"].get(sym, 0)
            rows.append(f"<tr><td class='sym'>{esc(sym)}</td>"
                        f"<td style='padding-left:{depth * 1.2 + .4}em'>{esc(nodes[sym]['title'])}</td>"
                        f"<td class='n'>{k or '–'}</td></tr>")
            for c in nodes[sym]["children"]:
                walk(c, depth + 1)
        walk(root, 0)
    if rows and cat["unclassified"]:
        rows.append(f"<tr class='other'><td class='sym'></td><td>no code in this group (found by title)</td>"
                    f"<td class='n'>{cat['unclassified']}</td></tr>")
    sub = (f"<section class='wide'><h4>Per subgroup</h4><table class='cpctree'>{''.join(rows)}</table>"
           "<p class='note'>a patent can carry several codes, so the counts overlap</p></section>") if rows else ""

    return f"""<div class='encart'>
  <section><h4>Search query</h4><dl>{''.join(query)}</dl></section>
  <section><h4>Results</h4><dl>{results}</dl></section>
  {sub}
</div>"""


def list_page(cat: dict) -> str:
    byyear = {}
    for p in cat["patents"]:
        byyear.setdefault(p["year"] // 10 * 10, []).append(p)  # v1 grouped by decade
    groups = []
    for year, pats in byyear.items():
        boxes = "".join(f"""
    <div class='linkanchor square'>
      <a href="patent/{p["id"]}.html" class='linkbox'>
        <div class='imgwrapper square'><span class='isvisited'>•</span><img src="{thumb(p)}" alt='🙈' loading="lazy"></div>
        <div class='infowrapper'><h5>{ocr_span(p["title"], p["title_ocr"])}</h5>
          <div class='inventor'>{ocr_span(p["inventor"], p["inventor_ocr"])}</div></div>
      </a>
    </div>""" for p in pats)
        groups.append(f"""<div class='yeargroup'>
  <div class='square square_year'><h2>{year}</h2></div>
  <div class='listwrapper'>{boxes}
  </div>
</div>""")
    return page(cat["name"], f"""
<a class='back' href="index.html">🡄 all categories</a>
<div class='pagehead'><h1>{esc(cat["name"])}</h1></div>
{query_box(cat)}
{"".join(groups) or "<div class='error'><span class='unicodeicon'>🙈</span> no drawings downloaded</div>"}""")


def patent_page(cat: dict, i: int) -> str:
    p = cat["patents"][i]
    pats = cat["patents"]
    if p["figures"]:
        figs = "".join(
            f'<figure><img src="../{f["src"]}" style="width:{f["dw"]}px" alt="nofig">'
            f'<figcaption>{"Fig. " + esc(f["label"]) if f["captioned"] else "&nbsp;"}</figcaption></figure>'
            for f in p["figures"])
    else:
        figs = "<div class='error'><span class='unicodeicon'>🙈</span> no figures</div>"
    nav = [f'<a href="https://patents.google.com/patent/{p["id"]}">google patent 🔗</a>',
           f'<a href="https://worldwide.espacenet.com/patent/search?q=pn%3D{p["id"]}">espacenet 🔗</a>']
    if i > 0:
        nav.append(f'<a href="{pats[i - 1]["id"]}.html">previous 🡐</a>')
    if i + 1 < len(pats):
        nav.append(f'<a href="{pats[i + 1]["id"]}.html">next 🡒</a>')
    return page(p["id"], f"""
<a class='back' href="../{cat["slug"]}.html">🡄 {esc(cat["name"])}</a>
<div class='boite_info'>
  <span class='patentnumber'>{p["id"]}</span>
  <h1>{ocr_span(p["title"], p["title_ocr"])}</h1>
  <div class="date_line">
    <span class='date' title="{p["date"]}">{p["year"]}</span>
    <span class='inventor'>{ocr_span(p["inventor"], p["inventor_ocr"])}</span>
  </div>
  {cpc_lines(p)}
</div>
<div class='boite_view'>
  <div class='figures'>{figs}</div>
  <div class='legende'><h4>Drawing sheet</h4><img src="../{p["sheet"]["src"]}" alt="sheet"></div>
</div>
<p class='navlinks'>{"".join(nav)}</p>""", css="../style.css")


def index_page(cats: dict, built: dict) -> str:
    cards = []
    for slug, c in cats.items():
        b = built.get(slug)
        notes = f"<p class='notes'>{esc(c.get('notes', ''))}</p>"
        notes = "".join(f"<p class='cpc'><span class='sym'>{esc(r)}</span> {esc(cpc.scheme(r)[r]['title'])}</p>"
                        for r in cpc.query_codes(c["query"])) + notes
        if b and b["patents"]:
            pats = b["patents"]
            withfig = [p for p in pats if p["figures"]] or pats
            imgs = "".join(f'<img src="{thumb(p)}" alt="">' for p in withfig[:: max(len(withfig) // 5, 1)][:5])
            cards.append(f"""<a class='cat' href="{slug}.html"><div class='thumbs'>{imgs}</div>
  <h2>{esc(c["name"])}</h2>{notes}
  <div class='sub'>{len(pats)} of {b["total"]} patents · {pats[0]["year"]}–{pats[-1]["year"]}</div></a>""")
        else:
            cards.append(f"""<div class='cat todo'><h2>{esc(c["name"])}</h2>{notes}
  <div class='sub'>{esc(c.get("status", ""))} · not downloaded</div></div>""")
    return page("Patent decoder", f"""
<div class='pagehead'><h1>Patent decoder</h1><div class='sub'>categories</div></div>
<div class='cats'>{"".join(cards)}</div>""")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("categories", nargs="*")
    args = ap.parse_args()
    cats = load_categories()
    (SITE / "patent").mkdir(parents=True, exist_ok=True)
    IMG.mkdir(parents=True, exist_ok=True)
    (SITE / "style.css").write_text(CSS)

    built = {}
    for slug, c in cats.items():
        if args.categories and slug not in args.categories:
            continue
        if (b := load_category(slug, c)) is None:
            continue
        built[slug] = b
        (SITE / f"{slug}.html").write_text(list_page(b))
        for i, p in enumerate(b["patents"]):
            (SITE / "patent" / f"{p['id']}.html").write_text(patent_page(b, i))
        print(f"{slug}: {len(b['patents'])} patents, {sum(len(p['figures']) for p in b['patents'])} figures")
    # categories not rebuilt this time still get their entry in the index
    for slug, c in cats.items():
        if slug not in built and (SITE / f"{slug}.html").exists():
            built[slug] = load_category(slug, c)
    (SITE / "index.html").write_text(index_page(cats, built))
    print(f"open {SITE / 'index.html'}")


if __name__ == "__main__":
    main()
