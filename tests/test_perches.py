"""A perch (#22): selected by name and region, cut like a bird, filed with no box."""

import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import checklist, cli
from PIL import Image
from test_fetch import Response, png
from test_shared import accept_crop

from fugart import (
    boxing,
    cutout,
    fetch,
    review,
    revisions,
    shared,
    shared_writer,
    sources,
    store,
    ui,
    upstream,
)
from fugart.shared_writer import MANIFEST, STYLE

PERCH = "banksia-branch"
EXISTING = "perches/oak-shoot.webp"
REGIONS = """
PERCH_REGIONS: dict[str, str] = {
    "europe": "Europe",
    "oceania": "Oceania",
}
"""


@pytest.fixture
def perches(source_workspace, checkout, monkeypatch):
    workspace, source_path = source_workspace
    names = checkout / "src/fugleramme/names.py"
    names.write_text(names.read_text() + REGIONS)
    (checkout / STYLE / "perches").mkdir()
    Image.new("RGBA", (30, 40), (40, 80, 40, 255)).save(checkout / STYLE / EXISTING)
    (checkout / MANIFEST).write_text(
        json.dumps({EXISTING: {"source": "gould", "url": "https://example.invalid/oak"}})
    )
    subprocess.run(["git", "add", "."], cwd=checkout, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "Perch fixture",
        ],
        cwd=checkout,
        check=True,
    )
    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(png()))
    monkeypatch.setattr(
        cutout,
        "PERCH_PREVIEW",
        "import shutil, sys; from pathlib import Path; p = Path(sys.argv[1]); "
        'shutil.copyfile(p / "final.png", p / "preview.png")',
    )

    def encode(_root, _workspace, folder):
        with Image.open(folder / "final.png") as image:
            image.save(folder / "shipped.webp")
        return {"returncode": 0, "stdout": "encoded", "stderr": ""}

    monkeypatch.setattr(revisions, "prepare", encode)
    return workspace, checkout, source_path


def select(workspace, *extra, ok=True):
    args = ["perch", PERCH, "--plant", "Banksia ericifolia", "--region", "oceania", *extra]
    return cli(workspace, *args, *(["--json"] if ok else []), ok=ok)


def test_a_perch_needs_a_plant_name_a_known_region_and_a_free_file(perches):
    workspace, _, _ = perches
    assert "lowercase words" in cli(
        workspace,
        "perch",
        "Banksia",
        "--plant",
        "Banksia ericifolia",
        "--region",
        "oceania",
        ok=False,
    )
    assert "unknown perch region mars" in cli(
        workspace, "perch", PERCH, "--plant", "Banksia ericifolia", "--region", "mars", ok=False
    )
    assert "already exists upstream" in cli(
        workspace,
        "perch",
        "oak-shoot",
        "--plant",
        "Quercus robur",
        "--region",
        "europe",
        ok=False,
    )
    before = cli(workspace, "status", "--json")
    selected = select(workspace)
    assert selected["id"] == f"{PERCH}-perch" and selected["created"]
    assert [(m["key"], m["kind"], m["region"]) for m in selected["members"]] == [
        (PERCH, "perch", "oceania")
    ]
    assert not select(workspace)["created"]
    printed = subprocess.run(
        [sys.executable, "-m", "fugart.cli", "--workspace", str(workspace), "perch", PERCH]
        + ["--plant", "Banksia ericifolia", "--region", "oceania"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert f"Batch {PERCH}-perch (1 perch)" in printed
    assert cli(workspace, "status", "--json")["total"] == before["total"]
    # A checklist lists birds; a refresh leaves the perch in the workflow.
    store.refresh(workspace, checklist(workspace / "work/again.json", ["Turdus merula"]))
    with store.connect(workspace, readonly=True) as db:
        assert store.find_species(db, PERCH)["active"]


def file_perch(workspace, source_path):
    """Select, source, approve, fetch, crop and cut the perch, ready for its batch."""
    select(workspace)
    record = workspace / "work/perch-source.json"
    record.write_text(
        json.dumps(
            json.loads(source_path.read_text())
            | {"scientific_name": "Banksia ericifolia", "historical_name": "Banksia ericifolia"}
        )
    )
    source = sources.record(workspace, PERCH, record)
    approved = ui.act(
        workspace,
        "/api/source/approve",
        {"species": PERCH, "revision": source["revision"], "reviewer": "Test", "confirm": True},
    )
    fetch.acquire(workspace, PERCH)
    accept_crop(workspace, PERCH, [0, 0, 800, 700])
    assert cutout.run(workspace, PERCH, None, None, "Perch fixture")["phase"] == "needs-review"
    return approved


def test_a_perch_goes_from_source_to_final_review_without_a_box(perches, monkeypatch):
    workspace, checkout, source_path = perches
    approved = file_perch(workspace, source_path)
    assert approved["approval"]["notes"] == ui.APPROVAL_NOTES["perch-source"]

    prepared = shared.prepare(workspace, f"{PERCH}-perch")
    target = f"perches/{PERCH}.webp"
    assert set(prepared["record"]["writer"]["changes"]) == {f"{STYLE}/{target}", MANIFEST}
    shared.apply(workspace, f"{PERCH}-perch", prepared["operation"])
    assert (checkout / STYLE / target).is_file()
    manifest = json.loads((checkout / MANIFEST).read_text())
    assert manifest[target] == {
        "source": "gould",
        "url": json.loads(source_path.read_text())["plate_url"],
        "region": "oceania",
    }
    assert EXISTING in manifest
    assert cli(workspace, "show", PERCH, "--json")["state"] == "imported"
    with pytest.raises(ValueError, match="no box"):
        boxing.propose(workspace, PERCH, [0.1, 0.2, 0.8, 0.9], "Fixture box")
    shown = ui.bird(workspace, PERCH)
    assert shown["kind"] == "perch"
    assert shown["gates"]["box"] == "done" and shown["gates"]["final"] == "current"

    calls = []

    def native(_root, _workspace, script, *args):
        calls.append(script)
        target = Path(args[1] if script == "-c" else args[0])
        if script.endswith("build.py"):
            (target / "birds.js").write_text("window.BIRDS=[];")
            (target / "index.html").write_text("fixture")
        else:
            target.mkdir()
            (target / "web.png").write_bytes(b"web fixture")
            (target / "panel.png").write_bytes(b"panel fixture")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(review.upstream, "native", native)
    built = review.build(workspace, PERCH)
    assert calls == ["tools/platereview/build.py", "-c"]
    review.approve(workspace, PERCH, built["id"], "Test reviewer", "Reviewed fixture")
    assert cli(workspace, "show", PERCH, "--json")["state"] == "approved"


def test_an_imported_perch_is_recut_by_replace_without_a_box(perches, monkeypatch):
    workspace, checkout, source_path = perches
    file_perch(workspace, source_path)
    prepared = shared.prepare(workspace, f"{PERCH}-perch")
    shared.apply(workspace, f"{PERCH}-perch", prepared["operation"])
    target = checkout / STYLE / f"perches/{PERCH}.webp"
    manifest = (checkout / MANIFEST).read_bytes()
    before = upstream.file_hash(target)

    folder = workspace / "work/perch-recut"
    folder.mkdir()
    with store.connect(workspace, readonly=True) as db:
        old = workspace / cutout.show(db, workspace, PERCH)["current"]["path"]
    shutil.copyfile(old / "crop.png", folder / "crop.png")
    with Image.open(old / "cut.png") as cut:
        size = cut.size
    recut = Image.new("RGBA", size, (0, 0, 0, 0))
    recut.paste((30, 90, 30, 255), (2, 2, size[0] - 2, size[1] - 2))
    for name in ("cut.png", "final.png"):
        recut.save(folder / name)
    (folder / "params.json").write_text('{"drop": []}')

    result = revisions.replace(workspace, PERCH, folder, "Drop edge widened")
    assert (result["phase"], result["cut_revision"], result["geometry_entry"]) == (
        "imported",
        2,
        None,
    )
    assert upstream.file_hash(target) != before
    assert (checkout / MANIFEST).read_bytes() == manifest
    assert not list(checkout.rglob("geometry.json"))
    with store.connect(workspace, readonly=True) as db:
        made = store.find_species(db, PERCH)
        assert review.snapshot(db, workspace, made)["cut_revision"] == 2
    assert ui.bird(workspace, PERCH)["gates"]["final"] == "current"
    # The same files again file nothing new.
    assert "unchanged" in revisions.replace(workspace, PERCH, folder, "Again")


def test_the_writer_adds_a_perch_only_as_a_new_file_with_a_region(perches, tmp_path):
    workspace, checkout, _ = perches
    root = checkout.resolve()
    image = workspace / "perch.png"
    Image.new("RGBA", (80, 90), "green").save(image)
    action = {
        "action": "add",
        "key": PERCH,
        "target": f"perches/{PERCH}.webp",
        "image": image.name,
        "image_sha256": upstream.file_hash(image),
        "manifest_entry": {"source": "gould", "url": "https://example.invalid/plate"},
    }
    with pytest.raises(ValueError, match="needs its region"):
        shared_writer.prepare(root, workspace.resolve(), [action], [], {})
    existing = action | {"key": "oak-shoot", "target": EXISTING}
    existing["manifest_entry"] = action["manifest_entry"] | {"region": "europe"}
    with pytest.raises(ValueError, match="already exists upstream"):
        shared_writer.prepare(root, workspace.resolve(), [existing], [], {})
    renamed = action | {"target": "perches/another-name.webp"}
    renamed["manifest_entry"] = existing["manifest_entry"]
    with pytest.raises(ValueError, match="only added"):
        shared_writer.prepare(root, workspace.resolve(), [renamed], [], {})
    shutil.rmtree(workspace / "work/shared-plates", ignore_errors=True)


def test_a_schema_four_workspace_migrates_before_a_perch(perches):
    workspace, _, _ = perches
    with sqlite3.connect(workspace / ".fugart/state.sqlite3") as db:
        db.execute("ALTER TABLE species DROP COLUMN kind")
        db.execute("ALTER TABLE species DROP COLUMN region")
        db.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    assert "fugart migrate" in select(workspace, ok=False)
    assert cli(workspace, "status", "--json")["total"] == 4
    result = cli(workspace, "migrate", "--json")
    assert (result["schema_version"], result["changed"]) == (5, True)
    with sqlite3.connect(workspace / ".fugart/state.sqlite3") as db:
        assert {row[0] for row in db.execute("SELECT DISTINCT kind FROM species")} == {"bird"}
    assert select(workspace)["created"]
