#!/usr/bin/env python3
"""Check that every Multi (triple) Moon's logic scenarios match where it exists.

Retail stage maps only place a boss/event Multi Moon (Multi Moon Atop the
Falls, Broodals Over the Lake, ...) as a linked child of its boss, in the
boss's scenario. tools/patch_persistent_triple_moons.py adds a standing copy
to later scenarios, and that edit ships in romfs/RandoData/StagePatches.bin,
which the mod applies to the player's retail archives at runtime
(src/Randomizer/StageCache.cpp).

The logic learns where a moon exists from moon_access.csv's
``shine_info_available_scenarios``. It becomes MoonAccess::scenarioMask, which
the live pass (tracker, Level Up probe, rescue, hints) checks exactly, and it
also restricts the moon's capture gate in LogicData.h and EnemySwapDB.h. The
retail ProgressBitFlag only names the boss scenario, so a mask copied from it
makes the live logic report a standing moon as gone.

For each ShineFlag_Multi row this script applies StagePatches.bin to the
retail map in memory, collects the scenarios that hold the ShineGrand (as a
boss link or standing), and compares them against the mask in every scenario
the kingdom can actually rest in. Blocked scenarios, scenarios above the
logic max, and peace scenarios the runtime promotes to post-game are skipped.

    MISMATCH  logic and game disagree in a resting scenario (exit code 1)
    gap       the moon is absent from a resting scenario after its first one.
              Logic already agrees, but an item there is lost if the kingdom
              gets past that scenario without collecting it (start-state
              rando, forced peace)

Sub-area moons are listed and not checked: a sub-area loads the scenario its
door asks for, not the kingdom's.

Needs no oead: tools/stage_patches.py decodes the archives itself.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))

import randomizer_logic as rl  # noqa: E402
import stage_patches as sp  # noqa: E402


def scalar(value):
    # stage_patches.plain() keeps scalars as (type, value) pairs.
    return value[1] if isinstance(value, tuple) else value


def load_map_tree(stage: str, retail_dir: Path, patches) -> tuple[list, bool]:
    """The stage's Map.byml scenario array as plain values, patched if the
    patch file has a record for the stage's retail archive."""
    name = f"{stage}Map.szs"
    retail_szs = (retail_dir / name).read_bytes()
    files = dict(sp.sarc_files(sp.yaz0_decompress(retail_szs)))
    map_name = f"{stage}Map.byml"
    for record in patches:
        if record["name"] != name:
            continue
        for file_name, program in record["files"]:
            if file_name == map_name and program is not None:
                try:
                    return sp.plain(sp.apply_program(sp.Byml(files[map_name]), program)), True
                except Exception:  # a retail variant this record was not built for
                    break
    return sp.plain(sp.Byml(files[map_name]).root), False


def shine_scenarios(tree: list, obj_id: str) -> dict[int, str]:
    """ScenarioNo -> 'standing' or 'linked' for every scenario holding the moon."""
    wanted = obj_id if obj_id.startswith("obj") else f"obj{obj_id}"
    found: dict[int, str] = {}
    for index, scenario in enumerate(tree):
        if not isinstance(scenario, dict):
            continue
        for value in scenario.values():
            if isinstance(value, list) and any(
                isinstance(o, dict) and scalar(o.get("Id")) == wanted
                and scalar(o.get("UnitConfigName")) == "ShineGrand"
                for o in value
            ):
                found[index + 1] = "standing"
        if index + 1 in found:
            continue
        seen: set[int] = set()
        stack = [scenario]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if id(node) in seen:
                    continue
                seen.add(id(node))
                if scalar(node.get("Id")) == wanted:
                    found[index + 1] = "linked"
                    break
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
    return found


def resting_scenarios(kingdom: str) -> list[int]:
    top = rl.SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom, 8)
    peace = rl.SCENARIO_PEACE_BY_KINGDOM.get(kingdom)
    postgame = rl.SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom)
    return [
        s for s in range(1, top + 1)
        if not rl.is_scenario_blocked(kingdom, s)
        and not (s == peace and postgame is not None and postgame != peace)
    ]


def fmt(values) -> str:
    return ",".join(map(str, values)) or "-"


def run(args) -> int:
    patches = sp.read_patch(args.patch.read_bytes())
    with args.moons.open(newline="", encoding="utf-8") as handle:
        rows = [r for r in csv.DictReader(handle) if "ShineFlag_Multi" in r.get("flags", "")]

    report = []
    mismatches = 0
    for row in rows:
        kingdom = row["kingdom"]
        # Zones embedded in a home stage (SkyWorldCastleZone) keep their own
        # archive; the runtime key names it, the "stage" column does not.
        stage = (row.get("runtime_shine_key") or row["moon_id"]).rsplit(":", 2)[0]
        try:
            tree, patched = load_map_tree(stage, args.retail, patches)
        except FileNotFoundError:
            report.append({"moon": row["moon_name"], "stage": stage, "status": "no retail archive"})
            continue
        present = shine_scenarios(tree, row["obj_id"])
        resting = resting_scenarios(kingdom)
        mask = rl.scenario_mask(row.get("shine_info_available_scenarios", ""))
        logic = [s for s in resting if rl.scenario_mask_contains(mask, s)]
        physical = [s for s in resting if s in present]
        subarea = row.get("area_scope", "") == "subarea"
        missing_in_logic = [s for s in physical if s not in logic]
        phantom_in_logic = [s for s in logic if s not in physical]
        first = min(physical) if physical else None
        gaps = [s for s in resting if first is not None and s > first and s not in physical]
        if subarea:
            status = "subarea (door sets scenario)"
        elif missing_in_logic or phantom_in_logic:
            status = "MISMATCH"
            mismatches += 1
        elif gaps:
            status = "gap"
        else:
            status = "ok"
        report.append({
            "uid": int(row["uid"]),
            "moon": row["moon_name"],
            "kingdom": kingdom,
            "stage": stage,
            "stage_patched": patched,
            "resting_scenarios": resting,
            "physical": physical,
            "standing": sorted(s for s, kind in present.items() if kind == "standing" and s in resting),
            "logic_mask": logic,
            "missing_in_logic": missing_in_logic,
            "phantom_in_logic": phantom_in_logic,
            "gaps": gaps,
            "status": status,
        })

    width = max(len(r["moon"]) for r in report)
    print(f"{'uid':>5}  {'moon':<{width}}  {'game':<12} {'logic':<12} {'gaps':<8} status")
    for r in report:
        if "uid" not in r:
            print(f"{'':>5}  {r['moon']:<{width}}  {r['status']}")
            continue
        print(f"{r['uid']:>5}  {r['moon']:<{width}}  {fmt(r['physical']):<12} "
              f"{fmt(r['logic_mask']):<12} {fmt(r['gaps']):<8} {r['status']}"
              + (f"  (game-only {fmt(r['missing_in_logic'])}; logic-only {fmt(r['phantom_in_logic'])})"
                 if r["status"] == "MISMATCH" else ""))
    print(f"\n{mismatches} Multi Moon(s) whose logic scenarios disagree with the patched stage data.")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return 1 if mismatches else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--moons", type=Path, default=ROOT / "logic" / "templates" / "moon_access.csv")
    parser.add_argument("--retail", type=Path, default=ROOT / "extraction" / "StageData")
    parser.add_argument("--patch", type=Path, default=ROOT / "romfs" / "RandoData" / "StagePatches.bin")
    parser.add_argument("--json", type=Path, default=None, help="optional JSON report path")
    args = parser.parse_args()

    # Retail stage BYMLs nest deeply; give the decoder room.
    result: list[int] = [1]

    def worker():
        sys.setrecursionlimit(200000)
        result[0] = run(args)

    threading.stack_size(512 * 1024 * 1024)
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    return result[0]


if __name__ == "__main__":
    raise SystemExit(main())
