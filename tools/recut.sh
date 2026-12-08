#!/bin/sh
# recut.sh <upstream checkout> <candidate dir> [--fast]
# Cut with vignette.py, finish with upstream's finish.py, hold colour with tone.py, then
# run qa.py's pre-flight checks (exit 1 on a fault; see lost.jpg and qa.json).
# --fast reuses vignette.py's cached background field while trying tailoff values. Such a
# candidate cannot be filed: run once more without --fast before `fugart replace`.
# Runs in upstream's locked environment (.fugart/upstream-env), which has numpy. Outside a
# fugart workspace, RECUT_PYTHON names another Python with numpy and Pillow.
# Leaves the scripts in the candidate so `fugart replace` files the recipe with the cut.
set -e
here=$(cd "$(dirname "$0")" && pwd)
py="${RECUT_PYTHON:-$here/../.fugart/upstream-env/bin/python}"
upstream=$(cd "$1" && pwd)
d=$(cd "$2" && pwd)
case "${3:-}" in
    "") cache="" ;;
    --fast) cache="--cache" ;;
    *) echo "recut.sh <upstream checkout> <candidate dir> [--fast]" >&2; exit 2 ;;
esac
cp "$here/vignette.py" "$here/tone.py" "$here/qa.py" "$d/"
"$py" -B "$d/vignette.py" "$d" $cache
"$py" -B "$upstream/tools/platereview/finish.py" "$d/cut.png" "$d/final-finish.png"
"$py" -B "$d/tone.py" "$d"
"$py" -B "$d/qa.py" "$d"
