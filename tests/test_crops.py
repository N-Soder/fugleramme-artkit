"""The crop gate: agents propose, a person accepts what they saw, and cutting uses only that."""

import io
import json

import pytest
from conftest import cli
from PIL import Image
from test_boxing import imported
from test_cutout import downloaded, phase
from test_imports import reviewable
from test_review import boxed
from test_sources import record

from artkit import crops, cutout, fetch, review, revisions, store, ui

assert downloaded and reviewable and imported and boxed
KEY = "hirundo-neoxena"
BOX = [100, 50, 700, 650]


def shown(workspace):
    return cli(workspace, "crop", "show", KEY, "--json")


def propose(workspace, *box, seed=(200, 200), **extra):
    args = [str(v) for v in box or BOX]
    turn = ["--rotate", str(extra["rotate"])] if "rotate" in extra else []
    return cli(
        workspace, "crop", "propose", KEY, "--box", *args, "--seed", *map(str, seed), *turn,
        "--notes", "Whole vignette", "--json", ok=extra.get("ok", True),
    )  # fmt: skip


def seen(workspace, **extra):
    state = shown(workspace)
    return {
        "species": KEY,
        "reviewer": "Nick",
        "source_fingerprint": state["scan"]["source_fingerprint"],
        "scan_sha256": state["scan"]["sha256"],
        "proposal": state["proposal"]["id"] if state["proposal"] else None,
        "rotate": 0,
        "box": BOX,
        "seed": [300, 250],
    } | extra


def accept(workspace, **extra):
    return ui.act(workspace, "/api/crop/accept", seen(workspace, **extra))


def spec(workspace, scan, **extra):
    path = workspace / "work/spec.json"
    made = {"scan": str(scan), "box": BOX, "paper_min": 232, "seed": [200, 200]}
    path.write_text(json.dumps(made | extra))
    return str(path)


def cut(workspace, *args, ok=True):
    return cli(workspace, "cutout", KEY, *args, "--json", ok=ok)


def test_a_fetched_scan_waits_for_its_crop_and_an_agent_cannot_accept_one(downloaded):
    workspace, scan = downloaded
    assert ui.bird(workspace, KEY)["gates"]["crop"] == "current"
    assert "no accepted crop" in cut(workspace, "--spec", spec(workspace, scan), ok=False)
    assert "no accepted crop" in cut(workspace, ok=False)
    propose(workspace)
    state = shown(workspace)
    assert state["open"] and not state["valid"] and state["accepted"] is None
    assert (
        ui.bird(workspace, KEY)["gates"]["crop"] == "current" and phase(workspace) == "downloaded"
    )
    assert "no accepted crop" in cut(workspace, "--spec", spec(workspace, scan), ok=False)
    cli(workspace, "crop", "accept", KEY, ok=False)
    assert not (workspace / "work/cuts").exists()


def test_acceptance_records_what_was_seen_and_the_next_step_uses_it(downloaded):
    workspace, scan = downloaded
    proposal = propose(workspace)
    with pytest.raises(ValueError, match="name"):
        accept(workspace, reviewer=" ")
    with pytest.raises(ValueError, match="scan changed"):
        accept(workspace, scan_sha256="0" * 64)
    with pytest.raises(ValueError, match="proposal changed"):
        accept(workspace, proposal=None)
    for seed in ([50, 50], [700, 300], None):
        with pytest.raises(ValueError, match="seed"):
            accept(workspace, seed=seed)
    for box in ([0, 0, 801, 700], [5, 5, 10, 10], None, [0, 0, float("nan"), 700]):
        with pytest.raises(ValueError, match="box"):
            accept(workspace, box=box)
    assert shown(workspace)["accepted"] is None
    made = accept(workspace)
    assert (made["reviewer"], made["proposal"], made["moved"]) == ("Nick", proposal["id"], False)
    assert (made["box"], made["seed"], made["scan_sha256"]) == (BOX, [200, 200], scan.stem)
    state = shown(workspace)
    assert state["valid"] and not state["open"] and state["accepted"]["source_revision"] == 1
    assert ui.bird(workspace, KEY)["gates"]["cut"] == "current"
    assert cut(workspace)["revision"] == 1
    used = json.loads((workspace / f"work/cuts/{KEY}/r001/spec.json").read_text())
    assert (used["scan"], used["box"], used["seed"]) == (str(scan), BOX, [200, 200])
    assert "rotate" not in used


def test_only_the_accepted_crop_is_cut(downloaded):
    workspace, scan = downloaded
    accept(workspace)
    for wrong in ({"box": [0, 0, 800, 700]}, {"rotate": 90}):
        error = cut(workspace, "--spec", spec(workspace, scan, **wrong), ok=False)
        assert "not the accepted crop" in error
    # extra seeds are the cutter's business, so the seed is not held to
    assert cut(workspace, "--spec", spec(workspace, scan, seed=[1, 1]))["revision"] == 1


def test_seeds_are_working_crop_pixels_and_small_crops_are_not_enlarged(downloaded):
    box = [370, 747, 3654, 5690]
    assert crops.to_crop(box, [1000, 2000]) == [round(630 * 2400 / 4943), round(1253 * 2400 / 4943)]
    assert crops.to_scan(box, crops.to_crop(box, [1000, 2000])) == pytest.approx(
        [1000, 2000], abs=2
    )
    assert crops.to_crop([100, 50, 700, 650], [300, 250]) == [200, 200]


def test_a_turned_scan_is_cropped_in_its_upright_pixels(downloaded):
    workspace, _ = downloaded
    propose(workspace, 0, 0, 800, 700, rotate=90, ok=False)  # upright it is 700 x 800
    propose(workspace, 10, 20, 690, 790, rotate=90)
    accept(workspace, rotate=90, box=[10, 20, 690, 790], seed=[210, 220])
    assert cut(workspace)["revision"] == 1
    used = json.loads((workspace / f"work/cuts/{KEY}/r001/spec.json").read_text())
    assert (used["rotate"], used["box"]) == (90, [10, 20, 690, 790])
    with Image.open(ui.full_scan(workspace, KEY, 90)) as full:
        assert full.size == (700, 800)


def test_a_new_proposal_asks_again_and_leaves_the_acceptance_in_force(downloaded):
    workspace, _ = downloaded
    accept(workspace)
    later = propose(workspace, 0, 0, 800, 700)
    state = shown(workspace)
    assert state["open"] and state["valid"] and state["accepted"]["box"] == BOX
    assert ui.bird(workspace, KEY)["gates"]["cut"] == "current"
    answered = accept(workspace)  # keeping the old one is an answer too
    assert answered["proposal"] == later["id"] and answered["moved"]
    assert not shown(workspace)["open"]


def test_a_new_source_makes_the_acceptance_stale(downloaded, source_workspace, monkeypatch):
    workspace, path = source_workspace
    propose(workspace)
    accept(workspace)
    path.write_text(json.dumps(json.loads(path.read_text()) | {"notes": "Another scan"}))
    record(workspace, path)
    assert "approval" in shown(workspace)["accepted"]["stale"]
    cli(workspace, "source", "approve", KEY, "--revision", "2", "--reviewer", "T", "--notes", "n",
        "--confirm-source-species-licence", "--json")  # fmt: skip
    body = io.BytesIO()
    Image.new("RGB", (800, 700), "grey").save(body, "PNG")
    from test_fetch import Response

    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(body.getvalue()))
    scan = workspace / fetch.acquire(workspace, KEY)["path"]
    state = shown(workspace)
    assert (
        not state["valid"] and not state["open"] and "source changed" in state["accepted"]["stale"]
    )
    assert ui.bird(workspace, KEY)["gates"]["crop"] == "current"
    assert "stale (the source changed since)" in cut(
        workspace, "--spec", spec(workspace, scan), ok=False
    )
    accept(workspace, proposal=None)
    assert cut(workspace)["revision"] == 1


def test_a_changed_scan_file_is_neither_accepted_nor_cut(downloaded):
    workspace, scan = downloaded
    accept(workspace)
    page = seen(workspace)
    scan.chmod(0o644)
    scan.write_bytes(scan.read_bytes() + b"x")
    assert not shown(workspace)["valid"]
    assert ui.bird(workspace, KEY)["gates"]["crop"] == "current"
    with pytest.raises(ValueError, match="checksum"):
        ui.act(workspace, "/api/crop/accept", page)
    assert "checksum" in cut(workspace, ok=False)


def without_acceptance(workspace):
    """The bird as it stood when it was cut before any crop was accepted."""
    with store.connect(workspace) as db:
        db.execute("DELETE FROM operations WHERE kind='crop-accept'")


def test_a_bird_cut_before_crop_review_is_not_asked_and_keeps_its_crop(reviewable):
    workspace, _ = reviewable
    without_acceptance(workspace)
    bird = ui.bird(workspace, KEY)
    assert bird["gates"]["crop"] == "done" and bird["gates"]["upstream"] == "current"
    assert bird["crop"]["cut"] == {"box": [0, 0, 800, 700], "rotate": 0}
    old = json.loads((workspace / f"work/cuts/{KEY}/r001/spec.json").read_text())
    path = workspace / "work/again.json"
    path.write_text(json.dumps(old | {"paper_min": 240}))
    assert cut(workspace, "--spec", str(path))["revision"] == 2
    path.write_text(json.dumps(old | {"box": BOX}))
    assert "no accepted crop" in cut(workspace, "--spec", str(path), ok=False)


def test_a_different_crop_accepted_after_the_cut_holds_the_final_review(boxed):
    workspace, _ = boxed
    built = review.build(workspace, KEY)
    review.approve(workspace, KEY, built["id"], "Reviewer", "Clean")
    assert phase(workspace) == "approved"
    accept(workspace)
    assert phase(workspace) == "boxed" and "Nick accepted" in shown(workspace)["mismatch"]
    for act in (
        lambda: review.build(workspace, KEY),
        lambda: review.approve(workspace, KEY, built["id"], "Reviewer", "Again"),
    ):
        with pytest.raises(ValueError, match="another crop"):
            act()
    # accepting the crop the cut was made from settles it
    accept(workspace, box=[0, 0, 800, 700])
    assert shown(workspace)["mismatch"] is None and phase(workspace) == "approved"


def test_replace_refuses_a_crop_nobody_accepted(boxed, tmp_path):
    workspace, _ = boxed
    old = workspace / f"work/cuts/{KEY}/r001"
    made = json.loads((old / "spec.json").read_text())
    (tmp_path / "spec.json").write_text(json.dumps(made | {"box": BOX}))
    for name in ("crop.png", "cut.png", "final.png"):
        Image.new("RGB" if name == "crop.png" else "RGBA", (600, 600), "black").save(
            tmp_path / name
        )
    with pytest.raises(ValueError, match="not the accepted crop"):
        revisions.replace(workspace, KEY, tmp_path, "Tighter")
    without_acceptance(workspace)
    with pytest.raises(ValueError, match="no accepted crop"):
        revisions.replace(workspace, KEY, tmp_path, "Tighter")
    with store.connect(workspace) as db:
        assert cutout.show(db, workspace, KEY)["revisions"] == [1]


def test_start_writes_a_candidate_from_the_accepted_crop(downloaded):
    workspace, scan = downloaded
    folder = workspace / "work/experiments/v001"
    start = ("crop", "start", KEY, str(folder), "--json")
    assert "no accepted crop" in cli(workspace, *start, ok=False)
    assert not folder.exists()
    accept(workspace)
    folder.mkdir(parents=True)
    (folder / "spec.json").write_text(json.dumps({"box": [1, 2, 3, 4], "rotate": 90, "remove": []}))
    cli(workspace, *start)
    made = json.loads((folder / "spec.json").read_text())
    assert made == {
        "paper_min": 232, "box": BOX, "remove": [], "scan": str(scan), "seed": [200, 200]
    }  # fmt: skip
    assert (folder / "crop.png").is_file()
    assert json.loads((folder / "params.json").read_text()) == {"seeds": [[200, 200]]}
    (folder / "params.json").write_text('{"seeds": [[9, 9]]}')
    cli(workspace, *start)
    assert json.loads((folder / "params.json").read_text()) == {"seeds": [[9, 9]]}
    Image.new("RGB", (3, 3)).save(folder / "crop.png")
    assert "another crop" in cli(workspace, *start, ok=False)
    root = json.loads(json.dumps(str(workspace / f"work/cuts/{KEY}/r001")))
    assert "work/cuts" in cli(workspace, "crop", "start", KEY, root, "--json", ok=False)


def test_crops_are_not_taken_for_artwork_in_the_checkout(boxed):
    workspace, root = boxed
    propose(workspace)
    from artkit import imports

    with store.connect(workspace) as db:
        imports.accounted_changes(db, root)
    cli(workspace, "withdraw", KEY, "--notes", "Retake", "--json")
    assert phase(workspace) == "needs-review"


def test_after_the_crop_the_next_bird_waiting_for_one_comes_up(downloaded):
    workspace, _ = downloaded
    assert ui.after_approval(workspace, KEY, "crop")["approved"] is False
    accept(workspace)
    assert ui.after_approval(workspace, KEY, "crop") == {
        "approved": True,
        "batch": None,
        "next": None,
    }
    with pytest.raises(ValueError, match="crop and final"):
        ui.after_approval(workspace, KEY, "source")
