#!/usr/bin/env python3
"""test_optimize_sheets.py — regression test for the sheet optimizer.

No test runner (the repo has none); runs as a bare `python3 test_optimize_sheets.py`,
like guide-renderer's test_verify_render.py.

The central assertion is independence: every layout the optimizer emits must pass
cut-verifier's `check_layout`, which re-derives fit, kerf, grain and guillotine validity
from the placements alone. The optimizer is never trusted to grade itself.

Exit codes:  0 = all assertions pass   1 = a mismatch   2 = usage/setup error
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SKILL = ROOT / ".claude" / "skills" / "sheet-optimizer"
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(ROOT / ".claude" / "skills" / "cut-verifier" / "scripts"))
sys.path.insert(0, str(ROOT / ".claude" / "skills" / "guide-renderer" / "scripts"))

import optimize_sheets as opt  # noqa: E402
import verify_cutlist as vc  # noqa: E402
import verify_render as vr  # noqa: E402

PROJECTS = ROOT / "projects" / "2026-stackable-cubby-benches" / "design"
PROBLEMS: list = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        PROBLEMS.append(msg)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def verified(spec: dict, layout: dict) -> list:
    """Failing cut-verifier layout findings for this spec + layout."""
    return [f for f in vc.check_layout(opt.apply_layout(spec, layout)) if not f["ok"]]


def sheet_spec(parts: list, **extra) -> dict:
    ss = {"sheet": [48, 96], "parts": parts}
    ss.update(extra)
    return {"kerf": 0.125, "sheet_stock": ss}


def cli(args: list) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = opt.main(args)
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- #
def test_golden() -> None:
    """The shipped specs pack in no more sheets than their hand plans claim, and the
    result survives the independent verifier."""
    for name in ("cubby_bench_3ft.spec.json", "cubby_bench_4ft.spec.json"):
        spec = load(PROJECTS / name)
        res = opt.run(spec)
        check(res["pass"], f"{name}: optimizer could not place every part")
        if not res["pass"]:
            continue
        claimed = spec["sheet_stock"]["count"]
        for lay in res["layouts"]:
            got = lay["metrics"]["new_sheets"]
            check(got <= claimed, f"{name}: option {lay['rank']} uses {got} sheets, "
                                  f"hand plan uses {claimed}")
            bad = verified(spec, lay)
            check(not bad, f"{name}: option {lay['rank']} fails cut-verifier: {bad[:1]}")
        # the whole applied spec (stack-ups, captured, sticks, layout) still exits clean
        applied = opt.apply_layout(spec, res["layouts"][0])
        check(all(f["ok"] for f in vc.run(applied)), f"{name}: applied spec fails verify_cutlist")


def test_grain() -> None:
    """A grain-locked part is never turned; an unlocked one may be."""
    spec = load(SKILL / "examples" / "cubby-bench-3ft.sheets.json")
    res = opt.run(spec, top=5)
    check(res["pass"], "grain: example did not pack")
    for lay in res["layouts"]:
        for sh in lay["sheets"]:
            for p in sh["placements"]:
                if p["part"] == "top":
                    check(not p["rotated"] and abs(p["dy"] - 36) < 1e-6,
                          "grain: a grain-locked top was rotated")
        check(not verified(spec, lay), "grain: example layout fails cut-verifier")
    # a 60-in part locked across the sheet cannot fit a 48-in width
    res = opt.run(sheet_spec([{"id": "a", "w": 60, "d": 10, "qty": 1, "grain": "d"}]))
    check(not res["pass"], "grain: a part locked across the sheet was placed anyway")
    res = opt.run(sheet_spec([{"id": "a", "w": 60, "d": 10, "qty": 1}]))
    check(res["pass"], "grain: an unlocked 60-in part should fit along the sheet")


def test_kerf() -> None:
    """Lesson 3: 17 + 17 + 13.5 with two kerfs fits a 48-in sheet; a 14-in rip does not."""
    def sheets(third: float) -> int:
        spec = sheet_spec([
            {"id": "a", "w": 96, "d": 17, "qty": 2, "grain": "w"},
            {"id": "b", "w": 96, "d": third, "qty": 1, "grain": "w"}])
        res = opt.run(spec)
        check(not verified(spec, res["layouts"][0]), f"kerf: {third} layout fails verifier")
        return res["layouts"][0]["metrics"]["new_sheets"]
    check(sheets(13.5) == 1, "kerf: 17 + 17 + 13.5 should fit one 48-in sheet")
    check(sheets(13.75) == 1, "kerf: 17 + 17 + 13.75 uses the sheet exactly and should fit")
    check(sheets(14) == 2, "kerf: 17 + 17 + 14 must not fit one 48-in sheet")


def test_offcuts_first() -> None:
    """On-hand pieces are consumed before a new sheet is opened."""
    spec = sheet_spec(
        [{"id": "p", "w": 20, "d": 10, "qty": 4}],
        on_hand=[{"w": 24, "l": 48, "qty": 1}])
    lay = opt.run(spec)["layouts"][0]
    check(lay["metrics"]["new_sheets"] == 0 and lay["metrics"]["on_hand_used"] == 1,
          "offcuts: four 20x10 parts should come out of the 24x48 offcut alone")
    check(not verified(spec, lay), "offcuts: layout fails cut-verifier")
    spec = load(SKILL / "examples" / "offcuts-first.sheets.json")
    lay = opt.run(spec)["layouts"][0]
    check(lay["metrics"]["on_hand_used"] == 2, "offcuts: example should use both offcuts")
    check(not verified(spec, lay), "offcuts: example layout fails cut-verifier")
    # a layout that claims an on-hand piece the spec does not list must fail
    ghost = copy.deepcopy(lay)
    ghost["sheets"][0]["size"] = [30, 60]
    check(verified(spec, ghost), "offcuts: verifier accepted a non-existent on-hand piece")


def test_objectives() -> None:
    spec = load(PROJECTS / "cubby_bench_3ft.spec.json")
    base = opt.run(spec, "sheets")["layouts"][0]["metrics"]
    off = opt.run(spec, "offcut")["layouts"][0]["metrics"]
    cuts = opt.run(spec, "cuts")["layouts"][0]["metrics"]
    check(off["new_sheets"] == base["new_sheets"] == cuts["new_sheets"],
          "objectives: an objective changed the sheet count")
    check(off["largest_offcut_sq_in"] >= base["largest_offcut_sq_in"],
          "objectives: 'offcut' returned a smaller largest offcut than the default")
    check(cuts["setups"] <= base["setups"],
          "objectives: 'cuts' returned more setups than the default")
    try:
        opt.run(spec, "cheapest")
        check(False, "objectives: an unknown objective was accepted")
    except opt.SpecError:
        pass


def test_replan() -> None:
    """After a mis-cut: parts already cut are not re-planned, and the remainder is
    placed on the stock actually left."""
    spec = load(SKILL / "examples" / "cubby-bench-3ft.sheets.json")
    consumed = {"cut": {"top": 6, "shelf": 6, "side": 12, "divider": 11, "stretcher": 12},
                "on_hand": [{"w": 13.5, "l": 63.25, "qty": 1}], "allow_new": False}
    res = opt.run(spec, consumed=consumed)
    check(res["pass"], "replan: the one remaining divider should fit the offcut")
    if res["pass"]:
        lay = res["layouts"][0]
        placed = [p["part"] for sh in lay["sheets"] for p in sh["placements"]]
        check(placed == ["divider"], f"replan: expected one divider, got {placed}")
        check(lay["metrics"]["new_sheets"] == 0, "replan: opened a new sheet")
    consumed["on_hand"] = [{"w": 10, "l": 12, "qty": 1}]
    check(not opt.run(spec, consumed=consumed)["pass"],
          "replan: a divider was placed on an offcut too small for it")
    try:
        opt.run(spec, consumed={"cut": {"top": 7}})
        check(False, "replan: more parts marked cut than the spec requires")
    except opt.SpecError:
        pass


def test_pinned() -> None:
    """A pinned sheet is carried over verbatim and its parts are not planned again."""
    spec = load(SKILL / "examples" / "cubby-bench-3ft.sheets.json")
    first = opt.run(spec)["layouts"][0]
    pinned_spec = opt.apply_layout(spec, first)
    pinned_spec["sheet_stock"]["layout"]["sheets"][0]["pinned"] = True
    keep = copy.deepcopy(pinned_spec["sheet_stock"]["layout"]["sheets"][0]["placements"])
    res = opt.run(pinned_spec)
    check(res["pass"], "pinned: re-run did not pack")
    lay = res["layouts"][0]
    check(lay["sheets"][0].get("pinned") and lay["sheets"][0]["placements"] == keep,
          "pinned: the pinned sheet was changed")
    check(not verified(spec, lay), "pinned: layout fails cut-verifier")


def test_property() -> None:
    """200 seeded random jobs: every emitted layout passes the independent verifier."""
    rng = random.Random(20261230)
    fails = 0
    for case in range(200):
        parts = []
        for i in range(rng.randint(1, 9)):
            parts.append({
                "id": f"p{i}",
                "w": rng.choice([3, 4.5, 6, 11.25, 13.5, 16.25, 17, 22.5, 30, 34.5, 47.75]),
                "d": rng.choice([2.5, 3, 5.75, 11.25, 14.25, 17, 23.875, 36]),
                "qty": rng.randint(1, 8),
                "grain": rng.choice(["any", "any", "w", "d"])})
        extra = {}
        if rng.random() < 0.4:
            extra["on_hand"] = [{"w": rng.choice([13.5, 24, 30.875]),
                                 "l": rng.choice([48, 63.25, 96]), "qty": rng.randint(1, 2)}]
        if rng.random() < 0.3:
            extra["trim"] = 0.25
        spec = sheet_spec(parts, **extra)
        spec["kerf"] = rng.choice([0.125, 0.09375, 0.0625])
        res = opt.run(spec, rng.choice(opt.OBJECTIVES))
        if not res["pass"]:
            continue                      # a locked part wider than the sheet is legitimate
        for lay in res["layouts"]:
            bad = verified(spec, lay)
            if bad and fails < 3:
                PROBLEMS.append(f"property: case {case} option {lay['rank']} "
                                f"[{lay['strategy']}] fails verifier: {bad[0]['detail']}")
            fails += bool(bad)
    check(fails == 0, f"property: {fails} random layout(s) failed cut-verifier")


def test_verifier_has_teeth() -> None:
    """Hand-corrupted layouts must fail: overlap, a missing part, a turned locked part,
    a non-guillotine pinwheel."""
    spec = load(SKILL / "examples" / "cubby-bench-3ft.sheets.json")
    good = opt.run(spec)["layouts"][0]
    check(not verified(spec, good), "teeth: the uncorrupted layout already fails")

    def corrupt(fn) -> list:
        lay = copy.deepcopy(good)
        fn(lay)
        return verified(spec, lay)

    def overlap(lay):
        ps = lay["sheets"][0]["placements"]
        ps[1]["x"], ps[1]["y"] = ps[0]["x"] + 1, ps[0]["y"] + 1

    def missing(lay):
        lay["sheets"][0]["placements"].pop()

    def turned(lay):
        for sh in lay["sheets"]:
            for p in sh["placements"]:
                if p["part"] == "top":
                    p["dx"], p["dy"] = p["dy"], p["dx"]
                    return

    def off_sheet(lay):
        lay["sheets"][0]["placements"][0]["y"] = 90

    for name, fn in (("overlap", overlap), ("missing part", missing),
                     ("turned grain-locked part", turned), ("off the sheet", off_sheet)):
        check(corrupt(fn), f"teeth: verifier accepted a layout with {name}")

    pin = sheet_spec([{"id": "a", "w": 30, "d": 10, "qty": 4}])
    pin["sheet_stock"]["layout"] = {"sheets": [{"index": 1, "source": "new", "size": [48, 96],
        "placements": [
            {"part": "a", "x": 0, "y": 0, "dx": 10, "dy": 30},
            {"part": "a", "x": 10.125, "y": 0, "dx": 30, "dy": 10},
            {"part": "a", "x": 30.25, "y": 10.125, "dx": 10, "dy": 30},
            {"part": "a", "x": 0, "y": 30.125, "dx": 30, "dy": 10}]}]}
    check(any(not f["ok"] and "edge-to-edge" in f["detail"] for f in vc.check_layout(pin)),
          "teeth: verifier accepted a pinwheel that no saw can cut")


def test_svg() -> None:
    """The generated diagram meets the render gate's structural rules and carries the
    machine-readable scale the gate's R-SCALE census asks for."""
    spec = load(SKILL / "examples" / "cubby-bench-3ft.sheets.json")
    lay = opt.run(spec)["layouts"][0]
    svg = opt.render_svg(lay)
    blocks = vr.svg_blocks(svg)
    distinct = [sh for sh in lay["sheets"] if "same_as" not in sh]
    check(len(blocks) == len(distinct), "svg: one figure per distinct sheet expected")
    check(not vr.check_svg_attrs(blocks), "svg: a figure breaks R-SVG (viewBox only)")
    check(not vr.check_scale_declared(svg, blocks), "svg: a figure declares no data-scale")
    applied = opt.apply_layout(spec, lay)
    check(not [f for f in vr.check_layout_drawn(applied, blocks) if f["level"] != "info"],
          "svg: the generated diagram does not match its own layout under the render gate")
    broken = copy.deepcopy(applied)
    broken["sheet_stock"]["layout"]["sheets"][0]["placements"][0]["dy"] += 5
    check([f for f in vr.check_layout_drawn(broken, blocks) if f["kind"] == "G-LAYOUT"],
          "svg: the render gate missed a placement that is not drawn")


def test_cli() -> None:
    """Shared CLI contract: exit 0/1/2, errors on stderr with a lowercase 'error: '."""
    ex = SKILL / "examples"
    code, out, err = cli([str(ex / "cubby-bench-3ft.sheets.json")])
    check(code == 0 and "ALL PARTS PLACED" in out and not err, "cli: clean run should exit 0")
    code, out, err = cli([str(ex / "cubby-bench-3ft.sheets.json"), "--format", "json"])
    check(code == 0 and json.loads(out)["pass"] is True, "cli: --format json is not valid JSON")
    code, out, err = cli([str(ex / "too-big.sheets.json")])
    check(code == 1 and "panel" in out, "cli: an unplaceable part should exit 1")
    code, out, err = cli([str(ex / "does-not-exist.json")])
    check(code == 2 and err.startswith("error: "), "cli: a missing file should exit 2")
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        code, out, err = cli([str(bad)])
        check(code == 2 and err.startswith("error: "), "cli: unparseable JSON should exit 2")
        bad.write_text(json.dumps({"sheet_stock": {"sheet": [48, 96], "parts": [
            {"id": "a", "w": 10, "d": 10, "qty": 1, "grain": "sideways"}]}}), encoding="utf-8")
        code, out, err = cli([str(bad)])
        check(code == 2 and err.startswith("error: "), "cli: a bad grain value should exit 2")
        applied = Path(tmp) / "applied.json"
        code, out, err = cli([str(ex / "cubby-bench-3ft.sheets.json"), "--apply", str(applied)])
        check(code == 0 and applied.exists(), "cli: --apply did not write the spec")
        if applied.exists():
            check(vc.main([str(applied), "--format", "json"]) == 0,
                  "cli: the applied spec fails verify_cutlist")


def main() -> int:
    tests = [test_golden, test_grain, test_kerf, test_offcuts_first, test_objectives,
             test_replan, test_pinned, test_property, test_verifier_has_teeth, test_svg,
             test_cli]
    for t in tests:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                t()
        except Exception as e:  # noqa: BLE001
            PROBLEMS.append(f"{t.__name__}: raised {type(e).__name__}: {e}")
    if PROBLEMS:
        print("optimize_sheets tests FAILED:")
        for p in PROBLEMS:
            print(f"  - {p}")
        return 1
    print(f"optimize_sheets tests OK ({len(tests)} groups; every emitted layout passed "
          "cut-verifier's independent check_layout)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
