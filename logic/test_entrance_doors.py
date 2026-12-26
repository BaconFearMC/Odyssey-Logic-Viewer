"""The host door model must be the runtime door model.

These pin the four predicates in logic/entrance_doors.py against the C++ they
mirror, and pin the two places the old id-based heuristic got the wrong answer:
a link with no enterable home side at all, and a landing-only ReturnSpawn that
is a routing surface without being a poolable source.
"""

from __future__ import annotations

import csv
import unittest
from types import SimpleNamespace

import entrance_doors
import entrance_rando as er
import randomizer_logic as rl


def find_link(home_stage: str, home_entrance_in: str, sub_stage: str) -> int:
    with entrance_doors.ENTRANCE_LINKS.open(newline="", encoding="utf-8-sig") as handle:
        for index, row in enumerate(csv.DictReader(handle)):
            if (
                row["home_stage"] == home_stage
                and row["home_entrance_in"] == home_entrance_in
                and row["sub_stage"] == sub_stage
            ):
                return index
    raise AssertionError(f"no {home_stage}/{home_entrance_in} -> {sub_stage} link")


class DoorFlagTests(unittest.TestCase):
    def setUp(self) -> None:
        self.flags = entrance_doors.load_door_flags()

    def test_flags_cover_every_template_row(self) -> None:
        with entrance_doors.ENTRANCE_LINKS.open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(self.flags), len(rows))
        for index, entry in enumerate(self.flags):
            self.assertEqual(entry.link_index, index)

    def test_an_enterable_home_out_is_always_a_surface(self) -> None:
        # isHomeOutEnterable requires DoorSideBehavior_Door, and Door is not
        # SameSide, so the enterable set is a subset of the surface set. A
        # violation means the two predicates have drifted apart.
        for entry in self.flags:
            if entry.home_out_enterable:
                self.assertTrue(
                    entry.home_out_surface,
                    f"link {entry.link_index} is enterable but not a surface",
                )

    def test_excluded_links_offer_no_doors(self) -> None:
        # isRuntimeUsableLink gates both enterable predicates on Active/Vanilla.
        with entrance_doors.ENTRANCE_LINKS.open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            rows = list(csv.DictReader(handle))
        excluded = [
            index
            for index, row in enumerate(rows)
            if (row.get("status") or "").strip().lower() == "excluded"
        ]
        self.assertTrue(excluded, "expected the template to carry excluded rows")
        for index in excluded:
            self.assertFalse(self.flags[index].home_in_enterable)
            self.assertFalse(self.flags[index].home_out_enterable)

    def test_a_link_with_no_home_endpoint_has_no_home_in_door(self) -> None:
        # The Jaxi/Sphinx return: its home_entrance_in column is populated, so
        # the retired "non-empty id means a door" heuristic handed it a HomeIn
        # source, but homeInEndpoint is -1 and the runtime skips it entirely.
        index = find_link(
            "SandWorldHomeStage", "run00return", "SandWorldSphinxExStage"
        )
        self.assertFalse(self.flags[index].home_in_enterable)

    def test_a_return_spawn_is_a_surface_but_not_a_source(self) -> None:
        # The distinction the single old predicate could not express: the
        # sub-area exit surfaces here (vanilla routing must point at it) but the
        # player can never walk in through it (the pools must not hand it out).
        index = find_link(
            "CapWorldHomeStage", "PushBlockExStageEnt", "PushBlockExStage"
        )
        self.assertTrue(self.flags[index].home_out_surface)
        self.assertFalse(self.flags[index].home_out_enterable)


class BuildDoorModelTests(unittest.TestCase):
    """The build has to ASK, rather than assume every link has a home-in door."""

    class Link:
        def __init__(self, index: int) -> None:
            self.link_index = index
            self.home_stage = f"Home{index}Stage"
            self.sub_stage = f"Sub{index}Stage"
            self.kingdom = "Cap Kingdom"

    def make_build(self, *, home_in, home_out, surface, far) -> er.EntranceBuild:
        links = [self.Link(index) for index in range(3)]
        return er.EntranceBuild(
            links,
            rl.Rng(1, "Entrance"),
            openness_level=2,
            mode="coupled",
            is_randomizable=lambda link: True,
            has_far_door=far,
            has_home_in_door=home_in,
            has_home_out_door=home_out,
            has_home_out_surface=surface,
            home_side_reachable=lambda link, out: True,
            sub_traversable=lambda link, far_side: True,
            sub_has_locations=lambda link: True,
        )

    def test_a_non_enterable_home_in_is_not_poolable(self) -> None:
        build = self.make_build(
            home_in=lambda link: link.link_index != 1,
            home_out=lambda link: False,
            surface=lambda link: False,
            far=lambda link: False,
        )
        build.begin()
        self.assertTrue(
            build.is_door_independently_poolable(er.make_door(0, er.DoorSlot.HOME_IN))
        )
        self.assertFalse(
            build.is_door_independently_poolable(er.make_door(1, er.DoorSlot.HOME_IN))
        )

    def test_a_non_enterable_home_in_never_seeds_a_chain(self) -> None:
        build = self.make_build(
            home_in=lambda link: link.link_index != 1,
            home_out=lambda link: False,
            surface=lambda link: False,
            far=lambda link: False,
        )
        build.begin()
        excluded = er.make_door(1, er.DoorSlot.HOME_IN)
        self.assertNotIn(excluded, build.kingdom_entrances)
        # ...and it is not folded in as a dead end either: the door simply does
        # not exist, exactly as buildPools continues past it.
        self.assertNotIn(excluded, [item.entry_door for item in build.subareas])

    def test_vanilla_routing_uses_the_surface_not_the_source(self) -> None:
        # A dead-end sub whose only exit lands on a ReturnSpawn: vanilla routing
        # must send the near door to HOME_OUT even though HOME_OUT is unusable
        # as a shuffle source. Mirrors EntranceRando::vanillaConnForDoor.
        build = self.make_build(
            home_in=lambda link: True,
            home_out=lambda link: False,
            surface=lambda link: True,
            far=lambda link: False,
        )
        conn = build.vanilla_conn(er.make_door(0, er.DoorSlot.SUB_NEAR))
        self.assertEqual(conn.kind, er.ConnKind.HOME_OUT)
        # With a far door present the far side takes the surface instead.
        build = self.make_build(
            home_in=lambda link: True,
            home_out=lambda link: False,
            surface=lambda link: True,
            far=lambda link: True,
        )
        self.assertEqual(
            build.vanilla_conn(er.make_door(0, er.DoorSlot.SUB_NEAR)).kind,
            er.ConnKind.HOME_IN,
        )
        self.assertEqual(
            build.vanilla_conn(er.make_door(0, er.DoorSlot.SUB_FAR)).kind,
            er.ConnKind.HOME_OUT,
        )



class SharedIdFarDoorTests(unittest.TestCase):
    """Two exits, one ChangeStageId: the far door comes from the door data."""

    LINKS = (
        ("LavaWorldHomeStage", "ForkEX", "ForkExStage"),
        ("BossRaidWorldHomeStage", "BossRaidWorldEx01_Eixt", "DotTowerExStage"),
        ("CityWorldHomeStage", "tenjo", "PoleGrabCeilExStage"),
    )

    def test_each_has_a_far_door_on_its_own_placement(self) -> None:
        text = entrance_doors.ENTRANCE_DB2.read_text(encoding="utf-8", errors="replace")
        links = entrance_doors._read_links(text, entrance_doors.ENTRANCE_DB2)
        for home_stage, entrance, sub_stage in self.LINKS:
            index = find_link(home_stage, entrance, sub_stage)
            self.assertTrue(entrance_doors.door_flags_for(index).far_door, sub_stage)
            row = links[index]
            self.assertEqual(row[4], row[5], sub_stage)  # one id for both sub doors
            self.assertNotEqual(row[8], row[9], sub_stage)  # two placements

    def test_the_logic_follows_the_door_data_not_the_ids(self) -> None:
        with entrance_doors.ENTRANCE_LINKS.open(newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        for index, row in enumerate(rows):
            ids_differ = bool(row["sub_entrance_out"]) and row["sub_entrance_out"] != row["sub_entrance_in"]
            far = rl.entrance_has_far_door(SimpleNamespace(link_index=index))
            shared = (row["home_stage"], row["home_entrance_in"], row["sub_stage"]) in self.LINKS
            # Everywhere else the old id test and the door data agree.
            self.assertEqual(far, ids_differ or shared, row["sub_stage"])


if __name__ == "__main__":
    unittest.main()
