"""A declared wash fade changes only the cut and excuses only erased pixels it retouched."""

import json

import pytest
from PIL import Image, ImageDraw
from test_tailoff import art_python

__all__ = ["art_python"]

PAGE = (232, 224, 205)
INK = (120, 102, 80)
SIZE = (320, 240)
FADE = {
    "what": "Ground beside the removed bird",
    "contour": [[230, 100], [230, 225]],
    "source_rows": [105, 190],
    "source_limit": 90,
    "depth": 32,
}
PARAMS = {"seeds": [[120, 145]], "balance": list(PAGE)}


def scene(folder):
    crop = Image.new("RGB", SIZE, PAGE)
    draw = ImageDraw.Draw(crop)
    for y in range(100, 195):
        start = 30 if y % 40 < 20 else 48
        draw.line([(start, y), (183, y)], fill=INK)
    # Two erased patches within the cut, separated by untouched pigment.
    draw.rectangle((183, 128, 270, 172), fill=INK)
    draw.rectangle((244, 132, 275, 168), fill=(205, 195, 176))
    draw.rectangle((90, 80, 115, 112), fill=(205, 195, 176))
    crop.save(folder / "crop.png")
    return crop


def settings(folder, extra):
    (folder / "params.json").write_text(json.dumps(PARAMS | extra))


def simulated_cut(folder, crop, left_loss=False, right_transparent=False, right_edge=288):
    cut = crop.copy()
    draw = ImageDraw.Draw(cut)
    draw.rectangle((244, 132, 275, 168), fill=PAGE)
    if left_loss:
        draw.rectangle((90, 80, 115, 112), fill=PAGE)
    alpha = Image.new("L", SIZE)
    ImageDraw.Draw(alpha).rectangle(
        (18, 65, 190 if right_transparent else right_edge, 210), fill=255
    )
    cut.putalpha(alpha)
    cut.save(folder / "cut.png")
    cut.crop(alpha.getbbox()).save(folder / "final.png")


def qa(art_python, folder):
    result = art_python("qa.py", folder)
    assert (folder / "qa.json").exists(), result.stdout + result.stderr
    return json.loads((folder / "qa.json").read_text())


def test_cut_fades_existing_pigment_and_keeps_native_crop(art_python, tmp_path):
    scene(tmp_path)
    native = (tmp_path / "crop.png").read_bytes()
    results = []
    for extra in ({}, {"wash_fade": [FADE]}):
        settings(tmp_path, extra)
        result = art_python("vignette.py", tmp_path)
        assert result.returncode == 0, result.stdout + result.stderr
        results.append(Image.open(tmp_path / "cut.png").copy())
        assert (tmp_path / "crop.png").read_bytes() == native
    plain, faded = results
    assert plain.getpixel((125, 145))[:3] == faded.getpixel((125, 145))[:3]
    assert sum(plain.getpixel((250, 145))[:3]) < sum(faded.getpixel((250, 145))[:3])


def test_qa_excuses_only_the_declared_wash(art_python, tmp_path):
    crop = scene(tmp_path)
    simulated_cut(tmp_path, crop, left_loss=True)
    settings(tmp_path, {})
    original = qa(art_python, tmp_path)
    assert len(original["erased"]["blobs"]) == 2
    settings(tmp_path, {"wash_fade": [FADE]})
    result = qa(art_python, tmp_path)
    assert result["wash_fade"]["ok"], result["wash_fade"]
    assert result["wash_fade"]["would_fail"]
    blobs = result["erased"]["blobs"]
    assert len(blobs) == 1 and blobs[0]["bbox"][2] <= 120, blobs
    assert original["lost"] == result["lost"] and original["box"] == result["box"]
    assert (
        "Ground beside the removed bird faded toward the page tone"
        in (tmp_path / "disclosure.md").read_text()
    )


def test_a_declared_wash_does_not_excuse_transparency_where_it_keeps_paint(art_python, tmp_path):
    crop = scene(tmp_path)
    # The cut ends at x=190, inside the contour, where the fade keeps the pigment.
    simulated_cut(tmp_path, crop, right_transparent=True)
    settings(tmp_path, {"wash_fade": [FADE]})
    result = qa(art_python, tmp_path)
    assert result["wash_fade"]["ok"]
    assert not result["lost"]["ok"]


def test_what_the_fade_clears_entirely_is_not_lost_and_is_disclosed(art_python, tmp_path):
    crop = scene(tmp_path)
    # outer_depth 12: the fade clears everything right of x=242 to page tone. A cut that
    # ends there loses only what the declaration already took out.
    simulated_cut(tmp_path, crop, right_edge=245)
    settings(tmp_path, {})
    assert not qa(art_python, tmp_path)["lost"]["ok"]
    settings(tmp_path, {"wash_fade": [FADE | {"outer_depth": 12}]})
    result = qa(art_python, tmp_path)
    assert result["wash_fade"]["ok"], result["wash_fade"]
    assert result["wash_fade"]["areas"][0]["cleared_paint_px"] > 0
    assert result["lost"]["ok"], result["lost"]
    assert "removed entirely beyond its outer edge" in (tmp_path / "disclosure.md").read_text()


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ({"protect": [[[247, 134], [270, 134], [270, 163], [247, 163]]]}, "protect"),
        ({"wash_fade": [FADE | {"source_rows": [110, 300]}]}, "source_rows"),
    ],
)
def test_invalid_fade_excuses_nothing(art_python, tmp_path, extra, problem):
    crop = scene(tmp_path)
    simulated_cut(tmp_path, crop)
    settings(tmp_path, {"wash_fade": [FADE]} | extra)
    result = qa(art_python, tmp_path)
    assert not result["wash_fade"]["ok"]
    assert problem in " ".join(result["wash_fade"]["problems"])
    assert not result["erased"]["ok"]
