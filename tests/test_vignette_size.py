"""vignette.py refuses a crop bigger than plate.py makes, before decoding it."""

import json

from PIL import Image
from test_tailoff import art_python

__all__ = ["art_python"]


def candidate(folder, size):
    Image.new("RGB", size, (232, 224, 205)).save(folder / "crop.png")
    params = {"seeds": [[5, 5]], "balance": [232, 224, 205]}
    (folder / "params.json").write_text(json.dumps(params))


def test_an_oversized_crop_is_refused_with_the_way_out(art_python, tmp_path):
    candidate(tmp_path, (2401, 40))
    result = art_python("vignette.py", tmp_path)
    assert result.returncode != 0
    assert "crop.png is 2401x40" in result.stderr
    assert "Cutting outside fugart" in result.stderr
    assert not (tmp_path / "cut.png").exists()


def test_a_crop_at_the_working_size_is_cut(art_python, tmp_path):
    candidate(tmp_path, (2400, 40))
    result = art_python("vignette.py", tmp_path)
    assert "crop.png is" not in result.stderr, result.stderr
