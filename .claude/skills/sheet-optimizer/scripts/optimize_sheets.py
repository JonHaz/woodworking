#!/usr/bin/env python3
"""optimize_sheets.py — propose saw-cuttable sheet-goods layouts for a design spec.

Packs the rectangular parts in a spec's `sheet_stock` onto on-hand offcuts first and
new sheets second, and returns the best few layouts with a tool-ordered cut sequence.

It PROPOSES; it does not verify. Every layout it emits is written into the spec as
`sheet_stock.layout` and must then pass `cut-verifier` (verify_cutlist.py `check_layout`),
which re-derives fit, kerf separation, grain and guillotine validity independently.

Method — staged guillotine strip packing, the way a table saw / track saw works:
  stage 1  cut the sheet into full-length strips          (rip, or crosscut in `cross` mode)
  stage 2  cut each strip into segments                   (the other direction)
  stage 3  stack narrower parts inside a segment          (re-rip; lesson 16)
  stage 4  trim a stacked part that is shorter than its segment
Every cut runs edge to edge across the piece it is made on, so no layout needs a
stopped cut. A portfolio of orderings and fit rules is run and the results ranked by
the chosen objective — good and cuttable, not provably optimal.

Kerf: one kerf is charged between adjacent pieces (17 + 17 + 13.5 with two 1/8 kerfs
fits a 48-in sheet; a 14-in third rip does not — lesson 3).

Exit codes:  0 = every part placed   1 = one or more parts could not be placed
             2 = usage / spec error
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

EPS = 1e-6
MIN_KEEP = 12.0          # an offcut is worth keeping at >= 12 x 12 (materials-on-hand.md)
OBJECTIVES = ("sheets", "offcut", "cuts")
GRAINS = ("w", "d", "any")
DEFAULT_TOOLS = {"breakdown": "track_saw", "rip_capacity": 24.0, "crosscut_capacity": 12.0}
FILLS = ["top", "shelf", "side", "div", "str", "rail", "rung"]   # house palette tokens

# svg frame, matching the shipped masters' sheet figures (432 px = 96 in -> 4.5 px/in)
SVG_W, SVG_X0, SVG_Y0, SVG_SPAN_L, SVG_SPAN_W = 520, 44, 40, 432.0, 216.0


class SpecError(Exception):
    """The spec cannot be optimized as written (exit 2)."""


# --------------------------------------------------------------------------- #
# formatting
# --------------------------------------------------------------------------- #
def _fmt(x: float) -> str:
    if abs(x - round(x)) < EPS:
        return str(int(round(x)))
    return f"{x:g}"


def tape(x: float, den: int = 16) -> str:
    """Tape-measure fraction, e.g. 13.5 -> '13-1/2'. Falls back to the decimal when the
    value does not land on the chosen resolution (never rounds a dimension silently)."""
    n = round(x * den)
    if abs(n / den - x) > EPS:
        return _fmt(x)
    whole, num = divmod(n, den)
    if num == 0:
        return str(whole)
    d = den
    while num % 2 == 0:
        num //= 2
        d //= 2
    return f"{whole}-{num}/{d}" if whole else f"{num}/{d}"


def part_key(p: dict) -> str:
    """How a part is named in a layout: id, else name, else '<w>x<d>'.
    verify_cutlist.py uses the same rule."""
    return str(p.get("id") or p.get("name") or f"{_fmt(p['w'])}x{_fmt(p['d'])}")


# --------------------------------------------------------------------------- #
# input model
# --------------------------------------------------------------------------- #
class Item:
    __slots__ = ("key", "w", "d", "grain", "fill")

    def __init__(self, key: str, w: float, d: float, grain: str, fill: str) -> None:
        self.key, self.w, self.d, self.grain, self.fill = key, w, d, grain, fill

    def orientations(self) -> list:
        """(dx across sheet width, dy along sheet length, rotated).
        Unrotated = the part's `w` runs along the sheet length (the grain direction)."""
        un = (self.d, self.w, False)
        ro = (self.w, self.d, True)
        if self.grain == "w":
            return [un]
        if self.grain == "d":
            return [ro]
        return [un] if abs(self.w - self.d) < EPS else [un, ro]


def _num(v, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        raise SpecError(f"{what} must be a positive number, got {v!r}")
    return float(v)


def load_problem(spec: dict, consumed: "dict | None" = None) -> dict:
    """Normalize a spec into the packing problem. Raises SpecError on bad input."""
    ss = spec.get("sheet_stock")
    if not isinstance(ss, dict):
        raise SpecError("spec has no sheet_stock to optimize")
    sheet = ss.get("sheet")
    if not (isinstance(sheet, list) and len(sheet) == 2):
        raise SpecError("sheet_stock.sheet must be [width, length]")
    sw, sl = _num(sheet[0], "sheet width"), _num(sheet[1], "sheet length")
    kerf = spec.get("kerf", 0.125)
    if isinstance(kerf, bool) or not isinstance(kerf, (int, float)) or kerf < 0:
        raise SpecError(f"kerf must be a non-negative number, got {kerf!r}")
    trim = ss.get("trim", 0)
    if isinstance(trim, bool) or not isinstance(trim, (int, float)) or trim < 0:
        raise SpecError(f"sheet_stock.trim must be a non-negative number, got {trim!r}")

    parts = ss.get("parts")
    if not isinstance(parts, list) or not parts:
        raise SpecError("sheet_stock.parts is empty")
    demand: dict = {}
    proto: dict = {}
    order: list = []
    for i, p in enumerate(parts):
        if not isinstance(p, dict):
            raise SpecError(f"sheet_stock.parts[{i}] must be an object")
        w, d = _num(p.get("w"), f"parts[{i}].w"), _num(p.get("d"), f"parts[{i}].d")
        qty = p.get("qty", 1)
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 0:
            raise SpecError(f"parts[{i}].qty must be a non-negative integer, got {qty!r}")
        grain = p.get("grain", "any")
        if grain not in GRAINS:
            raise SpecError(f"parts[{i}].grain must be one of {GRAINS}, got {grain!r}")
        key = part_key(p)
        if key in proto:
            raise SpecError(f"two sheet parts share the key {key!r}; give each an id")
        fill = p.get("fill") or FILLS[i % len(FILLS)]
        proto[key] = Item(key, w, d, grain, fill)
        demand[key] = qty
        order.append(key)

    cut = dict((consumed or {}).get("cut") or {})
    for key, n in cut.items():
        if key not in demand:
            raise SpecError(f"consumed part {key!r} is not in sheet_stock.parts")
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise SpecError(f"consumed count for {key!r} must be a non-negative integer")

    on_hand_src = (consumed or {}).get("on_hand", ss.get("on_hand", []))
    on_hand = []
    for i, s in enumerate(on_hand_src or []):
        w, l = _num(s.get("w"), f"on_hand[{i}].w"), _num(s.get("l"), f"on_hand[{i}].l")
        qty = s.get("qty", 1)
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 0:
            raise SpecError(f"on_hand[{i}].qty must be a non-negative integer")
        on_hand += [{"w": w, "l": l}] * qty
    on_hand.sort(key=lambda s: s["w"] * s["l"])       # smallest usable piece first

    tools = dict(DEFAULT_TOOLS)
    tools.update(spec.get("tool_profile") or {})
    if tools["breakdown"] not in ("track_saw", "table_saw"):
        raise SpecError("tool_profile.breakdown must be 'track_saw' or 'table_saw'")

    # pinned sheets from an existing layout are kept verbatim; their parts are satisfied
    pinned = []
    for sh in ((ss.get("layout") or {}).get("sheets") or []):
        if sh.get("pinned"):
            pinned.append(copy.deepcopy(sh))
            for pl in sh.get("placements", []):
                cut[pl["part"]] = cut.get(pl["part"], 0) + 1
            if sh.get("source") == "on_hand":
                size = sh.get("size", [0, 0])
                for j, s in enumerate(on_hand):
                    if abs(s["w"] - size[0]) < EPS and abs(s["l"] - size[1]) < EPS:
                        del on_hand[j]
                        break

    items = []
    for key in order:
        need = demand[key] - cut.get(key, 0)
        if need < 0:
            raise SpecError(f"{key!r}: {cut[key]} already cut but only {demand[key]} required")
        items += [proto[key]] * need

    return {
        "sheet": (sw, sl), "kerf": float(kerf), "trim": float(trim),
        "items": items, "on_hand": on_hand, "tools": tools, "pinned": pinned,
        "allow_new": bool((consumed or {}).get("allow_new", True)),
        "price": ss.get("price"),
        "objective": ss.get("objective", "sheets"),
    }


# --------------------------------------------------------------------------- #
# packing — one heuristic run
# --------------------------------------------------------------------------- #
def _st(mode: str, dx: float, dy: float) -> tuple:
    """Sheet (dx, dy) -> (s along the strip, t across the strip)."""
    return (dy, dx) if mode == "rip" else (dx, dy)


def _new_sheet(source: str, w: float, l: float, trim: float, mode: str) -> dict:
    uw, ul = w - 2 * trim, l - 2 * trim
    S, T = (ul, uw) if mode == "rip" else (uw, ul)
    return {"source": source, "w": w, "l": l, "trim": trim, "mode": mode,
            "S": S, "T": T, "used_t": 0.0, "strips": []}


def pack(prob: dict, mode: str, sort: str, long_along: bool, best_fit: bool,
         slack: float) -> tuple:
    """Run one greedy configuration. Returns (sheets, unplaced_items)."""
    kerf, trim = prob["kerf"], prob["trim"]
    sw, sl = prob["sheet"]
    free_stock = list(prob["on_hand"])

    def cands(it: Item) -> list:
        out = []
        for dx, dy, rot in it.orientations():
            s, t = _st(mode, dx, dy)
            out.append((s, t, rot))
        out.sort(key=lambda c: (c[0] < c[1]) if long_along else (c[0] > c[1]))
        return out

    def keyfn(it: Item):
        s, t, _ = cands(it)[0]
        if sort == "t":
            return (-t, -s)
        if sort == "s":
            return (-s, -t)
        if sort == "area":
            return (-s * t, -t)
        return (-max(s, t), -min(s, t))

    items = sorted(prob["items"], key=keyfn)        # stable: equal parts stay together
    sheets: list = []
    unplaced: list = []

    def choose(options: list):
        if not options:
            return None
        return min(options, key=lambda o: o[0]) if best_fit else options[0]

    for it in items:
        cs = cands(it)

        # tier 1 — stack inside an existing segment (uses waste beside a narrower part)
        opts = []
        for sh in sheets:
            for stp in sh["strips"]:
                for seg in stp["segments"]:
                    for s, t, rot in cs:
                        if (seg["next_t"] + t <= stp["width"] + EPS
                                and s <= seg["length"] + EPS):
                            opts.append(((seg["length"] - s,
                                          stp["width"] - seg["next_t"] - t), seg, s, t, rot))
        pick = choose(opts)
        if pick:
            _, seg, s, t, rot = pick
            seg["cells"].append({"t_off": seg["next_t"], "t": t, "s": s,
                                 "item": it, "rotated": rot})
            seg["next_t"] += t + kerf
            continue

        def strip_opts(limit: float) -> list:
            found = []
            for sh in sheets:
                for stp in sh["strips"]:
                    for s, t, rot in cs:
                        gap = stp["width"] - t
                        if (-EPS <= gap <= limit * stp["width"] + EPS
                                and stp["used_s"] + s <= sh["S"] + EPS):
                            found.append(((gap, sh["S"] - stp["used_s"] - s),
                                          stp, s, t, rot))
            return found

        def open_segment(pick) -> None:
            _, stp, s, t, rot = pick
            stp["segments"].append({
                "s_off": stp["used_s"], "length": s, "next_t": t + kerf,
                "cells": [{"t_off": 0.0, "t": t, "s": s, "item": it, "rotated": rot}]})
            stp["used_s"] += s + kerf

        # tier 2 — a new segment in a strip that is (nearly) the right width
        pick = choose(strip_opts(slack))
        if pick:
            open_segment(pick)
            continue

        # tier 3 — a new strip on a sheet already open
        def new_strip(sh: dict) -> bool:
            for s, t, rot in cs:
                if sh["used_t"] + t <= sh["T"] + EPS and s <= sh["S"] + EPS:
                    stp = {"t_off": sh["used_t"], "width": t, "used_s": 0.0, "segments": []}
                    sh["strips"].append(stp)
                    sh["used_t"] += t + kerf
                    open_segment((None, stp, s, t, rot))
                    return True
            return False

        if any(new_strip(sh) for sh in sheets):
            continue

        # tier 4 — any strip wide enough, before opening new stock
        pick = choose(strip_opts(1.0))
        if pick:
            open_segment(pick)
            continue

        # tier 5 — new stock: smallest on-hand piece that takes it, else a new sheet
        placed = False
        for j, st in enumerate(free_stock):
            sh = _new_sheet("on_hand", st["w"], st["l"], 0.0, mode)
            if new_strip(sh):
                sheets.append(sh)
                del free_stock[j]
                placed = True
                break
        if not placed and prob["allow_new"]:
            sh = _new_sheet("new", sw, sl, trim, mode)
            if new_strip(sh):
                sheets.append(sh)
                placed = True
        if not placed:
            unplaced.append(it)

    return sheets, unplaced


# --------------------------------------------------------------------------- #
# geometry — sheets -> placements, offcuts, cuts
# --------------------------------------------------------------------------- #
def _rect(mode: str, trim: float, s0: float, t0: float, s: float, t: float) -> tuple:
    """Strip-axis box -> sheet (x, y, dx, dy); x across width, y along length."""
    if mode == "rip":
        return (trim + t0, trim + s0, t, s)
    return (trim + s0, trim + t0, s, t)


def _tool_for(op: str, setting: float, across: float, full_sheet: bool, tools: dict) -> str:
    track = tools["breakdown"] == "track_saw"
    if op == "rip":
        if full_sheet and track:
            return "track saw"
        if setting <= tools["rip_capacity"] + EPS:
            return "table saw"
        return "track saw" if track else "table saw (over rip capacity)"
    if across <= tools["crosscut_capacity"] + EPS:
        return "miter saw"
    return "track saw" if track else "table saw + crosscut sled"


def realize(sheets: list, prob: dict, start_index: int = 1) -> list:
    """Turn packed sheets into the layout's sheet records."""
    kerf, tools = prob["kerf"], prob["tools"]
    out = []
    for n, sh in enumerate(sheets, start_index):
        mode, trim = sh["mode"], sh["trim"]
        op1, op2 = ("rip", "crosscut") if mode == "rip" else ("crosscut", "rip")
        # full extent across / along the strips, counting the far trim margin
        t_total = (sh["w"] if mode == "rip" else sh["l"]) - trim
        s_total = (sh["l"] if mode == "rip" else sh["w"]) - trim
        s_full = sh["l"] if mode == "rip" else sh["w"]
        t_full = sh["w"] if mode == "rip" else sh["l"]
        placements, offcuts, cuts, strips_out = [], [], [], []

        def keep(s0, t0, s, t):
            if s > EPS and t > EPS:
                x, y, dx, dy = _rect(mode, trim, s0, t0, s, t)
                if min(dx, dy) >= MIN_KEEP - EPS:
                    offcuts.append({"x": x, "y": y, "w": dx, "l": dy})

        def cut(stage, op, setting, across, full=False):
            cuts.append({"sheet": n, "stage": stage, "op": op, "setting": setting,
                         "tool": _tool_for(op, setting, across, full, tools)})

        if trim > EPS:
            cut(0, op1, trim, s_full, True)
        first = True
        for stp in sh["strips"]:
            if trim + stp["t_off"] + stp["width"] < t_full - EPS:
                cut(1, op1, stp["width"], s_full, first and sh["source"] == "new")
                first = False
            if trim > EPS:
                cut(2, op2, trim, stp["width"])
            segs_out = []
            for seg in stp["segments"]:
                if trim + seg["s_off"] + seg["length"] < s_full - EPS:
                    cut(2, op2, seg["length"], stp["width"])
                cells_out = []
                for c in seg["cells"]:
                    x, y, dx, dy = _rect(mode, trim, seg["s_off"], stp["t_off"] + c["t_off"],
                                         c["s"], c["t"])
                    it = c["item"]
                    placements.append({"part": it.key, "x": x, "y": y, "dx": dx, "dy": dy,
                                       "rotated": c["rotated"], "fill": it.fill})
                    if c["t_off"] + c["t"] < stp["width"] - EPS:
                        cut(3, op1, c["t"], seg["length"])
                    if c["s"] < seg["length"] - EPS:
                        cut(4, op2, c["s"], c["t"])
                        keep(seg["s_off"] + c["s"] + kerf, stp["t_off"] + c["t_off"],
                             seg["length"] - c["s"] - kerf, c["t"])
                    cells_out.append({"part": it.key, "across": c["t"], "along": c["s"],
                                      "rotated": c["rotated"]})
                keep(seg["s_off"], stp["t_off"] + seg["next_t"],
                     seg["length"], stp["width"] - seg["next_t"])
                segs_out.append({"offset": seg["s_off"], "length": seg["length"],
                                 "parts": cells_out})
            keep(stp["used_s"], stp["t_off"], s_total - trim - stp["used_s"], stp["width"])
            strips_out.append({"offset": stp["t_off"], "width": stp["width"],
                               "segments": segs_out})
        keep(0.0, sh["used_t"], s_total - trim, t_total - trim - sh["used_t"])

        out.append({
            "index": n, "source": sh["source"], "size": [sh["w"], sh["l"]],
            "trim": trim, "orientation": mode,
            "strips": strips_out, "placements": placements,
            "offcuts": offcuts, "_cuts": cuts,
        })
    return out


def _signature(sheet: dict) -> tuple:
    return (round(sheet["size"][0], 4), round(sheet["size"][1], 4), sheet["source"],
            tuple(sorted((p["part"], round(p["x"], 4), round(p["y"], 4),
                          round(p["dx"], 4), round(p["dy"], 4))
                         for p in sheet["placements"])))


def _sequence(sheets: list) -> list:
    """Group individual cuts into shop steps: by stage, then one tool + setting at a
    time, so each fence or stop setting is made once and every matching cut run on it."""
    groups: dict = {}
    for sh in sheets:
        for c in sh.get("_cuts", []):
            k = (c["stage"], c["op"], c["tool"], round(c["setting"], 4))
            g = groups.setdefault(k, {})
            g[c["sheet"]] = g.get(c["sheet"], 0) + 1
    names = {0: "trim factory edge", 1: "break sheet into strips",
             2: "cut strips into parts", 3: "re-rip stacked parts", 4: "trim to length"}
    steps = []
    # within a stage: track-saw breakdown of full sheets first, then widest setting first
    for k in sorted(groups, key=lambda k: (k[0], k[2] != "track saw", k[1], -k[3], k[2])):
        stage, op, tool, setting = k
        per = groups[k]
        steps.append({
            "step": len(steps) + 1, "stage": names[stage], "op": op, "tool": tool,
            "setting": setting, "setting_tape": tape(setting),
            "count": sum(per.values()),
            "sheets": [{"sheet": s, "count": per[s]} for s in sorted(per)],
        })
    return steps


def finish(sheets: list, prob: dict, strategy: str, parts_area: float) -> dict:
    """Assemble one candidate layout with its metrics."""
    seq = _sequence(sheets)
    seen: dict = {}
    for sh in sheets:
        sig = _signature(sh)
        if sig in seen:
            sh["same_as"] = seen[sig]
        else:
            seen[sig] = sh["index"]
    new = sum(1 for sh in sheets if sh["source"] == "new")
    stock_area = sum(sh["size"][0] * sh["size"][1] for sh in sheets)
    largest = max([o["w"] * o["l"] for sh in sheets for o in sh["offcuts"]] or [0.0])
    metrics = {
        "new_sheets": new,
        "on_hand_used": len(sheets) - new,
        "cuts": sum(s["count"] for s in seq),
        "setups": len(seq),
        "rip_fence_settings": len({s["setting"] for s in seq
                                   if s["op"] == "rip" and s["tool"].startswith("table saw")}),
        "yield_pct": round(100.0 * parts_area / stock_area, 1) if stock_area else 0.0,
        "largest_offcut_sq_in": round(largest, 2),
        "keepable_offcuts": sum(len(sh["offcuts"]) for sh in sheets),
    }
    if isinstance(prob.get("price"), (int, float)) and not isinstance(prob["price"], bool):
        metrics["cost"] = round(new * prob["price"], 2)
    for sh in sheets:
        sh.pop("_cuts", None)
    return {"generator": "optimize_sheets.py", "strategy": strategy, "kerf": prob["kerf"],
            "metrics": metrics, "sheets": sheets, "cut_sequence": seq}


def _rank_key(objective: str):
    def key(lay: dict):
        m = lay["metrics"]
        if objective == "offcut":
            return (m["new_sheets"], -m["largest_offcut_sq_in"], m["cuts"], m["setups"])
        if objective == "cuts":
            return (m["new_sheets"], m["setups"], m["cuts"], -m["largest_offcut_sq_in"])
        return (m["new_sheets"], m["new_sheets"] + m["on_hand_used"], m["cuts"],
                m["setups"], -m["largest_offcut_sq_in"])
    return key


# --------------------------------------------------------------------------- #
# run — the pure entry point
# --------------------------------------------------------------------------- #
def run(spec: dict, objective: "str | None" = None, top: int = 3,
        consumed: "dict | None" = None) -> dict:
    """Optimize a spec. Returns {"pass", "objective", "unplaced", "layouts"}; layouts are
    ranked best-first. Raises SpecError when the spec cannot be optimized."""
    prob = load_problem(spec, consumed)
    objective = objective or prob["objective"]
    if objective not in OBJECTIVES:
        raise SpecError(f"objective must be one of {OBJECTIVES}, got {objective!r}")
    parts_area = sum(it.w * it.d for it in prob["items"])
    pinned = prob["pinned"]
    for i, sh in enumerate(pinned, 1):
        sh["index"] = i
        parts_area += sum(p["dx"] * p["dy"] for p in sh.get("placements", []))

    candidates = []
    best_unplaced: "list | None" = None
    for mode in ("rip", "cross"):
        for sort in ("t", "s", "area", "max"):
            for long_along in (True, False):
                for best_fit in (False, True):
                    for slack in (0.0, 0.25, 1.0):
                        sheets, unplaced = pack(prob, mode, sort, long_along, best_fit, slack)
                        if best_unplaced is None or len(unplaced) < len(best_unplaced):
                            best_unplaced = unplaced
                        if unplaced:
                            continue
                        strategy = (f"{mode}/{sort}/{'long' if long_along else 'short'}/"
                                    f"{'best' if best_fit else 'first'}/slack{slack:g}")
                        real = realize(sheets, prob, start_index=len(pinned) + 1)
                        candidates.append(finish(copy.deepcopy(pinned) + real, prob,
                                                 strategy, parts_area))

    if not candidates:
        names: dict = {}
        for it in best_unplaced or []:
            names[it.key] = names.get(it.key, 0) + 1
        return {"pass": False, "objective": objective, "layouts": [],
                "unplaced": [{"part": k, "qty": v} for k, v in sorted(names.items())]}

    candidates.sort(key=_rank_key(objective))
    layouts, seen = [], set()
    for lay in candidates:
        sig = tuple(sorted(_signature(sh) for sh in lay["sheets"]))
        if sig in seen:
            continue
        seen.add(sig)
        lay["rank"] = len(layouts) + 1
        lay["objective"] = objective
        layouts.append(lay)
        if len(layouts) >= max(1, top):
            break
    return {"pass": True, "objective": objective, "unplaced": [], "layouts": layouts}


def apply_layout(spec: dict, layout: dict) -> dict:
    """Return a copy of the spec carrying the layout and the sheet count it implies."""
    out = copy.deepcopy(spec)
    out["sheet_stock"]["layout"] = layout
    out["sheet_stock"]["count"] = layout["metrics"]["new_sheets"]
    return out


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def render_svg(layout: dict) -> str:
    """One house-style <figure> per distinct sheet: to scale, viewBox only, with a
    machine-readable data-scale / data-sheet so verify_render.py can check it."""
    figs = []
    twins: dict = {}
    for sh in layout["sheets"]:
        if "same_as" in sh:
            twins.setdefault(sh["same_as"], []).append(sh["index"])
    for sh in layout["sheets"]:
        if "same_as" in sh:
            continue
        w, l = sh["size"]
        scale = min(SVG_SPAN_L / l, SVG_SPAN_W / w)
        pw, pl = w * scale, l * scale
        height = SVG_Y0 + pw + 16

        def X(y):      # sheet length runs left-to-right on the page
            return round(SVG_X0 + y * scale, 2)

        def Y(x):
            return round(SVG_Y0 + x * scale, 2)

        nums = [sh["index"]] + twins.get(sh["index"], [])
        label = "Sheet " + ", ".join(str(i) for i in nums)
        b = [f'<figure>',
             f'  <svg viewBox="0 0 {SVG_W} {_fmt(round(height, 2))}" role="img" '
             f'aria-label="Cutting layout for {label.lower()}" '
             f'data-scale="{scale:g}" data-sheet="{",".join(str(i) for i in nums)}">',
             f'    <rect x="{SVG_X0}" y="{SVG_Y0}" width="{_fmt(round(pl, 2))}" '
             f'height="{_fmt(round(pw, 2))}" fill="var(--waste)" stroke="var(--ink)" '
             f'stroke-width="2.4"/>']
        for p in sh["placements"]:
            rw, rh = round(p["dy"] * scale, 2), round(p["dx"] * scale, 2)
            cx, cy = X(p["y"]) + rw / 2, Y(p["x"]) + rh / 2
            b.append(f'    <rect x="{X(p["y"])}" y="{Y(p["x"])}" width="{rw}" height="{rh}" '
                     f'fill="var(--{p.get("fill", "top")})" stroke="var(--ink)" '
                     f'data-part="{_esc(p["part"])}"/>')
            name, dims = p["part"].upper(), f'{_fmt(p["dy"])} × {_fmt(p["dx"])}'
            if rh >= 22 and len(name) * 5.6 <= rw - 6:      # label only where it fits
                wide = len(dims) * 5.3 <= rw - 6
                b.append(f'    <text class="pcname sm" x="{cx:g}" '
                         f'y="{cy - 1 if wide else cy + 3:g}" '
                         f'text-anchor="middle">{_esc(name)}</text>')
                if wide:
                    b.append(f'    <text class="pcdim" x="{cx:g}" y="{cy + 9:g}" '
                             f'text-anchor="middle">{dims}</text>')
        if sh["orientation"] == "rip":
            for stp in sh["strips"]:
                mid = Y(sh["trim"] + stp["offset"] + stp["width"] / 2) + 4
                b.append(f'    <text class="rip" x="{round(SVG_X0 + pl + 4, 2)}" y="{mid:g}">'
                         f'{_fmt(stp["width"])}″</text>')
        ex, ey = SVG_X0 + pl, SVG_Y0 + pw
        b += [
            f'    <line class="dim" x1="{SVG_X0}" y1="30" x2="{_fmt(round(ex, 2))}" y2="30"/>',
            f'    <text class="dtx" x="{_fmt(round(SVG_X0 + pl / 2, 2))}" y="26" '
            f'text-anchor="middle">{_fmt(l)} in</text>',
            f'    <line class="dim" x1="34" y1="{SVG_Y0}" x2="34" y2="{_fmt(round(ey, 2))}"/>',
            f'    <text class="dtx" x="24" y="{_fmt(round(SVG_Y0 + pw / 2, 2))}" '
            f'transform="rotate(-90 24 {_fmt(round(SVG_Y0 + pw / 2, 2))})" '
            f'text-anchor="middle">{_fmt(w)} in</text>',
            '  </svg>',
            f'  <figcaption>{label} — {sh["source"].replace("_", "-")} '
            f'{_fmt(w)} × {_fmt(l)} · {_esc(_tally(sh))} · scale {scale:g} px/in · '
            f'kerf {_fmt(layout["kerf"])} in between parts</figcaption>',
            '</figure>']
        figs.append("\n".join(b))
    return "\n".join(figs)


def _tally(sheet: dict) -> str:
    counts: dict = {}
    for p in sheet["placements"]:
        counts[p["part"]] = counts.get(p["part"], 0) + 1
    return " · ".join(f"{n} {k}" for k, n in counts.items())


def _esc(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def render_text(name: str, result: dict) -> str:
    lines = [f"sheet-optimizer: {name}"]
    if not result["pass"]:
        lines.append("  [FAIL] could not place: " + ", ".join(
            f"{u['part']} x{u['qty']}" for u in result["unplaced"]))
        lines.append("\nPARTS UNPLACED — no layout emitted")
        return "\n".join(lines)
    lines.append(f"  objective: {result['objective']}   options: {len(result['layouts'])}")
    for lay in result["layouts"]:
        m = lay["metrics"]
        cost = f"  cost {m['cost']:g}" if "cost" in m else ""
        lines.append(
            f"  option {lay['rank']}: {m['new_sheets']} new sheet(s) + {m['on_hand_used']} "
            f"on-hand · {m['cuts']} cuts in {m['setups']} setups · yield {m['yield_pct']}% · "
            f"largest offcut {_fmt(m['largest_offcut_sq_in'])} sq in{cost}  [{lay['strategy']}]")
    best = result["layouts"][0]
    lines.append("\n  option 1 layout")
    for sh in best["sheets"]:
        tag = f" (same as sheet {sh['same_as']})" if "same_as" in sh else ""
        pin = " [pinned]" if sh.get("pinned") else ""
        lines.append(f"    sheet {sh['index']} — {sh['source'].replace('_', '-')} "
                     f"{_fmt(sh['size'][0])} x {_fmt(sh['size'][1])}{tag}{pin}")
        if "same_as" in sh:
            continue
        word = "rip" if sh["orientation"] == "rip" else "crosscut"
        for stp in sh.get("strips", []):
            segs = []
            for seg in stp["segments"]:
                names = " + ".join(c["part"] for c in seg["parts"])
                segs.append(f"{names} @ {tape(seg['length'])}")
            lines.append(f"      {word} {tape(stp['width'])}: " + " | ".join(segs))
        for o in sh["offcuts"]:
            lines.append(f"      keep offcut {tape(o['w'])} x {tape(o['l'])}")
    lines.append("\n  option 1 cut sequence")
    for s in best["cut_sequence"]:
        where = ", ".join(f"sheet {x['sheet']} x{x['count']}" for x in s["sheets"])
        lines.append(f"    {s['step']:>2}. {s['tool']}: {s['op']} at {s['setting_tape']} in "
                     f"— {s['count']} cut(s) — {s['stage']} ({where})")
    lines.append("\nALL PARTS PLACED — run cut-verifier on the applied spec before cutting")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("spec", help="path to the design spec (.json)")
    ap.add_argument("--format", choices=["text", "json", "svg"], default="text")
    ap.add_argument("--objective", choices=OBJECTIVES,
                    help="sheets (default): fewest sheets, then fewest cuts · "
                         "offcut: largest reusable offcut · cuts: fewest setups")
    ap.add_argument("--top", type=int, default=3, help="how many options to return")
    ap.add_argument("--pick", type=int, default=1,
                    help="which option --apply and --format svg use (1 = best)")
    ap.add_argument("--apply", metavar="OUT",
                    help="write a copy of the spec carrying the picked layout to OUT")
    ap.add_argument("--consumed", metavar="FILE",
                    help='re-plan: JSON {"cut": {part: n}, "on_hand": [...], '
                         '"allow_new": bool} — parts already cut and stock actually left')
    args = ap.parse_args(argv)

    path = Path(args.spec)
    if not path.exists():
        print(f"error: spec not found: {path}", file=sys.stderr)
        return 2
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
        consumed = None
        if args.consumed:
            consumed = json.loads(Path(args.consumed).read_text(encoding="utf-8"))
            if not isinstance(consumed, dict):
                raise ValueError("consumed file must be an object")
    except Exception as e:  # noqa: BLE001
        print(f"error: could not parse input: {e}", file=sys.stderr)
        return 2
    if not isinstance(spec, dict):
        print("error: spec must be a mapping/object", file=sys.stderr)
        return 2
    try:
        result = run(spec, args.objective, args.top, consumed)
    except SpecError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    name = spec.get("project", path.name)
    picked = None
    if result["pass"]:
        if not 1 <= args.pick <= len(result["layouts"]):
            print(f"error: --pick {args.pick} but only {len(result['layouts'])} option(s)",
                  file=sys.stderr)
            return 2
        picked = result["layouts"][args.pick - 1]
        if args.apply:
            Path(args.apply).write_text(
                json.dumps(apply_layout(spec, picked), indent=2) + "\n", encoding="utf-8")

    if args.format == "json":
        print(json.dumps({"spec": name, **result}, indent=2))
    elif args.format == "svg":
        if picked is None:
            print("error: no layout to draw; parts could not be placed", file=sys.stderr)
        else:
            print(render_svg(picked))
    else:
        print(render_text(name, result))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
