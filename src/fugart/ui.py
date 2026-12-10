"""fugart ui: a local page that walks each bird through its gates and records your decisions.

Every action calls the same function as the CLI command it stands for, so the UI adds no
second path round the checks. Approvals made here are human decisions, recorded under the
reviewer name typed in the page. "Needs work" notes go to `work/feedback.jsonl`, which
`fugart feedback` lists for whoever (or whichever agent) picks the work up.
One-line agent notes on a cut go the other way, through `work/notes.jsonl` (`fugart note`).

The server binds to 127.0.0.1 only, refuses other Host headers (DNS rebinding), and every
POST must carry the per-launch token embedded in the page.
"""

import hashlib
import json
import math
import mimetypes
import re
import secrets
import threading
import unicodedata
import webbrowser
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image

from . import boxing, crops, cutout, fetch, imports, review, sources, store, upstream

PAGE = Path(__file__).with_name("ui.html")
ICON = Path(__file__).with_name("icon.png")
# Gates in order; each phase says which gate the bird is waiting at.
GATES = ("source", "scan", "crop", "cut", "upstream", "box", "final", "pr")
WAITING = {
    "missing": "source",
    "researching": "source",
    "sourced": "scan",
    "downloaded": "cut",
    "cut": "cut",
    "needs-review": "upstream",
    "imported": "box",
    "boxed": "final",
    "approved": "pr",
    "ready-pr": "pr",
    "submitted": "pr",
    "merged": "done",
}
SHOWN = (
    "crop.png",
    "cut.png",
    "final.png",
    "preview.png",
    "debug-mask.png",
    "lost.jpg",
    "erased.jpg",
    "outline.jpg",
    "qa.json",
    "tone.json",
    "disclosure.md",
)
# The native review's layers, written by upstream's platereview/build.py. All four are the
# same size and line up pixel for pixel, so the page can wipe and sample between them.
REVIEW_LAYERS = ("cut.png", "plate.png", "scan.png", "flags.jpg")
THUMB = (400, 900, 1600, 2400)
# An agent note is one line on the page.
NOTE_LIMIT = 120
# What an approval click attests, recorded as its notes when the reviewer leaves them blank.
# The CLI still asks for --notes; only the page fills these in.
APPROVAL_NOTES = {
    "source": "Approved in fugart ui: reviewed plate, species and licence evidence",
    "perch-source": "Approved in fugart ui: reviewed plate, plant, region and licence evidence",
    "review": "Approved in fugart ui: reviewed comparison and web/panel previews",
}


# --- append-only logs in work/ ---------------------------------------------------------------


def read_entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open() as lines:
        return [json.loads(line) for line in lines if line.strip()]


def append_entry(path: Path, entry: dict) -> dict:
    """Add one line. The caller holds the mutation lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"id": secrets.token_hex(4), "at": datetime.now(UTC).isoformat()} | entry
    with path.open("a") as out:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


# --- feedback queue -------------------------------------------------------------------------


def feedback_path(workspace: Path) -> Path:
    return workspace / "work/feedback.jsonl"


# A point as the final step's viewer prints it under the plate: "x, y" in whole pixels. A
# number that is part of a decimal or of a longer list (a bird box, say) is not one.
POINT = re.compile(r"(?<![\d.])(?<!,)(?<!,\s)(\d{1,5})\s*,\s*(\d{1,5})(?![\d.])(?!\s*,\s*\d)")


def review_frame(workspace: Path, key: str, built: dict) -> dict | None:
    """Where a built review's layers sit over the crop of the cut it was built from.

    Measured from the files, with none of upstream's constants: the review's `cut.png` layer
    is the shipped plate on the review canvas, so its alpha bounds are where the plate lies,
    and the plate is the cut revision's `cut.png` trimmed to its own alpha bounds and scaled.
    None when the layers are not there or do not have that shape.
    """
    record = built["record"]
    revision = record["inputs"]["cut_revision"]
    layer = workspace / record["folder"] / "img" / key / "cut.png"
    cut = workspace / f"work/cuts/{key}/r{revision:03d}/cut.png"
    if not layer.is_file() or not cut.is_file():
        return None
    with Image.open(layer) as shown:
        canvas, plate = shown.size, shown.convert("RGBA").getchannel("A").getbbox()
    with Image.open(cut) as made:
        trim = made.convert("RGBA").getchannel("A").getbbox()
    if not plate or not trim:
        return None
    margin = plate[0]
    # upstream's build.py puts the plate one margin in from every side of the canvas
    if plate[1] != margin or canvas != (plate[2] + margin, plate[3] + margin):
        return None
    return {
        "review": built["id"],
        "cut_revision": revision,
        "canvas": list(canvas),
        "plate": list(plate),
        "trim": list(trim),
    }


def to_crop(frame: dict, x: int, y: int) -> list[int] | None:
    """A viewer pixel as a pixel of the cut revision's crop.png, or None off the plate.

    The same arithmetic as upstream's build.py, which resizes the crop's region
    (trim grown by margin / scale on every side) onto the whole canvas.
    """
    (left, top, right, bottom), (x0, y0, x1, y1) = frame["plate"], frame["trim"]
    if not (left <= x < right and top <= y < bottom):
        return None  # the viewer prints a point only on the plate
    width, height = frame["canvas"]
    grown = left * (x1 - x0) / (right - left)  # the canvas margin in crop px
    # the centre of the viewer pixel, as Pillow's resize places it
    return [
        math.floor(x0 - grown + (x + 0.5) * (x1 - x0 + 2 * grown) / width),
        math.floor(y0 - grown + (y + 0.5) * (y1 - y0 + 2 * grown) / height),
    ]


def mapped_points(workspace: Path, db, key: str, notes: str) -> dict:
    """Viewer points in a note on the final step, read against the review then on the page.

    Worked out once, when the note is left, and kept with it: the numbers belong to that
    review build and that cut revision's crop, and a later recut or recrop moves both.
    Nothing is added when the note has no point on the plate or the review cannot be read.
    """
    points = [(int(x), int(y)) for x, y in POINT.findall(notes)]
    built = review.latest(db, key) if points else None
    if not built or built["state"] != "complete":
        return {}
    try:
        frame = review_frame(workspace, key, built)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    mapped = [
        {"ui": [x, y], "crop": crop}
        for x, y in dict.fromkeys(points)
        if frame and (crop := to_crop(frame, x, y))
    ]
    if not mapped:
        return {}
    return {
        "review": frame["review"],
        "cut_revision": frame["cut_revision"],
        "mapped_coords": mapped,
    }


def feedback(workspace: Path, key: str | None = None, *, open_only: bool = False) -> list[dict]:
    """Notes in the order they were left, each with its resolution if it has one."""
    notes, resolved = {}, {}
    for entry in read_entries(feedback_path(workspace)):
        if entry.get("resolves"):
            resolved[entry["resolves"]] = entry
        else:
            notes[entry["id"]] = entry
    out = []
    for entry in notes.values():
        entry = entry | {"resolution": resolved.get(entry["id"])}
        if key and entry["species"] != key:
            continue
        if open_only and entry["resolution"]:
            continue
        out.append(entry)
    return out


def append_feedback(workspace: Path, entry: dict) -> dict:
    with store.mutation_lock(workspace):
        return append_entry(feedback_path(workspace), entry)


def leave_feedback(workspace: Path, key: str, gate: str, notes: str, by: str) -> dict:
    if gate not in GATES or not notes.strip() or not by.strip():
        raise ValueError("feedback needs a gate, notes and a name")
    with store.connect(workspace, readonly=True) as db:
        key = store.find_species(db, key)["key"]
        # only the final step's viewer prints points
        points = mapped_points(workspace, db, key, notes) if gate == "final" else {}
    return append_feedback(
        workspace,
        {"species": key, "gate": gate, "notes": notes.strip(), "by": by.strip()} | points,
    )


def resolve_feedback(workspace: Path, note: str, notes: str, by: str) -> dict:
    if not notes.strip() or not by.strip():
        raise ValueError("a resolution needs notes and a name")
    if note not in {entry["id"] for entry in feedback(workspace, open_only=True)}:
        raise ValueError(f"no open feedback {note}")
    return append_feedback(workspace, {"resolves": note, "notes": notes.strip(), "by": by})


# --- agent notes ----------------------------------------------------------------------------


def notes_path(workspace: Path) -> Path:
    return workspace / "work/notes.jsonl"


def current_cut(db, workspace: Path, key: str) -> dict | None:
    """The latest cut revision. One from an earlier source revision is history, not this
    bird's cut."""
    cuts = cutout.show(db, workspace, key)
    current = cuts and cuts["current"]
    return current if current and not current["superseded"] else None


def note_on(workspace: Path, key: str, revision: int) -> dict | None:
    """The note last left on exactly this cut revision, unless it was cleared since."""
    note = None
    for entry in read_entries(notes_path(workspace)):
        if (entry["species"], entry["cut_revision"]) == (key, revision):
            note = None if entry.get("cleared") else entry
    return note


def show_note(workspace: Path, identifier: str) -> dict | None:
    with store.connect(workspace, readonly=True) as db:
        key = store.find_species(db, identifier)["key"]
        cut = current_cut(db, workspace, key)
    return note_on(workspace, key, cut["revision"]) if cut else None


def one_line(value: str, what: str) -> str:
    if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value):
        raise ValueError(f"{what} must be one line, without control characters")
    value = value.strip()
    if not value:
        raise ValueError(f"{what} is empty")
    if len(value) > NOTE_LIMIT:
        raise ValueError(f"{what} is {len(value)} characters; the limit is {NOTE_LIMIT}")
    return value


def leave_note(workspace: Path, identifier: str, text: str | None, by: str = "agent") -> dict:
    """Set the note on the bird's current cut, or clear it when `text` is None. It is only a
    line in work/notes.jsonl: the state database is read, never written."""
    by = one_line(by, "the name")
    if text is not None:
        text = one_line(text, "the note")
    with store.mutation_lock(workspace):
        with store.connect(workspace, readonly=True) as db:
            key = store.find_species(db, identifier)["key"]
            cut = current_cut(db, workspace, key)
        if not cut:
            raise ValueError(f"{key} has no current cut to note")
        entry = {"species": key, "cut_revision": cut["revision"], "by": by}
        if text is not None:
            entry["text"] = text
        elif note_on(workspace, key, cut["revision"]):
            entry["cleared"] = True
        else:
            raise ValueError(f"{key} has no note on its current cut to clear")
        return append_entry(notes_path(workspace), entry)


# --- state for the page ---------------------------------------------------------------------


def relative(workspace: Path, path: Path) -> str | None:
    path = path.resolve()
    return str(path.relative_to(workspace)) if path.is_relative_to(workspace) else None


def waiting_at(db, key: str, phase: str | None) -> str:
    """The gate a bird waits at. A fetched scan waits for its crop, then for its cut.

    A perch has no box, so once imported it waits for its final review.
    """
    if phase == "downloaded" and not crops.accepted(db, key):
        return "crop"
    if (
        phase == "imported"
        and store.has_perches(db)
        and db.execute("SELECT 1 FROM species WHERE key=? AND kind='perch'", (key,)).fetchone()
    ):
        return "final"
    return WAITING.get(phase or "", "source")


def gate_states(waiting: str) -> dict:
    if waiting == "done":
        return dict.fromkeys(GATES, "done")
    at = GATES.index(waiting)
    return {g: "done" if i < at else "current" if i == at else "todo" for i, g in enumerate(GATES)}


def cut_files(workspace: Path, current: dict | None) -> dict:
    """The current revision's files, falling back to the candidate folder it was filed from."""
    if not current:
        return {}
    folder = workspace / current["path"]
    log = folder / "log.json"
    candidate = None
    if log.is_file():
        made = json.loads(log.read_text()).get("candidate_path")
        candidate = Path(made) if made else None
    files = {}
    for name in SHOWN:
        for base in (folder, candidate):
            if base and (base / name).is_file() and relative(workspace, base / name):
                files[name] = relative(workspace, base / name)
                break
    return files


def bird(workspace: Path, key: str) -> dict:
    with store.connect(workspace, readonly=True) as db:
        reading = review.Reading(db)
        about = store.show_species(db, key, reading)
        key = about["key"]
        root = Path(store.config(db)["upstream_path"])
        source = sources.show(db, key)
        current = current_cut(db, workspace, key)
        made = imports.show(db, key)
        box = boxing.show(db, key)
        built = reading.show(workspace, key)
        crop = crops.show(db, workspace, key)
        waiting = waiting_at(db, key, about["state"])
    # Records alone decide a listing; here the scan's bytes were read too.
    if about["state"] == "downloaded" and not crop["valid"]:
        waiting = "crop"
    files = cut_files(workspace, current)
    qa = json.loads((workspace / files["qa.json"]).read_text()) if "qa.json" in files else None
    tone = (
        json.loads((workspace / files["tone.json"]).read_text()) if "tone.json" in files else None
    )
    disclosure = (
        (workspace / files["disclosure.md"]).read_text() if "disclosure.md" in files else ""
    )
    scan = None
    if source["download"]:
        scan = relative(workspace, fetch.scan_path(workspace, source["download"]["path"]))
    plate = made and made["state"] == "complete" and made["record"].get("plate")
    geometry = box and box["state"] == "complete" and box["record"].get("geometry_entry")
    review_files = {}
    if built and built.get("record"):
        folder = workspace / built["record"].get("folder", "")
        names = {n: n for n in ("index.html", "preview/panel.png", "preview/web.png")}
        names |= {n: f"img/{key}/{n}" for n in REVIEW_LAYERS}
        for name, path in names.items():
            if (folder / path).is_file():
                review_files[name] = relative(workspace, folder / path)
    phase = about["state"]
    return {
        "key": key,
        "common_name": about["common_name"],
        "scientific_name": about["scientific_name"],
        "kind": about.get("kind", "bird"),
        "region": about.get("region"),
        "batch": about["batch"],
        "phase": phase,
        "blocked": about["blocked_reason"],
        "gates": gate_states(waiting),
        "events": about["events"][-30:],
        "source": source["current"],
        "scan": scan,
        "crop": crop
        | {"work": crops.WORK, "editable": bool(crop["scan"]) and phase in crops.PHASES},
        "cut": current
        and {
            "revision": current["revision"],
            "intact": current["intact"],
            "files": files,
            "qa": qa,
            "tone": tone,
            "disclosure": disclosure,
            "note": note_on(workspace, key, current["revision"]),
        },
        "plate": plate and bool((root / plate).is_file()) and plate,
        "box": geometry
        and {
            "box": geometry["box"],
            "cut": geometry["cut"],
            "method": box["record"].get("box_method", "human editor"),
            "origin": boxing.origin(box["record"]),
            "carried": bool(box["record"].get("box_carried")),
            "notes": box["record"].get("notes", ""),
            "can_edit": phase == "imported"
            or (phase in ("boxed", "approved") and made["record"].get("mode") == "replace"),
        },
        "review": built
        and {
            "id": built["id"],
            "valid": built["valid"],
            "approved": built["approved"],
            "approval": built["approval"],
            "files": review_files,
        },
        "feedback": feedback(workspace, key),
    }


def batch_ready(batch: dict) -> bool:
    shared = batch.get("shared")
    if shared and not (shared.get("apply") or {}).get("valid"):
        return False
    return bool(batch["members"]) and all(
        member.get("shared_action") == "drop"
        or member["state"] in ("approved", "ready-pr", "submitted", "merged")
        for member in batch["members"]
    )


def overview(workspace: Path) -> dict:
    with store.connect(workspace, readonly=True) as db:
        reading = review.Reading(db)
        status = store.status(db, reading)
        batches = [
            store.show_batch(db, row[0], reading)
            for row in db.execute("SELECT id FROM batches ORDER BY created_at DESC")
        ]
        root = Path(store.config(db)["upstream_path"])
        waiting = {
            m["key"]: waiting_at(db, m["key"], m["state"])
            for batch in batches
            for m in batch["members"]
        }
    for batch in batches:
        for member in batch["members"]:
            member["gates"] = gate_states(waiting[member["key"]])
            member["open_feedback"] = len(feedback(workspace, member["key"], open_only=True))
        batch["ready"] = batch_ready(batch)
    return {
        "status": {k: status[k] for k in ("total", "covered", "missing", "states")}
        | {"region": (status["inventory"] or {}).get("region")},
        "upstream": str(root),
        "batches": batches,
        "open_feedback": len(feedback(workspace, open_only=True)),
    }


def after_approval(workspace: Path, identifier: str, gate: str = "final") -> dict:
    """Whether the bird's approval (or accepted crop) stands, and the next bird of its batch
    waiting for one: in batch order from this bird, round to the start. A blocked bird cannot
    be approved."""
    if gate not in ("crop", "final"):
        raise ValueError("only the crop and final steps lead to the next bird")
    with store.connect(workspace, readonly=True) as db:
        bird = store.show_species(db, identifier, reading := review.Reading(db))
        members = store.show_batch(db, bird["batch"], reading)["members"] if bird["batch"] else []
        stands = bool(crops.accepted(db, bird["key"])) if gate == "crop" else None
        at_gate = {m["key"] for m in members if waiting_at(db, m["key"], m["state"]) == gate}
    keys = [m["key"] for m in members]
    at = keys.index(bird["key"]) + 1 if bird["key"] in keys else 0
    waiting = [
        m["key"]
        for m in members[at:] + members[:at]
        if m["key"] in at_gate and m["active"] and not m["blocked_reason"]
    ]
    return {
        "approved": bird["state"] == "approved" if stands is None else stands,
        "batch": bird["batch"],
        "next": next((key for key in waiting if key != bird["key"]), None),
    }


def pull_request(workspace: Path, batch: str) -> dict:
    """What the PR would carry: the upstream diff and the drafted body. Nothing is posted."""
    with store.connect(workspace, readonly=True) as db:
        report = store.show_batch(db, batch)
        members = report["members"]
        root = Path(store.config(db)["upstream_path"])
    body = workspace / f"work/research/{batch}/pr-body.md"
    return {
        "batch": batch,
        "ready": batch_ready(report),
        "birds": [{"key": m["key"], "phase": m["state"]} for m in members],
        "diff": upstream.run(["git", "diff", "--stat"], root),
        "untracked": upstream.run(["git", "ls-files", "--others", "--exclude-standard"], root),
        "body": body.read_text() if body.is_file() else "",
        "body_path": relative(workspace, body),
    }


# --- files ----------------------------------------------------------------------------------


def servable(workspace: Path, root: Path, path: str) -> Path:
    """Only work/ in the workspace and the style's artwork in the checkout are served."""
    if path.startswith("upstream/"):
        base, rest = (root / "assets/artwork").resolve(), path.removeprefix("upstream/")
        target = (root / rest).resolve()
    else:
        base, target = (workspace / "work").resolve(), (workspace / path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise FileNotFoundError(path)
    return target


def thumbnail(workspace: Path, target: Path, width: int) -> Path:
    """A cached WebP no wider than `width`; scans are 75 MB TIFFs, too big for a browser."""
    width = min((w for w in THUMB if w >= width), default=THUMB[-1])
    stat = target.stat()
    name = hashlib.sha256(f"{target}|{stat.st_mtime_ns}|{stat.st_size}|{width}".encode())
    cache = workspace / ".fugart/ui-cache" / f"{name.hexdigest()[:24]}.webp"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(target) as im:
            im.thumbnail((width, width * 4))
            keep = im.mode in ("RGBA", "LA") or "transparency" in im.info
            im = im.convert("RGBA" if keep else "RGB")
            part = cache.with_suffix(".part")
            im.save(part, "WEBP", quality=88, method=4)
            part.replace(cache)
    return cache


def full_scan(workspace: Path, identifier: str, turn: int) -> Path:
    """The whole scan at its own pixels, upright, as a cached JPEG a browser can show. Any EXIF
    turn is ignored, as plate.py ignores it."""
    if turn != 0 and turn not in cutout.TURNS:
        raise ValueError("turn must be 0, 90, 180 or 270")
    with store.connect(workspace, readonly=True) as db:
        _, scan = crops.scan_of(db, store.find_species(db, identifier)["key"])
    path = fetch.scan_path(workspace, scan["path"])
    cache = workspace / ".fugart/ui-cache" / f"scan-{scan['sha256'][:24]}-{turn}.jpg"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.info.pop("exif", None)
            if turn:
                im = im.transpose(cutout.TURNS[turn])
            part = cache.with_suffix(f".{secrets.token_hex(4)}.part")
            im.save(part, "JPEG", quality=92)
            part.replace(cache)
    return cache


# --- server ---------------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "fugart-ui"
    workspace: Path
    root: Path
    token: str
    hosts: set[str]

    def log_message(self, format, *args):
        pass

    def send(self, status: int, body: bytes, kind: str, cache: bool = False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, value, status: int = 200):
        self.send(status, json.dumps(value, default=str).encode(), "application/json")

    def allowed(self) -> bool:
        if self.headers.get("Host") not in self.hosts:
            self.send(403, b"wrong host", "text/plain")
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        query = parse_qs(url.query)
        try:
            if url.path == "/":
                page = PAGE.read_text().replace("__TOKEN__", self.token)
                return self.send(200, page.encode(), "text/html; charset=utf-8")
            if url.path == "/icon.png":
                return self.send(200, ICON.read_bytes(), "image/png", cache=True)
            if url.path == "/api/overview":
                return self.reply(overview(self.workspace))
            if url.path.startswith("/api/bird/"):
                return self.reply(bird(self.workspace, url.path.removeprefix("/api/bird/")))
            if url.path.startswith("/api/next/"):
                key = url.path.removeprefix("/api/next/")
                gate = query.get("gate", ["final"])[0]
                return self.reply(after_approval(self.workspace, key, gate))
            if url.path.startswith("/api/scan/"):
                key = url.path.removeprefix("/api/scan/")
                target = full_scan(self.workspace, key, int(query.get("turn", ["0"])[0]))
                return self.send(200, target.read_bytes(), "image/jpeg", cache="v" in query)
            if url.path.startswith("/api/pr/"):
                return self.reply(pull_request(self.workspace, url.path.removeprefix("/api/pr/")))
            if url.path == "/api/feedback":
                return self.reply(feedback(self.workspace, open_only=True))
            if url.path.startswith("/files/"):
                target = servable(self.workspace, self.root, url.path.removeprefix("/files/"))
                if "w" in query:
                    target = thumbnail(self.workspace, target, int(query["w"][0]))
                kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return self.send(200, target.read_bytes(), kind, cache="w" in query)
            self.send(404, b"not found", "text/plain")
        except (FileNotFoundError, KeyError):
            self.send(404, b"not found", "text/plain")
        except ValueError as error:
            self.reply({"error": str(error)}, 400)

    def do_POST(self):
        if not self.allowed():
            return
        if not secrets.compare_digest(self.headers.get("X-Fugau-Token", ""), self.token):
            return self.reply({"error": "missing or wrong page token; reload the page"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length) or b"{}")
            self.reply(act(self.workspace, urlparse(self.path).path, data))
        except (ValueError, TypeError, KeyError, OSError) as error:
            self.reply({"error": str(error)}, 400)


def act(workspace: Path, path: str, data: dict):
    """One POST, one fugart function. Approvals need the reviewer's name, as on the CLI, and
    the page asks for an explicit tick where the CLI asks for a --confirm flag. Notes are
    optional here: left blank, they record what the tick attests (APPROVAL_NOTES)."""
    who = str(data.get("reviewer", "")).strip()
    notes = str(data.get("notes", ""))
    key = str(data.get("species", ""))
    if path in ("/api/source/approve", "/api/review/approve") and not who:
        raise ValueError("enter your name (Reviewer, top right) before approving")
    if path == "/api/source/approve":
        if data.get("confirm") is not True:
            raise ValueError("tick that you checked the source, species and licence")
        with store.connect(workspace, readonly=True) as db:
            perch = store.find_species(db, key).get("kind") == "perch"
        notes = notes.strip() or APPROVAL_NOTES["perch-source" if perch else "source"]
        return sources.approve(workspace, key, int(data["revision"]), who, notes)
    if path == "/api/crop/accept":
        names = ("source_fingerprint", "scan_sha256", "proposal", "rotate", "box", "seed")
        return crops.accept(workspace, key, {name: data.get(name) for name in names}, who)
    if path == "/api/box":
        box = [float(v) for v in data["box"]]
        method = f"human, drawn in fugart ui by {who}" if who else "fugart ui"
        if not who:
            raise ValueError("enter your name before saving a box")
        return boxing.propose(
            workspace, key, box, notes or "Drawn in fugart ui", method, drawn_by="human"
        )
    if path == "/api/review/build":
        return review.build(workspace, key)
    if path == "/api/review/approve":
        if data.get("confirm") is not True:
            raise ValueError("tick that you looked at the plate at full size")
        notes = notes.strip() or APPROVAL_NOTES["review"]
        return review.approve(workspace, key, int(data["review"]), who, notes)
    if path == "/api/feedback":
        return leave_feedback(workspace, key, str(data.get("gate", "")), notes, who)
    if path == "/api/feedback/resolve":
        return resolve_feedback(workspace, str(data.get("id", "")), notes, who)
    raise ValueError(f"unknown action {path}")


def make_server(workspace: Path, port: int) -> ThreadingHTTPServer:
    with store.connect(workspace, readonly=True) as db:
        root = Path(store.config(db)["upstream_path"]).resolve()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    port = server.server_address[1]
    handler = type(
        "BoundHandler",
        (Handler,),
        {
            "workspace": workspace.resolve(),
            "root": root,
            "token": secrets.token_urlsafe(24),
            "hosts": {f"127.0.0.1:{port}", f"localhost:{port}"},
        },
    )
    server.RequestHandlerClass = handler
    return server


def serve(workspace: Path, port: int = 8090, open_browser: bool = True) -> dict:
    server = make_server(workspace, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"fugart ui on {url}  (Ctrl-C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.3, webbrowser.open, (url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return {"url": url, "stopped": True}
