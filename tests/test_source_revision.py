"""A new source revision after cutting: old cuts stay as history and can no longer be used."""

import io
import json
import sqlite3

import pytest
from conftest import cli
from PIL import Image
from test_boxing import imported
from test_cutout import cutout, digests, phase, write_spec
from test_fetch import Response
from test_imports import bring_in, plates, reviewable
from test_review import boxed
from test_sources import approve, record

from fugart import cutout as cuts
from fugart import fetch, revisions, store, ui

assert imported and reviewable and boxed

KEY = "hirundo-neoxena"
OLD_CUT = f"work/cuts/{KEY}/r001"


def better_scan():
    data = io.BytesIO()
    Image.new("RGB", (800, 700), "ivory").save(data, "PNG")
    return data.getvalue()


def revise(workspace):
    """Point the source at a different scan of the same plate and record it."""
    path = workspace / "work/source.json"
    data = json.loads(path.read_text())
    data["download_url"] = "https://archive.org/download/birdsAustraliav2Goul/page/n36_w.jpg"
    data["notes"] = "Uncropped scan: the first one trims the page edge into the drawing."
    path.write_text(json.dumps(data))
    return record(workspace, path)


def events(workspace):
    return cli(workspace, "show", "Welcome Swallow", "--json")["events"]


def current_cut(workspace):
    with store.connect(workspace, readonly=True) as db:
        return cuts.show(db, workspace, KEY)


def force_phase(workspace, state):
    # Stands in for any path that would reach a later phase without a new cut.
    with sqlite3.connect(workspace / ".fugart/state.sqlite3") as db:
        db.execute("UPDATE species SET state=? WHERE key=?", (state, KEY))


def test_new_source_after_review_supersedes_the_cut_and_starts_again(reviewable, monkeypatch):
    workspace, root = reviewable
    old_cut = digests(workspace / OLD_CUT)
    first = cli(workspace, "source", "show", "Welcome Swallow", "--json")
    old_scan = workspace / first["download"]["path"]
    old_scan_bytes = old_scan.read_bytes()

    revised = revise(workspace)
    assert (revised["revision"], revised["changed"], revised["approval"]) == (2, True, None)
    assert phase(workspace) == "researching"
    last = events(workspace)[-1]
    assert last["action"] == "cuts-superseded" and OLD_CUT in last["notes"]
    shown = current_cut(workspace)
    assert shown["revisions"] == [1]
    assert shown["current"]["superseded"] is True and shown["current"]["intact"] is True

    # Nothing moves on until a person approves the new revision.
    assert "approval" in cutout(workspace, "--spec", str(write_spec(workspace, old_scan)), ok=False)
    with pytest.raises(ValueError, match="approval"):
        fetch.acquire(workspace, "Welcome Swallow")
    assert "needs-review" in bring_in(workspace, ok=False)

    approve(workspace, revision="2")
    assert phase(workspace) == "sourced"
    history = cli(workspace, "source", "show", "Welcome Swallow", "--json")
    assert [row["revision"] for row in history["history"]] == [1, 2]
    with store.connect(workspace, readonly=True) as db:
        reviews = db.execute("SELECT source_id FROM source_reviews ORDER BY id").fetchall()
    assert [row[0] for row in reviews] == [first["current"]["id"], history["current"]["id"]]

    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(better_scan()))
    scan = workspace / fetch.acquire(workspace, "Welcome Swallow")["path"]
    assert scan != old_scan and scan.read_bytes() == better_scan()
    assert old_scan.read_bytes() == old_scan_bytes
    assert phase(workspace) == "downloaded"

    assert "approved scan" in cutout(
        workspace, "--spec", str(write_spec(workspace, old_scan)), ok=False
    )
    made = cutout(workspace, "--spec", str(write_spec(workspace, scan)))
    assert (made["revision"], made["source_revision"], made["phase"]) == (2, 2, "needs-review")
    assert made["scan"]["sha256"] == scan.stem
    assert current_cut(workspace)["current"]["superseded"] is False

    result = bring_in(workspace)
    assert result["phase"] == "imported" and plates(root) == ["hirundo-neoxena.webp"]
    shown = cli(workspace, "show", "Welcome Swallow", "--json")["import"]["record"]
    assert (shown["cut_revision"], shown["source_revision"]) == (2, 2)
    assert digests(workspace / OLD_CUT) == old_cut


def test_new_source_at_the_cut_phase(source_workspace, monkeypatch):
    workspace, path = source_workspace
    record(workspace, path)
    approve(workspace)
    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(better_scan()))
    scan = workspace / fetch.acquire(workspace, "Welcome Swallow")["path"]
    monkeypatch.setenv("FIXTURE_FAIL", "preview")
    cutout(workspace, "--spec", str(write_spec(workspace, scan)), ok=False)
    monkeypatch.delenv("FIXTURE_FAIL")
    assert phase(workspace) == "cut"
    assert revise(workspace)["revision"] == 2
    assert phase(workspace) == "researching"
    assert OLD_CUT in events(workspace)[-1]["notes"]


def test_identical_record_after_cutting_changes_nothing(reviewable):
    workspace, _ = reviewable
    assert record(workspace, workspace / "work/source.json")["changed"] is False
    assert phase(workspace) == "needs-review"
    assert events(workspace)[-1]["action"] == "preview-built"


@pytest.mark.parametrize("reached", ["imported", "boxed"])
def test_imported_and_boxed_birds_refuse_a_new_source(request, reached):
    workspace, root = request.getfixturevalue(reached)
    assert phase(workspace) == reached
    assert "already in the checkout" in revise_refused(workspace)
    assert phase(workspace) == reached
    history = cli(workspace, "source", "show", "Welcome Swallow", "--json")["history"]
    assert len(history) == 1 and plates(root) == ["hirundo-neoxena.webp"]


def revise_refused(workspace):
    path = workspace / "work/source.json"
    data = json.loads(path.read_text()) | {"notes": "A different scan"}
    path.write_text(json.dumps(data))
    return cli(workspace, "source", "record", "Welcome Swallow", "--file", str(path), ok=False)


def test_a_pending_import_journal_refuses_a_new_source(reviewable, monkeypatch):
    workspace, _ = reviewable
    monkeypatch.setenv("FIXTURE_FAIL", "manifest")
    assert "repair" in bring_in(workspace, ok=False)
    monkeypatch.delenv("FIXTURE_FAIL")
    assert phase(workspace) == "needs-review"
    assert "pending" in revise_refused(workspace)
    assert phase(workspace) == "needs-review"
    assert len(cli(workspace, "source", "show", "Welcome Swallow", "--json")["history"]) == 1


def test_a_blocked_cut_bird_refuses_a_new_source(reviewable):
    workspace, _ = reviewable
    cli(workspace, "block", "Welcome Swallow", "--reason", "artwork-quality", "--notes", "Hold")
    assert "unblock" in revise_refused(workspace)


def test_nothing_downstream_takes_a_superseded_cut(reviewable, monkeypatch, tmp_path):
    workspace, root = reviewable
    revise(workspace)
    with pytest.raises(ValueError, match="needs-review"):
        cuts.revalidate(workspace, "Welcome Swallow")
    with pytest.raises(ValueError, match="boxed"):
        revisions.replace(workspace, "Welcome Swallow", tmp_path, "Recut")
    approve(workspace, revision="2")
    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(better_scan()))
    scan = fetch.acquire(workspace, "Welcome Swallow")

    page = ui.bird(workspace, KEY)
    assert page["cut"] is None and page["source"]["revision"] == 2
    assert page["scan"] == scan["path"]

    # Even at a later phase, the old cut is refused because of its source.
    force_phase(workspace, "needs-review")
    assert "superseded" in bring_in(workspace, ok=False)
    with pytest.raises(ValueError, match="superseded"):
        cuts.revalidate(workspace, "Welcome Swallow")
    assert plates(root) == []
