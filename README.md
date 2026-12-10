<h1><img src="src/fugart/icon.png" alt="" width="72" align="middle"> <img src="docs/images/logo.svg" alt="fugart: missing plates for Fugleramme" width="350" align="middle"></h1>

Fugleramme is a bird frame. It listens with BirdNET and shows each bird it hears as a
hand-cut 1800s natural-history plate. Birds without a plate show nothing, and the
[coverage page](https://arnegiacomo.dev/fugleramme/species/) lists which ones those are.

`fugart` takes a few of them at a time from no art to a reviewed plate in your
[Fugleramme](https://github.com/arnegiacomo/fugleramme) checkout, ready for a PR. Every
source and licence is kept with its evidence, a person signs off on each source and each
finished plate, and every cut is kept. Upstream's own tools do the cutting and rendering.

> An independent companion tool, not part of or endorsed by Fugleramme. Follow upstream's
> [contributing guide](https://github.com/arnegiacomo/fugleramme/blob/main/CONTRIBUTING.md)
> for anything you send there.

## How it works

<img src="docs/images/how-it-works.svg" alt="Pick the birds: checklist build, inventory, batch create. Then, for each bird: source record, source approve (a person), fetch, cutout, import, box, review build, review approve (a person). Then it is ready for a PR." width="880">

| Step | What happens |
| --- | --- |
| `checklist build` | Lists the birds regularly seen in a country or state that BirdNET can hear. Same query as the coverage page. |
| `inventory` | Splits that list into birds with art and birds without. |
| `batch create` | Picks one to five missing birds. |
| `batch shared` | Selects explicit additions, replacements and variant removals together. `batch prepare` previews the exact changes and `batch apply` files an inspected operation. |
| `variant` | Selects another plate for a bird that already has one, filed at the next free number. One per bird per workspace; it then follows the `batch shared` path. |
| `perch` | Selects a bare perch, named for its plant (`banksia-branch`), with the region it is native to. Cut like a bird and filed to `perches/` through the `batch shared` path, with no box. |
| `source record` | Records a plate with its licence and taxonomy evidence. A changed record is a new revision: it needs approving again, and the bird is cut again. After an import, `withdraw` first. |
| `source approve` ✋ | A person checks the plate, species and licence. |
| `fetch` | Downloads and verifies the scan. |
| `cutout` | Cuts the bird out with upstream's tools. Each cut is a new revision. |
| `import` | Adds the plate to your checkout. Nothing is committed. |
| `box` | Sets the bird box. |
| `review build` / `approve` ✋ | Builds upstream's previews, and a person signs off. |
| `withdraw` | Takes a provisional import back out of your checkout, for example to switch plates. Refuses if the checkout no longer holds exactly what fugart wrote. |

`fugart ui` shows all of this one bird at a time, with what's waiting on you at the top.

![The source step in fugart ui for the New Holland Honeyeater](docs/images/ui-source-step.jpg)

*The source step for a New Holland Honeyeater from a Western Australia batch: the approval
at the top, the plate on the left, its source record and evidence on the right.*

![The scan crop, the vignette cut on the frame's paper, and the same cut on blue](docs/images/cut-stages.jpg)

*The same bird cut. The scan's sky wash, gutter shadow and show-through text are gone; the
whole drawn vignette is kept and the page is retoned to the frame's paper. On blue you can
see the edge of the cut.*

![A close-up of the scan beside the same spot on the finished plate](docs/images/cut-closeup.jpg)

*Before anyone is shown a cut, the agent checks full-size close-ups like this one against
the scan.*

**Not built yet:** batch validation and PR preparation. For now you run upstream's tests and
open the PR yourself.

## Requirements

- macOS or Linux
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Git, and a clone of Fugleramme (your fork, if you plan to open PRs) in a separate folder
- Network access for GBIF, scan downloads, and building upstream's environment on the
  first cut

Tested against Fugleramme v0.28.1 (`2cf70e5`). A weekly CI job checks the current upstream.

## Quick start

```bash
git clone https://github.com/arnegiacomo/fugleramme ~/src/fugleramme
git clone https://github.com/N-Soder/fugleramme-artkit ~/src/fugleramme-artkit
cd ~/src/fugleramme-artkit
uv sync --locked

uv run fugart init --upstream ~/src/fugleramme
uv run fugart checklist build --country NZ        # any two-letter ISO country code
uv run fugart inventory --checklist work/checklists/nz-<date>.json
uv run fugart status
uv run fugart list --state missing --limit 10
```

The first build for New Zealand finds about 167 birds BirdNET can hear, 89 of them with no
classic plate. Pick a few and start a batch:

```bash
uv run fugart batch create nz-01 'Tui' 'New Zealand Fantail' 'Silvereye'
uv run fugart next --batch nz-01
uv run fugart ui                                   # http://127.0.0.1:8090/
```

Birds can be named by common name, scientific name or BirdNET label. From here,
[docs/workflow.md](docs/workflow.md) walks through each command: the source record format,
fetching, cutting, importing, boxing and final review.

For a shared plate split, [create a shared batch](docs/workflow.md#split-shared-plates). It
can include covered birds and BirdNET species outside the checklist.

To narrow to a state or region, pass a GADM id: `--country AU --gadm AUS.11_1` is Western
Australia. `--years 2017,2026` pins the ten-year window so a rebuild asks the same question.

## Working with an AI agent

Built and tested with [Claude Code](https://claude.com/claude-code) running Claude Opus 5.5.
It isn't tied to Claude: any coding agent that reads [AGENTS.md](AGENTS.md) and can run shell
commands should manage it (Codex, Cursor, Gemini CLI and similar). `CLAUDE.md` just points
at `AGENTS.md`.

The split that works:

| The agent | You |
| --- | --- |
| Finds candidate plates and gathers licence and taxonomy evidence | Approve each source (`source approve` or the UI) |
| Records sources, fetches scans, writes cut specs, recuts | Look at the cuts in `fugart ui` and send notes back |
| Runs the QA checks, works through your notes (`fugart feedback`) | Accept the bird box |
| Builds the final review | Give final sign-off, then open the PR |

Try prompts like:

- "Read AGENTS.md. Build a checklist for Ireland, inventory it, and suggest a first batch of
  three common birds with no art that have good public-domain plates."
- "Research sources for batch ie-01 and record them. Stop when they're ready for me to approve."
- "Work through the open feedback in `fugart feedback`."

The tool enforces the important boundaries itself. Approvals need a reviewer name, notes and
an explicit `--confirm-*` flag. The review page only accepts posts carrying the token from the
page it served. Agent-proposed boxes are labelled as such. Nothing is ever posted upstream.
`AGENTS.md` tells agents never to approve on a person's behalf and never to post upstream
unasked.

## Cutting well

Read [CUTTING.md](CUTTING.md) before your first cut. In short: keep the drawn vignette and one
species per image, remove but never add, retone the page rather than cutting into it, hold colour to the scan, and choose plates drawn
on white paper where you can. `tools/recut.sh` runs the vignette cutter, upstream's finisher,
the colour hold and `tools/qa.py`, which fails a cut for the faults upstream has sent back
before.

Upstream's rules on retouching: conventional tools only. A generative model may fill only a
small, masked spot of damage, and the PR must say so. Keep PRs to at most five birds, one
open at a time, and claim the species in an upstream issue first.

## Your local state

`fugart` keeps everything in the folder you run it from:

- `.fugart/state.sqlite3`: inventory, batches, sources, approvals, the audit trail
- `work/`: checklists, research, evidence, scans, cut revisions and review pages

Both are ignored by Git and hold the only copy of your history. Back them up, and copy them
across when you move machines. A fresh clone has the code, not your work.

## Docs

- [docs/workflow.md](docs/workflow.md): every command, what it checks, and how to recover
- [docs/design.md](docs/design.md): state model, upstream contracts, failure handling
- [CUTTING.md](CUTTING.md): what a cut must get right, and what enforces each rule
- [AGENTS.md](AGENTS.md): instructions for AI agents
- [CONTRIBUTING.md](CONTRIBUTING.md): working on the tool itself

## Development

```bash
uv sync --locked
uv run pytest -q                                   # offline; stand-in upstream tools
FUGART_TEST_UPSTREAM=/absolute/path/to/fugleramme uv run pytest -q
uv run ruff check && uv run ruff format --check
uv build
```

## License

MIT; see [LICENSE](LICENSE). Scans and plates are not part of this repository and belong to
their sources. Fugleramme's artwork is CC BY-SA 4.0; see upstream for its terms.

The icon, `src/fugart/icon.png`, is the exception to MIT. It is a tilted, cropped close-up of
the ruby-throated hummingbird in
[Fugleramme](https://github.com/arnegiacomo/fugleramme)'s `classic` artwork, laid on a paper
background. Fugleramme cut it from a Louis Agassiz Fuertes plate in *Birds of New York*
(Eaton, 1910-1914). Like that artwork it is
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
