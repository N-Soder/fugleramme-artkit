"""The crop a person accepted on the scan: agents propose one, only a person accepts it.

Both are rows in the operations journal (`crop-propose`, `crop-accept`) and are only added.
The latest acceptance counts while the source, its approval and the scan are the ones it was
made on. Boxes are in the scan's pixels, or in the upright copy's when the scan is turned, and
the seed is also kept in working-crop pixels, as a plate.py spec holds both.
"""

import json
import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from . import fetch, sources, store, upstream

WORK = 2400  # plate.py's longest working-crop side (CUTTING.md)
SMALLEST = 20  # scan px: less is a stray click, not a box
PAPER_MIN = 232  # where a spec starts when nothing says otherwise
PHASES = ("downloaded", "cut", "needs-review", "imported", "boxed", "approved")
ASK = "accept the crop on the Crop step of fugart ui"


def scale(box: list) -> float:
    return min(1.0, WORK / max(box[2] - box[0], box[3] - box[1]))


def to_crop(box: list, point: list) -> list[int]:
    """A point of the scan in the working-crop pixels of `box`."""
    return [round((point[i] - box[i]) * scale(box)) for i in (0, 1)]


def to_scan(box: list, seed: list) -> list[float]:
    return [round(box[i] + seed[i] / scale(box), 1) for i in (0, 1)]


def numbers(values, count: int) -> bool:
    return (
        isinstance(values, list)
        and len(values) == count
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)
        and all(abs(v) < 1e6 for v in values)
    )


def scan_of(db: sqlite3.Connection, key: str) -> tuple[dict, dict]:
    """The approved source and its downloaded scan's record."""
    source = sources.current(db, key)
    if (
        not source
        or not source["approval"]
        or source["approval"]["fingerprint"] != source["fingerprint"]
    ):
        raise ValueError("a crop needs human source approval of the current revision")
    row = db.execute(
        "SELECT record_json FROM downloads WHERE source_id=?", (source["id"],)
    ).fetchone()
    if not row:
        raise ValueError("a crop needs the downloaded scan of the approved source")
    return source, json.loads(row[0])


def verified_scan(db: sqlite3.Connection, workspace: Path, key: str) -> tuple[dict, dict]:
    source, scan = scan_of(db, key)
    path = fetch.scan_path(workspace, scan["path"])
    if not path.is_file() or sources.sha256(path) != scan["sha256"]:
        raise ValueError("original scan checksum mismatch")
    return source, scan


def latest(db: sqlite3.Connection, key: str, kind: str) -> dict | None:
    if int(store.config(db)["schema_version"]) < 4:
        return None
    row = db.execute(
        "SELECT * FROM operations WHERE species_key=? AND kind=? AND state='complete' "
        "ORDER BY id DESC LIMIT 1",
        (key, kind),
    ).fetchone()
    return row and {"id": row["id"], "at": row["created_at"]} | json.loads(row["record_json"])


def stale(db: sqlite3.Connection, key: str, record: dict) -> str | None:
    """Why a proposal or acceptance no longer speaks for this bird, by the records alone."""
    try:
        source, scan = scan_of(db, key)
    except ValueError as error:
        return str(error)
    if record["source_fingerprint"] != source["fingerprint"]:
        return "the source changed since"
    if record["scan_sha256"] != scan["sha256"]:
        return "the scan changed since"
    return None


def accepted(db: sqlite3.Connection, key: str) -> dict | None:
    """The acceptance in force. Callers about to cut also check the scan's bytes."""
    record = latest(db, key, "crop-accept")
    return record if record and not stale(db, key, record) else None


def size(scan: dict, turn: int) -> tuple[int, int]:
    """The scan's size once turned upright."""
    return (scan["height"], scan["width"]) if turn in (90, 270) else (scan["width"], scan["height"])


def checked(scan: dict, box, turn) -> list[int]:
    from .cutout import TURNS

    if turn != 0 and turn not in TURNS:
        raise ValueError("a crop's rotate is 0, 90, 180 or 270 (degrees clockwise)")
    if not numbers(box, 4):
        raise ValueError("a crop box is four numbers in scan pixels: left, top, right, bottom")
    box = [round(v) for v in box]
    width, height = size(scan, turn)
    if not (0 <= box[0] and box[2] <= width and 0 <= box[1] and box[3] <= height):
        raise ValueError(f"the crop box runs off the scan ({width} x {height})")
    if box[2] - box[0] < SMALLEST or box[3] - box[1] < SMALLEST:
        raise ValueError("that crop box is too small")
    return box


def inside(box: list, point) -> bool:
    return numbers(point, 2) and box[0] <= point[0] < box[2] and box[1] <= point[1] < box[3]


def ready(db: sqlite3.Connection, identifier: str) -> dict:
    store.require_operations(db)
    bird = store.find_species(db, identifier)
    store.require_shared_reconciled(db, bird["key"])
    if not bird["active"] or bird["blocked_reason"] or bird["state"] not in PHASES:
        raise ValueError("a crop needs an active, unblocked bird with a downloaded scan and no PR")
    return bird


def add(db: sqlite3.Connection, key: str, kind: str, record: dict) -> dict:
    now = datetime.now(UTC).isoformat()
    made = db.execute(
        "INSERT INTO operations (species_key,kind,state,record_json,created_at,updated_at) "
        "VALUES (?,?,'complete',?,?,?)",
        (key, kind, json.dumps(record), now, now),
    ).lastrowid
    return {"id": made, "at": now, "species": key} | record


def record_of(source: dict, scan: dict, box: list, point: list, turn: int) -> dict:
    return {
        "source_revision": source["revision"],
        "source_fingerprint": source["fingerprint"],
        "scan_sha256": scan["sha256"],
        "scan_size": list(size(scan, turn)),
        "rotate": turn,
        "box": box,
        "seed": to_crop(box, point),
        "seed_scan": [float(v) for v in point],
    }


def propose(
    workspace: Path, identifier: str, box: list, seed: list, turn: int, notes: str, by: str
) -> dict:
    """An agent's crop, `seed` in working-crop pixels. It accepts nothing."""
    if not notes.strip() or not by.strip():
        raise ValueError("a proposed crop needs notes and who it is from")
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        bird = ready(db, identifier)
        source, scan = verified_scan(db, workspace, bird["key"])
        box = checked(scan, box, turn)
        if not numbers(seed, 2) or not inside(box, point := to_scan(box, seed)):
            raise ValueError("the seed is outside the crop; it is in working-crop pixels")
        record = record_of(source, scan, box, point, turn)
        record |= {"seed": [round(v) for v in seed], "notes": notes.strip(), "by": by.strip()}
        made = add(db, bird["key"], "crop-propose", record)
        sources.event(db, bird["key"], "crop-proposed", f"Operation {made['id']}; not accepted")
        return made


def accept(workspace: Path, identifier: str, seen: dict, reviewer: str) -> dict:
    """A person's decision on the crop the page showed them, and on nothing else: `seen` names
    the scan, the proposal and the acceptance that were on screen. Only fugart ui calls this."""
    if not reviewer.strip():
        raise ValueError("enter your name (Reviewer, top right) before accepting a crop")
    with store.mutation_lock(workspace), store.connect(workspace) as db:
        bird = ready(db, identifier)
        source, scan = verified_scan(db, workspace, bird["key"])
        proposal = latest(db, bird["key"], "crop-propose")
        if proposal and stale(db, bird["key"], proposal):
            proposal = None
        if seen.get("source_fingerprint") != source["fingerprint"] or (
            seen.get("scan_sha256") != scan["sha256"]
        ):
            raise ValueError("the source or scan changed since this page opened; reload it")
        if seen.get("proposal") != (proposal["id"] if proposal else None):
            raise ValueError("the agent's proposal changed since this page opened; reload it")
        turn = seen.get("rotate", 0)
        box = checked(scan, seen.get("box"), turn)
        point = seen.get("seed")
        if not inside(box, point):
            raise ValueError("the seed is outside the crop; drag it onto the drawing")
        record = record_of(source, scan, box, point, turn)
        record |= {
            "reviewer": reviewer.strip(),
            "proposal": proposal["id"] if proposal else None,
            "moved": not proposal or (box, turn) != (proposal["box"], proposal["rotate"]),
        }
        if proposal and not record["moved"] and record["seed_scan"] == proposal["seed_scan"]:
            record["seed"] = proposal["seed"]  # not even rounding may move it
        made = add(db, bird["key"], "crop-accept", record)
        sources.event(
            db,
            bird["key"],
            "crop-accepted",
            f"Operation {made['id']}; {reviewer.strip()}; box {box}, rotate {turn}",
        )
        return made


def same_crop(spec: dict, record: dict) -> bool:
    box = spec.get("box")
    return (
        numbers(box, 4)
        and list(box) == record["box"]
        and (spec.get("rotate") or 0) == record["rotate"]
    )


def spec_of_cut(db: sqlite3.Connection, workspace: Path, key: str) -> tuple[Path, dict] | None:
    """The current cut's folder and the spec its crop was made with ({} if none is kept)."""
    from . import revisions

    row = db.execute(
        "SELECT revision, source_id FROM artifacts WHERE species_key=? "
        "ORDER BY revision DESC LIMIT 1",
        (key,),
    ).fetchone()
    source = sources.current(db, key)
    if not row or not source or row["source_id"] != source["id"]:
        return None
    folder = workspace / f"work/cuts/{key}/r{row['revision']:03d}"
    path = folder / "spec.json"
    if not path.is_file():
        path = revisions.crop_spec(folder, scan_of(db, key)[1])
    return folder, json.loads(path.read_text()) if path else {}


def mismatch(db: sqlite3.Connection, workspace: Path, key: str) -> str | None:
    """Why the current cut is not of the accepted crop. A cut made before any crop was accepted,
    and a manual export, which has no crop, are not held to one."""
    record = accepted(db, key)
    if not record:
        return None
    made = spec_of_cut(db, workspace, key)
    if not made or not (made[0] / "crop.png").is_file() or same_crop(made[1], record):
        return None
    return f"the current cut was made from another crop than the one {record['reviewer']} accepted; recut it"


def require(db: sqlite3.Connection, workspace: Path, key: str, spec: dict) -> None:
    """Refuse to cut `spec` unless a person accepted its crop. A bird cut before any crop was
    accepted may be recut from the crop it already has."""
    record = accepted(db, key)
    if record:
        if not same_crop(spec, record):
            raise ValueError(
                f"spec box {spec.get('box')} rotate {spec.get('rotate') or 0} is not the accepted "
                f"crop {record['box']} rotate {record['rotate']}; use the accepted crop, or {ASK}"
            )
        return
    made = spec_of_cut(db, workspace, key)
    if made and made[1] and numbers(spec.get("box"), 4):
        was = {"box": made[1].get("box"), "rotate": made[1].get("rotate") or 0}
        if same_crop(spec, was):
            return
    past = latest(db, key, "crop-accept")
    why = past and stale(db, key, past)
    raise ValueError(
        f"the accepted crop is stale ({why}); {ASK}" if why else f"no accepted crop; {ASK}"
    )


def spec(db: sqlite3.Connection, workspace: Path, key: str, base: dict | None = None) -> dict:
    """A plate.py spec of the accepted crop, keeping whatever else `base` holds."""
    record = accepted(db, key)
    if not record:
        raise ValueError(f"no accepted crop in force; {ASK}")
    _, scan = verified_scan(db, workspace, key)
    made = {"paper_min": PAPER_MIN} | (base or {})
    made.pop("rotate", None)
    made |= {
        "scan": str(fetch.scan_path(workspace, scan["path"])),
        "box": record["box"],
        "seed": record["seed"],
    }
    return made | ({"rotate": record["rotate"]} if record["rotate"] else {})


def start(workspace: Path, identifier: str, folder: Path) -> dict:
    """Start a candidate from the accepted crop: its spec, native crop.png and first seed."""
    from . import cutout, revisions

    with store.mutation_lock(workspace), store.connect(workspace, readonly=True) as db:
        bird = ready(db, identifier)
        root = Path(store.config(db)["upstream_path"])
        if any(
            folder.is_relative_to(place.resolve())
            for place in (root, workspace / "work/cuts", workspace / "work/scans")
        ):
            raise ValueError("a candidate folder is not in the checkout, work/cuts or work/scans")
        path, params = folder / "spec.json", folder / "params.json"
        old = json.loads(path.read_text()) if path.is_file() else {}
        if not isinstance(old, dict):
            raise ValueError(f"{path} is not a spec")  # noqa: TRY004
        made = spec(db, workspace, bird["key"], old)
        upstream.validate_checkout(root, workspace)
        before = upstream.status(root)
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary).resolve()
            cutout.stage_spec(made, json.dumps(made).encode(), Path(made["scan"]), stage)
            ran = revisions.native_crop(root, workspace, stage / "spec.json")
            if ran["returncode"] or not (stage / "crop.png").is_file():
                raise ValueError(f"native crop failed: {ran['stderr'].strip()[-800:]}")
            if upstream.status(root) != before:
                raise ValueError("plate.py changed the upstream checkout; inspect it")
            crop = folder / "crop.png"
            if crop.is_file() and not revisions.same_pixels(crop, stage / "crop.png"):
                raise ValueError(f"{folder} holds another crop; start a new candidate folder")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(stage / "crop.png", crop)
        path.write_text(json.dumps(made, indent=1) + "\n")
        if not params.exists():
            params.write_text(json.dumps({"seeds": [made["seed"]]}, indent=1) + "\n")
        return {"species": bird["key"], "folder": str(folder), "spec": made}


def show(db: sqlite3.Connection, workspace: Path, identifier: str) -> dict:
    """The proposal and acceptance, and whether each still speaks for this bird."""
    key = store.find_species(db, identifier)["key"]
    out = {"species": key, "proposal": None, "accepted": None, "scan": None, "cut": None}
    try:
        source, scan = scan_of(db, key)
    except ValueError:
        source = scan = None
    if scan:
        path = fetch.scan_path(workspace, scan["path"])
        out["scan"] = {name: scan[name] for name in ("sha256", "width", "height")} | {
            "intact": path.is_file() and sources.sha256(path) == scan["sha256"],
            "source_fingerprint": source["fingerprint"],
        }
    for name, kind in (("proposal", "crop-propose"), ("accepted", "crop-accept")):
        if record := latest(db, key, kind):
            why = stale(db, key, record)
            if not why and not out["scan"]["intact"]:
                why = "the scan file changed since"
            out[name] = record | {"stale": why}
    why = None
    try:
        if int(store.config(db)["schema_version"]) >= 3:
            made = spec_of_cut(db, workspace, key)
            why = mismatch(db, workspace, key)
            if made and numbers(made[1].get("box"), 4):
                out["cut"] = {"box": made[1]["box"], "rotate": made[1].get("rotate") or 0}
    except (OSError, ValueError) as error:
        why = f"the current cut cannot be read: {error}"
    proposal, taken = out["proposal"], out["accepted"]
    return out | {
        "valid": bool(taken and not taken["stale"]),
        # A proposal nobody has answered is a question; it does not undo the acceptance.
        "open": bool(
            proposal
            and not proposal["stale"]
            and not (taken and not taken["stale"] and taken["id"] > proposal["id"])
        ),
        "mismatch": why,
    }
