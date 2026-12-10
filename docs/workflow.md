# Workflow reference

Every command, what it checks and what it leaves behind. The [README](../README.md)
has the short version; [design.md](design.md) has the reasoning. Examples use
Welcome Swallow (`Hirundo neoxena`) from a real batch; any bird in your inventory works.

## Build a checklist

```bash
uv run fugart checklist build --country NZ
uv run fugart checklist build --country AU --gadm AUS.11_1 --years 2017,2026
uv run fugart inventory --checklist work/checklists/nz-2026-10-30.json
```

`checklist build` asks GBIF the same question as upstream's
[coverage page](https://arnegiacomo.dev/fugleramme/species/): human observations of
birds with coordinates in the last ten years, counted per scientific name, keeping
names with at least 25 records (`--min-records`). It then joins those names to the
birds BirdNET can detect, using the checkout's own species rows and old label
spellings, so the result matches what the page shows for that country. GBIF
records are presence data, not detection probabilities or ranges.

The checklist lands in `work/checklists/<code>-<date>.json` (or `--output`). The raw
GBIF responses are kept beside it, and their URLs and SHA-256 hashes are recorded
in the file. If GBIF lists more names than its facet paging allows, the build fails
rather than writing a partial list. `--gadm` narrows to a GADM subdivision id
(GBIF's `gadmGid`), such as `AUS.11_1` for Western Australia. Pass `--years` to pin
the window so a later rebuild asks the same question.

`examples/au-2026-10-05.json` is a checklist built this way for Australia, kept as
a sample of the format.

## State and retries

- `.fugart/state.sqlite3` holds configuration, inventory snapshots, phases, audit
  events, batches, source revisions, human reviews and fetch journals. `work/`
  holds research, immutable evidence, original scans and subsequent artwork scratch.
  Both are ignored by Git. Preserve them when resuming; a fresh clone contains
  the code and checklist, not your local work history.
- `init` is a no-op for the same checkout and refuses silent rebinding. The two
  repositories must be separate directory trees. Only `classic` is supported.
  Read commands never initialize a database.
- Identical inventory reruns are no-ops. Refresh updates coverage and counts
  without resetting work or batch membership. Absent species become inactive.
  Unknown names, incomplete checklists and malformed input fail before writing.
  Cached coverage is not proof that a PR merged.
- Repeating a batch name with the same members is a no-op; changing membership
  fails. Ordinary batches select active, unblocked, unassigned birds missing artwork.
  Shared plate batches can explicitly select covered or off-checklist birds.
  There is no arbitrary state editing or approval bypass command.
- Inventory calls native helpers with Python bytecode writes disabled. It records
  the Git revision, dirty status and relevant input fingerprints. It does not
  install upstream dependencies or invoke artwork mutation tools.
- All workspace mutations share a nonblocking lock; a competing operation fails
  clearly. Read commands still work while a scan is being fetched.
- State from an older version needs `uv run fugart migrate`. It retains a
  SQLite backup under `.fugart/backups/` before the additive migration to
  schema 4. Fresh workspaces start on schema 4. Unknown versions fail without
  resetting anything.

## Review in the browser

```bash
uv run fugart ui            # http://127.0.0.1:8090/
```

One page per bird, with a step for each gate: source, scan, crop, cut, upstream, bird box,
final and PR. Each step shows the evidence for that gate: the plate and its licence record, the cut
against the scan (hold Space to flip), the automatic checks and the retouching to disclose,
a bird box you can drag, and the plate on the e-ink panel and web page.

The step's decision sits at the top, under the step tabs: what needs your approval, the tick
and button, or who approved it and when. Steps with a human gate (source approval, the
crop, the bird box, final approval) are marked "Needs you" while they wait on you; the other steps say there
is nothing to approve there. Before a scan is fetched, the source record takes the full
width, with its long fields (licence evidence, taxonomy, notes) below the short ones.

Approvals call the same functions as the CLI, with your name and an explicit tick standing
in for the `--confirm` flags. The name comes from the Reviewer field at the top right and is
required. Notes are optional on the page: left blank, the approval records what the tick
attests ("Approved in fugart ui: reviewed plate, species and licence evidence" for a source,
"... reviewed plate, plant, region and licence evidence" for a perch's source,
"Approved in fugart ui: reviewed comparison and web/panel previews" for the final review).
The CLI still requires `--notes`. "Send back with this note" queues the note in
`work/feedback.jsonl`. An
agent lists the queue with `fugart feedback` and closes each note with
`fugart feedback --resolve ID --notes "what changed" --by NAME`. Nothing is posted upstream
from the page.

On the final step, pointing at the plate prints that spot as `x, y` under the viewer, in
pixels of the review's layers. A note left on that step that quotes such a point ("notch at
412, 388") is stored with the same spot in the pixels of the cut's `crop.png`, which is
what `params.json` is written in. `fugart feedback` prints it under the note, and `--json`
has it as `mapped_coords`, with `review` and `cut_revision` naming the review build and
the cut revision the numbers belong to:

```
points on the plate -> cut r003 crop.png, from review 41: (412, 388) -> (873, 1142)
```

The mapping is measured from that review's own layers when the note is left and never
worked out again, so a later recut or a different crop does not move it; for a newer cut,
find the spot again. Only whole-number pairs that fall on the plate are read, and only on
the final step. A pair that is part of a decimal or a longer list, such as a bird box, is
left alone. The note itself is always kept as written; treat the mapped point as a place to
start looking, and look at the spot on `crop.png` before using it in a polygon.

On the final step, **Full screen** on the plate (or <kbd>F</kbd>) opens the scan over the whole
window. Hold Space to see the cut-out at the same place and zoom, and let go for the scan again.
Zoom with the buttons, `0` (fit), `1` (1:1) and `2` (2×), double-click to zoom in on a spot, drag
to move around, and press Escape to close. Both images are the final review's own layers, so 1:1
is the size the plate ships at.

After a final approval the page opens the final step of the next bird in the batch that waits for
one, with nothing ticked. When no other bird in the batch is waiting it opens the batch page,
which lists what each bird stands at. A refused approval stays where it is.

An agent can leave one line on a bird's current cut, the single biggest thing to notice:

```bash
uv run fugart note 'Welcome Swallow' --text 'Left tail streamer is faint in the scan' --by NAME
uv run fugart note 'Welcome Swallow'            # print it
uv run fugart note 'Welcome Swallow' --clear    # remove it
```

It shows as "Agent note" above the decision on the cut and final steps. It is one line of at
most 120 characters, and `--by` defaults to `agent`. Setting it again replaces what is shown.
The note belongs to one cut revision, so a recut or replace hides it; a bird with no current
cut (none made, or made from a superseded source) cannot have one. Notes are kept in
`work/notes.jsonl`, which is only added to. A note is not an approval: it changes no phase,
approval or review evidence, and does not make a review stale.

The server listens on 127.0.0.1 only, rejects other Host headers, and accepts a POST only
with the token embedded in the page it served.

## Box an imported bird

```bash
uv run fugart box 'Hirundo neoxena' --port 8081
# then open http://127.0.0.1:8081/ in a browser
```

The command journals the exact imported plate and geometry preimage, then runs
upstream's autosaving `bird_box.py`. `BROWSER=true` suppresses its external browser;
the installed Python's browser selection is checked before launch. Open the page
in any browser yourself. Box one whole bird, including bill, tail and feet, following
the native page's instructions. The vignette itself stays intact.

After editing, press Ctrl-C in the command's terminal. A valid saved box against
the native trimmed dimensions advances `imported` to `boxed`. No saved edit leaves
the bird `imported`. A pending operation is reconciled before another editor can
launch. Changed plates, manifests, other boxes or unrelated checkout edits stop
for repair. `show` includes the latest `box` journal. Boxing records geometry,
not a final quality approval.

Imports permit existing uncommitted artwork only when its complete contents match
`HEAD` plus completed import and box journals. Each new import records that
preimage and must preserve it. Paths alone never excuse unrelated changes.

## Record and review a source

Research stays under `work/research/`; the CLI records your findings rather than
scraping or guessing taxonomy. Recording a candidate does not approve it.

```bash
uv run fugart source record 'Hirundo neoxena' \
  --file work/research/hirundo-neoxena-source.json
uv run fugart source show 'Hirundo neoxena'
```

A source input is JSON with these required fields. The example is a real Gould plate
used for Welcome Swallow; swap in your own work, provider and evidence:

```json
{
  "schema_version": 1,
  "scientific_name": "Hirundo neoxena",
  "historical_name": "Hirundo neoxena",
  "work": "The Birds of Australia, volume 2",
  "work_date": "1840-1848",
  "creators": ["John Gould", "Henry Constantine Richter"],
  "provider": "Smithsonian Libraries via BHL / Internet Archive",
  "source_key": "gould",
  "plate_url": "https://archive.org/details/birdsAustraliav2Goul/page/n59/mode/1up",
  "download_url": "https://archive.org/download/birdsAustraliav2Goul/page/n59_s1.jpg",
  "licence": "Public domain",
  "licence_url": "https://commons.wikimedia.org/wiki/File:The_birds_of_Australia_(IA_birdsAustraliav2Goul).pdf",
  "licence_evidence": "Exact scan's Commons record reports Public domain; retain and review the original response.",
  "taxonomy_notes": "Plate caption uses the current scientific name; review the actual bird.",
  "taxonomy_urls": ["https://archive.org/details/birdsAustraliav2Goul/page/n59/mode/1up"],
  "evidence": [
    {"url": "https://archive.org/metadata/birdsAustraliav2Goul", "file": "birdsAustraliav2Goul-metadata.json"},
    {"url": "https://commons.wikimedia.org/wiki/File:The_birds_of_Australia_(IA_birdsAustraliav2Goul).pdf", "file": "birdsAustraliav2Goul-commons-licence.json"}
  ],
  "notes": "Optional research notes; never inferred approval."
}
```

Evidence paths are relative to the source JSON and must exist inside this
workspace. Each file is capped at 8 MiB and copied unchanged to hash-addressed
`work/evidence/`. Include the actual licence and taxonomy responses, not just a
metadata record lacking rights. All source URLs must use credential-free HTTPS.
Input records reject unknown fields. `source record` checks the current scientific
name and returns the immutable revision and evidence fingerprint.

After a human has reviewed the exact plate, species mapping and licence:

```bash
uv run fugart source approve 'Hirundo neoxena' --revision 1 \
  --reviewer NAME --notes 'Reviewed plate, species and licence evidence' \
  --confirm-source-species-licence
uv run fugart fetch 'Hirundo neoxena'
```

The confirmation flag records a human decision; the tool cannot verify that
judgment. An agent must not run approval just because the example exists.
Approval advances `researching` to `sourced`; fetch advances it to `downloaded`.
Identical source/approval reruns are no-ops. Edited source evidence creates a new
revision, returns the bird to `researching` and requires new approval; old
reviews and scans remain. Inventory name changes require updated source evidence.

A new source can also be recorded after cutting, while the bird is at `cut` or
`needs-review`, for example when close-ups show the approved scan clips the drawing
and another scan of the plate is better. The new revision returns the bird to
`researching`, and a `cuts-superseded` event names the cut revisions made from the
old source. Those cuts, the old source, its approval and its scan all stay on disk and
in history, unchanged. Approve the new revision, `fetch` its scan and `cutout` again.
Until then `fugart show` marks the latest cut `superseded`, `fugart ui` shows no
current cut, and `import`, `revalidate`, `box`, `replace` and `review build` refuse it.
The bird must be unblocked. Once a plate is in the checkout (`imported`, `boxed` or
later), or while an import, box, replacement or withdrawal journal is pending, `source
record` refuses: a new source would leave that plate stale. `fugart withdraw` (see
[Withdraw an import](#withdraw-an-import)) takes the plate back out and returns the bird
to `needs-review`, where a new source can be recorded.

Fetch allows an explicit list of scan providers (Internet Archive, Wikimedia image
storage, Project Gutenberg, the Biodiversity Heritage Library and the University of
Kansas digital library; see `SCAN_HOSTS` in `src/fugart/sources.py`), checks every redirect, uses 30-second network
timeouts, caps acquisition at 128 MiB and checks elapsed time against 120 seconds.
It fully decodes JPEG/PNG/WebP/TIFF with Pillow's image-bomb protection and requires
a 600 px longest side. Original bytes stay unchanged under `work/scans/<sha256>`
with a format extension. Source revision, checksum, dimensions, response URL,
headers and acquisition time are retained. Failed attempts leave `sourced` and
keep an audit event. Incomplete attempts restart; a verified interrupted scan
resumes without HTTP. Complete corrupt/missing files fail rather than silently
replacing evidence. Checks run on every retry; no destructive force option exists.

```bash
uv run fugart block 'Chenonetta jubata' --reason taxonomy-ambiguity \
  --notes 'Explain the unresolved mapping and references'
uv run fugart unblock 'Chenonetta jubata' --notes 'Explain the reviewed resolution'
```

Other block reasons are `source-unavailable`, `licensing-uncertainty` and
`artwork-quality`. Blocking preserves the phase and prevents approval/fetch;
unblocking records a resolution without granting approval.

## Accept the crop

```bash
uv run fugart crop propose 'Hirundo neoxena' --box 450 2450 2050 3750 --seed 700 420 \
  --notes 'Both birds and the whole branch; stops short of the caption'
uv run fugart crop show 'Hirundo neoxena'
```

An agent proposes the crop: the box in scan pixels, the seed in working-crop pixels (the
crop shrunk to 2400 px on its long side), and `--rotate` for a scan bound sideways, whose box
is then in the upright scan's pixels. The Crop step of `fugart ui` shows the whole scan with the
box and the seed to drag, the crop it gives and a 1:1 loupe. A person accepts there, under their
name; no command accepts a crop. The page then opens the next bird of the batch waiting for one.

The acceptance records the scan checksum, the source revision, the box, the turn and the seed. It
goes stale when the source, its approval or the scan changes. It is refused if the scan or the
proposal changed since the page was opened. A later proposal asks again and leaves the
acceptance in force. Both kinds are rows in schema 4's operations journal.

`cutout`, and a `replace` that changes the crop, refuse a box or turn nobody accepted. The seed
is a start and may be changed. `cutout --manual` has no crop. A bird cut before any crop was
accepted is not asked, and may be recut from the crop it has; another crop needs accepting. If
the accepted crop is not the one the current cut was made from, the final review cannot be built
or approved, and an earlier approval does not count, until the bird is recut.

```bash
uv run fugart crop start 'Hirundo neoxena' work/experiments/swallow/v001
```

This writes a candidate's `spec.json`, native `crop.png` and, if there is none, a `params.json`
with the accepted seed, ready for `tools/recut.sh`. It keeps a spec's other settings and never
overwrites another crop.

## Cut a downloaded scan

Cutting, finishing and encoding are upstream's: `tools/platereview/plate.py`,
`finish.py` and `tools/add_bird.py --dry-run`. This CLI only checks the inputs,
runs them and records what they wrote. Write a spec as upstream's
`tools/platereview/README.md` describes, with `scan` set to the absolute path
of the bird's downloaded scan (`fugart source show` prints its path under the workspace)
and the accepted `box` and `rotate`. Without `--spec`, `cutout` makes the spec from the accepted
crop and seed with `paper_min` 232:

```json
{
  "scan": "/absolute/path/to/work/scans/<sha256>.jpg",
  "box": [450, 2450, 2050, 3750],
  "paper_min": 182,
  "seed": [700, 420]
}
```

```bash
uv run fugart cutout 'Hirundo neoxena' --spec work/specs/hirundo-neoxena.json \
  --notes 'What was kept, dropped and corrected'
uv run fugart show 'Hirundo neoxena'
```

Each run writes a new `work/cuts/<key>/rNNN/` holding `spec.json`, the native
`crop.png`, `cut.png`, `check.jpg`, `final.png`, the importer's dry-run
`preview.png` and `log.json` (every native command, its output, any `!`
warnings such as severed pixels, your notes and the colour/cleanup disclosures).
Files are hashed, recorded and made read-only. Fix a fault by editing the spec
and cutting again: that is a new revision and the old one stays. A fault in the scan
itself needs a new source revision (see "Record and review a source"). The bird moves
`downloaded` -> `cut` -> `needs-review`. A failed step keeps its log, the earlier
revisions and the phase already reached. `needs-review` means there is something
to look at, not that anyone approved it; quality approval is a later human gate.

A landscape plate bound sideways takes `"rotate": 90` (or 180, 270; degrees
clockwise) in the spec. The cut then runs on a lossless upright `scan.png` written
into the revision folder, and `box` and every other coordinate are in that copy's
pixels. The approved scan itself is never rewritten.

To file the first vignette cut, run `fugart crop start SPECIES FOLDER`, edit the recipe and
run `tools/recut.sh UPSTREAM FOLDER`. Then run `fugart cutout SPECIES --candidate FOLDER`.
It reproduces the accepted crop from the approved scan, requires a full run and passing
QA, and keeps the recipe, disclosure and QA evidence with the immutable cut revision.

The first cut builds upstream's locked environment in `.fugart/upstream-env/`
(needs network once). Nothing is written to the checkout, and a native command
that changes its Git status stops the run. The original scan is only read.

A cut-out edited by hand is accepted with notes; it skips `plate.py`/`finish.py`
and goes straight to the native dry run:

```bash
uv run fugart cutout 'Hirundo neoxena' --manual ~/Desktop/swallow.png \
  --notes 'Cut in Krita from the approved scan; halo added per adding-artwork.md'
```

## Import a reviewed cut

```bash
uv run fugart import 'Hirundo neoxena'
uv run fugart show 'Hirundo neoxena'
```

Import writes the plate and manifest into the Fugleramme checkout; boxing also
writes its geometry. Import runs
upstream's `tools/add_bird.py` on the current cut revision with
`--no-detect --no-box`, which adds `birds/<key>.webp` and one `manifest.json`
entry, and moves the bird `needs-review` -> `imported`. Nothing is committed,
branched or pushed there. The import is provisional: boxing and the human
quality approval still follow.

It refuses unless the bird is unblocked at `needs-review`, the cut's files
still match their recorded hashes, existing uncommitted artwork matches completed
operation journals exactly, and its `HEAD` matches either the cut's dry run or a fresh intact revalidation.
A cut made by `replace` has no dry run of its own, so after a withdrawal it is revalidated
before it is imported again.

`add_bird.py` numbers a new variant on every call, so an import is never
retried blind. The attempt is journaled before the tool runs and the checkout
is read afterwards. If nothing was written, run `import` again. If the result
is partial or unexpected (a plate without its manifest entry, other changed
files), the command stops and says what it found: repair the checkout by hand,
either completing the import or reverting it, and run `import` again. It
re-reads the checkout and only runs the tool once no trace of the attempt is left.

## Split shared plates

Create a shared batch with one to five species actions. The native BirdNET catalog resolves
common names, scientific names and BirdNET labels, including species outside your checklist.
Actions use the `classic` style. `add` files the species' next free plate: `<key>.webp` for
a species missing classic artwork, otherwise the next number after its last variant
(`<key>-2.webp`, `<key>-3.webp`), as upstream's `add_bird.py` numbers them. `replace` and
`drop` name the exact existing filename relative to the style.
`remove_shared` names exact pairs to retire from the upstream duplicate artwork exceptions.

Example plan for a checkout that still has the original shared partridge plate and lacks a
Green Warbler plate:

```json
{
  "actions": [
    {"species": "Green Warbler", "action": "add"},
    {"species": "Greenish Warbler", "action": "replace", "target": "birds/phylloscopus-trochiloides.webp"},
    {"species": "Barbary Partridge", "action": "replace", "target": "birds/alectoris-barbara.webp"},
    {"species": "Alectoris graeca", "action": "drop", "target": "birds/alectoris-graeca-2.webp"}
  ],
  "remove_shared": [["birds/alectoris-barbara.webp", "birds/alectoris-graeca-2.webp"]]
}
```

```bash
uv run fugart batch shared plate-split --plan work/plate-split.json
```

Record and approve the source, fetch the scan, accept the crop in `fugart ui` and file a cut
for every `add` and `replace`. Each cut needs comparison files from its accepted crop.
The `drop` action identifies an existing variant and needs no new scan or cut.

```bash
uv run fugart batch prepare plate-split
uv run fugart batch show plate-split --operation 12
uv run fugart batch apply plate-split --operation 12
```

`prepare` encodes the new cuts with upstream's tools and writes the preview to the workspace.
Inspect its operation before authorizing `apply`. The journal names each planned file and
includes the old and new SHA-256 hashes and staged file paths. For a dropped variant, the
plan includes moves for surviving variants and their manifest, geometry and `SHARED`
references. The preview can be retrieved using its operation ID, shown here as `12`.
Preparation leaves the checkout untouched.

Apply uses that exact operation and checks its checkout, staged files, source approvals,
scans, crops and cut revisions. It journals changes before touching the checkout. If a write
is interrupted, rerun `batch apply` with the same ID. Each planned file must match the saved
old or new bytes. If it differs, restore the matching version from the staged paths and retry.
If checkout or evidence changes before apply starts, prepare and inspect a new operation.
For an interrupted apply, restore any changed evidence to the recorded version before retrying.

After apply, box each added or replaced bird and run `review build`. A replacement gets a
fresh box for the new cut. Inspect and approve each final comparison and web/panel preview
through the usual quality gate. A dropped variant's result is part of the batch apply journal.

## Add a variant plate

A bird that already has a plate can get another one, such as the other sex, a different
plumage or another artist's plate:

```bash
uv run fugart variant "Common Blackbird"
```

This creates a shared batch, `turdus-merula-variant` (`--batch` names another), with one
`add` action whose target is the next free number, here `birds/turdus-merula-2.webp`. The
existing plates stay as they are. From there it is the shared plate path above: record and
approve the source, fetch, accept the crop and cut, then `batch prepare`, `batch apply`, box
and review. `prepare` refuses if upstream has gained or lost a variant of that bird since
the batch was created; select it again in a fresh workspace.

A species can be in one batch per workspace, so this files one variant per bird. If the new
plate comes from the same scan as an existing one, upstream's duplicate check fails until
the pair is listed in `SHARED` there.

## Add a perch

A perch is the bare branch the frame draws on an empty page. Upstream names each for its plant
and part (`banksia-branch`, `oak-shoot`) and tags it with the region the plant is native to,
one of the keys of `PERCH_REGIONS` in upstream's `src/fugleramme/names.py`:

```bash
uv run fugart migrate   # once: perches need schema 5
uv run fugart perch banksia-branch --plant "Banksia ericifolia" --region oceania
```

This creates a shared batch, `banksia-branch-perch` (`--batch` names another), adding
`perches/banksia-branch.webp`. It refuses a name that is not lowercase words with hyphens, an
unknown region, and a file upstream already has. A perch is not on any checklist, so an
inventory refresh leaves it alone, and `status` counts birds only.

The source record is a bird's: `scientific_name` and `historical_name` are the plant's names,
and `taxonomy_urls` point at a botanical reference such as POWO. Then approve, fetch, accept the
crop and cut as for a bird (`CUTTING.md`, "Perches"). The cut's preview puts the perch on the
page's paper through `add_bird.py`'s own `prepare` and `preview`; `add_bird.py` itself files
birds only. `batch prepare` and `batch apply` write the plate and its manifest entry, with
`source`, `url` and `region`.

A perch has no box: `fugart box` refuses it and `fugart ui` passes over that step. `review
build` shows it as the frame would, alone on an empty page for the web and the panel, drawn
by upstream's `draw_perch`, and the final approval is as for a bird.

To recut an imported or approved perch, file the candidate with `fugart replace`, as for a
boxed bird. It writes the plate alone, with no box and no `geometry.json` entry, leaves the
manifest entry as it is, and returns the perch to `imported` for a new review.

## Checklist format

`inventory --checklist PATH` accepts JSON:

```json
{
  "schema_version": 1,
  "source_url": "https://arnegiacomo.dev/fugleramme/species/",
  "retrieved_at": "2026-10-05T00:00:00+00:00",
  "region": "New Zealand",
  "scope": "Hand-picked subset, with selection rationale recorded separately",
  "complete": true,
  "species": [{"scientific_name": "Hirundo neoxena", "records": 960164}]
}
```

`fugart checklist build` writes this format for you. `region` is optional and only
labels the review page. `complete` means complete for the declared scope; a truncated source response
must not use it. Names must be detectable birds recognized by native helpers.
`records` is optional, defaults to zero and must be a nonnegative integer.
Aliases fold into one species and their counts sum. Additional query URLs,
source hashes and notes are retained in SQLite and exposed by `show`.
Plate/licence provenance uses the separate source records described above.

## Checks

```bash
uv run pytest -q
FUGART_TEST_UPSTREAM=/absolute/path/to/fugleramme uv run pytest -q
uv run ruff check
uv run ruff format --check
uv build
```

The first command runs offline tests and skips the explicit real-checkout smoke
tests. The second also checks the example checklist against a real checkout
and tests inventory retries. Native tool behavior remains upstream's test suite.
Offline source/fetch tests cover approval invalidation, evidence corruption,
redirect/byte/time limits, immutable scans, failed attempts and recovery before
and after file promotion. Test human approvals exist only in disposable fixtures.
Cutout tests run stand-in native tools through `uv run --locked` in the fixture
checkout, so they need `uv` but no network; they cover revisions, failures at
each step, manual exports, retained warnings and an untouched checkout.

## Final quality review

After boxing, build fresh native comparison and web/panel previews:

```bash
uv run fugart review build 'Welcome Swallow'
uv run fugart review show 'Welcome Swallow' --json
```

The build returns an operation id and a unique folder under `work/review/`.
Serve that folder with a localhost HTTP server and inspect `index.html`,
`preview/web.png` and `preview/panel.png` in a browser. This does not open one for you.
Native browser Pass marks are feedback only. After explicitly reviewing those
exact files, record the human gate (replace the example id with the build id):

```bash
uv run fugart review approve 'Welcome Swallow' --review 4 --reviewer NAME \
  --notes 'Reviewed comparison and web/panel previews; clean.' --confirm-quality
```

Build and approval use schema 4's existing operation journal (`review-build` and
`quality-review` kinds); no migration is required. Every approval retains the
human identity, notes and exact evidence fingerprint. A new build requires a new
approval. Source, cut, plate, manifest entry, box, checkout revision or review-file
changes make the approval stale. `show`, `status`, `list` and batch output then
report `boxed`; the old approval remains audit history. These read commands do
not rewrite the database phase. Any future validation/PR gate must verify current
review evidence, rather than trusting the stored phase alone.

Failed or interrupted builds never count as review evidence. Run build again to
create a fresh operation/folder; retained failed folders are not overwritten.
Manual cuts currently need matching crop/cut comparison evidence before final
review; native spec cuts have both. `fugart replace` with a candidate cut from the approved
scan supplies it (see below).

## Revising and revalidating existing work

If the checkout moved since a cut's dry run, validate the unchanged current cut
with the current native tools before importing it:

```bash
uv run fugart revalidate 'Black Swan'
uv run fugart import 'Black Swan'
```

Revalidation records a new operation with the current HEAD, source fingerprint,
cut revision, final-image hash and preview hashes. It preserves the old cut and
its original log. Import accepts this evidence only while those inputs remain intact.

For an already boxed bird, replace the existing asset explicitly rather than
rerunning the importer (which would create a numbered variant):

```bash
uv run fugart replace 'Welcome Swallow' \
  --candidate work/experiments/swallow-compact-pair/v005 \
  --notes 'Compact pair/nest selected; perch contour restored from original plate.'
```

The candidate must provide matching `crop.png`, RGBA `cut.png` in that crop's
coordinates, and `final.png`. The scan crop must match the previous revision, whose
`spec.json` is then filed with the new one, or the candidate's own `spec.json` must name
the approved scan and a box that `plate.py` crops to the same pixels, with the previous
cut's `rotate`.
Replacement creates an immutable cut revision, prepares the WebP with native
helpers, backs up the previous asset and geometry, and journals the intended
writes before updating the existing filename. It projects the previous
bird box through the original crop coordinates and retains that method in the
review evidence. Old quality approvals become stale. A retry reconciles the
pending replacement, refusing conflicting edits instead of creating another cut.

A bird whose previous cut was a manual export (`cutout --manual`) has no crop to compare
with, so the candidate's `spec.json` is required: it names the approved scan and a box, and
`plate.py` must crop that to the candidate's `crop.png`. A manual export is in no crop's
coordinates, so its bird box cannot be projected. The old box is carried over unchanged as
a placeholder, and the cut's log, the journal's box method and the review say so. Check it
on the box step of `fugart ui`, or redraw it with `fugart box`, before the final review.

The recipe is filed with the cut: `params.json`, the reports `recut.sh` leaves, and every
`.py` and `.md` file at the top of the candidate folder (`NOTES.md`, any extra script).
If the images are the same but the recipe or a report differs, `replace` files a new
revision, and the bird needs a fresh review and sign-off; with the same outline and crop
the box stays exactly as it was. If every file matches the current revision it files
nothing and says so under `unchanged`.

An agent may propose a box for an imported plate for the human to inspect:

```bash
uv run fugart box 'Black Swan' --propose 0.035 0.015 0.945 0.79 \
  --notes 'Primary swan including bill and tail; excludes water reflection.'
```

The journal and final review explicitly identify these as agent-proposed boxes.
They are geometry for review, never human quality approvals. Build a fresh final
review and inspect its artwork, box and web/panel previews before recording sign-off.

## Withdraw an import

To take a bird's provisional import back out of the checkout, for example to switch to a
different plate after it was imported, boxed, replaced or reviewed:

```bash
uv run fugart withdraw 'Silver Gull' \
  --notes 'Switching to the Gould plate to match the rest of the batch.'
```

Withdraw works on an unblocked bird at `imported`, `boxed`, `approved` or `ready-pr` with
no import, box or replacement journal pending. It reads this bird's completed import,
box and replace journals since its last withdrawal and checks the checkout against them
first: the plate's hash, its `manifest.json` entry and its `geometry.json` entry must be
exactly what the last journals wrote, and every other uncommitted change must match the
completed journals of other birds (the same check `import` makes). If anything differs it
refuses, names what differs, and changes nothing. It also refuses when the plate is
tracked at `HEAD` or `HEAD` changed this bird's entries since the import.

It journals what it will write, then for this bird only: removes the plate, puts its
manifest entry and geometry entry back as they were before the import (normally that means
removing them) and leaves every other bird's entries and files alone. Files are written as
upstream writes them (`manifest.json` indent 2, `geometry.json` indent 1, sorted keys); a
file that ends up as it is at `HEAD` gets `HEAD`'s bytes back, and a `geometry.json` the box
created, absent at `HEAD`, is removed again once empty. Nothing is committed.

The bird returns to `needs-review` with an `import-withdrawn` event carrying the notes.
Cut revisions stay; the current cut can be imported again (a replacement cut after
`revalidate`), or a new source can be recorded. The old import, box, replace, review and
approval records stay as history; `fugart show` and `fugart ui` no longer show them as the
bird's current import, box or review.

While a withdrawal is pending, nothing else writes to the checkout. If it was interrupted,
run `withdraw` again: it checks each of its files is either as it was before or as the
journal says it will be, finishes the writes, and refuses (recording a
`withdraw-conflict` event) if anything else changed meanwhile.
