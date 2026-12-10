"""Native final review evidence and explicit, fingerprint-bound human approvals."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from . import boxing, crops, cutout, fetch, imports, sources, store, upstream


def fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Reading:
    """What one read-only answer has seen, so a page with many birds reads the checkout once.

    Made for a single request on a single connection and dropped with it; nothing is kept
    between requests or shared between threads. It starts over when the database changes
    under it. Gates (`build`, `approve`) take no reading and check everything themselves.
    """

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.seen = None
        self.checkout: tuple[str | None, ValueError | None] | None = None
        self.shown: dict[str, dict | None] = {}

    def refresh(self) -> None:
        # data_version moves when another connection commits, total_changes on our own writes.
        now = self.db.execute("PRAGMA data_version").fetchone()[0], self.db.total_changes
        if now != self.seen:
            self.seen, self.checkout, self.shown = now, None, {}

    def revision(self, root: Path) -> str:
        """HEAD of a checkout whose changes are all accounted for, or why they are not."""
        self.refresh()
        if self.checkout is None:
            try:
                self.checkout = accounted_revision(self.db, root), None
            except ValueError as error:
                self.checkout = None, error
        revision, error = self.checkout
        if error:
            raise ValueError(str(error)) from error
        return revision

    def show(self, workspace: Path, key: str) -> dict | None:
        self.refresh()
        # If the database changes meanwhile, refresh has replaced this dict: the answer is
        # returned once and not kept.
        shown = self.shown
        if key not in shown:
            shown[key] = show(self.db, workspace, key, self)
        return shown[key]


# A perch is drawn alone on an empty page, as the frame draws it, on a fixed day so the
# preview does not mirror on alternate days (draw_perch flips a perch every other lap).
PERCH_PAGE = (
    "import sys; from pathlib import Path; "
    "from fugleramme.config import DEFAULT_PANEL_SIZE, PANEL_SIZES; "
    "from fugleramme.render.dither import dither; "
    "from fugleramme.render.page import blank, draw_perch; "
    "out, plate = Path(sys.argv[1]), Path(sys.argv[2]); out.mkdir(parents=True); "
    "size = PANEL_SIZES[DEFAULT_PANEL_SIZE]; "
    "web = blank(size, True); draw_perch(web, [plate], 0, True); web.save(out / 'web.png'); "
    "panel = blank(size, False); draw_perch(panel, [plate], 0, False); "
    "dither(panel).save(out / 'panel.png')"
)


def accounted_revision(db: sqlite3.Connection, root: Path) -> str:
    head = upstream.run(["git", "rev-parse", "HEAD"], root)
    imports.accounted_changes(db, root, head)
    return head


def snapshot(
    db: sqlite3.Connection, workspace: Path, bird: dict, reading: Reading | None = None
) -> dict:
    root = Path(store.config(db)["upstream_path"])
    perch = bird.get("kind") == "perch"
    imported = imports.show(db, bird["key"])
    # A perch has no box: the page draws it alone, sized to the page (#22).
    boxed = None if perch else boxing.show(db, bird["key"])
    source = sources.current(db, bird["key"])
    cut = cutout.show(db, workspace, bird["key"])["current"]
    if not imported or imported["state"] != "complete":
        raise ValueError("review requires a completed import journal")
    if not perch and (not boxed or boxed["state"] != "complete"):
        raise ValueError("review requires completed import and box journals")
    if not source or not source["approval"] or not cut or not cut["intact"] or cut["superseded"]:
        raise ValueError("review requires intact approved source and cut")
    sources.verify_identity(bird, source)
    sources.verify_evidence(workspace, source)
    downloaded = db.execute(
        "SELECT record_json FROM downloads WHERE source_id=?", (source["id"],)
    ).fetchone()
    if not downloaded:
        raise ValueError("review requires original scan evidence")
    scan = json.loads(downloaded[0])
    if sources.sha256(fetch.scan_path(workspace, scan["path"])) != scan["sha256"]:
        raise ValueError("original scan checksum mismatch")
    made, box = imported["record"], boxed["record"] if boxed else None
    if (
        cut["revision"] != made["cut_revision"]
        or source["revision"] != made["source_revision"]
        or source["approval"]["fingerprint"] != source["fingerprint"]
        or (
            box
            and (
                box.get("import_operation") != imported["id"]
                or box.get("cut_revision") != cut["revision"]
                or box.get("plate_sha256") != made["plate_sha256"]
            )
        )
    ):
        raise ValueError("import source or cut changed")
    entry = json.loads((root / made["manifest"]).read_text()).get(made["manifest_key"])
    geometry = (
        json.loads((root / box["geometry"]).read_text()).get(box["geometry_key"]) if box else None
    )
    plate_sha = sources.sha256(root / made["plate"])
    if (
        plate_sha != made["plate_sha256"]
        or entry != made["manifest_entry"]
        or (box and geometry != box["geometry_entry"])
    ):
        raise ValueError("imported artwork or saved box changed")
    # This also rejects unrelated unjournaled edits before generating new evidence.
    revision = reading.revision(root) if reading else accounted_revision(db, root)
    # Only where the journal has it: adding it to older boxes would make their reviews stale.
    drawn_by = {"box_origin": box["box_origin"]} if box and "box_origin" in box else {}
    if perch:
        return {
            "upstream_revision": revision,
            "source_fingerprint": source["fingerprint"],
            "source_approval": source["approval"],
            "cut_revision": cut["revision"],
            "import_operation": imported["id"],
            "plate": made["plate"],
            "plate_sha256": plate_sha,
            "manifest_entry": entry,
        }
    return {
        "upstream_revision": revision,
        "source_fingerprint": source["fingerprint"],
        "source_approval": source["approval"],
        "cut_revision": cut["revision"],
        "import_operation": imported["id"],
        "box_operation": boxed["id"],
        "plate": made["plate"],
        "plate_sha256": plate_sha,
        "manifest_entry": entry,
        "geometry_entry": geometry,
        "box_method": box.get("box_method", "human editor"),
        **drawn_by,
    }


def valid(
    db: sqlite3.Connection,
    workspace: Path,
    bird: dict,
    record: dict,
    reading: Reading | None = None,
) -> bool:
    try:
        return (
            bird["active"]
            and not bird["blocked_reason"]
            and not crops.mismatch(db, workspace, bird["key"])
            and snapshot(db, workspace, bird, reading) == record["inputs"]
            and all(
                sources.sha256(workspace / path) == digest
                for path, digest in record["files"].items()
            )
        )
    except (OSError, ValueError, TypeError, KeyError):
        return False


def latest(db: sqlite3.Connection, key: str):
    if int(store.config(db)["schema_version"]) < 4:
        return None
    # Reviews of a withdrawn import are history, not this bird's review.
    row = db.execute(
        "SELECT * FROM operations WHERE species_key=? AND kind='review-build' AND id>? "
        "ORDER BY id DESC LIMIT 1",
        (key, imports.withdrawn(db, key)),
    ).fetchone()
    return row and dict(row) | {"record": json.loads(row["record_json"])}


def show(db: sqlite3.Connection, workspace: Path, identifier: str, reading: Reading | None = None):
    bird = store.find_species(db, identifier)
    row = latest(db, bird["key"])
    if not row:
        return None
    approval = db.execute(
        "SELECT record_json FROM operations WHERE species_key=? AND kind='quality-review' "
        "AND state='complete' AND id>? ORDER BY id DESC LIMIT 1",
        (bird["key"], imports.withdrawn(db, bird["key"])),
    ).fetchone()
    approval = json.loads(approval[0]) if approval else None
    intact = row["state"] == "complete" and valid(db, workspace, bird, row["record"], reading)
    return row | {
        "valid": bool(intact),
        "approval": approval,
        "approved": bool(
            intact
            and approval
            and approval["review"] == row["id"]
            and approval["fingerprint"] == fingerprint(row["record"])
        ),
    }


def effective(db: sqlite3.Connection, bird: dict, reading: Reading) -> dict:
    """An old approval remains audit history, but cannot present as current approval."""
    if bird["state"] == "approved":
        database = db.execute("PRAGMA database_list").fetchone()[2]
        current = reading.show(Path(database).parent.parent, bird["key"])
        if not current or not current["approved"]:
            return bird | {"state": "imported" if bird.get("kind") == "perch" else "boxed"}
    return bird


def build(workspace: Path, identifier: str) -> dict:
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        bird = store.find_species(db, identifier)
        perch = bird.get("kind") == "perch"
        ready = ("imported", "approved") if perch else ("boxed", "approved")
        if not bird["active"] or bird["blocked_reason"] or bird["state"] not in ready:
            raise ValueError(
                "review requires an active unblocked imported perch"
                if perch
                else "review requires an active unblocked boxed bird"
            )
        if why := crops.mismatch(db, workspace, bird["key"]):
            raise ValueError(why)
        before = snapshot(db, workspace, bird)
        root = Path(store.config(db)["upstream_path"])
        cut = workspace / f"work/cuts/{bird['key']}/r{before['cut_revision']:03d}"
        if not (cut / "crop.png").is_file() or not (cut / "cut.png").is_file():
            raise ValueError(
                "native review requires matching crop.png and cut.png; manual cuts need comparison evidence"
            )
        now = datetime.now(UTC).isoformat()
        operation = db.execute(
            "INSERT INTO operations (species_key, kind, state, record_json, created_at, updated_at) VALUES (?, 'review-build', 'started', '{}', ?, ?)",
            (bird["key"], now, now),
        ).lastrowid
        folder = workspace / f"work/review/{bird['key']}/review-{operation:04d}"
        record = {
            "inputs": before,
            "folder": str(folder.relative_to(workspace)),
            "commands": [],
            "files": {},
        }
        db.execute(
            "UPDATE operations SET record_json=? WHERE id=?", (json.dumps(record), operation)
        )
        db.commit()
        try:
            folder.mkdir(parents=True, exist_ok=False)
            (folder / "plates.json").write_text(
                json.dumps(
                    [
                        {
                            "id": bird["key"],
                            "name": bird["common_name"],
                            "pr": "",
                            "plate": str(root / before["plate"]),
                            "scan": str(cut / "crop.png"),
                            "cut": str(cut / "cut.png"),
                        }
                    ],
                    indent=2,
                )
            )
            preview = (
                ("-c", [PERCH_PAGE, str(folder / "preview"), before["plate"]])
                if perch
                else ("tools/preview_plates.py", [str(folder / "preview"), before["plate"]])
            )
            for script, args in [("tools/platereview/build.py", [str(folder)]), preview]:
                result = upstream.native(root, workspace, script, *args)
                record["commands"].append(result)
                if result["returncode"]:
                    raise ValueError(f"native review failed: {result.get('stderr', '')}")
            for required in ("birds.js", "index.html", "preview/web.png", "preview/panel.png"):
                if not (folder / required).is_file():
                    raise ValueError(f"native review missing {required}")
            record["files"] = {
                str(p.relative_to(workspace)): sources.sha256(p)
                for p in sorted(folder.rglob("*"))
                if p.is_file()
            }
            if snapshot(db, workspace, bird) != before:
                raise ValueError("review inputs changed during build")
        except Exception as error:
            record["error"] = str(error)
            db.execute(
                "UPDATE operations SET state='failed', record_json=?, updated_at=? WHERE id=?",
                (json.dumps(record), datetime.now(UTC).isoformat(), operation),
            )
            db.commit()
            raise
        db.execute(
            "UPDATE operations SET state='complete', record_json=?, updated_at=? WHERE id=?",
            (json.dumps(record), datetime.now(UTC).isoformat(), operation),
        )
        sources.event(
            db, bird["key"], "review-built", f"Operation {operation}; no quality approval"
        )
        return {"id": operation, "state": "complete", "record": record}


def approve(workspace: Path, identifier: str, operation: int, reviewer: str, notes: str):
    if not reviewer.strip() or not notes.strip():
        raise ValueError("reviewer and notes must be nonempty")
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        store.require_operations(db)
        bird = store.find_species(db, identifier)
        row = latest(db, bird["key"])
        if not row or row["id"] != operation or row["state"] != "complete":
            raise ValueError("approval must name the latest complete review operation")
        if why := crops.mismatch(db, workspace, bird["key"]):
            raise ValueError(why)
        if not valid(db, workspace, bird, row["record"]):
            raise ValueError("stale review evidence; rebuild and review again")
        record = {
            "review": operation,
            "fingerprint": fingerprint(row["record"]),
            "reviewer": reviewer.strip(),
            "notes": notes.strip(),
        }
        now = datetime.now(UTC).isoformat()
        db.execute(
            "INSERT INTO operations (species_key, kind, state, record_json, created_at, updated_at) VALUES (?, 'quality-review', 'complete', ?, ?, ?)",
            (bird["key"], json.dumps(record), now, now),
        )
        db.execute("UPDATE species SET state='approved' WHERE key=?", (bird["key"],))
        sources.event(db, bird["key"], "quality-approved", json.dumps(record))
        return {"species": bird["key"], "phase": "approved", **record}
