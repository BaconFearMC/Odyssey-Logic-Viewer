"""Structural invariants of the incremental door pairing.

These assert the PROPERTIES the pairing has to hold - every door wired exactly
once, both directions always written, mode rules respected, non-root kingdoms
reachable - rather than a bit-exact door list. The C++ runtime is what actually
generates a seed; pinning an exact permutation here would only break every time
either side changed a draw, without saying anything about correctness.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass

import entrance_rando as er
import randomizer_logic as rl


@dataclass
class FakeLink:
    """Just enough of an EntranceLink for the builder."""

    link_index: int
    home_stage: str
    sub_stage: str
    has_far: bool = True
    has_home_out: bool = True
    randomizable: bool = True
    kingdom: str = "Cap Kingdom"


def make_links(count: int, **kwargs) -> list[FakeLink]:
    return [
        FakeLink(index, f"Home{index}Stage", f"Sub{index}Stage", **kwargs)
        for index in range(count)
    ]


def make_build(links, *, seed: int = 1, openness: int = 2, mode: str = "coupled",
               home_reachable=lambda link, out: True,
               traversable=lambda link, far: True) -> er.EntranceBuild:
    return er.EntranceBuild(
        links,
        rl.Rng(seed, "Entrance"),
        openness_level=openness,
        mode=mode,
        is_randomizable=lambda link: link.randomizable,
        has_far_door=lambda link: link.has_far,
        has_home_out_door=lambda link: link.has_home_out,
        home_side_reachable=home_reachable,
        sub_traversable=traversable,
        sub_has_locations=lambda link: True,
    )


def wired_doors(build: er.EntranceBuild) -> dict[int, er.Conn]:
    return {door: conn for door, conn in build.conns.items() if conn.is_set()}


class DoorHandleTests(unittest.TestCase):
    def test_handle_round_trips(self) -> None:
        for link in (0, 1, 37, 159):
            for slot in er.DoorSlot:
                door = er.make_door(link, slot)
                self.assertEqual(er.door_link(door), link)
                self.assertEqual(er.door_slot(door), slot)

    def test_conn_round_trips_through_a_door(self) -> None:
        for link in (0, 5, 123):
            for slot in er.DoorSlot:
                door = er.make_door(link, slot)
                self.assertEqual(er.conn_target_door(er.conn_to_door(door)), door)

    def test_home_side_predicate(self) -> None:
        self.assertTrue(er.door_is_home_side(er.make_door(3, er.DoorSlot.HOME_IN)))
        self.assertTrue(er.door_is_home_side(er.make_door(3, er.DoorSlot.HOME_OUT)))
        self.assertFalse(er.door_is_home_side(er.make_door(3, er.DoorSlot.SUB_NEAR)))
        self.assertFalse(er.door_is_home_side(er.make_door(3, er.DoorSlot.SUB_FAR)))


class PairingInvariantTests(unittest.TestCase):
    def test_finalize_wires_every_sub_area(self) -> None:
        build = make_build(make_links(8))
        build.begin()
        build.finalize()
        self.assertEqual(build.subareas, [])
        self.assertTrue(build.is_fully_wired())

    def test_pairing_is_always_two_way(self) -> None:
        build = make_build(make_links(10), seed=99)
        build.begin()
        build.finalize()
        conns = wired_doors(build)
        for door, conn in conns.items():
            partner = er.conn_target_door(conn)
            self.assertIn(partner, conns, f"door {door} points at an unwired door")
            self.assertEqual(
                er.conn_target_door(conns[partner]),
                door,
                f"door {door} and {partner} are not reciprocal",
            )

    def test_no_door_is_wired_twice(self) -> None:
        build = make_build(make_links(10), seed=7)
        build.begin()
        build.finalize()
        conns = wired_doors(build)
        targets = [er.conn_target_door(conn) for conn in conns.values()]
        self.assertEqual(len(targets), len(set(targets)), "a door was claimed twice")

    def test_pools_are_emptied(self) -> None:
        build = make_build(make_links(6))
        build.begin()
        build.finalize()
        self.assertEqual(build.kingdom_entrances, [])
        self.assertEqual(build.chain_exits, [])
        self.assertFalse(build.active)

    def test_non_randomizable_links_are_left_alone(self) -> None:
        links = make_links(6)
        links[2].randomizable = False
        build = make_build(links)
        build.begin()
        build.finalize()
        for slot in er.DoorSlot:
            door = er.make_door(2, slot)
            self.assertFalse(
                build.conn_for(door).is_set(),
                "a link outside the shuffle pool was wired",
            )


class TraversabilityTests(unittest.TestCase):
    def test_untraversable_room_becomes_two_dead_ends(self) -> None:
        # Neither side reaches the other, so the room must never be treated as a
        # walk-through: both doors become independent dead ends.
        build = make_build(make_links(4), traversable=lambda link, far: False)
        build.begin()
        entries = {item.entry_door for item in build.subareas}
        for index in range(4):
            self.assertIn(er.make_door(index, er.DoorSlot.SUB_NEAR), entries)
            self.assertIn(er.make_door(index, er.DoorSlot.SUB_FAR), entries)
        for item in build.subareas:
            if not er.door_is_home_side(item.entry_door):
                self.assertEqual(item.other_door, -1)

    def test_one_way_room_is_entered_from_the_side_that_can_cross(self) -> None:
        # Only far -> near works, so the far side must be the entry.
        build = make_build(make_links(3), traversable=lambda link, far: far)
        build.begin()
        for index in range(3):
            item = next(
                item
                for item in build.subareas
                if er.door_link(item.entry_door) == index
                and not er.door_is_home_side(item.entry_door)
            )
            self.assertEqual(er.door_slot(item.entry_door), er.DoorSlot.SUB_FAR)
            self.assertEqual(
                er.door_slot(er.DoorSlot(item.other_door % 4)), er.DoorSlot.SUB_NEAR
            )

    def test_link_without_a_far_door_is_a_dead_end(self) -> None:
        build = make_build(make_links(3, has_far=False))
        build.begin()
        for item in build.subareas:
            if not er.door_is_home_side(item.entry_door):
                self.assertEqual(item.other_door, -1)


class SourcePoolTests(unittest.TestCase):
    def test_unreachable_home_doors_never_seed_a_chain(self) -> None:
        # A door the player cannot walk to is not a root; it is folded into the
        # target pool instead, so something else has to point at it.
        build = make_build(make_links(5), home_reachable=lambda link, out: False)
        build.begin()
        self.assertEqual(build.kingdom_entrances, [])
        entries = {item.entry_door for item in build.subareas}
        for index in range(5):
            self.assertIn(er.make_door(index, er.DoorSlot.HOME_IN), entries)

    def test_commit_refuses_a_source_outside_the_pools(self) -> None:
        build = make_build(make_links(4))
        build.begin()
        target = build.subareas[0].entry_door
        # A sub-side door that is not a chain exit was never proven reachable.
        stray = er.make_door(3, er.DoorSlot.SUB_FAR)
        self.assertNotIn(stray, [door for door, _ in build.unwired_sources()])
        self.assertFalse(build.commit_wiring(stray, target))

    def test_commit_refuses_an_already_wired_target(self) -> None:
        build = make_build(make_links(4))
        build.begin()
        source = build.unwired_sources()[0][0]
        target = build.subareas[0].entry_door
        self.assertTrue(build.commit_wiring(source, target))
        other = build.unwired_sources()[0][0]
        self.assertFalse(build.commit_wiring(other, target))

    def test_a_wired_sub_hands_its_far_door_back_as_a_source(self) -> None:
        build = make_build(make_links(4))
        build.begin()
        source = build.unwired_sources()[0][0]
        item = next(
            item for item in build.subareas if item.other_door >= 0
        )
        self.assertTrue(build.commit_wiring(source, item.entry_door))
        self.assertIn(item.other_door, [door for door, _ in build.unwired_sources()])
        self.assertIn(
            (item.other_door, True),
            build.unwired_sources(),
            "the far door should be flagged as a chain exit",
        )


class NonRootKingdomTests(unittest.TestCase):
    def make_mixed(self) -> list[FakeLink]:
        links = make_links(6)
        # Two links whose home side sits in a kingdom the route never unlocks.
        links[4].home_stage = "PeachWorldHomeStage"
        links[5].home_stage = "Special1WorldHomeStage"
        return links

    def test_non_root_home_doors_are_held_back(self) -> None:
        build = make_build(self.make_mixed())
        build.begin()
        for door in build.kingdom_entrances:
            link = build.links[er.door_link(door)]
            self.assertNotIn(link.home_stage, er.NON_ROOT_HOME_STAGES)

    def test_a_gateway_is_reserved_for_each_non_root_kingdom(self) -> None:
        build = make_build(self.make_mixed())
        build.begin()
        entries = {item.entry_door for item in build.subareas}
        for key in er.NON_ROOT_HOME_STAGES:
            gateway = build.gateway_door[key]
            self.assertGreaterEqual(gateway, 0, key)
            self.assertIn(gateway, entries, f"{key} gateway must be a target")

    def test_wiring_the_gateway_promotes_the_rest(self) -> None:
        links = self.make_mixed()
        # Give Mushroom a second home door so there is something to promote.
        links.append(FakeLink(6, "PeachWorldHomeStage", "Sub6Stage"))
        build = make_build(links)
        build.begin()
        key = "PeachWorldHomeStage"
        self.assertTrue(build.pending_home_doors[key])
        source = build.unwired_sources()[0][0]
        self.assertTrue(build.commit_wiring(source, build.gateway_door[key]))
        self.assertEqual(build.pending_home_doors[key], [])
        self.assertEqual(build.gateway_door[key], -1)


class ModeTests(unittest.TestCase):
    def test_limited_keeps_a_door_inside_its_own_kingdom(self) -> None:
        links = make_links(6)
        for link in links[:3]:
            link.home_stage = "SandWorldHomeStage"
        for link in links[3:]:
            link.home_stage = "SnowWorldHomeStage"
        build = make_build(links, mode="limited")
        build.begin()
        for source, _ in build.unwired_sources():
            source_home = links[er.door_link(source)].home_stage
            for target in build.unwired_targets(source):
                self.assertEqual(links[er.door_link(target)].home_stage, source_home)

    def test_coupled_allows_crossing_kingdoms(self) -> None:
        links = make_links(6)
        for link in links[:3]:
            link.home_stage = "SandWorldHomeStage"
        for link in links[3:]:
            link.home_stage = "SnowWorldHomeStage"
        build = make_build(links, mode="coupled")
        build.begin()
        source = build.unwired_sources()[0][0]
        source_home = links[er.door_link(source)].home_stage
        targets = build.unwired_targets(source)
        self.assertTrue(
            any(links[er.door_link(t)].home_stage != source_home for t in targets)
        )


class OpennessPolicyTests(unittest.TestCase):
    def test_closed_kinds_lose_weight_as_the_seed_opens_up(self) -> None:
        dead_end = [
            er.door_class_weight(er.DoorClass.DEAD_END, level) for level in range(5)
        ]
        self.assertEqual(dead_end, sorted(dead_end, reverse=True))

    def test_cross_kingdom_gains_weight_as_the_seed_opens_up(self) -> None:
        cross = [
            er.door_class_weight(er.DoorClass.CROSS_KINGDOM, level) for level in range(5)
        ]
        self.assertEqual(cross, sorted(cross))

    def test_standard_openness_is_an_even_draw(self) -> None:
        # Index 2 must reduce to the unweighted behaviour the algorithm had
        # before Seed Openness existed.
        self.assertEqual(er.chain_bias(2), (1, 1))
        weights = {
            er.door_class_weight(door_class, 2) for door_class in er.DoorClass
        }
        self.assertEqual(weights, {3})

    def test_long_chains_are_the_less_open_shape(self) -> None:
        # Compact reproduces the retired Long Chains mode (chain-exit heavy) and
        # Open the retired Small Chains mode.
        self.assertGreater(er.chain_bias(1)[0], er.chain_bias(1)[1])
        self.assertLess(er.chain_bias(3)[0], er.chain_bias(3)[1])

    def test_reserve_grows_with_openness(self) -> None:
        reserve = [er.open_door_reserve(level) for level in range(5)]
        self.assertEqual(reserve, sorted(reserve))
        self.assertEqual(er.open_door_reserve(0), 0)

    def test_classify_uses_the_pool_item(self) -> None:
        build = make_build(make_links(4))
        build.begin()
        for item in build.subareas:
            got = build.classify_target(item.entry_door)
            if er.door_is_home_side(item.entry_door):
                self.assertIs(got, er.DoorClass.CROSS_KINGDOM)
            elif item.other_door >= 0:
                self.assertIs(got, er.DoorClass.PASS_THROUGH)
            else:
                self.assertIs(got, er.DoorClass.POCKET)


class RepairTests(unittest.TestCase):
    def test_repair_keeps_the_graph_a_perfect_matching(self) -> None:
        build = make_build(make_links(10), seed=5)
        build.begin()
        build.finalize()
        build.repair_unreachable([1, 2, 3])
        conns = wired_doors(build)
        for door, conn in conns.items():
            partner = er.conn_target_door(conn)
            self.assertIn(partner, conns)
            self.assertEqual(er.conn_target_door(conns[partner]), door)

    def test_repair_is_a_no_op_without_leftover_pairs(self) -> None:
        build = make_build(make_links(4))
        build.begin()
        # Nothing finalized, so no leftover pair is available to break.
        self.assertEqual(build.repair_unreachable([0, 1]), 0)


if __name__ == "__main__":
    unittest.main()
