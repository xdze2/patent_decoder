#!/usr/bin/env bash
# Publish docs/ (the site built by build_site.py) to the gh-pages branch, served by GitHub Pages.
#
#   ./publish.sh            commit docs/ as the only commit of gh-pages and force-push it
#   ./publish.sh --dry-run  build the commit and show what would change, push nothing
#
# gh-pages has no history: each publish replaces it, so old images do not pile up in the
# repository. Only the files that changed are uploaded. Your index and working folder are not
# touched (the commit is built with a temporary index); a local gh-pages branch is kept on the
# published commit, so that its files stay reachable for git (no unreachable-objects warnings).
set -euo pipefail
cd "$(dirname "$0")"
SITE=docs REMOTE=origin BRANCH=gh-pages
DRY=; [ "${1:-}" = "--dry-run" ] && DRY=1

[ -f "$SITE/index.html" ] || { echo "no $SITE/index.html: run build_site.py first" >&2; exit 1; }
touch "$SITE/.nojekyll"  # serve the files as they are

export GIT_INDEX_FILE
GIT_INDEX_FILE=$(mktemp)
TMP_OBJECTS=
trap 'rm -f "$GIT_INDEX_FILE"; [ -z "$TMP_OBJECTS" ] || rm -rf "$TMP_OBJECTS"' EXIT
rm -f "$GIT_INDEX_FILE"  # git wants to create the index itself
if [ -n "$DRY" ]; then
    # a dry run writes its objects to a temporary store, deleted at the end, reading the repository's
    TMP_OBJECTS=$(mktemp -d)
    export GIT_ALTERNATE_OBJECT_DIRECTORIES
    GIT_ALTERNATE_OBJECT_DIRECTORIES=$(cd "$(git rev-parse --git-path objects)" && pwd)
    export GIT_OBJECT_DIRECTORY=$TMP_OBJECTS
fi
git --work-tree="$SITE" add -A .
tree=$(git write-tree)
source=$(git rev-parse --short HEAD)
commit=$(git commit-tree "$tree" -m "Site built from $source on $(date -u +%Y-%m-%dT%H:%MZ)")

echo "$(git ls-tree -r "$tree" | wc -l) files, $(du -sh --apparent-size "$SITE" | cut -f1)"
if git fetch -q "$REMOTE" "$BRANCH" 2>/dev/null; then
    git diff --shortstat FETCH_HEAD "$commit" | sed 's/^/changes since the last publish:/'
else
    echo "first publish: no $BRANCH on $REMOTE yet"
fi
if [ -n "$DRY" ]; then
    echo "dry run: nothing pushed"
    exit 0
fi
git push --force "$REMOTE" "$commit:refs/heads/$BRANCH"
git update-ref "refs/heads/$BRANCH" "$commit"  # keeps the published files reachable locally
echo "published $BRANCH = $commit"
