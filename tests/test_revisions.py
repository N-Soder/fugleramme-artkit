import json
import shutil
from pathlib import Path

import pytest
from PIL import Image
from test_boxing import GEOMETRY, imported, save
from test_cutout import cutout as cutout_cli
from test_fetch import Response, png
from test_imports import PLATE, bring_in, reviewable
from test_review import boxed
from test_sources import approve, record

from fugart import boxing, crops, cutout, fetch, imports, review, revisions, store

assert imported and reviewable and boxed


@pytest.fixture
def candidate(boxed, tmp_path, monkeypatch):
    workspace, root = boxed
    folder = tmp_path / "candidate"
    folder.mkdir()
    old = workspace / "work/cuts/hirundo-neoxena/r001"
    shutil.copyfile(old / "crop.png", folder / "crop.png")
    with Image.open(old / "cut.png") as im:
        im.convert("RGBA").save(folder / "cut.png")
    with Image.open(old / "final.png") as im:
        im.convert("RGBA").save(folder / "final.png")

    # Native staging boundary only: the fixture's native tools copy instead of rendering.
    def prepare(root, workspace, folder):
        shutil.copyfile(folder / "final.png", folder / "shipped.webp")
        shutil.copyfile(folder / "final.png", folder / "preview.png")
        return {"returncode": 0, "stdout": "prepared", "stderr": ""}

    monkeypatch.setattr(revisions, "prepare", prepare)
    return workspace, root, folder


def replace(candidate):
    workspace, _, folder = candidate
    return revisions.replace(workspace, "Welcome Swallow", folder, "Compact pair selected")


def test_replace_preserves_history_and_invalidates_old_review(candidate):
    workspace, root, folder = candidate
    previous = review.build(workspace, "Welcome Swallow")
    review.approve(workspace, "Welcome Swallow", previous["id"], "Reviewer", "Old cut clean")
    before = (root / PLATE).read_bytes()
    result = replace(candidate)
    assert result["phase"] == "boxed"
    assert (root / PLATE).read_bytes() == (folder / "final.png").read_bytes()
    assert sorted((root / PLATE).parent.glob("hirundo-neoxena*")) == [root / PLATE]
    with store.connect(workspace) as db:
        cuts = cutout.show(db, workspace, "Welcome Swallow")
        assert cuts["revisions"] == [1, 2] and cuts["current"]["intact"]
        assert (workspace / cuts["current"]["path"] / "previous.webp").read_bytes() == before
        assert imports.show(db, "Welcome Swallow")["kind"] == "replace"
        imports.accounted_changes(db, root)
        assert not review.show(db, workspace, "Welcome Swallow")["valid"]
        assert not review.show(db, workspace, "Welcome Swallow")["approved"]
    fresh = review.build(workspace, "Welcome Swallow")
    assert fresh["record"]["inputs"]["cut_revision"] == 2
    again = replace(candidate)
    assert again["operation"] == result["operation"]
    assert "r002 already holds" in again["unchanged"] and "unchanged" not in result


@pytest.mark.parametrize("change", ["report", "recipe", "added", "removed"])
def test_replace_files_the_same_images_again_when_the_report_or_recipe_changed(candidate, change):
    workspace, root, folder = candidate
    (folder / "qa.json").write_text('{"ok": false}')
    (folder / "params.json").write_text("{}")
    first = replace(candidate)
    built = review.build(workspace, "Welcome Swallow")
    review.approve(workspace, "Welcome Swallow", built["id"], "Reviewer", "First cut clean")
    plate, geometry = (root / PLATE).read_bytes(), (root / GEOMETRY).read_bytes()
    if change == "report":
        (folder / "qa.json").write_text('{"ok": true}')
    elif change == "recipe":
        (folder / "params.json").write_text('{"sky": []}')
    elif change == "added":
        (folder / "pale-curve.py").write_text("# last step")
    else:
        (folder / "params.json").unlink()
    result = replace(candidate)
    assert "unchanged" not in result
    assert (result["cut_revision"], result["phase"]) == (3, "boxed")
    assert result["operation"] != first["operation"]
    # the artwork in the checkout does not move, but the evidence needs a fresh sign-off
    assert ((root / PLATE).read_bytes(), (root / GEOMETRY).read_bytes()) == (plate, geometry)
    cuts = workspace / "work/cuts/hirundo-neoxena"
    assert revisions.recipe(cuts / "r003") == revisions.recipe(folder)
    assert (cuts / "r002/qa.json").read_text() == '{"ok": false}'
    with store.connect(workspace) as db:
        imports.accounted_changes(db, root)
        assert cutout.show(db, workspace, "Welcome Swallow")["current"]["intact"]
        assert not review.show(db, workspace, "Welcome Swallow")["approved"]
    assert review.build(workspace, "Welcome Swallow")["record"]["inputs"]["cut_revision"] == 3
    assert replace(candidate)["operation"] == result["operation"]


def test_replace_files_every_script_and_note_with_the_cut(candidate):
    workspace, _root, folder = candidate
    kept = ("pale-curve.py", "vignette.py", "NOTES.md", "disclosure.md", "params.json")
    for name in kept:
        (folder / name).write_text(name)
    (folder / "review-01.jpg").write_bytes(b"close-up")
    (folder / "__pycache__").mkdir()
    replace(candidate)
    filed = workspace / "work/cuts/hirundo-neoxena/r002"
    for name in kept:
        assert (filed / name).read_text() == name
    assert not (filed / "review-01.jpg").exists() and not (filed / "__pycache__").exists()
    with store.connect(workspace) as db:
        current = cutout.show(db, workspace, "Welcome Swallow")["current"]
    assert set(kept) <= {item["path"].rsplit("/", 1)[1] for item in current["artifacts"]}


@pytest.mark.parametrize("damage", ["crop", "unrelated", "source"])
def test_replace_rejects_invalid_preimage_without_writes(candidate, damage):
    workspace, root, folder = candidate
    before = (root / PLATE).read_bytes()
    if damage == "crop":
        (folder / "crop.png").write_bytes(b"wrong scan crop")
    elif damage == "unrelated":
        (root / "user.txt").write_text("keep")
    else:
        with store.connect(workspace) as db:
            db.execute("UPDATE sources SET fingerprint='changed'")
    with pytest.raises((ValueError, OSError)):
        replace(candidate)
    assert (root / PLATE).read_bytes() == before
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, "Welcome Swallow")["revisions"] == [1]


@pytest.mark.parametrize("cached", [True, False])
def test_replace_refuses_a_cut_made_from_a_cached_background_field(candidate, cached):
    workspace, root, folder = candidate
    before = (root / PLATE).read_bytes()
    (folder / "cut-stats.json").write_text(json.dumps({"drawing_px": 9, "cached_bg": cached}))
    if not cached:
        assert replace(candidate)["phase"] == "boxed"
        return
    with pytest.raises(ValueError, match="without --fast"):
        replace(candidate)
    assert (root / PLATE).read_bytes() == before
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, "Welcome Swallow")["revisions"] == [1]


def test_replace_recovers_after_first_write_without_another_revision(candidate, monkeypatch):
    workspace, root, _ = candidate
    write = revisions.atomic_write

    def interrupted(path, data):
        write(path, data)
        if str(path).endswith(".webp"):
            raise RuntimeError("interrupted after plate write")

    monkeypatch.setattr(revisions, "atomic_write", interrupted)
    with pytest.raises(RuntimeError):
        replace(candidate)
    with store.connect(workspace) as db:
        assert (
            db.execute("SELECT state FROM operations WHERE kind='replace'").fetchone()[0]
            == "started"
        )
    monkeypatch.setattr(revisions, "atomic_write", write)
    assert replace(candidate)["phase"] == "boxed"
    with store.connect(workspace) as db:
        imports.accounted_changes(db, root)
        assert cutout.show(db, workspace, "Welcome Swallow")["revisions"] == [1, 2]
        assert len(list(db.execute("SELECT id FROM operations WHERE kind='replace'"))) == 1


def test_replace_does_not_overwrite_conflicting_geometry_on_resume(candidate, monkeypatch):
    _workspace, root, _ = candidate
    write = revisions.atomic_write

    def interrupted(path, data):
        write(path, data)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(revisions, "atomic_write", interrupted)
    with pytest.raises(RuntimeError):
        replace(candidate)
    (root / GEOMETRY).write_text(json.dumps({"user-edit": "keep"}))
    monkeypatch.setattr(revisions, "atomic_write", write)
    with pytest.raises(ValueError, match="geometry"):
        replace(candidate)
    assert json.loads((root / GEOMETRY).read_text()) == {"user-edit": "keep"}


def test_box_projection_uses_original_crop_coordinates(tmp_path):
    from PIL import ImageDraw

    old = Image.new("RGBA", (100, 100))
    ImageDraw.Draw(old).rectangle((10, 10, 89, 89), fill=(0, 0, 0, 255))
    new = Image.new("RGBA", (100, 100))
    old.save(tmp_path / "old.png")
    same = [0.18, 0.015, 0.815, 0.9]
    assert revisions.project_box(tmp_path / "old.png", tmp_path / "old.png", same) == same
    ImageDraw.Draw(new).rectangle((20, 20, 79, 79), fill=(0, 0, 0, 255))
    old.save(tmp_path / "old.png")
    new.save(tmp_path / "new.png")
    box = revisions.project_box(
        tmp_path / "old.png", tmp_path / "new.png", [0.25, 0.25, 0.75, 0.75]
    )
    assert box == pytest.approx([1 / 6, 1 / 6, 5 / 6, 5 / 6])


def test_resume_refuses_tampered_staged_plate(candidate, monkeypatch):
    workspace, _root, _ = candidate

    def interrupted(*_):
        raise RuntimeError("interrupted before first write")

    monkeypatch.setattr(revisions, "atomic_write", interrupted)
    with pytest.raises(RuntimeError):
        replace(candidate)
    (workspace / "work/cuts/hirundo-neoxena/r002/shipped.webp").chmod(0o644)
    (workspace / "work/cuts/hirundo-neoxena/r002/shipped.webp").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="cut changed"):
        replace(candidate)


def test_identical_crop_pixels_with_different_png_encoding_are_accepted(candidate):
    workspace, _root, folder = candidate
    old = workspace / "work/cuts/hirundo-neoxena/r001/crop.png"
    with Image.open(folder / "crop.png") as image:
        image.save(folder / "crop.png", compress_level=0)
    assert old.read_bytes() != (folder / "crop.png").read_bytes()
    assert replace(candidate)["phase"] == "boxed"


def test_box_projection_follows_a_wider_crop_of_the_same_scan(tmp_path):
    from PIL import ImageDraw

    old = Image.new("RGBA", (100, 100))
    ImageDraw.Draw(old).rectangle((10, 10, 89, 89), fill=(0, 0, 0, 255))
    new = Image.new("RGBA", (200, 200))
    ImageDraw.Draw(new).rectangle((20, 20, 179, 179), fill=(0, 0, 0, 255))
    old.save(tmp_path / "old.png")
    new.save(tmp_path / "new.png")
    # the old crop is scan px 100-200 at full size; the new one is the whole 400 px scan halved
    box = revisions.project_box(
        tmp_path / "old.png",
        tmp_path / "new.png",
        [0.25, 0.25, 0.75, 0.75],
        frames=([100, 100, 200, 200], [0, 0, 400, 400]),
    )
    assert box == pytest.approx([0.28125, 0.28125, 0.40625, 0.40625])


def accept_any_crop(workspace, box):
    """An acceptance as the Crop step records it, of a box as large as the test wants."""
    with store.connect(workspace) as db:
        source, scan = crops.scan_of(db, "hirundo-neoxena")
        made = crops.record_of(source, scan, box, box[:2], 0) | {"reviewer": "R", "proposal": None}
        crops.add(db, "hirundo-neoxena", "crop-accept", made)


def recropped(candidate, monkeypatch, native=(255, 250, 240)):
    """A candidate cut from a wider box; `native` is what plate.py crop makes of its spec."""
    workspace, _root, folder = candidate
    old = workspace / "work/cuts/hirundo-neoxena/r001"
    spec = json.loads((old / "spec.json").read_text())
    (folder / "spec.json").write_text(json.dumps(spec | {"box": [0, 0, 1600, 1400]}))
    accept_any_crop(workspace, [0, 0, 1600, 1400])
    Image.new("RGB", (400, 350), (255, 250, 240)).save(folder / "crop.png")
    for name in ("cut.png", "final.png"):
        Image.new("RGBA", (400, 350), (0, 0, 0, 255)).save(folder / name)

    def crop(root, workspace, spec_path):
        assert json.loads(spec_path.read_text())["box"] == [0, 0, 1600, 1400]
        Image.new("RGB", (400, 350), native).save(spec_path.parent / "crop.png")
        return {"returncode": 0, "stdout": "crop (400, 350)", "stderr": ""}

    monkeypatch.setattr(revisions, "native_crop", crop)


def test_replace_accepts_a_wider_crop_the_native_tool_reproduces(candidate, monkeypatch):
    workspace, _root, _folder = candidate
    recropped(candidate, monkeypatch)
    result = replace(candidate)
    assert result["phase"] == "boxed"
    # twice the box at a quarter of the scale: the old box keeps its scan pixels
    assert result["geometry_entry"]["box"] == pytest.approx([0.05, 0.1, 0.4, 0.45])
    with store.connect(workspace) as db:
        current = cutout.show(db, workspace, "Welcome Swallow")["current"]
    made = workspace / current["path"]
    assert json.loads((made / "spec.json").read_text())["box"] == [0, 0, 1600, 1400]
    with Image.open(made / "crop.png") as crop:
        assert crop.size == (400, 350)
    assert any("re-cropped" in line for line in current["disclosures"])
    assert review.build(workspace, "Welcome Swallow")["record"]["inputs"]["cut_revision"] == 2


@pytest.mark.parametrize("filed", [True, False])
def test_a_cut_that_kept_its_crop_can_still_be_recropped(candidate, monkeypatch, filed):
    workspace, _root, folder = candidate
    cuts = workspace / "work/cuts/hirundo-neoxena"
    # the crop is the previous cut's, so its spec is filed, not whatever the candidate holds
    (folder / "spec.json").write_text('{"box": [0, 0, 1, 1]}')
    replace(candidate)
    assert (cuts / "r002/spec.json").read_bytes() == (cuts / "r001/spec.json").read_bytes()
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, "Welcome Swallow")["current"]["intact"]
        if not filed:  # as replace left it before it filed the spec
            db.execute("DELETE FROM artifacts WHERE path LIKE '%r002/spec.json'")
            (cuts / "r002/spec.json").unlink()
    recropped(candidate, monkeypatch)
    result = replace(candidate)
    assert result["cut_revision"] == 3
    assert result["geometry_entry"]["box"] == pytest.approx([0.05, 0.1, 0.4, 0.45])
    assert json.loads((cuts / "r003/spec.json").read_text())["box"] == [0, 0, 1600, 1400]


@pytest.mark.parametrize("other", ["crop", "scan", "failed"])
def test_a_spec_is_not_taken_from_a_cut_of_something_else(candidate, other):
    workspace, _root, _folder = candidate
    replace(candidate)
    cuts = workspace / "work/cuts/hirundo-neoxena"
    log = json.loads((cuts / "r001/log.json").read_text())
    scan = log["scan"]
    (cuts / "r002/spec.json").unlink()
    assert revisions.crop_spec(cuts / "r002", scan) == cuts / "r001/spec.json"
    (cuts / "r003").mkdir()
    assert revisions.crop_spec(cuts / "r003", scan) is None  # a manual export has no crop
    for name in ("crop.png", "log.json"):
        (cuts / "r001" / name).chmod(0o644)
    if other == "crop":
        Image.new("RGB", (3, 3)).save(cuts / "r001/crop.png")
    else:
        changed = {"scan": {"sha256": "0"}} if other == "scan" else {"error": "cut failed"}
        (cuts / "r001/log.json").write_text(json.dumps(log | changed))
    assert revisions.crop_spec(cuts / "r002", scan) is None


def test_replace_rejects_a_crop_the_native_tool_does_not_reproduce(candidate, monkeypatch):
    workspace, root, _ = candidate
    before = (root / PLATE).read_bytes()
    recropped(candidate, monkeypatch, native=(0, 0, 0))
    with pytest.raises(ValueError, match="native crop"):
        replace(candidate)
    assert (root / PLATE).read_bytes() == before
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, "Welcome Swallow")["revisions"] == [1]


def test_replace_rejects_a_different_crop_without_a_spec(candidate, monkeypatch):
    _workspace, _root, folder = candidate
    recropped(candidate, monkeypatch)
    (folder / "spec.json").unlink()
    with pytest.raises(ValueError, match="original approved scan crop"):
        replace(candidate)


def test_replaced_bird_can_be_boxed_again_and_needs_fresh_review(candidate, monkeypatch):
    workspace, root, _ = candidate
    replace(candidate)
    monkeypatch.setattr(boxing, "measure", lambda *_: imports_cut(workspace))
    result = boxing.propose(workspace, "Welcome Swallow", [0.2, 0.3, 0.7, 0.6], "Bird only")
    assert result["phase"] == "boxed"
    geometry = json.loads((root / GEOMETRY).read_text())
    assert geometry["birds/hirundo-neoxena.webp"]["box"] == [0.2, 0.3, 0.7, 0.6]
    built = review.build(workspace, "Welcome Swallow")
    assert built["record"]["inputs"]["geometry_entry"]["box"] == [0.2, 0.3, 0.7, 0.6]


def test_rebox_refuses_a_box_edited_outside_the_journal(candidate, monkeypatch):
    workspace, root, _ = candidate
    replace(candidate)
    monkeypatch.setattr(boxing, "measure", lambda *_: imports_cut(workspace))
    geometry = json.loads((root / GEOMETRY).read_text())
    geometry["birds/hirundo-neoxena.webp"]["box"] = [0.1, 0.1, 0.5, 0.5]
    (root / GEOMETRY).write_text(json.dumps(geometry))
    with pytest.raises(ValueError):
        boxing.propose(workspace, "Welcome Swallow", [0.2, 0.3, 0.7, 0.6], "Bird only")


@pytest.mark.parametrize("origin", ["human", "agent"])
def test_replace_carries_the_box_origin_through(candidate, monkeypatch, origin):
    workspace, _, folder = candidate
    replace(candidate)
    monkeypatch.setattr(boxing, "measure", lambda *_: imports_cut(workspace))
    boxing.propose(
        workspace, "Welcome Swallow", [0.2, 0.3, 0.7, 0.6], "Bird", "any label", drawn_by=origin
    )
    (folder / "NOTES.md").write_text("another recipe")
    replace(candidate)
    with store.connect(workspace, readonly=True) as db:
        record = boxing.show(db, "Welcome Swallow")["record"]
    assert record["mode"] == "replace" and record["box_origin"] == origin
    assert f"{origin}-" in record["box_method"]
    built = review.build(workspace, "Welcome Swallow")
    assert built["record"]["inputs"]["box_origin"] == origin


def test_a_review_of_an_older_box_is_not_made_stale_by_its_missing_origin(candidate):
    workspace, _, _ = candidate
    inputs = review.build(workspace, "Welcome Swallow")["record"]["inputs"]
    assert "box_origin" not in inputs  # this box is from upstream's editor, with no field


def imports_cut(workspace):
    with store.connect(workspace, readonly=True) as db:
        return imports.show(db, "Welcome Swallow")["record"]["cut"]


@pytest.fixture
def manual_boxed(source_workspace, monkeypatch):
    """A bird cut by hand (`cutout --manual`), imported and boxed: no crop.png, no cut.png."""
    workspace, path = source_workspace
    record(workspace, path)
    approve(workspace)
    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(png()))
    scan = workspace / fetch.acquire(workspace, "Welcome Swallow")["path"]
    export = workspace / "work/hand-cut.png"
    Image.new("RGBA", (800, 700), (0, 0, 0, 255)).save(export)
    cutout_cli(workspace, "--manual", str(export), "--notes", "Cut by hand")
    bring_in(workspace)
    with store.connect(workspace, readonly=True) as db:
        root = Path(store.config(db)["upstream_path"])
    monkeypatch.setattr(boxing, "measure", lambda *_: [800, 700])
    monkeypatch.setattr(boxing, "launch", lambda *_: save(root) or {"returncode": 0})
    boxing.run(workspace, "Welcome Swallow")

    def prepare(root, workspace, folder):
        shutil.copyfile(folder / "final.png", folder / "shipped.webp")
        shutil.copyfile(folder / "final.png", folder / "preview.png")
        return {"returncode": 0, "stdout": "prepared", "stderr": ""}

    monkeypatch.setattr(revisions, "prepare", prepare)
    folder = workspace / "work/experiments/swallow/v001"
    folder.mkdir(parents=True)
    # the stand-in plate.py crops by copying the scan, so this is its native crop
    shutil.copyfile(scan, folder / "crop.png")
    cut = Image.new("RGBA", (800, 700))
    cut.paste((0, 0, 0, 255), (200, 100, 600, 500))
    for name in ("cut.png", "final.png"):
        cut.save(folder / name)
    (folder / "spec.json").write_text(json.dumps({"scan": str(scan), "box": [0, 0, 800, 700]}))
    accept_any_crop(workspace, [0, 0, 800, 700])
    return workspace, root, folder


def test_replace_follows_a_manual_cut_and_says_the_box_was_not_projected(manual_boxed):
    workspace, root, folder = manual_boxed
    old = workspace / "work/cuts/hirundo-neoxena/r001"
    assert not (old / "crop.png").exists() and not (old / "cut.png").exists()
    result = replace(manual_boxed)
    assert (result["cut_revision"], result["phase"]) == (2, "boxed")
    assert (root / PLATE).read_bytes() == (folder / "final.png").read_bytes()
    # the outline changed and nothing could be projected, so the old box is only a placeholder
    assert result["geometry_entry"]["box"] == [0.1, 0.2, 0.8, 0.9]
    made = workspace / "work/cuts/hirundo-neoxena/r002"
    assert json.loads((made / "spec.json").read_text())["box"] == [0, 0, 800, 700]
    assert (made / "crop.png").is_file()
    with store.connect(workspace) as db:
        imports.accounted_changes(db, root)
        current = cutout.show(db, workspace, "Welcome Swallow")["current"]
        journal = imports.show(db, "Welcome Swallow")["record"]
        events = [row["notes"] for row in db.execute("SELECT notes FROM events")]
    assert current["intact"]
    said = " ".join(current["disclosures"])
    assert "carried over unchanged" in said and "reprojected" not in said
    assert "not projected" in journal["box_method"] and journal["box_carried"]
    assert journal["box_origin"] == "unknown"
    assert any("carried over unchanged" in notes for notes in events)
    assert not any("box projected" in notes for notes in events)
    # the placeholder can be redrawn, and the review names how the box got there
    boxing.propose(workspace, "Welcome Swallow", [0.25, 0.15, 0.75, 0.7], "Bird only")


def test_a_projected_box_is_still_recorded_as_projected(candidate):
    workspace, _root, _folder = candidate
    replace(candidate)
    with store.connect(workspace) as db:
        journal = imports.show(db, "Welcome Swallow")["record"]
        current = cutout.show(db, workspace, "Welcome Swallow")["current"]
        events = [row["notes"] for row in db.execute("SELECT notes FROM events")]
    assert journal["box_method"].startswith("reprojected from a human-drawn box")
    assert not journal["box_carried"]
    assert any("Box reprojected" in line for line in current["disclosures"])
    assert any("box projected from the previous box" in notes for notes in events)


@pytest.mark.parametrize("fault", ["no spec", "other scan", "no box", "not the crop"])
def test_replace_after_a_manual_cut_needs_a_crop_the_native_tool_reproduces(manual_boxed, fault):
    workspace, root, folder = manual_boxed
    before = (root / PLATE).read_bytes()
    spec = json.loads((folder / "spec.json").read_text())
    if fault == "no spec":
        (folder / "spec.json").unlink()
    elif fault == "other scan":
        (folder / "spec.json").write_text(json.dumps(spec | {"scan": str(folder / "crop.png")}))
    elif fault == "no box":
        (folder / "spec.json").write_text(json.dumps({"scan": spec["scan"]}))
    else:
        Image.new("RGB", (800, 700), "black").save(folder / "crop.png")
    match = {
        "no spec": "manual export",
        "other scan": "approved scan",
        "no box": "scan box",
        "not the crop": "native crop",
    }[fault]
    with pytest.raises(ValueError, match=match):
        replace(manual_boxed)
    assert (root / PLATE).read_bytes() == before
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, "Welcome Swallow")["revisions"] == [1]
        assert not db.execute("SELECT 1 FROM operations WHERE kind='replace'").fetchone()
