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

    def run(tool, folder):
        return subprocess.run(
            ["uv", "run", "--locked", "python", "-B", str(TOOLS / tool), str(folder)],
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


def cut(art_python, folder, params):
    folder.mkdir(exist_ok=True)
    brush(folder)
    (folder / "params.json").write_text(json.dumps(params))
    result = art_python("vignette.py", folder)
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
    assert (
        "- Branch end clipped by the scan's trimmed page edge thinned out along its brush"
        " strokes over 80 px." in lines
    )

    # The same cut without the declaration is a loss: qa does not guess at intent.
    (folder / "params.json").write_text(json.dumps(PARAMS))
    assert art_python("qa.py", folder).returncode == 1
    assert "thinned out" not in (folder / "disclosure.md").read_text()


def test_debug_spec_edge_crops_cache_and_spec_conflicts(art_python, tmp_path):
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
    stats = json.loads((folder / "cut-stats.json").read_text())
    assert stats["cached_bg"] is False
    assert "plate_transform" in stats and stats["plate_transform"]["pad"] == 40

    # Second pass with changed tailoff reuses cached background field.
    params_v2 = {**params, "tailoff": [TAIL]}
    (folder / "params.json").write_text(json.dumps(params_v2))
    assert art_python("vignette.py", folder).returncode == 0
    assert json.loads((folder / "cut-stats.json").read_text())["cached_bg"] is True

    # Restore conflicting params for qa.py conflict checks and 1:1 edge-crops.png.
    (folder / "params.json").write_text(json.dumps(params))
    art_python("qa.py", folder)
    assert (folder / "edge-crops.png").is_file()
    qa = json.loads((folder / "qa.json").read_text())
    assert qa["spec"]["warn"] is True
    assert qa["spec"]["protect_tailoff"]
    assert qa["spec"]["tailoff_overlap"]
    assert qa["spec"]["drop_on_ink"]
