# Handoff: where the work stopped (2026-12-20)

## State

- `master` has the work merged; **nothing is pushed** since `49c0079` (the v2 merge). `origin/master`
  is behind: `git push origin master` when ready.
- The site is built in `docs/` (170 MB, 2317 patents, 13,578 images), ignored by git. Check it locally:
  `python -m http.server -d docs` → http://localhost:8000
- **Not published yet.** GitHub Pages is still set to `master` + `/docs`, which no longer exists.
  To publish:
  1. `./publish.sh --dry-run`, then `./publish.sh` (creates the `gh-pages` branch, one commit, force-pushed)
  2. in the repository's Pages settings: branch `gh-pages`, folder `/ (root)`

## Done in this session

- **Site size 1.06 GB → 170 MB** (`build_site.py`): figures at full resolution in lossless WebP
  (1-bit content), drawing sheets at half size (black and white, kept whole when the patent has no
  figure), 300 px thumbnails for the grids, no PDFs. Tested: halving the figures breaks fine hatching,
  so they stay full size; SVG tracing is ~4x heavier than WebP.
- **Figure cleaning** (`clean.py`, run by `extract.py`, also on `--restat` without OCR): dirt specks
  (judged on dilated shapes, so dotted shading stays), long lines within 12% of the page side, solid
  bars, small non-text shapes at the page edge; the crop is cut again (`data/cache/clean/`, originals
  untouched). New junk rule `band` for the scanner's black strips (192 figures).
- **Repeated figure numbers** got the same file name and overwrote each other (24 patents): now 5, 5b,
  5c…; the affected patents were extracted again.
- `ops.py`: at least 3 s between requests; an OPS block is saved in `data/cache/ops_blocked_until` and
  every script waits it out.
- Viewer: JSON fetched with `cache: 'no-cache'` (a rebuild renames thumbnails; stale caches showed
  empty category cards).
- `publish.sh` for the history-less `gh-pages` branch.

## Next steps

1. **Adjustable wrench category** (`categories.toml`, 4885 patents before 1980). The search was stopped:
   OPS kept answering "robot detected" (blocks of 5–15 min, even on the first request after waiting).
   Start it after a long break (an hour), and run one script at a time:
   ```sh
   uv run search.py adjustable_wrench                       # ~50 requests, writes data/adjustable_wrench/search.json
   uv run fetch.py adjustable_wrench --random 30 --seed 1   # a sample to judge the drawings
   uv run extract.py adjustable_wrench
   uv run build_site.py
   ```
   If blocks continue, raise `MIN_WAIT` in `ops.py` (3 s is a guess: OPS does not publish its rule).
2. Look at the cleaned figures in the browser, then publish (see above).
3. Possible improvements to the cleaning: patches of dense dirt merge into one shape and stay;
   a page corner touching a bar can stay; a few real lines at 12–18% of the page side are kept on purpose.

## Idea: towards colouring the drawings

Prototype on ~20 clean drawings, without training: close small gaps and fill the enclosed regions,
follow each reference number's leader line to the region it touches, colour the parts listed in the
patent text ("toothed ring 6"). That shows whether flat colour per part is realistic and where a model
is needed (object detector for figures/captions/marks; small U-Net for cleaning; a vision-language
model to check the number → part matches). Generative colouring (diffusion guided by the lines) looks
good but invents details and does not follow the parts.

## Notes

- The checks run in this session (every image opens, pixels match the source crop, no unused file)
  were ad-hoc scripts, not kept in the repository.
- `site/` (the old 1 GB output) is no longer used and can be deleted.
