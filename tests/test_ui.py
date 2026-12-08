"""fugart ui: the page's API calls the same gates as the CLI, and nothing else gets in."""

import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import cli
from PIL import Image, ImageDraw
from test_boxing import imported
from test_imports import reviewable
from test_review import boxed

from fugart import cutout, review, revisions, ui, upstream

assert imported and reviewable and boxed


@pytest.fixture
def server(boxed):
    workspace, root = boxed
    made = ui.make_server(workspace, 0)
    thread = threading.Thread(target=made.serve_forever, daemon=True)
    thread.start()
    port = made.server_address[1]
    token = made.RequestHandlerClass.token
    yield workspace, root, f"http://127.0.0.1:{port}", token
    made.shutdown()
    made.server_close()


def call(url, body=None, token=None, host=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Fugau-Token"] = token
    if host:
        headers["Host"] = host
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read()
            return response.status, raw
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_page_carries_its_token_and_overview_lists_the_batch_bird(server):
    _, _, base, token = server
    status, page = call(base + "/")
    assert status == 200 and token.encode() in page
    status, raw = call(base + "/api/overview")
    assert status == 200
    assert "status" in json.loads(raw)


def test_page_shows_the_icon_in_its_header_and_as_the_favicon(server):
    _, _, base, _ = server
    page = call(base + "/")[1].decode()
    assert '<link rel="icon" type="image/png" href="/icon.png">' in page
    assert '<img src="/icon.png"' in page
    status, icon = call(base + "/icon.png")
    assert status == 200 and icon.startswith(b"\x89PNG")


def test_bird_shows_each_gate_and_the_saved_box(server):
    _, _, base, _ = server
    status, raw = call(base + "/api/bird/hirundo-neoxena")
    bird = json.loads(raw)
    assert status == 200 and bird["phase"] == "boxed"
    assert bird["gates"]["final"] == "current" and bird["gates"]["box"] == "done"
    assert bird["box"]["box"] == [0.1, 0.2, 0.8, 0.9]


def test_posts_need_the_page_token_and_the_right_host(server):
    _, _, base, token = server
    assert call(base + "/api/review/build", {"species": "hirundo-neoxena"})[0] == 403
    assert call(base + "/api/overview", host="evil.example:80")[0] == 403
    status, raw = call(base + "/api/review/build", {"species": "hirundo-neoxena"}, token)
    assert status == 200, raw


def test_files_are_confined_to_work_and_the_artwork(server):
    workspace, _, base, _ = server
    (workspace / "work/hello.txt").write_text("hi")
    assert call(base + "/files/work/hello.txt")[0] == 200
    for path in (
        "/files/.fugart/fugart.sqlite3",
        "/files/work/../pyproject.toml",
        "/files/upstream/pyproject.toml",
    ):
        assert call(base + path)[0] == 404, path


def test_approval_needs_the_tick_and_a_name_but_not_notes(server):
    workspace, _, base, token = server
    built = review.build(workspace, "Welcome Swallow")
    body = {"species": "hirundo-neoxena", "review": built["id"], "reviewer": "Reviewer"}
    status, raw = call(base + "/api/review/approve", body, token)
    assert status == 400 and b"tick" in raw
    status, raw = call(
        base + "/api/review/approve", body | {"confirm": True, "reviewer": " "}, token
    )
    assert status == 400 and b"name" in raw
    status, raw = call(base + "/api/review/approve", body | {"confirm": True, "notes": ""}, token)
    assert status == 200, raw
    approval = json.loads(call(base + "/api/bird/hirundo-neoxena")[1])["review"]["approval"]
    assert approval["reviewer"] == "Reviewer"
    assert approval["notes"] == ui.APPROVAL_NOTES["review"]


def test_source_approval_from_the_page_records_what_the_tick_attests(source_workspace):
    workspace, source_file = source_workspace
    cli(workspace, "source", "record", "Hirundo neoxena", "--file", str(source_file), "--json")
    body = {"species": "Hirundo neoxena", "revision": 1, "confirm": True, "notes": "  "}
    # the CLI still asks for notes; only the page fills in a default
    cli(
        workspace,
        "source",
        "approve",
        "Hirundo neoxena",
        "--revision",
        "1",
        "--reviewer",
        "Reviewer",
        "--notes",
        " ",
        "--confirm-source-species-licence",
        "--json",
        ok=False,
    )
    with pytest.raises(ValueError, match="name"):
        ui.act(workspace, "/api/source/approve", body | {"reviewer": ""})
    ui.act(workspace, "/api/source/approve", body | {"reviewer": "Reviewer"})
    approval = ui.bird(workspace, "hirundo-neoxena")["source"]["approval"]
    assert approval["reviewer"] == "Reviewer"
    assert approval["notes"] == ui.APPROVAL_NOTES["source"]


def test_final_step_gets_the_aligned_review_layers(server):
    workspace, _, base, _ = server
    review.build(workspace, "Welcome Swallow")
    files = json.loads(call(base + "/api/bird/hirundo-neoxena")[1])["review"]["files"]
    for name in ui.REVIEW_LAYERS:
        assert files[name].endswith(f"img/hirundo-neoxena/{name}"), name
        assert call(base + "/files/" + files[name])[0] == 200, name


def test_feedback_queues_for_the_agent_and_resolves(server):
    workspace, _, base, token = server
    note = {
        "species": "Welcome Swallow",
        "gate": "cut",
        "notes": "Tail tip clipped",
        "reviewer": "Reviewer",
    }
    status, raw = call(base + "/api/feedback", note, token)
    assert status == 200, raw
    made = json.loads(raw)
    listed = cli(workspace, "feedback", "--json")
    assert [n["id"] for n in listed] == [made["id"]] and listed[0]["species"] == "hirundo-neoxena"
    cli(workspace, "feedback", "--resolve", made["id"], "--notes", "Recut v003", "--by", "agent")
    assert cli(workspace, "feedback", "--json") == []
    assert cli(workspace, "feedback", "--all", "--json")[0]["resolution"]["notes"] == "Recut v003"


def test_a_settled_box_cannot_be_redrawn_from_the_page(server):
    _, _, base, token = server
    body = {"species": "hirundo-neoxena", "box": [0.2, 0.25, 0.7, 0.8], "reviewer": "Reviewer"}
    # the fixture bird was imported, not replaced, so its box is settled
    status, raw = call(base + "/api/box", body, token)
    assert status == 400 and b"box" in raw


MARGIN = 40


def review_layer(workspace, built, plate=(400, 350), margin=MARGIN):
    """The review's cut.png layer as upstream's build.py lays it out: the plate on a canvas
    one margin larger on every side. The fixture's stand-in build writes placeholders."""
    layer = workspace / built["record"]["folder"] / "img/hirundo-neoxena/cut.png"
    canvas = Image.new("RGBA", (plate[0] + 2 * margin, plate[1] + 2 * margin))
    canvas.paste((90, 70, 50, 255), (margin, margin, margin + plate[0], margin + plate[1]))
    canvas.save(layer)
    return layer


def leave(base, token, notes, gate="final"):
    note = {"species": "hirundo-neoxena", "gate": gate, "notes": notes, "reviewer": "Reviewer"}
    status, raw = call(base + "/api/feedback", note, token)
    assert status == 200, raw
    return json.loads(raw)


def test_a_note_on_the_final_step_maps_viewer_points_to_the_crop(server):
    workspace, _, base, token = server
    built = review.build(workspace, "Welcome Swallow")
    # the fixture's cut is the whole 800x700 crop, shipped here at half size
    layer = review_layer(workspace, built)
    left = leave(
        base,
        token,
        "Notch at 140, 240 and at (439,389). Not points: margin 10, 10; rule 6, 13; "
        "box [0.1, 0.2, 0.8, 0.9]; sizes 100, 200, 300; 12.5, 40",
    )
    assert left["mapped_coords"] == [
        {"ui": [140, 240], "crop": [201, 401]},
        {"ui": [439, 389], "crop": [799, 699]},  # the plate's last pixel is the crop's
    ]
    assert (left["review"], left["cut_revision"]) == (built["id"], 1)
    assert "mapped_coords" not in leave(base, token, "Tail tip at 140, 240", gate="cut")
    assert "mapped_coords" not in leave(base, token, "Nothing to point at")

    # The points belong to the review the note was left on: a later build does not move them.
    layer.chmod(0o644)
    review_layer(workspace, built, plate=(200, 175))
    listed = cli(workspace, "feedback", "--json")
    assert [note.get("mapped_coords") for note in listed] == [left["mapped_coords"], None, None]
    plain = subprocess.run(
        [sys.executable, "-m", "fugart.cli", "--workspace", str(workspace), "feedback"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        f"points on the plate -> cut r001 crop.png, from review {built['id']}: "
        "(140, 240) -> (201, 401); (439, 389) -> (799, 699)" in plain.stdout
    )


@pytest.mark.parametrize("fault", ["no review", "placeholder", "off centre", "no cut"])
def test_a_note_is_kept_without_points_when_the_review_cannot_be_read(server, fault):
    workspace, _, base, token = server
    if fault != "no review":
        built = review.build(workspace, "Welcome Swallow")
        if fault == "off centre":  # not the canvas upstream builds: nothing is guessed
            layer = review_layer(workspace, built)
            with Image.open(layer) as canvas:
                wider = Image.new("RGBA", (canvas.width + 30, canvas.height))
                wider.paste(canvas, (0, 0))
            wider.save(layer)
        elif fault == "no cut":
            review_layer(workspace, built)
            cut = workspace / "work/cuts/hirundo-neoxena/r001/cut.png"
            cut.rename(cut.with_name("cut-moved.png"))
    left = leave(base, token, "Notch at 140, 240")
    assert left["notes"] == "Notch at 140, 240" and "mapped_coords" not in left
    assert cli(workspace, "feedback", "--json")[0]["id"] == left["id"]


def scan_layer(crop, trim, plate, margin=MARGIN):
    """The scan on the review canvas, resized as upstream's build.py does it."""
    x0, y0, x1, y1 = trim
    grown = margin / (plate[0] / (x1 - x0))
    wide = Image.new("RGB", (crop.width + 400, crop.height + 400), "white")
    wide.paste(crop, (200, 200))
    region = (x0 - grown + 200, y0 - grown + 200, x1 + grown + 200, y1 + grown + 200)
    canvas = (plate[0] + 2 * margin, plate[1] + 2 * margin)
    return wide.resize(canvas, Image.Resampling.LANCZOS, box=region)


def centre_of(image, colour):
    """The middle of the pixels nearest one marker colour."""
    close = [
        (x, y)
        for y in range(image.height)
        for x in range(image.width)
        if max(abs(a - b) for a, b in zip(image.getpixel((x, y)), colour, strict=True)) < 60
    ]
    assert close, colour
    return (
        round(sum(x for x, _ in close) / len(close)),
        round(sum(y for _, y in close) / len(close)),
    )


MARKS = {(255, 0, 0): (300, 260), (0, 0, 255): (1010, 300), (0, 200, 0): (640, 770)}


def marked_crop(size=(1200, 900)):
    crop = Image.new("RGB", size, (232, 224, 205))
    for colour, (x, y) in MARKS.items():
        crop.paste(colour, (x - 6, y - 6, x + 7, y + 7))
    return crop


@pytest.mark.parametrize("plate", [(450, 300), (900, 600), (333, 222)])
def test_viewer_points_land_on_the_crop_pixel_the_canvas_shows(plate):
    trim = [150, 180, 1050, 780]
    shown = scan_layer(marked_crop(), trim, plate)
    frame = {
        "canvas": list(shown.size),
        "plate": [MARGIN, MARGIN, MARGIN + plate[0], MARGIN + plate[1]],
        "trim": trim,
    }
    for colour, (x, y) in MARKS.items():
        cx, cy = ui.to_crop(frame, *centre_of(shown, colour))
        # within the crop pixels one canvas pixel covers
        assert abs(cx - x) <= 2 and abs(cy - y) <= 2, (colour, cx, cy)
    assert ui.to_crop(frame, MARGIN - 1, MARGIN + 5) is None
    assert ui.to_crop(frame, MARGIN + plate[0], MARGIN + 5) is None


def test_viewer_points_agree_with_a_review_built_by_upstream(tmp_path):
    """The real finish.py, add_bird.prepare and platereview/build.py, on a marked plate."""
    checkout = os.environ.get("FUGART_TEST_UPSTREAM")
    if not checkout:
        pytest.skip("set FUGART_TEST_UPSTREAM to build a review with upstream's tools")
    root, workspace = Path(checkout), tmp_path / "companion"
    cut = workspace / "work/cuts/marked/r001"
    cut.mkdir(parents=True)
    big = {colour: (2 * x, 2 * y) for colour, (x, y) in MARKS.items()}
    crop = Image.new("RGB", (2400, 1800), (232, 224, 205))
    ImageDraw.Draw(crop).ellipse((330, 250, 2130, 1650), fill=(120, 100, 80))
    for colour, (x, y) in big.items():
        crop.paste(colour, (x - 12, y - 12, x + 13, y + 13))
    crop.save(cut / "crop.png")
    alpha = Image.new("L", crop.size, 0)
    ImageDraw.Draw(alpha).ellipse((300, 220, 2160, 1680), fill=255)
    made = crop.convert("RGBA")
    made.putalpha(alpha)
    made.save(cut / "cut.png")

    finished = upstream.native(
        root, workspace, cutout.FINISH, str(cut / "cut.png"), str(cut / "final.png")
    )
    assert finished["returncode"] == 0, finished["stderr"]
    revisions.prepare(root, workspace, cut)
    style = tmp_path / "style"
    (style / "birds").mkdir(parents=True)
    shutil.copyfile(cut / "shipped.webp", style / "birds/marked.webp")
    folder = workspace / "work/review/marked/review-0001"
    folder.mkdir(parents=True)
    plates = [
        {
            "id": "marked",
            "name": "Marked",
            "pr": "",
            "plate": str(style / "birds/marked.webp"),
            "scan": str(cut / "crop.png"),
            "cut": str(cut / "cut.png"),
        }
    ]
    (folder / "plates.json").write_text(json.dumps(plates))
    result = upstream.native(root, workspace, "tools/platereview/build.py", str(folder))
    assert result["returncode"] == 0, result["stderr"]

    built = {
        "id": 1,
        "record": {
            "folder": str(folder.relative_to(workspace)),
            "inputs": {"cut_revision": 1},
        },
    }
    frame = ui.review_frame(workspace, "marked", built)
    with Image.open(style / "birds/marked.webp") as plate:
        assert 1195 <= plate.width <= 1200  # shipped at upstream's cap: the canvas is scaled
        margin = frame["plate"][0]
        assert frame["canvas"] == [plate.width + 2 * margin, plate.height + 2 * margin]
    assert frame["trim"] == [300, 220, 2161, 1681]
    with Image.open(folder / "img/marked/scan.png") as shown:
        shown = shown.convert("RGB")
        assert list(shown.size) == frame["canvas"]
        for colour, (x, y) in big.items():
            cx, cy = ui.to_crop(frame, *centre_of(shown, colour))
            assert abs(cx - x) <= 2 and abs(cy - y) <= 2, (colour, cx, cy)


def batch_of(monkeypatch, **states):
    """The bird's batch as after_approval reads it, without walking five birds to review."""
    members = [
        {
            "key": key.replace("_", "-"),
            "state": state,
            "active": True,
            "blocked_reason": "artwork-quality" if key == "e_blocked" else None,
        }
        for key, state in states.items()
    ]
    monkeypatch.setattr(
        ui.store,
        "show_species",
        lambda db, key, reading: {"batch": "b1"} | next(m for m in members if m["key"] == key),
    )
    monkeypatch.setattr(ui.store, "show_batch", lambda db, batch, reading: {"members": members})


def test_after_an_approval_the_next_waiting_bird_of_the_batch_comes_up(initialized, monkeypatch):
    batch_of(monkeypatch, a="boxed", b="approved", c="cut", d="boxed", e_blocked="boxed")
    # in batch order, past birds at an earlier step and blocked ones, round to the start
    assert ui.after_approval(initialized, "b") == {"approved": True, "batch": "b1", "next": "d"}
    assert ui.after_approval(initialized, "d")["next"] == "a"
    # none other waiting: a stale approval reads as boxed, and never offers the bird itself
    batch_of(monkeypatch, a="approved", b="boxed", c="cut")
    assert ui.after_approval(initialized, "b") == {"approved": False, "batch": "b1", "next": None}


def test_after_approval_tells_an_approval_that_stands_from_one_gone_stale(server):
    workspace, _, base, token = server
    built = review.build(workspace, "Welcome Swallow")
    ask = base + "/api/next/hirundo-neoxena"
    assert json.loads(call(ask)[1]) == {"approved": False, "batch": None, "next": None}
    body = {"species": "hirundo-neoxena", "review": built["id"], "reviewer": "Reviewer"}
    assert call(base + "/api/review/approve", body | {"confirm": True}, token)[0] == 200
    assert json.loads(call(ask)[1])["approved"] is True
    (workspace / built["record"]["folder"] / "preview/web.png").write_bytes(b"edited")
    assert json.loads(call(ask)[1])["approved"] is False


def test_shared_batch_readiness_includes_the_variant_removal():
    members = [
        {"state": "approved", "shared_action": "replace"},
        {"state": None, "shared_action": "drop"},
    ]
    assert not ui.batch_ready({"members": members, "shared": {"apply": None}})
    applied = {"members": members, "shared": {"apply": {"state": "complete", "valid": True}}}
    assert ui.batch_ready(applied)
    applied["shared"]["apply"]["valid"] = False
    assert not ui.batch_ready(applied)
