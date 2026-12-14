"""tools/qa.py catches each way a PR #261 plate was sent back, on synthetic plates.

qa.py needs numpy, which lives in upstream's locked environment, so these run only with
ARTKIT_TEST_UPSTREAM set (as the real-checkout smoke test does).
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

QA = Path(__file__).parents[1] / "tools/qa.py"
PAGE = (232, 224, 205)  # an aged page
SIZE = (600, 500)
BIRD = [200, 150, 420, 330]
LEAF = [460, 360, 540, 430]  # pale wash, brighter than the bird but not page


@pytest.fixture(scope="session")
def art_python(tmp_path_factory):
    upstream = os.environ.get("ARTKIT_TEST_UPSTREAM")
    if not upstream:
        pytest.skip("set ARTKIT_TEST_UPSTREAM to run qa.py in upstream's environment")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(tmp_path_factory.mktemp("art") / "env")

    def run(folder):
        return subprocess.run(
            ["uv", "run", "--locked", "python", "-B", str(QA), str(folder)],
            cwd=upstream,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )

    return run


def plate(folder, bird=BIRD, leaf=True):
    crop = Image.new("RGB", SIZE, PAGE)
    draw = ImageDraw.Draw(crop)
    draw.ellipse(bird, fill=(90, 70, 50))
    if leaf:
        draw.ellipse(LEAF, fill=(205, 200, 160))
        draw.line([(400, 300), (480, 380)], fill=(150, 130, 100), width=8)  # its stalk
    crop.save(folder / "crop.png")
    return crop


def cut(folder, crop, keep, saturate=1.0, joined=True):
    alpha = Image.new("L", SIZE, 0)
    draw = ImageDraw.Draw(alpha)
    for box in keep:
        draw.ellipse([box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10], fill=255)
    if joined and LEAF in keep:
        draw.line([(400, 300), (480, 380)], fill=255, width=30)
    rgba = crop.copy()
    rgba.putalpha(alpha)
    rgba.save(folder / "cut.png")
    final = rgba.crop(alpha.getbbox())
    if saturate != 1.0:
        from PIL import ImageEnhance

        rgb = ImageEnhance.Color(final.convert("RGB")).enhance(saturate)
        rgb.putalpha(final.getchannel("A"))
        final = rgb
    final.save(folder / "final.png")
    (folder / "params.json").write_text(json.dumps({"seeds": [[300, 240]]}))


def verdict(folder):
    return json.loads((folder / "qa.json").read_text())


def test_whole_vignette_passes(art_python, tmp_path):
    crop = plate(tmp_path)
    cut(tmp_path, crop, [BIRD, LEAF])
    result = art_python(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert verdict(tmp_path)["ok"]
    assert (tmp_path / "lost.jpg").exists() and (tmp_path / "disclosure.md").exists()


def test_eaten_pale_leaf_fails(art_python, tmp_path):
    crop = plate(tmp_path)
    cut(tmp_path, crop, [BIRD])
    result = art_python(tmp_path)
    assert result.returncode == 1
    lost = verdict(tmp_path)["lost"]
    assert not lost["ok"] and lost["pale"] + lost["strong"]


def test_dropped_region_is_not_a_loss(art_python, tmp_path):
    crop = plate(tmp_path)
    cut(tmp_path, crop, [BIRD])
    x0, y0, x1, y1 = LEAF
    x0, y0 = 392, 298  # the leaf and its whole stalk, clear of the bird
    drop = [[x0, y0], [x1 + 15, y0], [x1 + 15, y1 + 15], [x0, y1 + 15]]
    (tmp_path / "params.json").write_text(json.dumps({"seeds": [[300, 240]], "drop": [drop]}))
    assert art_python(tmp_path).returncode == 0
    assert "Removed 1" in (tmp_path / "disclosure.md").read_text()


def test_clipped_box_fails(art_python, tmp_path):
    clipped = [-60, 150, 160, 330]  # the bird runs off the left edge of the crop
    crop = plate(tmp_path, bird=clipped, leaf=False)
    cut(tmp_path, crop, [clipped])
    assert art_python(tmp_path).returncode == 1
    assert not verdict(tmp_path)["box"]["ok"]


def test_oversaturated_final_fails(art_python, tmp_path):
    crop = plate(tmp_path)
    cut(tmp_path, crop, [BIRD, LEAF], saturate=1.6)
    assert art_python(tmp_path).returncode == 1
    assert not verdict(tmp_path)["colour"]["ok"]


def test_foxing_far_from_the_drawing_is_reported_not_failed(art_python, tmp_path):
    crop = plate(tmp_path, leaf=False)
    draw = ImageDraw.Draw(crop)
    for x, y in [(60, 60), (540, 80), (80, 440), (560, 460), (300, 470)]:
        draw.ellipse([x, y, x + 9, y + 9], fill=(196, 150, 110))  # rust-coloured age spots
    crop.save(tmp_path / "crop.png")
    cut(tmp_path, crop, [BIRD])
    result = art_python(tmp_path)
    assert result.returncode == 0, result.stdout
    lost = verdict(tmp_path)["lost"]
    assert lost["specks"] and not lost["strong"] and not lost["pale"]


def test_small_loss_against_the_outline_fails(art_python, tmp_path):
    # a tail tip clipped off at the outline: small, but touching the kept drawing
    crop = plate(tmp_path, leaf=False)
    ImageDraw.Draw(crop).rectangle([420, 236, 446, 246], fill=(90, 70, 50))
    crop.save(tmp_path / "crop.png")
    cut(tmp_path, crop, [BIRD])
    assert art_python(tmp_path).returncode == 1
    assert not verdict(tmp_path)["lost"]["ok"]


def test_open_pocket_inside_the_outline_fails(art_python, tmp_path):
    # a pocket of page enclosed by the drawing but cut open (PR #322: page-tone it instead)
    crop = plate(tmp_path, leaf=False)
    cut(tmp_path, crop, [BIRD])
    for name in ("cut.png", "final.png"):
        image = Image.open(tmp_path / name)
        alpha = image.getchannel("A")
        x0, y0 = (0, 0) if name == "final.png" else (BIRD[0] - 10, BIRD[1] - 10)
        ImageDraw.Draw(alpha).rectangle([x0 + 90, y0 + 80, x0 + 130, y0 + 110], fill=0)
        image.putalpha(alpha)
        image.save(tmp_path / name)
    assert art_python(tmp_path).returncode == 1
    assert not verdict(tmp_path)["pockets"]["ok"]


def test_floating_part_fails(art_python, tmp_path):
    # a leaf kept as its own island, detached from the vignette (maintainer, #124)
    far = [470, 20, 560, 80]
    crop = plate(tmp_path, leaf=False)
    ImageDraw.Draw(crop).ellipse(far, fill=(120, 140, 90))
    crop.save(tmp_path / "crop.png")
    cut(tmp_path, crop, [BIRD, far], joined=False)
    assert art_python(tmp_path).returncode == 1
    assert not verdict(tmp_path)["floating"]["ok"]


def test_drawing_painted_over_in_page_tone_fails(art_python, tmp_path):
    # PR #348: a pale twig end kept inside the outline but faded to the page colour.
    # Nothing turned transparent, so the lost check passes; the erased check must not.
    crop = plate(tmp_path, leaf=False)
    twig = [(415, 240), (540, 240)]
    ImageDraw.Draw(crop).line(twig, fill=(212, 202, 182), width=10)
    crop.save(tmp_path / "crop.png")
    cut(tmp_path, crop, [BIRD, [415, 225, 545, 255]])
    painted = Image.open(tmp_path / "cut.png")
    ImageDraw.Draw(painted).line([(440, 240), (540, 240)], fill=PAGE + (255,), width=14)
    painted.save(tmp_path / "cut.png")
    result = art_python(tmp_path)
    assert result.returncode == 1, result.stdout
    qa = verdict(tmp_path)
    assert qa["lost"]["ok"] and not qa["erased"]["ok"]
    assert (tmp_path / "erased.jpg").exists()


def test_faded_foxing_is_reported_not_failed(art_python, tmp_path):
    # A rust spot inside the outline with no path to ink may fade with the page (#348).
    crop = plate(tmp_path, leaf=False)
    ImageDraw.Draw(crop).ellipse([440, 200, 470, 230], fill=(220, 205, 180))
    crop.save(tmp_path / "crop.png")
    cut(tmp_path, crop, [BIRD, [430, 190, 480, 240]])
    painted = Image.open(tmp_path / "cut.png")
    ImageDraw.Draw(painted).ellipse([436, 196, 474, 234], fill=PAGE + (255,))
    painted.save(tmp_path / "cut.png")
    result = art_python(tmp_path)
    erased = verdict(tmp_path)["erased"]
    assert erased["ok"] and erased["foxing"], result.stdout


# A page that browns toward the gutter at the top: blue falls 46 levels over 240 px, well
# past the first pass's tolerance of the page tone, but smoothly (Singing Honeyeater, perth-01).
BROWNING = (12, 30, 46)
GUTTER_PX = 240
HIGH_BIRD = [200, 60, 420, 240]  # its back sits in the browned band
TWIG = [(395, 100), (530, 100)]
CHIN = [400, 112, 446, 150]  # white, joined to the bird by the bill


def gutter(flat, browned):
    """The scan of `flat` on a page browned toward the top, as paper darkens what is on it."""
    if not browned:
        return flat.copy()
    shade = Image.new("RGB", flat.size, (255, 255, 255))
    draw = ImageDraw.Draw(shade)
    for y in range(GUTTER_PX):
        t = 1 - y / GUTTER_PX
        tone = tuple(round(255 * (p - t * b) / p) for p, b in zip(PAGE, BROWNING, strict=True))
        draw.line([(0, y), (SIZE[0], y)], fill=tone)
    return ImageChops.multiply(flat, shade)


def gutter_plate(folder, browned, part=None, fade=False, eat=False):
    """A bird high on the page, perhaps with a pale part; the cut on the flattened page.

    `fade` paints the part over in page tone and keeps it opaque (erased); `eat` leaves it
    out of the outline (lost). vignette.py lands the page on one tone, so the cut does too.
    """
    flat = Image.new("RGB", SIZE, PAGE)
    draw = ImageDraw.Draw(flat)
    draw.ellipse(HIGH_BIRD, fill=(90, 70, 50))
    kept = [HIGH_BIRD]
    if part == "twig":
        draw.line(TWIG, fill=(212, 202, 182), width=10)
        kept.append([TWIG[0][0], 85, TWIG[1][0] + 5, 115])
    elif part == "chin":
        draw.ellipse(CHIN, fill=(246, 243, 234))
        kept.append(CHIN)
    gutter(flat, browned).save(folder / "crop.png")
    alpha = Image.new("L", SIZE, 0)
    for box in kept if not eat else kept[:1]:
        ImageDraw.Draw(alpha).ellipse([box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10], 255)
    cut = flat.copy()
    if fade and part == "twig":
        ImageDraw.Draw(cut).line([(420, 100), (530, 100)], fill=PAGE, width=14)
    elif fade and part == "chin":
        ImageDraw.Draw(cut).ellipse([404, 108, 450, 154], fill=PAGE)
    cut.putalpha(alpha)
    cut.save(folder / "cut.png")
    cut.crop(alpha.getbbox()).save(folder / "final.png")
    (folder / "params.json").write_text(json.dumps({"seeds": [[310, 150]]}))


def test_clean_cut_on_a_browned_page_passes(art_python, tmp_path):
    # The browning is page: not a clipped box along the top, not lost wash, not erased.
    gutter_plate(tmp_path, browned=True, part="twig")
    result = art_python(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    qa = verdict(tmp_path)
    assert qa["box"]["ok"] and qa["lost"]["ok"] and qa["erased"]["ok"]
    assert not qa["erased"]["blobs"] and not qa["lost"]["specks"]


@pytest.mark.parametrize("browned", [False, True], ids=["flat", "browned"])
@pytest.mark.parametrize("part", ["chin", "twig"])
def test_faint_drawing_faded_to_page_fails_on_any_page(art_python, tmp_path, browned, part):
    # Following the page's browning must not take in faint drawing on it (PR #348).
    gutter_plate(tmp_path, browned=browned, part=part, fade=True)
    result = art_python(tmp_path)
    assert result.returncode == 1, result.stdout
    qa = verdict(tmp_path)
    assert qa["lost"]["ok"] and not qa["erased"]["ok"], result.stdout


def test_faint_twig_cut_away_on_a_browned_page_fails(art_python, tmp_path):
    # Left transparent rather than faded. (A chin this small sits under lost_pale_px on any
    # page; erased cannot see transparency. The full-size look in rule 6 covers it.)
    gutter_plate(tmp_path, browned=True, part="twig", eat=True)
    result = art_python(tmp_path)
    assert result.returncode == 1, result.stdout
    assert not verdict(tmp_path)["lost"]["ok"], result.stdout


def wash_plate(folder, protect, edge=False):
    """A bird on a wash that fades into the page; the cut keeps it out to `protect`."""
    crop = Image.new("RGB", (1400, 1200), PAGE)
    draw = ImageDraw.Draw(crop)
    for n in range(9):  # nine one-level steps, 40 px apart: no edge anywhere
        inset = n * 40
        draw.ellipse(
            [100 + inset, 100 + inset, 1300 - inset, 1100 - inset],
            fill=tuple(v - n for v in PAGE),
        )
    if edge:  # the same shape, but drawn on the plate
        draw.ellipse([250, 200, 1150, 1000], fill=(205, 200, 160))
    draw.ellipse([600, 500, 800, 700], fill=(90, 70, 50))
    crop.save(folder / "crop.png")
    alpha = Image.new("L", crop.size, 0)
    ImageDraw.Draw(alpha).ellipse(
        [225, 175, 1175, 1025] if protect else [575, 475, 825, 725], fill=255
    )
    rgba = crop.copy()
    rgba.putalpha(alpha)
    rgba.save(folder / "cut.png")
    rgba.crop(alpha.getbbox()).save(folder / "final.png")
    params = {"seeds": [[700, 600]]}
    if protect:
        params["protect"] = [protect]
    (folder / "params.json").write_text(json.dumps(params))


def oval():
    from math import cos, pi, sin

    turns = [2 * pi * n / 60 for n in range(60)]
    return [[700 + 450 * cos(a), 600 + 400 * sin(a)] for a in turns]


def test_a_protect_shape_that_makes_the_outline_fails(art_python, tmp_path):
    wash_plate(tmp_path, oval())
    assert art_python(tmp_path).returncode == 1
    report = verdict(tmp_path)
    assert not report["protect"]["ok"] and report["protect"]["longest_px"] > 3000
    assert all(
        v["ok"] for k, v in report.items() if isinstance(v, dict) and "ok" in v and k != "protect"
    )
    sheet = Image.open(tmp_path / "outline.jpg").convert("RGB")
    red = sum(r > 180 and g < 70 and b < 70 for r, g, b in sheet.get_flattened_data())
    assert red > 500


def test_a_protect_shape_along_a_drawn_edge_passes(art_python, tmp_path):
    wash_plate(tmp_path, oval(), edge=True)
    art_python(tmp_path)
    assert verdict(tmp_path)["protect"] == {"ok": True, "bare_px": 0, "longest_px": 0, "look": []}


def test_without_protect_there_is_no_protect_check_but_still_a_sheet(art_python, tmp_path):
    wash_plate(tmp_path, None)
    art_python(tmp_path)
    assert "protect" not in verdict(tmp_path)
    assert (tmp_path / "outline.jpg").exists()
