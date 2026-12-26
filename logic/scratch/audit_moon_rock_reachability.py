#!/usr/bin/env python3
"""Moon-rock-scenario reachability audit.

Question: with every ability and capture granted and every kingdom pinned to
its MOON ROCK scenario (not a sweep -- the single post-peace state the player
actually ends up in), can we reach every moon?

The expected exceptions are moons that only exist behind a painting warp, so
the audit runs twice: once with the painting links in place, once with them
removed. The difference is the painting-dependent set; anything unreachable in
BOTH runs is a genuine topology gap.

Run from repo root:  python logic/scratch/audit_moon_rock_reachability.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import randomizer_logic as R


def reachable_set(world, drop_paintings: bool):
    settings = R.LogicSettings(seed=1, entrance_rando=False)
    rnd = R.LogicRandomizer(world, settings)
    if drop_paintings:
        rnd.painting_links = []
        world_paintings = world.painting_links
        world.painting_links = []

    # Vanilla topology means EVERY door leads to its own destination, not just
    # the ones the shuffler is allowed to touch. expand_stage_access skips any
    # link missing from this lookup, so filtering by is_entrance_randomizable
    # silently made status="vanilla" doors, shop doors and the reserved Darker
    # Side link untraversable - and every sub-area behind them unreachable.
    entrance_lookup = {
        link.link_index: R.EntrancePlacement(link.link_index, link.link_index)
        for link in world.entrances
        if link.status != "excluded"
    }

    state = rnd.entrance_proof_state()
    for k in R.WORLD_IDS:
        state.story_counts[k] = 999
        rock = R.SCENARIO_MOON_ROCK_BY_KINGDOM.get(k)
        if rock is not None:
            state.kingdom_scenarios[k] = rock
    state.tokens.add(R.MUSHROOM_REACHED_TOKEN)

    while True:
        before = set(state.accessible_stages)
        rnd.expand_stage_access(state, entrance_lookup, rnd.reachable_nodes(state))
        reachable_nodes = rnd.expand_cross_stage_route_access(state)
        events = state.refresh_reachable_events(world, reachable_nodes)
        if before == state.accessible_stages and not events:
            break

    got = {
        mid for mid, mo in world.moons.items()
        if rnd.is_location_reachable(mo, state, reachable_nodes)
    }
    if drop_paintings:
        world.painting_links = world_paintings
    return got


def main() -> int:
    world = R.load_world(ROOT / "templates", None)
    allm = set(world.moons.keys())

    print("Kingdom scenarios pinned to SCENARIO_MOON_ROCK_BY_KINGDOM:")
    for k in R.WORLD_IDS:
        print("   %-18s %s" % (k, R.SCENARIO_MOON_ROCK_BY_KINGDOM.get(k, "(none)")))
    print()

    with_p = reachable_set(world, drop_paintings=False)
    without_p = reachable_set(world, drop_paintings=True)

    gaps = allm - with_p
    painting_only = with_p - without_p

    print("Total moons:                       %d" % len(allm))
    print("Reachable at moon rock (paintings): %d/%d" % (len(with_p), len(allm)))
    print("Reachable with paintings removed:   %d/%d" % (len(without_p), len(allm)))
    print("Painting-dependent moons:           %d" % len(painting_only))
    print("Genuine gaps (unreachable either way): %d" % len(gaps))
    print()

    def dump(title, ids):
        if not ids:
            print("%s: none" % title)
            return
        print("%s (%d):" % (title, len(ids)))
        cur = None
        for mo in sorted((world.moons[i] for i in ids),
                         key=lambda m: (m.kingdom, m.stage, m.moon_name)):
            if mo.kingdom != cur:
                cur = mo.kingdom
                print("  -- %s --" % cur)
            print('     "%s"  [%s]  node=%s' % (mo.moon_name, mo.stage,
                                                mo.from_node_id or "(none)"))
        print()

    dump("GENUINE GAPS", gaps)
    dump("PAINTING-DEPENDENT", painting_only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
