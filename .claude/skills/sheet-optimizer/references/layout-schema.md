# Layout schema (the sheet-optimizer contract)

`sheet-optimizer` reads a design spec, proposes a layout, and writes it back as
`sheet_stock.layout`. `cut-verifier` then checks that layout independently. The canonical
spec contract is `.claude/skills/cut-verifier/references/spec-schema.md`; everything here
is **additive** — a spec with none of these fields is still valid.

Run: `python3 scripts/optimize_sheets.py <spec.json> [--format text|json|svg]
[--objective sheets|offcut|cuts] [--top N] [--pick K] [--apply OUT] [--consumed FILE]`
Exit `0` = every part placed · `1` = a part cannot be placed · `2` = bad spec/usage.

## Input fields

| Field | Meaning |
|---|---|
| `kerf` | Charged once between adjacent pieces. Default `0.125`. |
| `sheet_stock.sheet` | `[width, length]`. Face grain runs along the length. |
| `sheet_stock.parts[].id` | Name used in layouts. Falls back to `name`, then `"<w>x<d>"`. Must be unique. |
| `sheet_stock.parts[].grain` | `"w"` — the part's `w` must run along the sheet length · `"d"` — its `d` must · `"any"` (default) — may be turned. |
| `sheet_stock.parts[].fill` | House palette token for the diagram (`top`, `shelf`, `side`, `div`, `str`, `rail`, `rung`). Optional. |
| `sheet_stock.on_hand[]` | `{ "w", "l", "qty" }` sheet offcuts. Consumed smallest-first, before any new sheet. |
| `sheet_stock.trim` | Factory-edge cleanup taken off all four edges of each **new** sheet. Default `0`. |
| `sheet_stock.price` | Price per new sheet; adds `cost` to the metrics. Optional. |
| `sheet_stock.objective` | Default ranking: `sheets` (fewest sheets, then fewest cuts) · `offcut` (largest reusable offcut) · `cuts` (fewest saw setups). Sheet count always ranks first. |
| `tool_profile` | `{ "breakdown": "track_saw" \| "table_saw", "rip_capacity": 24, "crosscut_capacity": 12 }` — decides which saw each cut step names. |

```json
"sheet_stock": {
  "sheet": [48, 96],
  "on_hand": [ { "w": 13.5, "l": 63.25, "qty": 1 } ],
  "parts": [
    { "id": "top",   "w": 36,   "d": 17, "qty": 6, "grain": "w" },
    { "id": "shelf", "w": 34.5, "d": 17, "qty": 6 }
  ]
}
```

## Output — `sheet_stock.layout`

```json
"layout": {
  "generator": "optimize_sheets.py", "strategy": "rip/t/long/first/slack0",
  "objective": "sheets", "kerf": 0.125,
  "metrics": { "new_sheets": 4, "on_hand_used": 0, "cuts": 60, "setups": 12,
               "rip_fence_settings": 3, "yield_pct": 75.8,
               "largest_offcut_sq_in": 1284.0, "keepable_offcuts": 5 },
  "sheets": [ {
      "index": 1, "source": "new", "size": [48, 96], "trim": 0, "orientation": "rip",
      "strips": [ { "offset": 0, "width": 17, "segments": [
          { "offset": 0, "length": 36,
            "parts": [ { "part": "top", "across": 17, "along": 36, "rotated": false } ] } ] } ],
      "placements": [ { "part": "top", "x": 0, "y": 0, "dx": 17, "dy": 36, "rotated": false } ],
      "offcuts": [ { "x": 34.25, "y": 0, "w": 13.75, "l": 96 } ]
  } ],
  "cut_sequence": [ { "step": 1, "stage": "break sheet into strips", "op": "rip",
      "tool": "track saw", "setting": 17, "setting_tape": "17", "count": 3,
      "sheets": [ { "sheet": 1, "count": 1 } ] } ]
}
```

- **Coordinates:** `x` runs across the sheet width, `y` along its length, from one corner.
  `rotated: false` means the part's `w` lies along `y`.
- **`placements` is the truth.** `cut-verifier` checks placements only. `strips` (rip
  widths, which part each crosscut yields, the sheet it lands on) exist for the diagram
  and the cut sequence — the fields the render gate's `G-GAP` census asked for.
- **`orientation`:** `rip` = strips run the length of the sheet; `cross` = the sheet is
  crosscut into bands first.
- **`same_as`:** a sheet identical to an earlier one — cut them as a batch.
- **`offcuts`:** only pieces worth keeping (both sides ≥ 12 in), as clean rectangles.
- **`pinned: true`** on a sheet (set by hand) keeps it verbatim on the next run; only the
  remaining parts are re-packed.

## Cut sequence

Cuts are grouped so each fence or stop setting is made once: full-sheet breakdown first
(track saw), then rips widest-first, then crosscuts, then re-rips of stacked parts, then
length trims. `setting` is the dimension between fence/stop and blade; `setting_tape`
is the same in tape fractions (decimal if it does not land on a 1/16).

## Re-planning after a mis-cut — `--consumed FILE`

```json
{ "cut": { "top": 6, "shelf": 5 },
  "on_hand": [ { "w": 13.5, "l": 63.25, "qty": 1 } ],
  "allow_new": false }
```

`cut` = good parts already made (a ruined part is simply not counted). `on_hand` = the
stock **actually** left, measured — it replaces the spec's `on_hand`. `allow_new: false`
answers "can I finish without buying a sheet?" — `exit 1` means no.

## What the verifier checks (`check_layout` in `verify_cutlist.py`)

Each placement is the size of its part · inside its sheet (and inside `trim`) · at least a
kerf from every neighbour · not turned against a grain lock · every part placed exactly
`qty` times · each sheet separable by edge-to-edge cuts alone · on-hand sheets match a
declared `on_hand` piece · `count` covers the new sheets used.
