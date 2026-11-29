"""Withdrawing a provisional import puts the checkout back as it was before it, for one bird."""

import hashlib
import json
import subprocess

import pytest
from conftest import cli
from test_boxing import GEOMETRY, KEY, imported
from test_cutout import phase, upstream_status
from test_imports import MANIFEST, PLATE, bring_in, plates, reviewable
from test_review import boxed
from test_revisions import candidate, replace
from test_source_revision import revise

from fugart import boxing, imports, review, store, ui, withdraw
from fugart import cutout as cuts

assert imported and reviewable and boxed and candidate

NEIGHBOR = "birds/coloeus-monedula.webp"
NEIGHBOR_PLATE = "assets/artwork/classic/birds/coloeus-monedula.webp"
NEIGHBOR_ENTRY = {"source": "gould", "url": "https://example.org/jackdaw"}
NEIGHBOR_BOX = {"box": [0.1, 0.1, 0.9, 0.9], "cut": [800, 700]}


def take_back(workspace, notes="Switching to the Gould plate for style", ok=True):
    return cli(workspace, "withdraw", "Welcome Swallow", "--notes", notes, "--json", ok=ok)


def checkout_files(root):
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.parts and ".venv" not in path.parts
    }


def operations(workspace, kind):
    with store.connect(workspace, readonly=True) as db:
        return [
            dict(row)
            for row in db.execute("SELECT id, state FROM operations WHERE kind=?", (kind,))
        ]


def neighbor(workspace, root):
    """Another bird of the batch, imported and boxed, with its own completed journals."""
    image = workspace / "work/cuts/hirundo-neoxena/r001/final.png"
    (root / NEIGHBOR_PLATE).write_bytes(image.read_bytes())
    manifest = json.loads((root / MANIFEST).read_text()) | {NEIGHBOR: NEIGHBOR_ENTRY}
    (root / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    path = root / GEOMETRY
    geometry = (json.loads(path.read_text()) if path.exists() else {}) | {NEIGHBOR: NEIGHBOR_BOX}
    path.write_text(json.dumps(geometry, indent=1, sort_keys=True) + "\n")
    made = {
        "plate": NEIGHBOR_PLATE,
        "plate_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
        "manifest": MANIFEST,
        "manifest_key": NEIGHBOR,
        "manifest_entry": NEIGHBOR_ENTRY,
    }
    box = {"geometry": GEOMETRY, "geometry_key": NEIGHBOR, "geometry_entry": NEIGHBOR_BOX}
    with store.connect(workspace) as db:
        for kind, record in (("import", made), ("box", box)):
            db.execute(
                "INSERT INTO operations (species_key, kind, state, record_json, created_at, "
                "updated_at) VALUES ('coloeus-monedula', ?, 'complete', ?, 'test', 'test')",
                (kind, json.dumps(record)),
            )


def test_withdraw_after_import_restores_head_and_allows_a_fresh_import(imported):
    workspace, root = imported
    result = take_back(workspace)
    assert (result["phase"], result["previous_phase"]) == ("needs-review", "imported")
    assert result["restored"] == [MANIFEST] and phase(workspace) == "needs-review"
    assert plates(root) == [] and upstream_status(workspace) == ""
    shown = cli(workspace, "show", "Welcome Swallow", "--json")
    assert shown["import"] is None and shown["box"] is None
    assert shown["events"][-1]["action"] == "import-withdrawn"
    assert "Switching to the Gould plate" in shown["events"][-1]["notes"]
    assert [row["state"] for row in operations(workspace, "import")] == ["complete"]
    # The cut is untouched and imports again as the same plate, not a numbered variant.
    assert bring_in(workspace)["phase"] == "imported"
    assert plates(root) == ["hirundo-neoxena.webp"]
    with store.connect(workspace, readonly=True) as db:
        imports.accounted_changes(db, root)


def test_withdraw_after_a_proposed_box_removes_the_box(imported):
    workspace, root = imported
    boxing.propose(workspace, "Welcome Swallow", [0.1, 0.2, 0.8, 0.9], "Agent proposal")
    assert phase(workspace) == "boxed" and (root / GEOMETRY).exists()
    result = take_back(workspace)
    assert result["restored"] == [MANIFEST, GEOMETRY]
    # geometry.json is not at HEAD in the fixture, so the box's file goes away again.
    assert not (root / GEOMETRY).exists() and upstream_status(workspace) == ""
    bring_in(workspace)
    boxing.propose(workspace, "Welcome Swallow", [0.2, 0.2, 0.8, 0.9], "Second proposal")
    assert phase(workspace) == "boxed"
    assert json.loads((root / GEOMETRY).read_text())[KEY]["box"] == [0.2, 0.2, 0.8, 0.9]


def test_withdraw_after_review_and_approval_keeps_them_as_history(boxed):
    workspace, root = boxed
    built = review.build(workspace, "Welcome Swallow")
    review.approve(workspace, "Welcome Swallow", built["id"], "Reviewer", "Clean")
    assert phase(workspace) == "approved"
    assert take_back(workspace)["previous_phase"] == "approved"
    assert phase(workspace) == "needs-review" and plates(root) == []
    with store.connect(workspace, readonly=True) as db:
        assert review.show(db, workspace, "Welcome Swallow") is None
        kinds = [row[0] for row in db.execute("SELECT kind FROM operations ORDER BY id")]
    assert {"import", "box", "review-build", "quality-review", "withdraw"} <= set(kinds)
    assert (workspace / built["record"]["folder"] / "index.html").is_file()
    page = ui.bird(workspace, "hirundo-neoxena")
    assert page["phase"] == "needs-review" and page["gates"]
    assert (page["plate"], page["box"], page["review"]) == (None, None, None)
    assert page["cut"]["revision"] == 1


def test_withdrawn_bird_takes_a_new_source_revision(boxed):
    workspace, root = boxed
    take_back(workspace)
    revised = revise(workspace)
    assert (revised["revision"], revised["changed"]) == (2, True)
    assert phase(workspace) == "researching"
    last = cli(workspace, "show", "Welcome Swallow", "--json")["events"][-1]
    assert last["action"] == "cuts-superseded"
    assert plates(root) == []


def test_withdraw_after_replace_removes_the_replaced_plate(candidate, monkeypatch):
    workspace, root, _ = candidate
    replace(candidate)
    monkeypatch.undo()  # the native stand-ins from here on, not the review stubs
    assert take_back(workspace)["cut_revision"] == 2
    assert plates(root) == [] and upstream_status(workspace) == ""
    # A replacement cut was never dry-run filed, so it is revalidated before importing.
    assert "revalidate" in bring_in(workspace, ok=False)
    cuts.revalidate(workspace, "Welcome Swallow")
    again = bring_in(workspace)
    assert again["phase"] == "imported" and plates(root) == ["hirundo-neoxena.webp"]
    shown = cli(workspace, "show", "Welcome Swallow", "--json")["import"]["record"]
    assert shown["cut_revision"] == 2


def test_other_birds_entries_and_files_are_untouched(boxed):
    workspace, root = boxed
    neighbor(workspace, root)
    plate = (root / NEIGHBOR_PLATE).read_bytes()
    take_back(workspace)
    assert (root / NEIGHBOR_PLATE).read_bytes() == plate
    assert json.loads((root / MANIFEST).read_text()) == {NEIGHBOR: NEIGHBOR_ENTRY}
    assert json.loads((root / GEOMETRY).read_text()) == {NEIGHBOR: NEIGHBOR_BOX}
    # Written as upstream writes them: manifest indent 2, geometry indent 1.
    assert (root / MANIFEST).read_text() == json.dumps(
        {NEIGHBOR: NEIGHBOR_ENTRY}, indent=2, sort_keys=True
    ) + "\n"
    assert (root / GEOMETRY).read_text() == json.dumps(
        {NEIGHBOR: NEIGHBOR_BOX}, indent=1, sort_keys=True
    ) + "\n"
    with store.connect(workspace, readonly=True) as db:
        assert set(imports.accounted_changes(db, root)) == {MANIFEST, GEOMETRY, NEIGHBOR_PLATE}
    assert bring_in(workspace)["phase"] == "imported"
    assert set(json.loads((root / MANIFEST).read_text())) == {NEIGHBOR, KEY}


@pytest.mark.parametrize(
    "damage, message",
    [
        ("plate", "plate"),
        ("plate-gone", "missing"),
        ("manifest", "manifest.json entry"),
        ("geometry", "geometry.json entry"),
        ("neighbor", "unaccounted entries"),
        ("unrelated", "stray.txt"),
    ],
)
def test_withdraw_refuses_a_checkout_that_differs_from_the_journals(boxed, damage, message):
    workspace, root = boxed
    if damage == "plate":
        (root / PLATE).write_bytes(b"retouched by hand")
    elif damage == "plate-gone":
        (root / PLATE).unlink()
    elif damage == "manifest":
        listed = json.loads((root / MANIFEST).read_text())
        listed[KEY]["url"] = "https://example.org/other"
        (root / MANIFEST).write_text(json.dumps(listed))
    elif damage == "geometry":
        (root / GEOMETRY).write_text(json.dumps({KEY: {"box": [0, 0, 1, 1], "cut": [800, 700]}}))
    elif damage == "neighbor":
        listed = json.loads((root / MANIFEST).read_text()) | {NEIGHBOR: NEIGHBOR_ENTRY}
        (root / MANIFEST).write_text(json.dumps(listed))
    else:
        (root / "stray.txt").write_text("someone's edit")
    before = checkout_files(root)
    refused = take_back(workspace, ok=False)
    assert message in refused and "nothing was changed" in refused
    assert checkout_files(root) == before
    assert phase(workspace) == "boxed" and operations(workspace, "withdraw") == []


def test_withdraw_needs_notes_and_an_imported_bird(imported):
    workspace, _ = imported
    assert "notes" in take_back(workspace, notes=" ", ok=False)
    assert phase(workspace) == "imported"
    take_back(workspace)
    assert "needs-review" in take_back(workspace, ok=False)


def test_an_interrupted_withdrawal_finishes_on_retry(boxed, monkeypatch):
    workspace, root = boxed
    real = withdraw.write

    def dies_halfway(root, record):
        (root / record["plate"]).unlink()
        raise OSError("killed")

    monkeypatch.setattr(withdraw, "write", dies_halfway)
    with pytest.raises(OSError):
        withdraw.run(workspace, "Welcome Swallow", "Switching plate")
    assert phase(workspace) == "boxed" and plates(root) == []
    assert [row["state"] for row in operations(workspace, "withdraw")] == ["started"]
    # Nothing else touches the checkout while the withdrawal is unresolved.
    with store.connect(workspace, readonly=True) as db, pytest.raises(ValueError, match="pending"):
        imports.accounted_changes(db, root)
    monkeypatch.setattr(withdraw, "write", real)
    result = take_back(workspace)
    assert result["phase"] == "needs-review" and upstream_status(workspace) == ""
    assert [row["state"] for row in operations(workspace, "withdraw")] == ["complete"]


def test_a_withdrawal_journaled_before_any_write_finishes_on_retry(boxed, monkeypatch):
    workspace, root = boxed

    def killed(root, record):
        raise KeyboardInterrupt

    monkeypatch.setattr(withdraw, "write", killed)
    with pytest.raises(KeyboardInterrupt):
        withdraw.run(workspace, "Welcome Swallow", "Switching plate")
    assert plates(root) == ["hirundo-neoxena.webp"]
    monkeypatch.undo()
    assert take_back(workspace)["phase"] == "needs-review"
    assert plates(root) == [] and upstream_status(workspace) == ""


def test_a_conflicting_edit_during_a_withdrawal_stops_it(boxed, monkeypatch):
    workspace, root = boxed
    monkeypatch.setattr(withdraw, "write", lambda *_: (_ for _ in ()).throw(OSError("killed")))
    with pytest.raises(OSError):
        withdraw.run(workspace, "Welcome Swallow", "Switching plate")
    monkeypatch.undo()
    (root / PLATE).write_bytes(b"edited meanwhile")
    assert "neither" in take_back(workspace, ok=False)
    assert (root / PLATE).read_bytes() == b"edited meanwhile"
    assert phase(workspace) == "boxed"
    assert cli(workspace, "show", "Welcome Swallow", "--json")["events"][-1]["action"] == (
        "withdraw-conflict"
    )


def test_withdraw_refuses_a_plate_tracked_at_head(imported):
    workspace, root = imported
    git = ["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", PLATE], check=True)
    subprocess.run([*git, "commit", "-qm", "plate"], check=True)
    assert "tracked at HEAD" in take_back(workspace, ok=False)
    assert plates(root) == ["hirundo-neoxena.webp"]
