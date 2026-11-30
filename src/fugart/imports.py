"""Provisional imports by upstream's own add_bird.py, journaled before it runs.

add_bird.py writes the plate and the manifest separately and numbers a new variant on
every call, so an import is never retried blind: the checkout is read first, and only
one that shows no trace of the attempt is imported again.
"""

import json
import re
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from . import cutout, sources, store, upstream

DESTINATION = re.compile(r"-> (\S+)\s+\((\d+)x(\d+)\)")
PENDING = "SELECT * FROM operations WHERE species_key=? AND kind='import' AND state='started'"


def head_json(root: Path, path: str) -> dict:
    if not upstream.run(["git", "ls-tree", "--name-only", "HEAD", "--", path], root):
        return {}
    return json.loads(upstream.run(["git", "show", f"HEAD:{path}"], root))


def withdrawn(db: sqlite3.Connection, key: str) -> int:
    """The last completed withdrawal of this bird; its earlier journals are history."""
    row = db.execute(
        "SELECT MAX(id) FROM operations WHERE species_key=? AND kind='withdraw' AND state='complete'",
        (key,),
    ).fetchone()
    return row[0] or 0


def accounted_changes(db: sqlite3.Connection, root: Path) -> dict[str, str]:
    """Verify whole files against HEAD plus completed journal entries, never just paths."""
    if db.execute("SELECT 1 FROM operations WHERE kind='replace' AND state='started'").fetchone():
        raise ValueError("pending replacement must be reconciled first")
    if db.execute("SELECT 1 FROM operations WHERE kind='withdraw' AND state='started'").fetchone():
        raise ValueError("pending withdrawal must be reconciled first; rerun fugart withdraw")
    changed = upstream.changed_paths(root)
    if not changed:
        return {}
    expected = {}
    hashes = {}

    def entries_of(path: str) -> dict:
        # Read from HEAD once, the first time a journal names the file.
        if path not in expected:
            expected[path] = head_json(root, path)
        return expected[path]

    resolved_root = root.resolve()
    for row in db.execute(
        "SELECT species_key, kind, record_json FROM operations WHERE state='complete' ORDER BY id"
    ):
        if store.checkout_for_species(db, row["species_key"]) != resolved_root:
            continue
        made = json.loads(row["record_json"])
        if row["kind"] in ("import", "replace"):
            hashes[made["plate"]] = made["plate_sha256"]
            path, key, entry = made["manifest"], made["manifest_key"], made["manifest_entry"]
        elif row["kind"] == "box":
            path, key, entry = made["geometry"], made["geometry_key"], made["geometry_entry"]
        elif row["kind"] == "withdraw":
            # A withdrawal takes the bird's plate out and puts its entries back as they were.
            hashes.pop(made["plate"], None)
            for restored in made["restores"]:
                entries = entries_of(restored["path"])
                if restored["entry"] is None:
                    entries.pop(restored["key"], None)
                else:
                    entries[restored["key"]] = restored["entry"]
            continue
        else:
            continue
        entries_of(path)[key] = entry
        if row["kind"] == "replace":
            entries_of(made["geometry"])[made["geometry_key"]] = made["geometry_entry"]
    try:
        for path, digest in hashes.items():
            if sources.sha256(root / path) != digest:
                raise ValueError(f"journaled plate changed: {path}")
        for path, entries in expected.items():
            if not entries and path not in changed and not (root / path).exists():
                continue  # a file a withdrawal removed again, absent at HEAD too
            if json.loads((root / path).read_text()) != entries:
                raise ValueError(f"unaccounted entries in {path}")
        if extra := sorted(set(changed) - (hashes.keys() | expected.keys())):
            raise ValueError(f"paths outside completed journals: {', '.join(extra)}")
        return {path: sources.sha256(root / path) for path in changed}
    except (OSError, ValueError, TypeError) as error:
        raise ValueError(
            f"upstream checkout has uncommitted changes not accounted for: {error}"
        ) from error


def plan(db: sqlite3.Connection, workspace: Path, bird: dict) -> dict:
    """What this import is expected to write, checked against the reviewed cut."""
    if not bird["active"] or bird["blocked_reason"] or bird["state"] != "needs-review":
        raise ValueError("import requires an active, unblocked bird at needs-review")
    settings = store.config(db)
    root = store.checkout_for_species(db, bird["key"])
    source, _ = cutout.approved_scan(db, workspace, bird)
    current = cutout.show(db, workspace, bird["key"])["current"]
    if not current or not current["intact"]:
        raise ValueError("import requires the current cut revision intact; recut it")
    if current["superseded"] or current["source_revision"] != source["revision"]:
        raise ValueError("the current cut was made from a superseded source revision; recut it")
    files = {item["kind"]: item for item in current["artifacts"]}
    image = files.get("final") or files["manual"]
    log = json.loads((workspace / files["log"]["path"]).read_text())
    head = upstream.run(["git", "rev-parse", "HEAD"], root)
    # A replacement cut was never filed by a dry run; like a moved HEAD, it needs a fresh one.
    dry_run = log["commands"] and DESTINATION.search(log["commands"][-1]["stdout"])
    if head != log["upstream"]["revision"] or not dry_run:
        validation = db.execute(
            "SELECT record_json FROM operations WHERE species_key=? AND kind='revalidate' AND state='complete' ORDER BY id DESC LIMIT 1",
            (bird["key"],),
        ).fetchone()
        validation = json.loads(validation[0]) if validation else None
        expected = {
            "cut_revision": current["revision"],
            "upstream_revision": head,
            "source_fingerprint": source["fingerprint"],
            "image_sha256": image["sha256"],
        }
        if (
            not validation
            or validation["inputs"] != expected
            or not validation["files"]
            or not all(
                sources.sha256(workspace / path) == digest
                for path, digest in validation["files"].items()
            )
        ):
            raise ValueError(
                "upstream has moved since this cut's dry run, or the cut has no dry run of its "
                "own (a replacement cut); run revalidate (or recut) first"
            )
        log = validation
    baseline = accounted_changes(db, root)
    style = f"assets/artwork/{settings['style']}"
    plate = f"{style}/birds/{bird['key']}.webp"
    filed = DESTINATION.search(log["commands"][-1]["stdout"])
    if not filed or filed[1] != plate:
        raise ValueError(f"the reviewed dry run did not file this bird as {plate}; recut it")
    entry = {"source": source["record"]["source_key"], "url": source["record"]["plate_url"]}
    return {
        "cut_revision": current["revision"],
        "image": {"path": image["path"], "sha256": image["sha256"]},
        "source_revision": source["revision"],
        "upstream_revision": head,
        "plate": plate,
        "size": [int(filed[2]), int(filed[3])],
        "manifest": f"{style}/manifest.json",
        "manifest_key": f"birds/{bird['key']}.webp",
        "manifest_entry": entry,
        "changed_before": baseline,
        "manifest_before": json.loads((root / f"{style}/manifest.json").read_text()),
        "args": [
            cutout.ADD_BIRD,
            str(workspace / image["path"]),
            "--style",
            settings["style"],
            "--key",
            bird["key"],
            "--source",
            entry["source"],
            "--url",
            entry["url"],
            "--no-detect",
            "--no-box",
        ],
        "commands": [],
    }


def begin(db: sqlite3.Connection, workspace: Path, bird: dict) -> tuple[int, dict]:
    """Journal the planned import; the caller commits before anything touches the checkout."""
    record = plan(db, workspace, bird)
    now = datetime.now(UTC).isoformat()
    cursor = db.execute(
        """INSERT INTO operations (species_key, kind, state, record_json, created_at, updated_at)
        VALUES (?, 'import', 'started', ?, ?, ?)""",
        (bird["key"], json.dumps(record), now, now),
    )
    return cursor.lastrowid, record


def observe(root: Path, record: dict) -> str:
    """What the checkout shows of an attempt: "untouched", "complete", or what conflicts."""
    if upstream.run(["git", "rev-parse", "HEAD"], root) != record["upstream_revision"]:
        return "upstream HEAD moved since the import began"
    changed = upstream.changed_paths(root)
    baseline = record.get("changed_before", {})
    try:
        if changed == sorted(baseline) and all(
            sources.sha256(root / path) == digest for path, digest in baseline.items()
        ):
            return "untouched"
        for path, digest in baseline.items():
            if path != record["manifest"] and sources.sha256(root / path) != digest:
                return f"previously journaled file changed during import: {path}"
    except OSError as error:
        return f"unreadable previous import: {error}"
    if changed != sorted(set(baseline) | {record["plate"], record["manifest"]}):
        return f"expected a new plate and its manifest entry, found: {', '.join(changed)}"
    before = record.get("manifest_before")
    if before is None:
        before = head_json(root, record["manifest"])
    try:
        after = json.loads((root / record["manifest"]).read_text())
        with Image.open(root / record["plate"]) as plate:
            plate.load()
            size = list(plate.size)
    except (OSError, ValueError) as error:
        return f"unreadable import: {error}"
    if after != before | {record["manifest_key"]: record["manifest_entry"]}:
        return "the manifest differs by more than this bird's entry"
    if size != record["size"]:
        return f"the plate is {size[0]}x{size[1]}, not the reviewed {record['size']}"
    return "complete"


def settle(db: sqlite3.Connection, root: Path, key: str, operation: int, record: dict):
    """Close the journal from what is in the checkout; None when the attempt left no trace."""
    seen = observe(root, record)
    record["outcome"] = seen
    state = {"untouched": "failed", "complete": "complete"}.get(seen, "started")
    if state == "complete":
        record["plate_sha256"] = sources.sha256(root / record["plate"])
        record["manifest_sha256"] = sources.sha256(root / record["manifest"])
    db.execute(
        "UPDATE operations SET state=?, record_json=?, updated_at=? WHERE id=?",
        (state, json.dumps(record), datetime.now(UTC).isoformat(), operation),
    )
    if state == "failed":
        sources.event(db, key, "import-failed", "nothing was written upstream")
        db.commit()
        return None
    if state == "started":
        sources.event(db, key, "import-conflict", seen)
        db.commit()
        raise ValueError(
            f"{seen}; repair the checkout by hand, then rerun import to reconcile it "
            "(add_bird.py is not run again while this attempt is unresolved)"
        )
    db.execute("UPDATE species SET state='imported' WHERE key=?", (key,))
    sources.event(
        db, key, "imported", f"{record['plate']}; provisional until boxed and quality-approved"
    )
    return {
        "species": key,
        "phase": "imported",
        "operation": operation,
        "plate": record["plate"],
        "plate_sha256": record["plate_sha256"],
    }


def run(workspace: Path, identifier: str) -> dict:
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        bird = store.find_species(db, identifier)
        root = store.checkout_for_species(db, bird["key"])
        upstream.validate_checkout(root, workspace)
        if pending := db.execute(PENDING, (bird["key"],)).fetchone():
            record = json.loads(pending["record_json"])
            if result := settle(db, root, bird["key"], pending["id"], record):
                return result
        operation, record = begin(db, workspace, bird)
        db.commit()
        entry = upstream.native(root, workspace, *record["args"])
        record["commands"].append(entry)
        if result := settle(db, root, bird["key"], operation, record):
            return result
        raise ValueError(f"add_bird.py wrote nothing: {entry['stderr'].strip()[-800:]}")


def show(db: sqlite3.Connection, identifier: str) -> dict | None:
    if int(store.config(db)["schema_version"]) < 4:
        return None
    key = store.find_species(db, identifier)["key"]
    row = db.execute(
        "SELECT * FROM operations WHERE species_key=? AND kind IN ('import','replace') AND id>? "
        "ORDER BY id DESC LIMIT 1",
        (key, withdrawn(db, key)),
    ).fetchone()
    return row and dict(row) | {"record": json.loads(row["record_json"])}


def export_batches(
    workspace: Path,
    batch_ids: list[str],
    target: Path | None = None,
    *,
    worktree: bool = False,
    branch: str | None = None,
    base: str = "HEAD",
) -> dict:
    """Export only the named batches' plates, manifest entries, and geometry entries."""
    batches = list(dict.fromkeys(b.strip() for b in batch_ids if b.strip()))
    if not batches:
        raise ValueError("export needs at least one batch id")
    with store.connect(workspace, readonly=True) as db:
        store.require_operations(db)
        root = Path(store.config(db)["upstream_path"])
        species_keys: set[str] = set()
        for bid in batches:
            if not db.execute("SELECT 1 FROM batches WHERE id=?", (bid,)).fetchone():
                raise ValueError(f"unknown batch: {bid}")
            rows = db.execute(
                "SELECT species_key FROM batch_members WHERE batch_id=?", (bid,)
            ).fetchall()
            species_keys.update(row["species_key"] for row in rows)
        dest = (target or (workspace / "work/export" / "-".join(batches))).resolve()
        if worktree and not dest.exists():
            upstream.create_worktree(root, dest, branch=branch, base=base)
        dest.mkdir(parents=True, exist_ok=True)
        base_root = dest if (dest / ".git").exists() else root

        plates: dict[str, tuple[str, str, Path]] = {}
        other_plates: set[str] = set()
        manifests: dict[str, dict] = {}
        geometries: dict[str, dict] = {}
        for row in db.execute(
            "SELECT species_key, kind, record_json FROM operations "
            "WHERE state='complete' AND kind IN ('import', 'replace', 'box') ORDER BY id"
        ):
            made = json.loads(row["record_json"])
            key = row["species_key"]
            if key not in species_keys:
                if row["kind"] in ("import", "replace") and "plate" in made:
                    other_plates.add(made["plate"])
                continue
            if row["kind"] in ("import", "replace"):
                plates[key] = (
                    made["plate"],
                    made["plate_sha256"],
                    store.checkout_for_species(db, key),
                )
                manifests.setdefault(made["manifest"], {})[made["manifest_key"]] = made[
                    "manifest_entry"
                ]
            if row["kind"] in ("box", "replace") and "geometry" in made:
                geometries.setdefault(made["geometry"], {})[made["geometry_key"]] = made[
                    "geometry_entry"
                ]

        copied: list[str] = []
        for key, (plate_rel, digest, src_root) in sorted(plates.items()):
            src = src_root / plate_rel
            if not src.is_file():
                raise ValueError(f"missing plate for {key}: {plate_rel}")
            if sources.sha256(src) != digest:
                raise ValueError(f"plate hash mismatch for {key}: {plate_rel}")
            out = dest / plate_rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, out)
            copied.append(plate_rel)

        # If exporting into a git repo/worktree, ensure plates from excluded batches are not left untracked.
        if (dest / ".git").exists():
            for plate_rel in other_plates - {p for p, _, _ in plates.values()}:
                candidate = dest / plate_rel
                if candidate.is_file() and not upstream.run(
                    ["git", "ls-files", "--", plate_rel], dest
                ):
                    candidate.unlink()

        for rel, updates in sorted(manifests.items()):
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            merged = head_json(base_root, rel) | updates
            out.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
            copied.append(rel)

        for rel, updates in sorted(geometries.items()):
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            merged = head_json(base_root, rel) | updates
            out.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
            copied.append(rel)

        return {
            "batches": batches,
            "target": str(dest),
            "exported": sorted(plates),
            "skipped": sorted(species_keys - plates.keys()),
            "files": sorted(copied),
        }
