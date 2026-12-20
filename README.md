# patents_img

Browse the drawings of old patents (before 1980), one everyday object at a time:
pencil sharpeners, apple parers, staplers… Patents are found through the
[EPO OPS](https://www.epo.org/en/searching-for-patents/data/web-services/ops) API. The first
drawing sheet of each patent is downloaded, the individual figures are cut out of it, and the
result is a static site with a timeline of thumbnails per category.

## Setup

```sh
uv sync
```

Register a free OPS account at <https://developers.epo.org> and put its keys in `.env`:

```
OPS_KEY=...
OPS_SECRET=...
```

The free tier allows about 4 GB a week. The scripts slow down automatically according to the
throttling headers OPS returns.

## Pipeline

Categories are defined in [categories.toml](categories.toml): each one has a CQL query and some notes.

```sh
uv run search.py --list                     # show the categories
uv run search.py pencil_sharpener --count   # count the results (one cheap request)
uv run search.py pencil_sharpener           # -> data/pencil_sharpener/search.json
uv run fetch.py pencil_sharpener -n 200    # download drawing pages + texts (resumable)
uv run fetch.py pencil_sharpener --since 1940   # ... only for some years
uv run fetch.py coffee_maker --random 30    # a random sample, to judge a category first
uv run extract.py pencil_sharpener          # OCR + cut out the figures (CPU only)
uv run build_site.py                        # -> docs/ (images + JSON)
python -m http.server -d docs               # then open http://localhost:8000
```

Every step caches its output in `data/cache/`, which all categories share, so re-running a
step only does the missing work. `uv run cpc.py B43L23` prints the CPC classification tree
for a code, which helps when writing a query.

| file | role |
|---|---|
| [ops.py](ops.py) | minimal OPS client: tokens, throttling, retries |
| [search.py](search.py) | runs the query and saves the bibliographic data (split into date ranges past OPS's 2000-result limit) |
| [fetch.py](fetch.py) | downloads the first drawing page (+ thumbnail) and the OPS text: abstract, claims, description |
| [extract.py](extract.py) | finds the figures and their captions on the drawing page (RapidOCR + morphology) |
| [patent_text.py](patent_text.py) | reads the OPS text: figure legends, parts list ("the toothed ring 6"), GB abridgments |
| [cpc.py](cpc.py) | CPC scheme titles, cached |
| [build_site.py](build_site.py) | exports the images and the JSON data of the viewer into `docs/` |
| [site_src/](site_src/) | the viewer: static pages + `app.js` + `style.css`, copied into `docs/` |

The viewer is a static JS site: the pages fetch `docs/data/*.json`, so the folder has to be
served (browsers refuse to fetch files from `file://`). To change the look or behaviour, edit
`site_src/` and copy it over (`cp site_src/* docs/`, or re-run `build_site.py`).

`data/` and `docs/` are not tracked by git. To put the site online:

```sh
./publish.sh --dry-run   # what would change
./publish.sh             # docs/ -> the gh-pages branch, served by GitHub Pages
```

The `gh-pages` branch holds a single commit, replaced at each publish, so old images do not
pile up in the repository history.
