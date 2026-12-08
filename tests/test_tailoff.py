"""vignette.py `tailoff`: a stroke clipped by the scan's trimmed page edge thins out along its
own texture, and qa.py treats the run as a declared removal (CUTTING.md rule 20).

vignette.py and qa.py need numpy, which lives in upstream's locked environment, so these run
only with FUGART_TEST_UPSTREAM set (as tests/test_qa.py does).
"""

import json
import math
import os
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

TOOLS = Path(__file__).parents[1] / "tools"
PAGE = (232, 224, 205)
PAPER = (0xF0, 0xEC, 0xE5)
SIZE = (600, 400)
# A branch running off the crop's right edge, where the scan's page was trimmed.
STROKE = (40, 180, 600, 220)
TAIL = {"what": "Branch end", "start": [480, 200], "end": [560, 200], "width": 40}
PARAMS = {"seeds": [[200, 200]], "balance": list(PAGE)}


@pytest.fixture(scope="session")
def art_python(tmp_path_factory):
    upstream = os.environ.get("FUGART_TEST_UPSTREAM")
    if not upstream:
        pytest.skip("set FUGART_TEST_UPSTREAM to run the tools in upstream's environment")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(tmp_path_factory.mktemp("art") / "env")

    def run(tool, folder, *args):
        return subprocess.run(
            ["uv", "run", "--locked", "python", "-B", str(TOOLS / tool), str(folder), *args],
            cwd=upstream,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )

    return run


def brush(folder):
    """A pencil-textured branch: streaks along it, grain across, no randomness."""
    crop = Image.new("RGB", SIZE, PAGE)
    draw = ImageDraw.Draw(crop)
    x0, y0, x1, y1 = STROKE
    for y in range(y0, y1):
        streak = 0.5 + 0.5 * math.sin(y * 1.7) * math.sin(y * 0.45)
        for x in range(x0, x1):
            grain = (math.sin(x * 12.9898 + y * 78.233) * 43758.5453) % 1
            tone = 60 + 80 * streak * 0.6 + 60 * grain
            draw.point((x, y), fill=(int(tone), int(tone * 0.85), int(tone * 0.7)))
    crop.save(folder / "crop.png")


def cut(art_python, folder, params, *args):
    folder.mkdir(exist_ok=True)
    brush(folder)
    (folder / "params.json").write_text(json.dumps(params))
    result = art_python("vignette.py", folder, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    image = Image.open(folder / "cut.png").convert("RGBA")
    image.crop(image.getchannel("A").getbbox()).save(folder / "final.png")
    return image


def drawn(image, x, y):
    r, g, b, a = image.getpixel((x, y))
    return a == 255 and max(abs(r - PAPER[0]), abs(g - PAPER[1]), abs(b - PAPER[2])) > 30


def near_run(x, y, pad):
    """Within `pad` px of the tailoff corridor (1.5 x width across, start to end + length)."""
    half = 0.75 * TAIL["width"] + pad
    return TAIL["start"][0] - pad <= x and abs(y - TAIL["start"][1]) <= half


def test_tailoff_thins_the_end_inside_the_run_only(art_python, tmp_path):
    plain = cut(art_python, tmp_path / "plain", PARAMS)
    tailed = cut(art_python, tmp_path / "tailed", {**PARAMS, "tailoff": [TAIL]})
    again = cut(art_python, tmp_path / "again", {**PARAMS, "tailoff": [TAIL]})
    assert tailed.tobytes() == again.tobytes()  # deterministic

    changed = [
        (x, y)
        for y in range(SIZE[1])
        for x in range(SIZE[0])
        if plain.getpixel((x, y)) != tailed.getpixel((x, y))
    ]
    assert changed
    # The outline and halo follow the thinned end; nothing farther away moves.
    assert all(near_run(x, y, 40) for x, y in changed)
    # Before the run the stroke is untouched.
    for x in range(TAIL["start"][0] - 60, TAIL["start"][0]):
        for y in range(STROKE[1], STROKE[3]):
            assert tailed.getpixel((x, y)) == plain.getpixel((x, y))

    # Along the run the stroke thins monotonically and is gone by the clip.
    counts = []
    for x0 in range(TAIL["start"][0], SIZE[0], 10):
        counts.append(
            sum(
                drawn(tailed, x, y) for x in range(x0, x0 + 10) for y in range(STROKE[1], STROKE[3])
            )
        )
    full = sum(drawn(plain, x, y) for x in range(470, 480) for y in range(STROKE[1], STROKE[3]))
    assert counts[0] > 0.6 * full
    assert all(b <= a for a, b in pairwise(counts))
    past = (TAIL["end"][0] - TAIL["start"][0]) // 10
    assert not any(counts[past:])
    # It thins through the brush texture, not as one blunt front: some columns part way
    # along keep some of the stroke but not all of it.
    assert any(0 < c < 0.8 * full for c in counts[1:-1])
    # Strands toward the sides stop first: the middle of the run keeps more at the axis.
    mid = range(TAIL["start"][0] + 30, TAIL["start"][0] + 50)
    axis = sum(drawn(tailed, x, y) for x in mid for y in range(195, 206))
    edges = sum(drawn(tailed, x, y) for x in mid for y in [*range(180, 186), *range(215, 221)])
    assert axis > edges


def test_qa_declares_the_tailoff(art_python, tmp_path):
    folder = tmp_path / "tailed"
    cut(art_python, folder, {**PARAMS, "tailoff": [TAIL]})
    result = art_python("qa.py", folder)
    assert result.returncode == 0, result.stdout + result.stderr
    qa = json.loads((folder / "qa.json").read_text())
    assert qa["lost"]["ok"] and qa["erased"]["ok"] and qa["box"]["ok"]
    assert qa["tailoff"] == [
        {"what": "Branch end", "length_px": 80, "corridor": qa["tailoff"][0]["corridor"]}
    ]
    lines = (folder / "disclosure.md").read_text().splitlines()
    assert "- Branch end thinned out along its brush strokes over 80 px." in lines
    (folder / "params.json").write_text(
        json.dumps({**PARAMS, "tailoff": [TAIL | {"reason": "the removed bird"}]})
    )
    assert art_python("qa.py", folder).returncode == 0
    assert (
        "Branch end clipped by the removed bird thinned" in (folder / "disclosure.md").read_text()
    )

    # The same cut without the declaration is a loss: qa does not guess at intent.
    (folder / "params.json").write_text(json.dumps(PARAMS))
    assert art_python("qa.py", folder).returncode == 1
    assert "thinned out" not in (folder / "disclosure.md").read_text()


CACHE = ".vignette-bg-cache.npz"
# Page a little browner than the rest, as beside a gutter: sampled into the background field
# until a `drop` takes it out.
FACING = [[0, 0], [30, 0], [30, 400], [0, 400]]


def browned(folder):
    crop = Image.open(folder / "crop.png")
    ImageDraw.Draw(crop).rectangle((0, 0, 30, 400), fill=(214, 205, 186))
    crop.save(folder / "crop.png")


def recut(art_python, folder, params, *args):
    (folder / "params.json").write_text(json.dumps(params))
    result = art_python("vignette.py", folder, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    stats = json.loads((folder / "cut-stats.json").read_text())
    return (folder / "cut.png").read_bytes(), stats["cached_bg"], result.stdout


def test_the_cut_is_made_in_full_unless_the_cache_is_asked_for(art_python, tmp_path):
    folder = tmp_path / "plain"
    cut(art_python, folder, {**PARAMS, "tailoff": [TAIL]})
    stats = json.loads((folder / "cut-stats.json").read_text())
    assert stats["cached_bg"] is False and not (folder / CACHE).exists()
    assert (stats["crop_size"], len(stats["trim_bbox"])) == ([600, 400], 4)
    result = art_python("vignette.py", folder, "--no-such-flag")
    assert result.returncode != 0 and "--no-such-flag" in result.stderr


def test_a_cached_field_gives_the_same_cut_as_a_full_run(art_python, tmp_path):
    folder = tmp_path / "cached"
    params = {**PARAMS, "tailoff": [TAIL]}
    cut(art_python, folder, params, "--cache")
    assert (folder / CACHE).is_file()
    # Only the tailoff changed, which the field does not depend on: the cache is used.
    shorter = {**PARAMS, "tailoff": [TAIL | {"start": [500, 200]}]}
    cached, used, said = recut(art_python, folder, shorter, "--cache")
    assert used and "run without --cache to file" in said
    full, used, _ = recut(art_python, folder, shorter)
    assert not used and cached == full
    assert not (folder / CACHE).exists()  # a full run leaves no cache beside the cut


def test_a_changed_drop_is_never_cut_from_a_stale_field(art_python, tmp_path):
    folder = tmp_path / "dropped"
    folder.mkdir()
    brush(folder)
    browned(folder)
    recut(art_python, folder, PARAMS, "--cache")
    # Dropped pixels are not sampled, so the field beside them moves with the polygon.
    dropped = {**PARAMS, "drop": [FACING]}
    fast, used, _ = recut(art_python, folder, dropped, "--cache")
    assert not used
    again, used, _ = recut(art_python, folder, dropped, "--cache")
    assert used and again == fast
    full, used, _ = recut(art_python, folder, dropped)
    assert not used and full == fast
    # and it does differ from the cut the stale field would have given
    stale, _, _ = recut(art_python, folder, PARAMS)
    assert stale != full


def test_a_damaged_or_foreign_cache_is_ignored(art_python, tmp_path):
    folder = tmp_path / "damaged"
    cut(art_python, folder, PARAMS, "--cache")
    full = (folder / "cut.png").read_bytes()
    whole = (folder / CACHE).read_bytes()
    for damaged in (b"not an archive", whole[: len(whole) // 2]):
        (folder / CACHE).write_bytes(damaged)
        again, used, _ = recut(art_python, folder, PARAMS, "--cache")
        assert not used and again == full
    # a cache from another crop: the key holds the crop's bytes
    browned(folder)
    other, used, _ = recut(art_python, folder, PARAMS, "--cache")
    assert not used and other != full


def test_debug_spec_edge_crops_and_spec_conflicts(art_python, tmp_path):
    folder = tmp_path / "artifacts"
    params = {
        **PARAMS,
        "protect": [[[470, 175], [530, 175], [530, 225], [470, 225]]],
        "drop": [[[280, 170], [340, 170], [340, 230], [280, 230]]],
        "tailoff": [
            TAIL,
            {"what": "Overlap end", "start": [490, 205], "end": [565, 205], "width": 30},
        ],
    }
    cut(art_python, folder, params)
    assert (folder / "debug-spec.png").is_file()
    with Image.open(folder / "debug-spec.png") as overlay:
        assert overlay.size == SIZE

    result = art_python("qa.py", folder)
    with Image.open(folder / "edge-crops.png") as sheet:
        assert sheet.width >= 360 and sheet.height > 200  # a row for each corridor and drop
    qa = json.loads((folder / "qa.json").read_text())
    # A warning: it never fails the cut by itself, and says so where the checks are listed.
    assert qa["spec"]["ok"] is True and qa["spec"]["warn"] is True
    assert qa["spec"]["protect_tailoff"] == [
        {"protect": 0, "tailoff": 0, "px": qa["spec"]["protect_tailoff"][0]["px"]},
        {"protect": 0, "tailoff": 1, "px": qa["spec"]["protect_tailoff"][1]["px"]},
    ]
    assert [(o["tailoff_a"], o["tailoff_b"]) for o in qa["spec"]["tailoff_overlap"]] == [(0, 1)]
    assert [o["drop"] for o in qa["spec"]["drop_on_ink"]] == [0]
    assert any(line.split()[:2] == ["warn", "spec"] for line in result.stdout.splitlines())


def test_a_spec_without_conflicts_does_not_warn(art_python, tmp_path):
    folder = tmp_path / "clean"
    # a drop over open page, clear of the stroke
    clear = [[100, 40], [300, 40], [300, 90], [100, 90]]
    cut(art_python, folder, {**PARAMS, "drop": [clear], "tailoff": [TAIL]})
    result = art_python("qa.py", folder)
    assert result.returncode == 0, result.stdout + result.stderr
    spec = json.loads((folder / "qa.json").read_text())["spec"]
    assert spec == {
        "ok": True,
        "warn": False,
        "protect_tailoff": [],
        "tailoff_overlap": [],
        "drop_on_ink": [],
    }
    assert any(line.split()[:2] == ["ok", "spec"] for line in result.stdout.splitlines())
