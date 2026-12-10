import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import checklist, cli
from PIL import Image
from test_fetch import Response, png

from artkit import (
    boxing,
    crops,
    cutout,
    fetch,
    imports,
    review,
    revisions,
    shared,
    sources,
    store,
    upstream,
)
from artkit.shared_writer import DUPLICATES, GEOMETRY, MANIFEST, STYLE

ADD = "platycercus-eximius"
REPLACE = "turdus-merula"
DROP = "hirundo-neoxena"
PLAN = {
    "actions": [
        {"species": "Platycercus eximius_Eastern Rosella", "action": "add"},
        {"species": "Common Blackbird", "action": "replace", "target": f"birds/{REPLACE}.webp"},
        {"species": "Welcome Swallow", "action": "drop", "target": f"birds/{DROP}-2.webp"},
    ],
    "remove_shared": [[f"birds/{REPLACE}.webp", f"birds/{DROP}-2.webp"]],
}


@pytest.fixture
def mixed(source_workspace, checkout, monkeypatch):
    workspace, source_path = source_workspace
    plate_keys = [
        f"birds/{REPLACE}.webp",
        f"birds/{DROP}.webp",
        f"birds/{DROP}-2.webp",
        f"birds/{DROP}-3.webp",
    ]
    catalog = checkout / "catalog.json"
    rows = json.loads(catalog.read_text())
    for row in rows:
        if row["name"] == "Hirundo neoxena":
            row["plates"] = [f"classic/{key}" for key in plate_keys[1:]]
    catalog.write_text(json.dumps(rows))
    for number, key in enumerate(plate_keys):
        Image.new("RGB", (30, 40), (number * 40, 40, 40)).save(checkout / STYLE / key)
    (checkout / MANIFEST).write_text(
        json.dumps(
            {
                key: {"source": "gould", "url": f"https://example.invalid/{key}"}
                for key in plate_keys
            }
        )
    )
    (checkout / GEOMETRY).write_text(
        json.dumps({key: {"box": [0.2, 0.2, 0.8, 0.8], "cut": [30, 40]} for key in plate_keys})
    )
    (checkout / DUPLICATES).write_text(
        "SHARED = {\n"
        f'    frozenset({{"birds/{REPLACE}.webp", "birds/{DROP}-2.webp"}}),\n'
        '    frozenset({"birds/other-one.webp", "birds/other-two.webp"}),\n'
        "}\n"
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
            "Shared plate fixture",
        ],
        cwd=checkout,
        check=True,
    )
    monkeypatch.setattr(fetch, "open_remote", lambda _: Response(png()))

    def encode(_root, _workspace, folder):
        with Image.open(folder / "final.png") as image:
            image.save(folder / "shipped.webp")
        shutil.copyfile(folder / "final.png", folder / "preview.png")
        return {"returncode": 0, "stdout": "encoded", "stderr": ""}

    monkeypatch.setattr(revisions, "prepare", encode)
    plan = workspace / "work/plan.json"
    plan.write_text(json.dumps(PLAN))
    return workspace, checkout, source_path, plan


def select(workspace, path):
    return cli(workspace, "batch", "shared", "split", "--plan", str(path), "--json")


def file_source(workspace, template, key, name):
    path = workspace / "work" / f"{key}.json"
    path.write_text(
        json.dumps(
            json.loads(template.read_text())
            | {
                "scientific_name": name,
                "historical_name": name,
            }
        )
    )
    return sources.record(workspace, key, path)


def accept_crop(workspace, key, box):
    with store.connect(workspace, readonly=True) as db:
        scan = crops.show(db, workspace, key)["scan"]
    return crops.accept(
        workspace,
        key,
        {
            "source_fingerprint": scan["source_fingerprint"],
            "scan_sha256": scan["sha256"],
            "proposal": None,
            "rotate": 0,
            "box": box,
            "seed": [40, 40],
        },
        "Test reviewer",
    )


def cut_both(workspace, template):
    for key, name in [(ADD, "Platycercus eximius"), (REPLACE, "Turdus merula")]:
        source = file_source(workspace, template, key, name)
        with pytest.raises(ValueError, match="human source"):
            fetch.acquire(workspace, key)
        sources.approve(workspace, key, source["revision"], "Test reviewer", "Fixture")
        fetch.acquire(workspace, key)
        with pytest.raises(ValueError, match="accepted crop"):
            cutout.run(workspace, key, None, None, "No crop")
        accept_crop(workspace, key, [0, 0, 800, 700])
        cutout.run(workspace, key, None, None, "Approved crop fixture")


def test_shared_selection_is_explicit_and_retains_off_checklist_species(mixed):
    workspace, _, _, path = mixed
    result = select(workspace, path)
    assert result["created"]
    assert {m["key"]: m["shared_action"] for m in result["members"]} == {
        ADD: "add",
        REPLACE: "replace",
        DROP: "drop",
    }
    assert not select(workspace, path)["created"]
    cli(
        workspace,
        "inventory",
        "--checklist",
        str(checklist(workspace / "work/other.json", ["Cygnus atratus"])),
        "--json",
    )
    result = cli(workspace, "batch", "show", "split", "--json")
    assert all(m["active"] for m in result["members"])
    assert result["shared"]["prepared"] is None
    with pytest.raises(ValueError, match="current cut"):
        shared.prepare(workspace, "split")
    assert "filed together" in cli(workspace, "import", ADD, ok=False)
    assert "standalone" in cli(workspace, "withdraw", DROP, "--notes", "fixture", ok=False)


def test_inventory_leaves_a_drop_out_of_the_cut_workflow(mixed, monkeypatch):
    workspace, _, _, path = mixed
    select(workspace, path)
    native = upstream.inventory

    def without_drop(*args, **kwargs):
        snapshot = native(*args, **kwargs)
        for row in snapshot["rows"]:
            if row["key"] == DROP:
                row["row"]["plates"] = []
        snapshot["fingerprint"] += " updated fixture coverage"
        return snapshot

    monkeypatch.setattr(upstream, "inventory", without_drop)
    store.refresh(workspace, checklist(workspace / "work/drop.json", ["Hirundo neoxena"]))
    with store.connect(workspace, readonly=True) as db:
        bird = store.find_species(db, DROP)
        assert bird["active"] and bird["artwork"] == [] and bird["state"] is None
        assert store.next_species(db, "split")["key"] != DROP


def test_mixed_batch_applies_exact_paths_and_passes_through_final_review(mixed, monkeypatch):
    workspace, checkout, source_path, path = mixed
    select(workspace, path)
    cut_both(workspace, source_path)
    prepared = shared.prepare(workspace, "split")
    identifier = prepared["operation"]
    writer = prepared["record"]["writer"]
    assert (
        cli(workspace, "batch", "show", "split", "--operation", str(identifier), "--json")
        == prepared
    )
    third = (checkout / STYLE / f"birds/{DROP}-3.webp").read_bytes()
    changes = writer["changes"]
    assert set(changes) == {
        f"{STYLE}/birds/{ADD}.webp",
        f"{STYLE}/birds/{REPLACE}.webp",
        f"{STYLE}/birds/{DROP}-2.webp",
        f"{STYLE}/birds/{DROP}-3.webp",
        MANIFEST,
        GEOMETRY,
        DUPLICATES,
    }
    assert changes[f"{STYLE}/birds/{DROP}-3.webp"]["after"] is None
    assert not (checkout / STYLE / f"birds/{ADD}.webp").exists()
    applied = cli(workspace, "batch", "apply", "split", "--operation", str(identifier), "--json")
    assert applied["state"] == "complete"
    assert shared.apply(workspace, "split", identifier) == applied
    assert (checkout / STYLE / f"birds/{DROP}-2.webp").read_bytes() == third
    assert not (checkout / STYLE / f"birds/{DROP}-3.webp").exists()
    assert f"birds/{DROP}-2.webp" not in (checkout / DUPLICATES).read_text()
    assert "other-two" in (checkout / DUPLICATES).read_text()
    manifest = json.loads((checkout / MANIFEST).read_text())
    assert manifest[f"birds/{DROP}-2.webp"]["url"].endswith("-3.webp")
    geometry = json.loads((checkout / GEOMETRY).read_text())
    assert f"birds/{REPLACE}.webp" not in geometry
    for key in (ADD, REPLACE):
        with store.connect(workspace, readonly=True) as db:
            assert imports.show(db, key)["record"]["shared_apply"] == applied["operation"]
            assert review.show(db, workspace, key) is None
        boxing.propose(workspace, key, [0.1, 0.2, 0.8, 0.9], "Fixture box")

    def native(_root, _workspace, script, *args):
        target = Path(args[0])
        if script.endswith("build.py"):
            (target / "birds.js").write_text("window.BIRDS=[];")
            (target / "index.html").write_text("fixture")
        else:
            target.mkdir()
            (target / "web.png").write_bytes(b"web fixture")
            (target / "panel.png").write_bytes(b"panel fixture")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(review.upstream, "native", native)
    for key in (ADD, REPLACE):
        built = review.build(workspace, key)
        with store.connect(workspace, readonly=True) as db:
            assert not review.show(db, workspace, key)["approved"]
        review.approve(workspace, key, built["id"], "Test reviewer", "Reviewed fixture")
        assert cli(workspace, "show", key, "--json")["state"] == "approved"


def test_stale_crop_and_checkout_refuse_apply_without_starting(mixed):
    workspace, checkout, source_path, path = mixed
    select(workspace, path)
    cut_both(workspace, source_path)
    prepared = shared.prepare(workspace, "split")
    other = checkout / "unrelated.txt"
    other.write_text("unrelated change")
    with pytest.raises(ValueError, match="uncommitted changes"):
        shared.apply(workspace, "split", prepared["operation"])
    other.unlink()
    accept_crop(workspace, REPLACE, [0, 0, 799, 700])
    with pytest.raises(ValueError, match="human-accepted crop"):
        shared.apply(workspace, "split", prepared["operation"])
    with store.connect(workspace, readonly=True) as db:
        assert shared.operation(db, "split", "shared-apply") is None


def test_interrupted_drop_reconciles_and_detects_clean_reversion(mixed, monkeypatch):
    from artkit import shared_writer

    workspace, checkout, _, path = mixed
    # Keep both sides of the explicit exception visible in the mutation record.
    path.write_text(
        json.dumps({"actions": [PLAN["actions"][2]], "remove_shared": PLAN["remove_shared"]})
    )
    select(workspace, path)
    prepared = shared.prepare(workspace, "split")
    identifier = prepared["operation"]
    replace = shared_writer._write

    def interrupt(*args):
        replace(*args)
        raise OSError("interrupted after publishing one file")

    monkeypatch.setattr(shared_writer, "_write", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        shared.apply(workspace, "split", identifier)
    shown = cli(workspace, "batch", "show", "split", "--json")
    assert shown["shared"]["apply"]["state"] == "started"
    assert "reconcile" in cli(workspace, "import", "Black Swan", ok=False)
    monkeypatch.setattr(shared_writer, "_write", replace)
    assert shared.apply(workspace, "split", identifier)["state"] == "complete"
    assert cli(workspace, "batch", "show", "split", "--json")["shared"]["apply"]["valid"]

    subprocess.run(["git", "restore", "."], cwd=checkout, check=True)
    with pytest.raises(ValueError, match="journaled file changed"):
        shared.apply(workspace, "split", identifier)
    assert not cli(workspace, "batch", "show", "split", "--json")["shared"]["apply"]["valid"]


def test_a_variant_files_the_next_plate_and_passes_through_final_review(mixed, monkeypatch):
    workspace, checkout, source_path, _ = mixed
    first = (checkout / STYLE / f"birds/{REPLACE}.webp").read_bytes()
    selected = cli(workspace, "variant", "Common Blackbird", "--json")
    assert selected["id"] == f"{REPLACE}-variant"
    assert [m["shared_action"] for m in selected["members"]] == ["add"]
    with store.connect(workspace, readonly=True) as db:
        plan = shared.selection(db, f"{REPLACE}-variant")
        assert store.next_species(db, f"{REPLACE}-variant")["key"] == REPLACE
    assert plan["actions"][0]["target"] == f"birds/{REPLACE}-2.webp"
    assert not cli(workspace, "variant", "Common Blackbird", "--json")["created"]

    source = file_source(workspace, source_path, REPLACE, "Turdus merula")
    sources.approve(workspace, REPLACE, source["revision"], "Test reviewer", "Fixture")
    fetch.acquire(workspace, REPLACE)
    accept_crop(workspace, REPLACE, [0, 0, 800, 700])
    cutout.run(workspace, REPLACE, None, None, "Approved crop fixture")
    prepared = shared.prepare(workspace, f"{REPLACE}-variant")
    assert set(prepared["record"]["writer"]["changes"]) == {
        f"{STYLE}/birds/{REPLACE}-2.webp",
        MANIFEST,
    }
    shared.apply(workspace, f"{REPLACE}-variant", prepared["operation"])
    assert (checkout / STYLE / f"birds/{REPLACE}.webp").read_bytes() == first
    assert (checkout / STYLE / f"birds/{REPLACE}-2.webp").exists()
    manifest = json.loads((checkout / MANIFEST).read_text())
    assert f"birds/{REPLACE}.webp" in manifest and f"birds/{REPLACE}-2.webp" in manifest
    boxing.propose(workspace, REPLACE, [0.1, 0.2, 0.8, 0.9], "Fixture box")
    geometry = json.loads((checkout / GEOMETRY).read_text())
    assert f"birds/{REPLACE}-2.webp" in geometry and f"birds/{REPLACE}.webp" in geometry

    def native(_root, _workspace, script, *args):
        target = Path(args[0])
        if script.endswith("build.py"):
            (target / "birds.js").write_text("window.BIRDS=[];")
            (target / "index.html").write_text("fixture")
        else:
            target.mkdir()
            (target / "web.png").write_bytes(b"web fixture")
            (target / "panel.png").write_bytes(b"panel fixture")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(review.upstream, "native", native)
    built = review.build(workspace, REPLACE)
    review.approve(workspace, REPLACE, built["id"], "Test reviewer", "Reviewed fixture")
    assert cli(workspace, "show", REPLACE, "--json")["state"] == "approved"


def test_a_variant_needs_a_bird_that_has_a_plate_and_is_one_per_bird(mixed):
    workspace, _, _, _ = mixed
    assert "has no plate yet" in cli(workspace, "variant", "Eastern Rosella", ok=False)
    cli(workspace, "variant", "Common Blackbird", "--json")
    second = cli(workspace, "variant", "Common Blackbird", "--batch", "another", ok=False)
    assert f"already in batch {REPLACE}-variant" in second


def test_a_variant_refuses_to_prepare_once_upstream_numbering_moved(mixed, monkeypatch):
    workspace, _, source_path, _ = mixed
    cli(workspace, "variant", "Common Blackbird", "--json")
    source = file_source(workspace, source_path, REPLACE, "Turdus merula")
    sources.approve(workspace, REPLACE, source["revision"], "Test reviewer", "Fixture")
    fetch.acquire(workspace, REPLACE)
    accept_crop(workspace, REPLACE, [0, 0, 800, 700])
    cutout.run(workspace, REPLACE, None, None, "Approved crop fixture")
    native = upstream.inventory

    def another_plate(*args, **kwargs):
        snapshot = native(*args, **kwargs)
        for row in snapshot["rows"]:
            if row["key"] == REPLACE:
                row["row"]["plates"].append(f"classic/birds/{REPLACE}-2.webp")
        return snapshot

    monkeypatch.setattr(upstream, "inventory", another_plate)
    with pytest.raises(ValueError, match="no longer its next free plate"):
        shared.prepare(workspace, f"{REPLACE}-variant")
