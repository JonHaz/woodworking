---
name: sheet-optimizer
description: Propose saw-cuttable plywood and sheet-goods layouts for a design — which parts come out of which sheet, in what cut order, starting from offcuts already on hand. Use whenever sheet parts need laying out or a sheet count needs to be earned rather than guessed — "lay out the plywood", "how should I cut these sheets", "can I get this out of 3 sheets", "use my offcuts first", "give me the cut order", "what if I lock the grain on the tops", "I ruined a part — what can I still cut it from". Runs a guillotine (edge-to-edge) strip packer with kerf, edge trim, per-part grain locks and on-hand-first stock; returns the best few options with a tool-ordered cut sequence and a to-scale house-style SVG per sheet; and re-plans after a mis-cut from the stock actually left. It proposes — cut-verifier independently verifies every layout before it is trusted. Do not use for deciding part sizes (build-planner), for checking that numbers close (cut-verifier), or for rendering the full build guide (guide-renderer).
---

A cut list says *what* to cut. This skill works out *where each part comes from* — the
part the repo used to do by hand. Before it existed a sheet layout was authored by eye
and only area-checked, which is how the 4-ft cubby plan came to buy four sheets where
three verifiably do the job.

The layout is produced by `scripts/optimize_sheets.py`, never estimated in prose. It is
a **proposal**: the optimizer is deliberately not allowed to grade itself. Every layout
is written into the spec as `sheet_stock.layout` and must pass `cut-verifier`, which
re-derives fit, kerf clearance, grain and cuttability from the placements alone.

## When to use this skill

- `build-planner` has settled the part sizes and needs the sheet count and cut diagram.
- Jon asks how to break down sheets, whether a job fits in fewer sheets, or what a
  grain lock costs him.
- There are sheet offcuts on hand that a new build should consume first.
- A cut went wrong at the bench and the remaining parts must be re-planned from what is
  left (`build-companion` calls this).

Do not use it to choose dimensions (`build-planner`), to check stack-ups or captured
panels (`cut-verifier`), or to produce the build document (`guide-renderer`).

## How to use this skill

1. **Put the parts in the spec.** `sheet_stock.parts` needs `w`, `d`, `qty`; add an `id`
   to every part (layouts name parts by it), a `grain` lock where the face grain must run
   a set way, and `sheet_stock.on_hand` for every sheet offcut in
   `knowledge/shop/materials-on-hand.md`. Fields: `references/layout-schema.md`.
2. **Run it:**
   `python3 .claude/skills/sheet-optimizer/scripts/optimize_sheets.py <spec.json>`
   Add `--objective offcut` to favour one big reusable drop, `--objective cuts` for the
   fewest saw setups, `--top N` for more options, `--format json` for another skill.
3. **Read the exit code.** `0` = every part placed · `1` = a part cannot be placed (too big
   for the stock, or locked across a sheet it does not fit) · `2` = the spec is unusable.
4. **Show Jon the options, not just the winner.** State the trade-off in sheets, cuts,
   setups and the largest offcut. If a grain lock costs a sheet, say so and let him choose.
5. **Apply the chosen option and gate it:**
   `optimize_sheets.py <spec.json> --pick K --apply <spec.json>` writes the layout and the
   sheet `count` into the spec; then run `verify_cutlist.py` on it and require `exit 0`.
6. **Hand the diagram to `guide-renderer`:** `--format svg` prints one house-style
   `<figure>` per distinct sheet, with `data-scale` and `data-sheet` so the render gate
   can check the drawing against the layout.
7. **Re-plan after a mis-cut:** `--consumed <file.json>` with the parts already cut and
   the stock actually left (measured). See `references/layout-schema.md`.

## Reference map

| File | When to load |
|---|---|
| `references/layout-schema.md` | Building the input, reading a layout, or writing a `--consumed` file. |
| `scripts/optimize_sheets.py` | The packer; run it, do not lay sheets out in prose. |
| `scripts/test_optimize_sheets.py` | After any change to the packer or to `check_layout`. |
| `examples/cubby-bench-3ft.sheets.json` | A complete input with ids, fills and a grain lock. |
| `examples/offcuts-first.sheets.json` | On-hand offcuts consumed before a new sheet. |
| `examples/too-big.sheets.json` | What an unplaceable part looks like (`exit 1`). |
| `.claude/skills/cut-verifier/references/spec-schema.md` | The canonical spec contract these fields extend. |

## Common output template

- **Verdict:** sheets to buy (firm — it comes from a verified layout), on-hand pieces used.
- **Options table:** new sheets · on-hand used · cuts · setups · largest offcut, one row each.
- **Chosen layout:** per sheet, the strips and what each yields; identical sheets grouped.
- **Cut sequence:** tool, setting in tape fractions, how many cuts, on which sheets.
- **Offcuts to keep:** measured sizes, ready for `shop-close-out` to log.
- **Verifier line:** "cut-verifier: layout PASS — N sheets, every part placed".

## Non-negotiable principles

- **Proposed is not verified.** No layout, sheet count or cut diagram is presented until
  `verify_cutlist.py` has passed the applied spec.
- **On-hand before new, always.** Offcuts in the inventory go into `on_hand`; a plan that
  buys a sheet while a fitting offcut sits on the rack is a finding.
- **Only cuts a saw can make.** Every layout is guillotine — each cut runs edge to edge
  across the piece it is made on. There is no tighter "nesting" mode, on purpose.
- **Never turn a locked part to save a sheet.** Report what the lock costs instead.
- **Good, not optimal.** The packer is a heuristic. A layout it did not find may exist;
  say "no layout found in N sheets", never "impossible".

## Gotchas

- **`grain` names a part dimension, not a direction word.** `"w"` = the part's `w` runs
  along the sheet length (the face grain); `"d"` = its `d` does; `"any"` (default) may turn.
- **Kerf is charged between pieces, not per cut.** 17 + 17 + 13.75 with two 1/8 kerfs uses
  a 48-in sheet exactly. The legacy `rip_plan` check charges one kerf per crosscut and is
  slightly more conservative; a layout is checked by `check_layout`, not `rip_plan`.
- **`trim` applies to new sheets only.** On-hand offcuts are assumed to have sawn edges.
- **Tool capacities are assumptions until measured.** `tool_profile` defaults to a 24-in
  rip fence and a 12-in miter-saw crosscut; they only choose which saw a step names, never
  whether a layout is valid. Set the real numbers once Jon confirms them.
- **Two parts with the same key is an error.** Without ids a part is named `<w>x<d>`.
