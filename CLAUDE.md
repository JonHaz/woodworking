# Instructions for Claude

This repo is Jon's DIY woodworking build system. Follow these rules in every
session that touches it.

## Skills and agents (the build pipeline)

Work flows through focused capabilities, not one monolith. Route to the
right one for the stage:

| Stage | Capability | Kind | Use when |
|---|---|---|---|
| FOUNDATION | `shop-inventory` | skill + script | Confirm what tools and materials Jon actually owns; resolve `inferred` entries. |
| PLAN | `project-intake` | skill | A vague idea needs scoping into a feasible brief. |
| DESIGN | `build-planner` | skill (orchestrator) | Turn a scoped build into a dimensioned design. |
| DESIGN | `sheet-optimizer` | skill + script | Lay out sheet parts on stock (offcuts first), earn the sheet count, give the cut order; re-plan after a mis-cut. |
| DESIGN | `cut-verifier` | agent + script | Confirm the numbers close before anything is presented. |
| BUILD | `guide-renderer` | agent + skill | Render the house-style print-ready HTML/SVG guides, and check a rendered master against its spec. |
| BUILD | `build-companion` | skill | Coach the build at the bench; recover from off-spec cuts. |
| LOOP | `shop-close-out` | skill | Feed a finished build back into the knowledge base. |

Pipeline order: **project-intake → build-planner → sheet-optimizer →
cut-verifier (gate) → guide-renderer → build-companion → shop-close-out**, all resting on the
`shop-inventory` foundation. `build-planner` is the orchestrator: it emits
a structured design spec (schema:
`.claude/skills/cut-verifier/references/spec-schema.md`), gates it through
`cut-verifier` (never present a cut list the verifier has not passed), then
delegates guides to `guide-renderer`. `build-companion` then coaches the physical
build, delegating any off-spec recovery math back to `cut-verifier`. The
verifier's script is the source of truth for cut-list math — do not hand-estimate
stack-ups or yields. `sheet-optimizer` only *proposes* a sheet layout; the verifier
checks it from the placements alone, and a layout it has not passed is not a plan. `shop-inventory` keeps `tools.md`/`materials-on-hand.md`
honest so the "confirmed tools only" rule below has teeth.

## Before generating ANY build plan, cut list, or design

Read, in order:

1. `knowledge/shop/tools.md` — design only around tools marked `confirmed`.
   If a better approach needs an unowned tool, offer it as a clearly labeled
   alternative, never as the default plan. If the entries you need are still
   `inferred` (unverified), run `shop-inventory` to confirm them with Jon first.
2. `knowledge/shop/materials-on-hand.md` — allocate on-hand stock **before**
   adding anything to a shopping list. State which on-hand pieces the plan
   consumes.
3. `knowledge/methods/lessons-learned.md` — apply every relevant lesson
   (kerf allowances, captured-panel math, spacer-block layout, top fastening,
   etc.). These exist because they were once gotten wrong.

## Design conventions

- Dimensions in inches; sheet goods assumed 4×8 unless noted; allow ~1/8 in
  saw kerf per cut in all yield math.
- Verify every cut list closes on the finished dimensions before presenting it
  — run `cut-verifier` (`.claude/skills/cut-verifier/scripts/verify_cutlist.py`)
  on the design spec. An `exit 0` is required, not optional.
- Deliverables: dimensioned markdown spec in `design/`, plus **one print-ready,
  self-contained HTML master per size/variant** in `guides/` — a single file with
  the shopping list, to-scale cut diagrams, the build-and-assembly sequence, and
  safety callouts (not a scattered set of separate guides). Match the visual style
  of the 2026 cubby-bench masters (`projects/2026-stackable-cubby-benches/guides/`).
- Firm numbers (sheet/stick counts from yield math) vs. estimates (screws,
  glue, pads) must be labeled as such.
- Safety callouts are required where relevant: two-person lifts, mechanical
  top fastening, stacking limits, strap-to-wall guidance.
- Figure scales are **per-figure** and legitimately differ — a 96-in sheet and a
  1/8-in roundover detail cannot share a scale. Each figure must declare its own
  scale and be internally consistent; there is no house-wide "1 in = N px".

## Skill scripts

- **Standard library only.** The existing scripts import nothing outside stdlib,
  and `verify_cutlist.py` keeps even PyYAML lazy and optional behind a
  `ModuleNotFoundError` guard. Scripts are invoked as bare
  `python3 .claude/skills/<skill>/scripts/<name>.py` — there is no manifest, no
  venv, and no install step, so a hard third-party import would simply fail.
- **Python 3.9 floor.** That is what the system `python3` resolves to on Jon's Mac.
  No `match` statements, no runtime `X | Y` unions.
- **Shared CLI contract:** `--format {text,json}` defaulting to `text`; exit `0`
  clean, `1` findings, `2` usage or parse error; errors to stderr with a lowercase
  `error: ` prefix; a pure `run()` separate from `main(argv=None)`.

## After a project milestone or close-out

Run the `shop-close-out` skill, which performs this ritual:

1. Update `knowledge/shop/materials-on-hand.md` (consume used stock, add
   leftovers with measured sizes).
2. Append new lessons to `knowledge/methods/lessons-learned.md`.
3. Add or update the project concept doc in `knowledge/projects/`.
4. Record the change in `knowledge/log.md` (newest date first, ISO dates).
5. If a new tool was acquired, add it to `knowledge/shop/tools.md` as
   `confirmed`.

## Knowledge format (OKF v0.1)

`knowledge/` is an Open Knowledge Format bundle
(spec: https://github.com/GoogleCloudPlatform/knowledge-catalog/tree/main/okf).

- Every concept `.md` needs YAML frontmatter with at least a `type` field;
  include `title`, `description`, `tags`, and `timestamp` when possible.
- `index.md` files are directory listings (no frontmatter, except the bundle
  root which declares `okf_version`). Keep them current when adding concepts.
- `log.md` is the chronological history: `## YYYY-MM-DD` headings, newest
  first, `**Update**` / `**Creation**` style entries.
- Use bundle-relative links (starting with `/`) between concepts.

## Tone and safety

Treat structural and safety claims conservatively. If a request would produce
something unsafe to sit on, stack, or lift, say so and fix the design rather
than silently complying.
