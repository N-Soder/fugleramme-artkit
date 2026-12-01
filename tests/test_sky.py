"""params.json `sky`: painted sky the cut retones on purpose, out of qa.py's erased check only
(CUTTING.md rule 22), and the guards that stop it covering drawing.

qa.py needs numpy, which lives in upstream's locked environment, so these run only with
FUGART_TEST_UPSTREAM set (as tests/test_qa.py does).
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

TOOLS = Path(__file__).parents[1] / "tools"
PAGE = (232, 224, 205)
SIZE = (600, 500)
BIRD = [60, 170, 240, 330]
HILLS = [240, 300, 520, 380]
SKY_TOP, SKY_PX = 200, 9  # the wash deepens from SKY_TOP down to the hills by this many levels
OUTLINE = [230, 250, 530, 390]
SKY = [[250, 215], [510, 215], [510, 298], [250, 298]]
TWIG = (520, 340, 580, 350)  # faint, joined to the hills, clear of the sky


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


def scene(folder, params, twig=False, mark=None):
    """A bird by hills under a painted wash; the cut retones the wash to the page."""
    folder.mkdir(exist_ok=True)
    crop = Image.new("RGB", SIZE, PAGE)
    draw = ImageDraw.Draw(crop)
    for y in range(SKY_TOP, HILLS[1]):
        step = round(SKY_PX * min(1, (y - SKY_TOP) / 60))
        draw.line([(260, y), (500, y)], fill=tuple(v - step for v in PAGE))
    if mark:
        draw.line(mark[0], fill=mark[1], width=mark[2])
    draw.ellipse(BIRD, fill=(90, 70, 50))
    draw.rectangle(HILLS, fill=(120, 125, 130))
    if twig:
        draw.rectangle(TWIG, fill=(212, 202, 182))
    crop.save(folder / "crop.png")
    alpha = Image.new("L", SIZE, 0)
    draw = ImageDraw.Draw(alpha)
    draw.ellipse([BIRD[0] - 10, BIRD[1] - 10, BIRD[2] + 10, BIRD[3] + 10], fill=255)
    draw.rectangle(OUTLINE, fill=255)
    if twig:
        draw.rectangle([TWIG[0], TWIG[1] - 10, TWIG[2] + 10, TWIG[3] + 10], fill=255)
    cut = Image.new("RGB", SIZE, PAGE)
    for box in ([50, 160, 250, 340], HILLS):
        cut.paste(crop.crop(box), box[:2])
    draw = ImageDraw.Draw(cut)
    draw.rectangle([241, 250, 530, HILLS[1] - 1], fill=PAGE)
    draw.rectangle(HILLS, fill=(120, 125, 130))
    cut.putalpha(alpha)
    cut.save(folder / "cut.png")
    cut.crop(alpha.getbbox()).save(folder / "final.png")
    (folder / "params.json").write_text(json.dumps({"seeds": [[150, 250]], **params}))


def verdict(folder):
    return json.loads((folder / "qa.json").read_text())


def test_without_sky_a_retoned_wash_is_judged_as_drawing(art_python, tmp_path):
    # The values are what qa.py gave this plate before it knew `sky`; [] declares nothing.
    reports = []
    for name, params in (("absent", {}), ("empty", {"sky": []})):
        scene(tmp_path / name, params)
        assert art_python("qa.py", tmp_path / name).returncode == 1
        reports.append(verdict(tmp_path / name))
        assert "Painted sky" not in (tmp_path / name / "disclosure.md").read_text()
    assert reports[0] == reports[1]
    assert "sky" not in reports[0]
    assert reports[0]["erased"] == {
        "ok": False,
        "blobs": [{"px": 1401, "bbox": [468, 248, 508, 300]}],
        "foxing": [],
    }
    assert reports[0]["lost"] == {
        "ok": True,
        "strong": [],
        "pale": [],
        "specks": [],
        "noise_p90": 0.8,
    }


def test_declared_sky_passes_and_is_reported(art_python, tmp_path):
    scene(tmp_path, {"sky": [SKY]})
    result = art_python("qa.py", tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    qa = verdict(tmp_path)
    assert qa["erased"] == {"ok": True, "blobs": [], "foxing": []}
    sky = qa["sky"]
    assert sky["ok"] and sky["problems"] == [] and sky["polygons"] == 1
    assert sky["px"] > 20000 and sky["drawn_px"] == 0
    assert sky["erased_px"] >= sky["would_fail_px"] > 1000
    assert sky["would_fail"][0]["bbox"] == [468, 248, 508, 300]
    assert (
        "- Painted sky retoned to the page tone in 1 declared area.\n"
        in (tmp_path / "disclosure.md").read_text()
    )
    sheet = Image.open(tmp_path / "erased.jpg").convert("RGB")
    green = sum(g > r + 60 and g > b + 30 for r, g, b in sheet.get_flattened_data())
    assert green > 50  # the declared outline, on the spot it excuses


def test_two_areas_are_counted_in_the_disclosure(art_python, tmp_path):
    left = [[x if x < 400 else 380, y] for x, y in SKY]
    right = [[x if x > 400 else 380, y] for x, y in SKY]
    scene(tmp_path, {"sky": [left, right]})
    result = art_python("qa.py", tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert verdict(tmp_path)["sky"]["polygons"] == 2
    assert "in 2 declared areas." in (tmp_path / "disclosure.md").read_text()


def test_faded_drawing_outside_the_sky_still_fails(art_python, tmp_path):
    scene(tmp_path, {"sky": [SKY]}, twig=True)
    assert art_python("qa.py", tmp_path).returncode == 1
    qa = verdict(tmp_path)
    assert qa["sky"]["ok"] and not qa["erased"]["ok"]
    x0, y0 = qa["erased"]["blobs"][0]["bbox"][:2]
    assert x0 >= TWIG[0] - 8 and y0 >= TWIG[1] - 8


def test_a_fade_left_in_pieces_round_the_sky_still_fails(art_python, tmp_path):
    # Polygons that cut the faded part into pieces each under erased_px excuse none of it.
    # Columns 6 px wide leave 3 px of it between them.
    columns = [[[x, 215], [x + 5, 215], [x + 5, 298], [x, 298]] for x in range(250, 505, 9)]
    scene(tmp_path, {"sky": columns})
    assert art_python("qa.py", tmp_path).returncode == 1
    qa = verdict(tmp_path)
    assert qa["sky"]["ok"], qa["sky"]
    assert not qa["erased"]["ok"]


def over(*points):
    return [list(p) for p in points]


@pytest.mark.parametrize(
    ("polygon", "extra", "mark", "problem"),
    [
        # into the hills
        (over((250, 215), (510, 215), (510, 315), (250, 315)), {}, None, "of drawing"),
        # a faint outline, too weak to be ink
        (SKY, {}, ([(270, 270), (480, 270)], (210, 202, 184), 2), "of drawing"),
        # up to a protected part
        (SKY, {"protect": [[[480, 280], [520, 280], [520, 320], [480, 320]]]}, None, "protect"),
        # nothing but the inside of the outline: how a white breast would be covered
        (over((270, 260), (490, 260), (490, 296), (270, 296)), {}, None, "kept outline"),
    ],
    ids=["ink", "faint-line", "protect", "inside"],
)
def test_sky_over_drawing_fails_and_excuses_nothing(
    art_python, tmp_path, polygon, extra, mark, problem
):
    scene(tmp_path, {"sky": [polygon], **extra}, mark=mark)
    assert art_python("qa.py", tmp_path).returncode == 1
    qa = verdict(tmp_path)
    assert not qa["sky"]["ok"] and problem in " ".join(qa["sky"]["problems"])
    assert not qa["erased"]["ok"]


def test_a_paper_speck_in_the_sky_is_allowed(art_python, tmp_path):
    scene(tmp_path, {"sky": [SKY]}, mark=([(400, 260), (402, 260)], (190, 180, 160), 3))
    result = art_python("qa.py", tmp_path)
    assert result.returncode == 0, result.stdout
    assert verdict(tmp_path)["sky"]["drawn_px"] > 0


@pytest.mark.parametrize(
    ("sky", "problem"),
    [
        ("all of it", "must be a list of polygons"),
        (None, "must be a list of polygons"),
        (SKY, "three or more [x, y] points"),  # one polygon, not a list of them
        ([SKY[:2]], "three or more [x, y] points"),
        ([[[250, 215], [510, "215"], [510, 298]]], "three or more [x, y] points"),
        ([[[250, 215], [5100, 215], [510, 298]]], "outside the 600x500 crop"),
        ([[[250, 215], [300, 215], [510, 215]]], "has no area"),
    ],
)
def test_malformed_sky_fails_clearly(art_python, tmp_path, sky, problem):
    scene(tmp_path, {"sky": sky})
    result = art_python("qa.py", tmp_path)
    assert result.returncode == 1 and problem in result.stdout, result.stdout + result.stderr
    qa = verdict(tmp_path)
    assert not qa["sky"]["ok"] and not qa["erased"]["ok"]


def test_vignette_ignores_sky(art_python, tmp_path):
    for name, sky in (("absent", {}), ("declared", {"sky": [SKY]})):
        scene(tmp_path / name, {"balance": list(PAGE), **sky})
        result = art_python("vignette.py", tmp_path / name)
        assert result.returncode == 0, result.stdout + result.stderr
    cuts = [(tmp_path / n / "cut.png").read_bytes() for n in ("absent", "declared")]
    assert cuts[0] == cuts[1]


ESTIMATE = """
import json, sys
from pathlib import Path
import numpy as np
from PIL import Image
sys.path.insert(0, {tools!r})
import qa
folder = Path(sys.argv[1])
crop = np.asarray(Image.open(folder / "crop.png").convert("RGB"), np.float32)
drop = qa.region([{drop}], (crop.shape[1], crop.shape[0]))
beside = (slice(140, 160), slice(200, 400))
print(json.dumps([
    float(np.abs(qa.page_estimate(crop, skip=skip)[beside] - {page}).max())
    for skip in (None, drop)
]))
"""


def test_dropped_strip_does_not_skew_the_page_estimate(art_python, tmp_path):
    # A facing page, inside the first pass's tolerance of this one, along the crop's top.
    strip = [[0, 0], [600, 0], [600, 136], [0, 136]]
    crop = Image.new("RGB", SIZE, PAGE)
    ImageDraw.Draw(crop).rectangle([0, 0, 600, 135], fill=tuple(v - 20 for v in PAGE))
    crop.save(tmp_path / "crop.png")
    script = tmp_path / "estimate.py"
    script.write_text(ESTIMATE.format(tools=str(TOOLS), drop=strip, page=list(PAGE)))
    result = art_python(script, tmp_path)
    assert result.returncode == 0, result.stderr
    sampled, skipped = json.loads(result.stdout)
    assert sampled > 4  # more than erased_rise: clean page beside the strip reads as drawing
    assert skipped < 1
