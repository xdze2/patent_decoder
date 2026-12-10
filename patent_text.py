"""Make sense of the OPS full text of a patent (data/cache/text/<id>.json) for the viewer.

    legends(description)          -> {"1": "a front elevation", ...}   from "Fig. 1 is a front elevation"
    parts(texts, sheet_labels)    -> {"6": "toothed ring", ...}       from "the toothed ring 6"
    abridgment(abstract)          -> {"subject", "text"}               GB abridgments: "28,438. Spiegel, L. Dec. 27. Pencil-sharpeners.- The ..."
    purpose(description, claims)  -> {"why", "what"}                   "The object of this invention is to provide ...",
                                                                       "This invention relates to ...", "Die Erfindung betrifft ..."
    paragraphs(text)              -> cleaned paragraphs
    markup(paragraph, figs, refs) -> escaped HTML with <a class=figref> and <span class=ref> around mentions

The text is the EPO's OCR of the original documents: all of this is best-effort regexes, in
English, German and French.
"""

import html
import re
from collections import Counter, defaultdict

# ---------------------------------------------------------------- cleaning

NOISE = [
    r"<Desc/Clms Page number \d+>",
    r"<img [^>]*>",
    r"\*\*(WARNING|WARNUNG|ATTENTION)\*\*.*",  # "end of CLMS field may overlap start of DESC"
]


def paragraphs(text: str) -> list[str]:
    out = []
    for line in text.split("\n"):
        for pat in NOISE:
            line = re.sub(pat, "", line)
        line = re.sub(r"^\[\d{4}\]\s*", "", line)  # FR paragraph numbers
        line = re.sub(r"^(\d+)\.\s+\1\.\s*", r"\1. ", line)  # "2. 2. A pencil..." (claim number doubled)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            out.append(line)
    return out


def is_heading(line: str) -> bool:
    """'PROVISIONAL SPECIFICATION.', 'PATENT-ANSPRÜCHE :', 'BREVET D'INVENTION.'"""
    return len(line) < 50 and line.upper() == line and sum(c.isalpha() for c in line) >= 6


# ---------------------------------------------------------------- figures

LABEL = r"\d{1,2}[a-z]?"
FIGWORD = r"(?:Fig(?:ure|ur)?s?|Abb(?:ildung)?(?:en)?)\.?"
FIGLIST = rf"{FIGWORD}\s*({LABEL}(?:\s*(?:,|and|und|et|to|bis|à|&|-)\s*{LABEL})*)"
FIGMENTION = re.compile(rf"\b{FIGLIST}", re.I)
VERB = (r"is|are|being|shows?|represents?|illustrates?|ist|sind|zeigt|zeigen|stellt|stellen|veranschaulicht"
        r"|est|sont|représente|représentent|montre|montrent|en")
LEGEND = re.compile(rf"\b{FIGLIST}\s*,?\s*(?:{VERB})\b\s*(?:respectively\s*)?([^.;:\n]{{3,160}})", re.I)


def fig_labels(s: str) -> list[str]:
    """'1 to 3' -> 1,2,3 ; '2 and 3' -> 2,3 ; '4a, 4b' -> 4a,4b"""
    out = []
    for a, sep, b in re.findall(rf"({LABEL})(?:\s*(to|bis|à|-)\s*(\d+))?", s):
        if sep and a.isdigit() and int(b) > int(a) and int(b) - int(a) < 20:
            out += [str(n) for n in range(int(a), int(b) + 1)]
        else:
            out.append(a.lower())
    return out


def legends(description: str) -> dict[str, str]:
    out = {}
    description = re.sub(rf"\b({FIGWORD[:-3]})\.", r"\1", description, flags=re.I)
    for m in LEGEND.finditer(description):
        labels = fig_labels(m.group(1))
        phrase = re.split(rf"\b{FIGWORD}\s*\d|,\s*(?:and|und|et)\s+(?:in\s+)?(?:the\s+)?$", m.group(2), flags=re.I)[0]
        phrase = re.sub(r"^(?:respectively|respectivement|(?:{VERB})\b)[ ,]*".format(VERB=VERB), "", phrase.strip(" ,-–"), flags=re.I)
        phrase = re.sub(r"(?:[ ,]+(?:and|et|und|in|of|de|à|à la|de la|en|dans|la|le|the|on|par))+$", "", phrase, flags=re.I)
        phrase = re.sub(rf"[ ,]+{FIGWORD}$", "", phrase, flags=re.I).strip(" ,")
        if len(phrase) < 4:
            continue
        # "Figs. 1 to 3 being respectively a front elevation, a plan and an inverted plan"
        pieces = [x.strip() for x in re.split(r",\s*(?:and\s+|et\s+|und\s+)?|\s+(?:and|et|und)\s+", phrase) if x.strip()]
        if len(labels) > 1 and len(pieces) == len(labels):
            for lab, piece in zip(labels, pieces):
                out.setdefault(lab, piece)
        else:
            for lab in labels:
                out.setdefault(lab, phrase)
    return out


# ---------------------------------------------------------------- parts

DET = (r"the|a|an|each|said|der|die|das|den|dem|des|ein|eine|einen|einem|eines|einer|le|la|les|du|un|une"
       r"|au|aux")
WORD = r"[^\W\d_][\w'-]*"
REF = r"\d{1,3}[a-z]?|[A-HJ-Z]"  # numerals; capital letters (not I) on older drawings
PART = re.compile(rf"(?<![\w'])(?:(?i:{DET})[ \t]+|[lL]['’])((?:{WORD}[ \t]+){{0,2}}?{WORD})[ \t]+({REF})\b(?![.,]?\d)")
STOP = {"fig", "figs", "figure", "figures", "figur", "abb", "claim", "claims", "anspruch", "page", "line", "lines",
        "sheet", "seite", "zeile", "ligne", "lignes", "planche", "revendication", "and", "und", "et", "or", "oder",
        "ou", "no", "nr", "n°", "year", "jahr", "année", "day", "von", "de", "of", "in", "en", "with", "mit"}


def parts(texts: list[str], sheet_labels: set[str] = frozenset()) -> dict[str, str]:
    """Reference sign -> part name. Kept if it is also read on the drawing, or named twice."""
    names = defaultdict(Counter)
    for t in texts:
        for m in PART.finditer(t):
            name, ref = m.group(1), m.group(2)
            words = name.lower().split()
            if words[-1] in STOP or words[0] in STOP or name.endswith("-") or len(name) < 3:
                continue
            if ref.isalpha() and len(words) == 1 and words[0] in {"is", "are", "ist"}:
                continue
            if ref == "0":
                continue
            names[ref][name if _german(t) else name.lower()] += 1
    out = {}
    for ref, c in names.items():
        name, n = c.most_common(1)[0]
        if ref in sheet_labels or sum(c.values()) >= 2:
            out[ref] = name
    return dict(sorted(out.items(), key=lambda kv: ref_key(kv[0])))


def _german(t: str) -> bool:
    return len(re.findall(r"\b(?:der|die|das|und)\b", t)) > 3


def ref_key(r: str):
    m = re.match(r"(\d+)(.*)", r)
    return (0, int(m.group(1)), m.group(2)) if m else (1, 0, r)


# ---------------------------------------------------------------- abridgment

MONTH = r"(?:Jan|Feb|March|Mar|April|Apr|May|June|July|Aug|Sept|Sep|Oct|Nov|Dec)\.?"


def abridgment(text: str) -> dict:
    """GB abridgment: drop the leading 'number. Names. Date.' and split the subject heading off."""
    t = " ".join(paragraphs(text))
    t = re.sub(rf"^[\d,]+\.\s.*?\b{MONTH}\s*\d{{1,2}}(?:,\s*\d{{4}})?\.\s*", "", t, count=1)
    m = re.match(r"(.{3,120}?)\s?\.\s?[-–—]\s?(.*)", t)
    return {"subject": m.group(1).strip(), "text": m.group(2).strip()} if m else {"subject": "", "text": t}


# ---------------------------------------------------------------- purpose

# "why": the aim the inventor states; "what": the field / kind of device it is about
_INV = (r"(?:(?:this|the|my|our|the present|the said|the instant)\s+(?:improved\s+)?invention|l'invention|cette invention"
        r"|la présente invention|(?:die\s+(?:vorliegende\s+)?)?Erfindung)")
WHY = re.compile(
    r"(?:\b(?:an?|the|one|another|further|other|main|principal|chief|primary|general|important|special)\s+)*"
    r"(?:objects?|purposes?|aims?)\s+of\s+" + _INV + r"\s+(?:is|are|being)\s+(?:to|the)\b"
    r"|\b(?:I|we|it is|my|our)\s+(?:have|has)?\s*(?:as|for)\s+(?:its|my|our)\s+(?:main\s+|principal\s+|primary\s+)?object"
    r"|" + _INV + r"\s+(?:has|have)\s+for\s+(?:its|their|it)\s+(?:main\s+|principal\s+|primary\s+|chief\s+)?objects?"
    r"|" + _INV + r"\s+a\s+(?:principalement\s+|notamment\s+|aussi\s+)?pour\s+but"
    r"|" + _INV + r"\s+(?:bezweckt|hat\s+(?:sich\s+)?(?:zum\s+Zweck|zur\s+Aufgabe|die\s+Aufgabe))"
    r"|\bDer\s+Erfindung\s+liegt\s+die\s+Aufgabe\s+zugrunde"
    r"|\bZweck\s+der\s+Erfindung\s+ist"
    r"|\ble\s+but\s+de\s+(?:l'|la\s+présente\s+|cette\s+)invention\s+est", re.I)
WHAT = re.compile(
    _INV + r"\s+(?:relates?|has\s+(?:particular\s+)?reference|pertains|is\s+concerned|consists|has\s+relation)\s+(?:to|in|with)\b"
    r"|" + _INV + r"\s+(?:concerne|se\s+rapporte|est\s+relative|a\s+(?:principalement\s+)?pour\s+objet)"
    r"|" + _INV + r"\s+(?:betrifft|bezieht\s+sich)", re.I)


def _sentence(text: str, start: int, cap: int = 320) -> str:
    """The sentence starting at `start`, OCR breaks undone, cut to about `cap` characters."""
    t = re.sub(r"\[\d{4}\]\s*", " ", text[start:start + cap * 3])  # FR/US paragraph numbers
    t = re.sub(r"(\w)-\s+(\w)", r"\1\2", t)  # "appa- reil"
    t = re.sub(r"\s+", " ", t)
    end = re.search(r"(?<!\bFig)(?<!\bNo)(?<!\bcf)\.(?:\s|$)|;|:\s|\n", t)
    t = t[:end.start()] if end else t
    if len(t) > cap:
        t = t[:cap].rsplit(" ", 1)[0] + " …"
    t = t.strip()
    return t[0].upper() + t[1:] if t else t


def purpose(*texts: str | None) -> dict:
    """{"why", "what"}: the first statement of each kind in the texts (description, then claims); "" if none."""
    out = {"why": "", "what": ""}
    for text in filter(None, texts):
        for k, pat in (("why", WHY), ("what", WHAT)):
            if not out[k] and (m := pat.search(text)):
                out[k] = _sentence(text, m.start())
    return out


# ---------------------------------------------------------------- html

def markup(par: str, figs: set[str], refs: dict[str, str]) -> str:
    """Escape a paragraph and mark the figure mentions and the reference signs of known parts."""
    s = html.escape(par, quote=False)

    def fig(m):
        labs = [lab for lab in fig_labels(m.group(1)) if lab in figs]
        if not labs:
            return m.group(0)
        return f"<a class='figref' href='#fig{labs[0]}' data-figs='{' '.join(labs)}'>{m.group(0)}</a>"

    s = FIGMENTION.sub(fig, s)

    def ref(m):
        r = m.group(2)
        if r not in refs or m.group(1).lower().split()[-1] in STOP:
            return m.group(0)
        return m.group(0)[: m.start(2) - m.start(0)] + f"<span class='ref' data-ref='{html.escape(r)}'>{r}</span>"

    return PART.sub(ref, s)
