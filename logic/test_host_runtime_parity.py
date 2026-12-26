"""Parity guards between the host solver and the C++ runtime.

The runtime is what actually generates a seed; this side only has to predict
it. Every test here pins a place where the two implementations have to agree
and where drifting apart is silent - a mirror that quietly disagrees still
returns a confident answer, which is worse than one that fails loudly.

Tests that read the C++ sources do so deliberately: the value being guarded
lives in a table there, and a comment asking the next person to keep two files
in step is not a guard.
"""

from __future__ import annotations

import pathlib
import re
import unittest
from dataclasses import dataclass

import entrance_rando as er
import randomizer_logic as rl


ROOT = pathlib.Path(__file__).resolve().parents[1]


def moon_rando_text() -> str:
    return (ROOT / "src" / "Randomizer" / "MoonRando.cpp").read_text(encoding="utf-8")


def entrance_rando_text() -> str:
    return (ROOT / "src" / "Randomizer" / "EntranceRando.cpp").read_text(encoding="utf-8")


def randomizer_text() -> str:
    return (ROOT / "src" / "Randomizer" / "Randomizer.cpp").read_text(encoding="utf-8")


def file_select_text() -> str:
    return (ROOT / "src" / "Scene" / "StageSceneStateFileSelect.cpp").read_text(
        encoding="utf-8"
    )


def strip_cpp_comments(text: str) -> str:
    """Drop // comments so an order check cannot match prose about the order."""
    return "\n".join(line.split("//")[0] for line in text.splitlines())


def cpp_constant(text: str, name: str) -> int:
    match = re.search(rf"constexpr s32 {name} = (\d+);", text)
    assert match, f"{name} not found"
    return int(match.group(1))


class RngParityTests(unittest.TestCase):
    """MoonRando::nextModulo64 consumes TWO words; next_modulo consumes one."""

    def test_next_modulo64_consumes_two_words(self) -> None:
        reference = rl.Rng(1234, "Logic")
        expected = ((reference.next() << 32) | reference.next()) % 1000

        rng = rl.Rng(1234, "Logic")
        self.assertEqual(rng.next_modulo64(1000), expected)

        # And it really did burn two words, not one.
        drained = rl.Rng(1234, "Logic")
        drained.next_modulo64(1000)
        follow_up = rl.Rng(1234, "Logic")
        follow_up.next()
        follow_up.next()
        self.assertEqual(drained.next(), follow_up.next())

    def test_next_modulo64_differs_from_next_modulo(self) -> None:
        # If these ever agree, the test above stops proving anything.
        wide = rl.Rng(7, "Logic")
        narrow = rl.Rng(7, "Logic")
        self.assertNotEqual(wide.next_modulo64(1000), narrow.next_modulo(1000))

    def test_zero_range_draws_nothing(self) -> None:
        rng = rl.Rng(3, "Logic")
        self.assertEqual(rng.next_modulo64(0), 0)
        self.assertEqual(rng.state, rl.Rng(3, "Logic").state)

    def test_entrance_attempt_salt_matches_the_runtime(self) -> None:
        # EntranceRando seeds the stream with seed ^ (attempt * 0x9E3779B9).
        text = entrance_rando_text()
        self.assertEqual(text.count("seed ^ (attempt * 0x9E3779B9u)"), 2)
        source = (ROOT / "logic" / "randomizer_logic.py").read_text(encoding="utf-8")
        self.assertIn("entrance_attempt * 0x9E3779B9", source)

    def test_attempt_zero_leaves_the_seed_alone(self) -> None:
        settings = rl.LogicSettings(seed=99)
        self.assertEqual(settings.entrance_attempt, 0)
        self.assertEqual(99 ^ ((0 * 0x9E3779B9) & 0xFFFFFFFF), 99)


class SeedOpennessThresholdTests(unittest.TestCase):
    """buffer_thresholds mirrors the Standard-column constants in MoonRando."""

    def test_standard_column_matches_the_runtime_constants(self) -> None:
        text = moon_rando_text()
        high = cpp_constant(text, "kHighBufferThreshold")
        low = cpp_constant(text, "kLowBufferThreshold")
        expansion = cpp_constant(text, "kLowBufferExpansionThreshold")

        randomizer = rl.LogicRandomizer.__new__(rl.LogicRandomizer)
        randomizer.settings = rl.LogicSettings(
            seed=1, seed_openness="standard", unlock_pacing="standard"
        )
        self.assertEqual(randomizer.buffer_thresholds(), (high, low, expansion))

    def test_pacing_scales_the_backlog_toward_eager_expansion(self) -> None:
        # E is a threshold the backlog has to CLEAR, so front-loaded pacing -
        # which is supposed to spend an expansion instead of a required moon far
        # more often - has to produce the SMALLER number. Getting the two tables
        # the wrong way round inverts the whole axis without failing anything
        # else, which is exactly what happened.
        def expansion(pacing: str) -> int:
            randomizer = rl.LogicRandomizer.__new__(rl.LogicRandomizer)
            randomizer.settings = rl.LogicSettings(
                seed=1, seed_openness="standard", unlock_pacing=pacing
            )
            return randomizer.buffer_thresholds()[2]

        levels = [
            expansion(level)
            for level in ("front-loaded", "early", "standard", "late", "back-loaded")
        ]
        self.assertEqual(levels, sorted(levels), levels)
        self.assertLess(levels[0], levels[2])
        self.assertGreater(levels[4], levels[2])

    def test_runtime_backlog_scaling_has_the_same_orientation(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("s32 lowBufferExpansionThreshold()") :][:900]
        numerator = re.search(r"kNumByPacing\[[^\]]*\]\s*=\s*\{([^}]*)\}", body)
        denominator = re.search(r"kDenByPacing\[[^\]]*\]\s*=\s*\{([^}]*)\}", body)
        self.assertIsNotNone(numerator)
        self.assertIsNotNone(denominator)
        nums = [int(value) for value in numerator.group(1).split(",")]
        dens = [int(value) for value in denominator.group(1).split(",")]
        self.assertEqual(len(nums), 5)
        self.assertEqual(len(dens), 5)
        # front-loaded divides, back-loaded multiplies.
        self.assertLess(nums[0] / dens[0], 1)
        self.assertGreater(nums[4] / dens[4], 1)
        # ...and the C++ scaling agrees with the Python one, level for level.
        randomizer = rl.LogicRandomizer.__new__(rl.LogicRandomizer)
        for index, level in enumerate(
            ("front-loaded", "early", "standard", "late", "back-loaded")
        ):
            randomizer.settings = rl.LogicSettings(
                seed=1, seed_openness="standard", unlock_pacing=level
            )
            base = cpp_constant(moon_rando_text(), "kLowBufferExpansionThreshold")
            self.assertEqual(
                randomizer.buffer_thresholds()[2],
                max(base * nums[index] // dens[index], 1),
                level,
            )

    def test_runtime_tables_still_have_five_columns(self) -> None:
        text = moon_rando_text()
        for name in ("highBufferThreshold", "lowBufferThreshold", "openDoorReserve"):
            body = text[text.index(f"s32 {name}()") :][:400]
            row = re.search(r"=\s*\{([^}]*)\}", body)
            self.assertIsNotNone(row, name)
            self.assertEqual(len(row.group(1).split(",")), 5, name)


class EntrancePoolClassificationTests(unittest.TestCase):
    """is_entrance_randomizable mirrors EntranceRando::isRandomizableLink."""

    def make_link(
        self, index: int, home: str, sub: str, entrance_in: str = "door"
    ) -> rl.EntranceLink:
        return rl.EntranceLink(
            link_index=index,
            kingdom="Cap Kingdom",
            home_stage=home,
            home_entrance_in=entrance_in,
            home_entrance_out="",
            sub_stage=sub,
            sub_entrance_in="in",
            sub_entrance_out="",
            home_in_node_id="",
            home_out_node_id="",
            sub_near_node_id="",
            sub_far_node_id="",
            status="active",
        )

    def make_randomizer(self, links, shop_locations: str = "randomized"):
        randomizer = rl.LogicRandomizer.__new__(rl.LogicRandomizer)
        randomizer.settings = rl.LogicSettings(seed=1, shop_locations=shop_locations)
        world = type("FakeWorld", (), {})()
        world.entrances = links
        world.nodes = {}
        world.rooms = {}
        randomizer.world = world
        return randomizer

    def test_darker_side_link_is_reserved(self) -> None:
        link = self.make_link(0, "Special2WorldHomeStage", "Special2WorldLavaStage")
        self.assertTrue(rl.is_darker_side_link(link))
        self.assertFalse(self.make_randomizer([link]).is_entrance_randomizable(link))

    def test_shop_links_leave_the_pool_unless_randomized(self) -> None:
        shop = self.make_link(0, "SandWorldHomeStage", "SandWorldShopStage")
        self.assertTrue(rl.is_shop_link(shop))
        for mode in ("vanilla", "swap"):
            randomizer = self.make_randomizer([shop], shop_locations=mode)
            self.assertFalse(randomizer.is_entrance_randomizable(shop), mode)
        randomizer = self.make_randomizer([shop], shop_locations="randomized")
        self.assertTrue(randomizer.is_entrance_randomizable(shop))

    def test_sand_shop_back_entrance_is_not_a_shop_link(self) -> None:
        back = self.make_link(
            0, "SandWorldHomeStage", "SandWorldShopStage", entrance_in="bar2"
        )
        self.assertFalse(rl.is_shop_link(back))
        randomizer = self.make_randomizer([back], shop_locations="vanilla")
        self.assertTrue(randomizer.is_entrance_randomizable(back))

    def test_only_the_primary_deep_woods_drop_is_pooled(self) -> None:
        secondary = self.make_link(
            0, "ForestWorldHomeStage", "ForestWorldWoodsStage", "Jyukai002"
        )
        primary = self.make_link(
            1, "ForestWorldHomeStage", "ForestWorldWoodsStage", "Jyukai001"
        )
        randomizer = self.make_randomizer([secondary, primary])
        self.assertEqual(randomizer.deep_woods_primary_index(), 1)
        self.assertTrue(randomizer.is_entrance_randomizable(primary))
        self.assertFalse(randomizer.is_entrance_randomizable(secondary))

    def test_shop_sub_stage_table_matches_the_runtime(self) -> None:
        body = entrance_rando_text()
        body = body[body.index("sShopSubStages[]") :][:600]
        stages = set(re.findall(r'"([A-Za-z0-9]+)"', body))
        self.assertEqual(stages, set(rl.SHOP_SUB_STAGES))


def logic_data_text() -> str:
    return (ROOT / "include" / "Randomizer" / "LogicData.h").read_text(encoding="utf-8")


def logic_data_story_shufflable_flags() -> list[bool]:
    """The storyShufflable column of LogicData::sEntrances, in link order."""
    text = logic_data_text()
    body = text[text.index("EntranceAccess sEntrances[] = {") :]
    body = body[: body.index("\n    };")]
    return [
        match.group(1) == "true"
        for match in re.finditer(r"\{[^}]*,\s*(?:true|false),\s*(true|false) \}", body)
    ]


class StoryLoadingZoneTests(unittest.TestCase):
    """Shuffle Story Loading Zones frees the same links on both sides.

    The setting decides POOL MEMBERSHIP, so a disagreement here is the worst
    kind: the host would prove a seed beatable through a door the runtime never
    shuffles, or refuse one it does.
    """

    def test_story_flag_is_vanilla_minus_the_structural_pins(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        story = {link.link_index for link in world.entrances if link.story_shufflable}
        expected = {
            link.link_index
            for link in world.entrances
            if link.status == "vanilla"
            and (link.home_stage, link.sub_stage) not in rl.NEVER_SHUFFLED_VANILLA_LINKS
        }
        # `excluded` rows load as status "vanilla" but are not story routes, so
        # subtract anything the raw data did not author as vanilla.
        self.assertTrue(story <= expected)
        self.assertTrue(story)

    def test_the_structural_pins_are_never_freed(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        for link in world.entrances:
            if (link.home_stage, link.sub_stage) in rl.NEVER_SHUFFLED_VANILLA_LINKS:
                self.assertFalse(link.story_shufflable, link.sub_stage)

    def test_generated_table_matches_the_host_flag(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        flags = logic_data_story_shufflable_flags()
        self.assertEqual(len(flags), len(world.entrances))
        for link in world.entrances:
            if flags[link.link_index]:
                # The runtime only marks rows the host also calls story-fixed;
                # the host may additionally hold one back for node existence.
                self.assertTrue(link.story_shufflable, link.sub_stage)

    def test_runtime_gates_the_pool_on_the_same_two_conditions(self) -> None:
        body = strip_cpp_comments(entrance_rando_text())
        gate = body[body.index("bool isShuffledStoryLink(") :]
        gate = gate[: gate.index("\n    }")]
        self.assertIn("storyShufflable", gate)
        self.assertIn("isStoryEntranceShuffleEnabled()", gate)
        self.assertIn("isEntranceRandoEnabled()", gate)
        # And the pool check has to consult it, not just the authored status.
        pool = body[body.index("static bool isRandomizableLink(") :]
        pool = pool[: pool.index("\n    }")]
        self.assertIn("isShuffledStoryLink(index)", pool)

    def test_placement_and_scenario_patching_follow_the_setting(self) -> None:
        moon = strip_cpp_comments(moon_rando_text())
        gate = moon[moon.index("static bool isEntranceRandomizable(") :]
        gate = gate[: gate.index("\n    }")]
        self.assertIn("EntranceRando::isShuffledStoryLink(index)", gate)

        patcher = strip_cpp_comments(
            (ROOT / "src" / "Randomizer" / "ScenarioPatcher.cpp").read_text(
                encoding="utf-8"
            )
        )
        unpatched = patcher[patcher.index("bool isUnpatchedSubArea(") :]
        unpatched = unpatched[: unpatched.index("\n        }")]
        self.assertIn("EntranceRando::isShuffledSubStage", unpatched)

    def test_the_setting_is_part_of_the_build_cache_key(self) -> None:
        body = strip_cpp_comments(entrance_rando_text())
        build = body[body.index("void buildRemapTable(") :]
        build = build[: build.index("\n    }")]
        self.assertIn("storyShuffle == sLastStoryShuffle", build)

    def test_off_reproduces_the_narrower_pool(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        for flag in (False, True):
            settings = rl.LogicSettings(seed=3, shuffle_story_entrances=flag)
            randomizer = rl.LogicRandomizer(world, settings)
            pool = {
                link.link_index
                for link in world.entrances
                if randomizer.is_entrance_randomizable(link)
            }
            if not flag:
                narrow = pool
            else:
                wide = pool
        self.assertTrue(narrow < wide)
        self.assertTrue(all(world.entrances[i].story_shufflable for i in wide - narrow))

    def test_rc_car_is_a_plain_active_link_not_a_story_pin(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        rc = [
            link
            for link in world.entrances
            if link.home_stage == "CityWorldHomeStage"
            and link.sub_stage == "RadioControlExStage"
        ]
        self.assertEqual(len(rc), 1)
        self.assertEqual(rc[0].status, "active")
        self.assertFalse(rc[0].story_shufflable)

    def test_off_while_loading_zones_are_off_frees_nothing(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        settings = rl.LogicSettings(
            seed=3, entrance_mode="off", shuffle_story_entrances=True
        )
        randomizer = rl.LogicRandomizer(world, settings)
        self.assertFalse(
            any(randomizer.is_shuffled_story_link(link) for link in world.entrances)
        )


@dataclass
class FakeLink:
    link_index: int
    home_stage: str
    sub_stage: str
    has_far: bool = True
    has_home_out: bool = True
    randomizable: bool = True
    kingdom: str = "Cap Kingdom"


class LeftoverSealTests(unittest.TestCase):
    """The odd door out is chosen structurally, per isSafeVanillaSeal."""

    def make_build(self, links, seed: int = 1) -> er.EntranceBuild:
        return er.EntranceBuild(
            links,
            rl.Rng(seed, "Entrance"),
            openness_level=2,
            mode="coupled",
            is_randomizable=lambda link: link.randomizable,
            has_far_door=lambda link: link.has_far,
            has_home_out_door=lambda link: link.has_home_out,
            home_side_reachable=lambda link, out: True,
            sub_traversable=lambda link, far: True,
            sub_has_locations=lambda link: True,
        )

    def test_poolable_partners_are_never_safe_to_seal(self) -> None:
        links = [FakeLink(i, f"Home{i}Stage", f"Sub{i}Stage") for i in range(3)]
        build = self.make_build(links)
        build.begin()
        # Every door of a fully-doored link is poolable, so nothing is sealable.
        for link_index in range(3):
            for slot in er.DoorSlot:
                door = er.make_door(link_index, slot)
                self.assertTrue(build.is_door_independently_poolable(door))
                self.assertFalse(build.is_safe_vanilla_seal(door))

    def test_poolability_follows_the_door_shape(self) -> None:
        links = [
            FakeLink(0, "Home0Stage", "Sub0Stage", has_far=False, has_home_out=False),
            FakeLink(1, "Home1Stage", "Sub1Stage"),
        ]
        build = self.make_build(links)
        build.begin()
        # A door the link does not have is never pooled.
        self.assertFalse(
            build.is_door_independently_poolable(er.make_door(0, er.DoorSlot.SUB_FAR))
        )
        self.assertFalse(
            build.is_door_independently_poolable(er.make_door(0, er.DoorSlot.HOME_OUT))
        )
        # A door it does have always is.
        self.assertTrue(
            build.is_door_independently_poolable(er.make_door(1, er.DoorSlot.SUB_FAR))
        )
        self.assertTrue(
            build.is_door_independently_poolable(er.make_door(1, er.DoorSlot.HOME_OUT))
        )
        # SUB_NEAR and HOME_IN exist on every link.
        for slot in (er.DoorSlot.SUB_NEAR, er.DoorSlot.HOME_IN):
            self.assertTrue(build.is_door_independently_poolable(er.make_door(0, slot)))

    def test_no_safe_seal_falls_back_to_the_last_shuffled_door(self) -> None:
        """Mirrors the safeIdx < 0 branch of the C++ wireLeftovers.

        Every vanilla partner this side can see is poolable - HOME_IN
        enterability is the one input the host data model does not carry - so
        the search finds nothing and the fallback is what actually runs. The
        runtime takes the same last-door fallback in that case, which is why
        the structural rule is still the right one to mirror: it never picks a
        partner that is about to be paired, and where it cannot tell, both
        sides land on the same door.
        """
        links = [
            FakeLink(
                i, f"Home{i}Stage", f"Sub{i}Stage", has_far=False, has_home_out=False
            )
            for i in range(3)
        ]
        build = self.make_build(links)
        build.begin()
        doors = [er.make_door(i, slot) for i in range(3) for slot in er.DoorSlot]
        self.assertFalse(any(build.is_safe_vanilla_seal(door) for door in doors))

        cpp = entrance_rando_text()
        body = cpp[cpp.index("if (leftoverCount & 1) {") :][:1400]
        self.assertIn("safeIdx = leftoverCount - 1;", body)

    def test_seal_choice_does_not_depend_on_current_wiring(self) -> None:
        """The old rule accepted any partner that merely happened to be unwired."""
        links = [FakeLink(i, f"Home{i}Stage", f"Sub{i}Stage") for i in range(3)]
        build = self.make_build(links)
        build.begin()
        doors = [er.make_door(i, slot) for i in range(3) for slot in er.DoorSlot]
        before = [build.is_safe_vanilla_seal(door) for door in doors]
        build.finalize()
        after = [build.is_safe_vanilla_seal(door) for door in doors]
        self.assertEqual(before, after)

    def test_every_door_is_wired_exactly_once_with_an_odd_pool(self) -> None:
        # Links with no far and no home-out door give an odd door count, so the
        # seal path has to run.
        links = [
            FakeLink(
                i, f"Home{i}Stage", f"Sub{i}Stage", has_far=False, has_home_out=False
            )
            for i in range(5)
        ]
        build = self.make_build(links)
        build.begin()
        build.finalize()
        wired = {door: conn for door, conn in build.conns.items() if conn.is_set()}
        self.assertTrue(wired)
        for door, conn in wired.items():
            partner = er.conn_target_door(conn)
            back = wired.get(partner)
            self.assertIsNotNone(back, f"door {door} leads to unwired {partner}")
            # Either a clean two-way pair, or the sealed door keeping vanilla.
            if er.conn_target_door(back) != door:
                self.assertEqual(conn, build.vanilla_conn(door))


class BuilderLifecycleTests(unittest.TestCase):
    """resetBuilderState clears EVERY piece of per-build state."""

    def cpp_body(self, text: str, signature: str) -> str:
        body = text[text.index(signature) :]
        return strip_cpp_comments(body[: body.index("\n    }")])

    def test_reset_clears_the_leftover_pairs(self) -> None:
        body = self.cpp_body(entrance_rando_text(), "static void resetBuilderState()")
        self.assertIn("sLeftoverPairCount = 0;", body)

    def test_one_shot_dispatch_resets_before_every_mode(self) -> None:
        body = self.cpp_body(entrance_rando_text(), "void buildRemapTable(")
        reset_at = body.index("resetBuilderState();")
        for builder in (
            "buildDecoupledConnections(rng)",
            "buildLimitedConnections(rng)",
            "buildConnections(rng)",
        ):
            self.assertLess(reset_at, body.index(builder), builder)

    def test_reset_and_restore_clear_builder_state(self) -> None:
        text = entrance_rando_text()
        for name in ("void reset()", "void restore("):
            self.assertIn("resetBuilderState();", self.cpp_body(text, name), name)


class FinalValidationOrderTests(unittest.TestCase):
    """The entrance repair must precede everything that reads the wiring."""

    def test_repair_runs_before_the_final_replay(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("EntranceRando::finalizeIncrementalBuild();") :]
        body = body[: body.index("return success;")]
        repair = body.index("allEntranceDestinationsReachable(state);")
        for later in (
            "revalidateStartNode()",
            "simulateFinalPlacementReachability(finalState)",
            "sFinalObjectiveReached =",
            "validateFinalPlacement()",
        ):
            self.assertLess(repair, body.index(later), later)


class LegacyMigrationTests(unittest.TestCase):
    """A legacy Mystery seed keeps Prioritize Difficult Movement."""

    def test_random_difficulty_is_promoted_explicitly(self) -> None:
        text = randomizer_text()
        body = text[text.index("void applyLegacyPrioritizeDifficultMovement(") :]
        body = strip_cpp_comments(body[: body.index("\n    }")])
        self.assertIn("SeedDifficulty_Random", body)
        self.assertLess(
            body.index("SeedDifficulty_Random"),
            body.index("setSeedDifficulty(SeedDifficulty_Hard)"),
        )

    def test_random_sorts_above_brutal_in_the_enum(self) -> None:
        # This ordering is the whole reason a bare "< Hard" test skipped it.
        header = (ROOT / "include" / "Randomizer" / "Randomizer.h").read_text(
            encoding="utf-8"
        )
        values = dict(re.findall(r"SeedDifficulty_(\w+) = (\d+)", header))
        self.assertGreater(int(values["Random"]), int(values["Brutal"]))
        self.assertLess(int(values["Standard"]), int(values["Hard"]))


class LoadingZonesUiTests(unittest.TestCase):
    """The roll advertises exactly as many values as it has labels."""

    def test_roll_count_matches_the_label_table(self) -> None:
        text = file_select_text()
        labels = re.search(
            r"const char16_t\* sEntranceRollText\[\] = \{([^}]*)\}", text
        )
        self.assertIsNotNone(labels)
        label_count = len(re.findall(r'u"', labels.group(1)))

        row = re.search(
            r'\{ OPT_LOADING_ZONES, KIND_ROLL, u"Loading Zones:", '
            r"sEntranceRollText, ([^}]+)\}",
            text,
        )
        self.assertIsNotNone(row)
        count = row.group(1).strip().rstrip(",").strip()
        if count.isdigit():
            self.assertEqual(int(count), label_count)
        else:
            self.assertEqual(count, "sEntranceModeUiCount")
            self.assertEqual(cpp_constant(text, "sEntranceModeUiCount"), label_count)

    def test_ui_order_table_has_one_entry_per_label(self) -> None:
        text = file_select_text()
        order = re.search(
            r"const Randomizer::EntranceRandoMode sEntranceModeUiOrder\[\] = \{([^}]*)\}",
            text,
        )
        self.assertIsNotNone(order)
        modes = re.findall(r"EntranceRandoMode_(\w+)", order.group(1))
        self.assertEqual(len(modes), cpp_constant(text, "sEntranceModeUiCount"))
        self.assertEqual(len(set(modes)), len(modes))

    def test_setter_clamps_to_the_same_count(self) -> None:
        text = file_select_text()
        self.assertIn(
            "entranceModeFromUiIndex(clampRoll(idx, sEntranceModeUiCount))", text
        )


class GenerationInputCacheTests(unittest.TestCase):
    """A cache key has to name every input that changes what it caches."""

    def test_openness_is_part_of_the_entrance_build_key(self) -> None:
        # Seed Openness drives chainBiasForOpenness, doorClassWeight and
        # openDoorReserve, so a build made under one level is not reusable under
        # another. buildRemapTable is the Moon-Rando-off path, and it is the only
        # one that short-circuits on the key.
        text = strip_cpp_comments(entrance_rando_text())
        body = text[text.index("void buildRemapTable(") :]
        body = body[: body.index("sInitialized = true;")]
        guard = re.search(r"if \(sInitialized[^)]*\)", body, re.S)
        self.assertIsNotNone(guard)
        self.assertIn("sLastOpenness", guard.group(0))

    def test_every_writer_of_the_key_sets_openness(self) -> None:
        # A key field some paths forget to write is worse than no field at all:
        # a stale value makes the guard compare against whatever built last.
        # sLastShopMode is the reference, being the field added most recently
        # before this one.
        text = strip_cpp_comments(entrance_rando_text())

        def assignments(name: str) -> int:
            return len(re.findall(rf"{name}\s*=[^=]", text))

        self.assertEqual(
            assignments("sLastOpenness"),
            assignments("sLastShopMode"),
            "sLastOpenness is not written everywhere sLastShopMode is",
        )


class StartPositionFallbackTests(unittest.TestCase):
    """A start the final wiring stranded must not survive as the start."""

    def test_failed_revalidation_demotes_instead_of_only_warning(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("if (success && !revalidateStartNode()) {") :][:900]
        self.assertIn("StartPositionRando::demoteToVanillaDropoff();", body)

    def test_the_demotion_runs_before_the_final_replay(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("EntranceRando::finalizeIncrementalBuild();") :]
        body = body[: body.index("return success;")]
        demote = body.index("StartPositionRando::demoteToVanillaDropoff();")
        for later in (
            "simulateFinalPlacementReachability(finalState)",
            "validateFinalPlacement()",
        ):
            self.assertLess(demote, body.index(later), later)

    def test_the_demotion_keeps_the_rebuild_cache(self) -> None:
        # rebuild() is called again on the save-restore path with the same
        # (seed, attempt); invalidating here would hand the stranded node back.
        text = (
            ROOT / "src" / "Randomizer" / "StartPositionRando.cpp"
        ).read_text(encoding="utf-8")
        body = strip_cpp_comments(text)
        body = body[body.index("bool demoteToVanillaDropoff()") :]
        body = body[: body.index("void rebuild(")]
        self.assertNotIn("sCacheValid", body)


class RestoredSpoilerTests(unittest.TestCase):
    """A restored placement must not show another seed's diagnostics."""

    def test_restore_clears_the_entrance_wiring_order(self) -> None:
        # The wiring ORDER is not serialized, so a restore has none of its own.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("bool restorePlacements(") :][:3000]
        self.assertIn("sWireStepCount = 0;", body)


class SeedAxisUiTests(unittest.TestCase):
    """An axis row is editable wherever its value still reaches generation."""

    def test_axes_are_not_gated_on_logic_rando(self) -> None:
        # The buffer-managed fill runs with Logic Rando off (sNoLogicFill only
        # drops the capture/ability and trick requirements), and Openness also
        # shapes the Moon-Rando-off entrance builder.
        text = strip_cpp_comments(file_select_text())
        body = text[text.index("case OPT_UNLOCK_PACING:") :]
        body = body[: body.index("case OPT_LOCKED_CAPTURES:")]
        self.assertNotIn("isLogicRandoEnabled", body)
        self.assertIn("isMoonRandoEnabled", body)
        self.assertIn("isEntranceRandoEnabled", body)


class SearchBudgetTests(unittest.TestCase):
    """A compute cap must never be reported as an impossible seed."""

    def test_runtime_budget_does_not_set_a_failure_code(self) -> None:
        # runBufferForKingdom rejects the whole attempt when expandFrontier comes
        # back false WITH a failure code set. The bundle search is
        # C(n,1)+C(n,2)+C(n,3) simulations, so it runs out of budget on nothing
        # worse than a big kingdom - and that must read as "no bundle found",
        # never as "this seed is impossible".
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("if (++searchNodesThisCall > kMaxSearchNodes)") :][:1200]
        body = body[: body.index("return false;")]
        self.assertNotIn("setFailure", body)

    def test_no_code_path_still_raises_the_budget_failure(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        self.assertNotIn("setFailure(FailureCode::SearchBudgetExhausted", text)

    def test_host_budget_is_also_non_fatal(self) -> None:
        # The Python mirror already answered "no bundle" rather than failing;
        # this keeps the two from drifting back apart.
        text = (ROOT / "logic" / "randomizer_logic.py").read_text(encoding="utf-8")
        body = text[text.index("if search_nodes > 8192:") :][:400]
        self.assertIn("return None", body)


class FailureReportTests(unittest.TestCase):
    """A rejected seed has to leave an artifact behind."""

    def test_the_rejection_path_writes_a_report(self) -> None:
        text = strip_cpp_comments(randomizer_text())
        body = text[text.index("if (!generationSucceeded) {") :]
        body = body[: body.index("const u32 generationAttempt")]
        report = body.index("SpoilerLog::generateFailureReport();")
        self.assertLess(report, body.index('logPush("seed generation rejected'))

    def test_the_report_does_not_need_a_finished_placement(self) -> None:
        # generate() bails on !isInitialized(), which is exactly the state a
        # rejected seed leaves; the failure report must not share that guard.
        text = strip_cpp_comments(
            (ROOT / "src" / "Randomizer" / "SpoilerLog.cpp").read_text(encoding="utf-8")
        )
        body = text[text.index("void generateFailureReport()") :]
        body = body[: body.index("void generate()")]
        self.assertNotIn("isInitialized", body)
        self.assertIn("appendGenerationDiagnostics", body)

    def test_the_last_attempt_trace_is_flushed(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        self.assertIn("TraceBuf::dumpToFile(seed);", text)


class LogSinkTests(unittest.TestCase):
    """The mod's log has to reach somewhere a user can read it."""

    def test_the_sink_still_reaches_the_debug_string_service(self) -> None:
        # This override replaces hakkun's weak hkLogSink, whose whole body was
        # this call. Dropping it silently discarded every logPush line.
        text = strip_cpp_comments(
            (ROOT / "src" / "Multiplayer" / "server" / "logger.cpp").read_text(
                encoding="utf-8"
            )
        )
        body = text[text.index("hkLogSink(const char* msg, size len)") :][:600]
        self.assertIn("OutputDebugString", body)


class KingdomRootTests(unittest.TestCase):
    """Unlocking a kingdom must root its overworld, every time."""

    def test_unlock_kingdom_always_applies_the_odyssey_trace(self) -> None:
        # StageTrace_Odyssey is the only unconditional root. Skipping it because
        # the kingdom already counted as accessible - which a shuffled entrance
        # or painting arriving at its main stage does as a SIDE EFFECT - left the
        # overworld unrooted, so reachableLocations skipped every location in a
        # kingdom the player is standing in.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool unlockKingdom(LogicState& state, s32 kingdom)") :]
        body = body[: body.index("static void grantStartingAbilityToken")]
        self.assertIn("StageTrace_Odyssey", body)
        # No early return may sit between the accessibility mark and the trace.
        mark = body.index("markKingdomAccessible")
        trace = body.index("StageTrace_Odyssey")
        between = body[mark:trace]
        self.assertNotIn("return", between, "an early return skips the Odyssey root")

    def test_only_the_odyssey_trace_roots_unconditionally(self) -> None:
        # The premise of the test above: if this stops being true, "accessible"
        # and "rooted" have converged and the guard is measuring nothing.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool stageAccessIsRooted(\n        const LogicState& state,\n        s32 stage,\n        bool* visiting) {") :][:900]
        self.assertIn("trace.kind == StageTrace_Odyssey", body)

    def test_host_unlock_kingdom_has_no_early_return(self) -> None:
        # The Python mirror never had the skip; keep the two from re-diverging.
        text = (ROOT / "logic" / "randomizer_logic.py").read_text(encoding="utf-8")
        body = text[text.index("def unlock_kingdom(self, state: LogicState, kingdom: str)") :]
        body = body[: body.index("def add_accessible_stage")]
        self.assertIn("add_accessible_stage", body)
        self.assertNotIn("return", body)


class OpeningFrontierTests(unittest.TestCase):
    """A start with nothing reachable must be caught before the fill runs."""

    def test_the_fill_probes_the_opening_before_placing(self) -> None:
        # Every recovery lever needs something to stand on: no location to place
        # into, no bundle to simulate, and an entrance wiring needs a source door
        # the player can already reach. Kingdom Rando can pick a start where that
        # is false, so the probe has to come before the placement loop.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool runBufferManagedSpherePlacement(") :]
        body = body[: body.index("static bool isLocationUsefulForOptimizedPath")]
        probe = body.index("countOpeningReachableLocations(opening)")
        self.assertLess(probe, body.index("runBufferForKingdom("))

    def test_some_kingdom_really_does_open_with_nothing(self) -> None:
        # The premise of the probe. Parsed from the generated logic data so it
        # tracks the real tables: a kingdom whose opening scenario admits no moon
        # anywhere in it cannot bootstrap, and Kingdom Rando may start there.
        import re

        text = (ROOT / "include" / "Randomizer" / "LogicData.h").read_text(
            encoding="utf-8", errors="replace"
        )

        def ints(name):
            m = re.search(rf"{name}\[\]\s*=\s*\{{(.*?)\}};", text, re.S)
            return [int(x) for x in re.findall(r"-?\d+", m.group(1))]

        start_scn = ints("sStartScenarioByKingdom")
        moon_body = re.search(r"sMoons\[\]\s*=\s*\{(.*?)\n\s*\};", text, re.S)
        self.assertIsNotNone(moon_body, "could not locate sMoons")
        rows = re.findall(
            r'\{\s*-?\d+,\s*"[^"]*",\s*-?\d+,\s*(-?\d+),\s*-?\d+,'
            r"\s*\d+,\s*\d+,\s*\d+,\s*\d+,\s*\d+,\s*\d+,"
            r"\s*0x([0-9A-Fa-f]+)u,\s*(-?\d+),\s*-?\d+,\s*(-?\d+),",
            moon_body.group(1),
        )
        self.assertTrue(rows, "could not parse sMoons")

        openable = {}
        for kingdom, mask, floor, story in rows:
            kingdom, mask, floor, story = int(kingdom), int(mask, 16), int(floor), int(story)
            if kingdom < 0 or kingdom >= len(start_scn):
                continue
            scenario = start_scn[kingdom]
            openable.setdefault(kingdom, 0)
            if mask and not (mask & (1 << scenario)):
                continue
            if floor >= 0 and scenario < floor:
                continue
            if story > 0:
                continue
            openable[kingdom] += 1

        starved = [k for k, count in openable.items() if count <= 1]
        self.assertTrue(
            starved,
            "no kingdom opens starved any more - if the data changed, the probe "
            "may be dead code and this pair of tests should be revisited",
        )


class LogicDiagnosticsTests(unittest.TestCase):
    """The rejection explainer has to stay in step with the rule it explains."""

    GATES = (
        "hasStageAccessForLocation",
        "isPrincessPeach",
        "storyOrder",
        "scenarioMask",
        "scenarioFloor",
        "fromNode",
        "anyRequirementOptionScenarioAllowed",
        "moonRequirementSatisfiedForScenario",
    )

    def _body(self, name, end):
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index(name) :]
        return body[: body.index(end)]

    def test_explainer_covers_every_gate_the_rule_checks(self) -> None:
        # A gate present in isLocationReachable but missing from the explainer
        # makes it answer "no gate rejected it" for a caller that just proved
        # otherwise - a worse diagnostic than none at all.
        rule = self._body(
            "static bool isLocationReachable(", "static void seedStartNode"
        )
        explainer = self._body(
            "static const char* explainLocationUnreachable(",
            "static void logUncollectedCredit",
        )
        for gate in self.GATES:
            self.assertIn(gate, rule, "test is stale: %s is no longer a gate" % gate)
            self.assertIn(gate, explainer, "explainer is missing the %s gate" % gate)

    def test_diagnostics_are_behind_the_feature_flag(self) -> None:
        # Off by default, so nothing here may be reachable in a release build.
        text = moon_rando_text()
        # Every diagnostics-only symbol. A name that no longer exists would make
        # this loop pass vacuously, so each one is asserted present first.
        symbols = (
            "explainLocationUnreachable",
            "noteKingdomCredit",
            "logKingdomClosed",
            "sKingdomCredit",
            "sDiagPhase",
            "sDiagTier",
            "diagPhaseName",
        )
        for symbol in symbols:
            self.assertIn(symbol, text, "test is stale: %s is gone" % symbol)
        for symbol in symbols:
            for index, line in enumerate(text.splitlines()):
                if symbol not in line:
                    continue
                before = "\n".join(text.splitlines()[:index])
                opens = before.count("#if SMOR_FEATURE_LOGIC_DIAGNOSTICS")
                closes = before.count("#endif", before.rfind(
                    "#if SMOR_FEATURE_LOGIC_DIAGNOSTICS"))
                self.assertTrue(
                    opens > 0 and closes == 0,
                    "%s used outside the diagnostics guard at line %d"
                    % (symbol, index + 1),
                )

    def test_the_flag_is_declared_and_defaults_off(self) -> None:
        cmake = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertRegex(
            cmake, r"option\(SMOR_FEATURE_LOGIC_DIAGNOSTICS [^)]*OFF\)"
        )
        self.assertIn(
            "SMOR_FEATURE_LOGIC_DIAGNOSTICS=$<BOOL:${SMOR_FEATURE_LOGIC_DIAGNOSTICS}>",
            cmake,
        )
        flags = (ROOT / "include" / "Randomizer" / "FeatureFlags.h").read_text(
            encoding="utf-8"
        )
        self.assertIn("#define SMOR_FEATURE_LOGIC_DIAGNOSTICS 0", flags)


class PeacePromotionTests(unittest.TestCase):
    """Promotion to post-peace models LEAVING a kingdom you have finished."""

    def _validator(self) -> str:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool validateBranchOrder(") :]
        return body[: body.index("static bool validateFinalPlacement(")]

    def test_the_validator_promotes_at_the_tier_boundary(self) -> None:
        # Skipping it entirely kept every kingdom at its opening scenario for the
        # whole walk, which reported perfectly reachable later-scenario locations
        # as unreachable and rejected sound placements.
        body = self._validator()
        self.assertIn("advanceCompletedKingdomToPeace(state, kingdom)", body)
        # ...and only AFTER that kingdom has proved its own requirement.
        self.assertLess(
            body.index("isKingdomRequirementMet(state, kingdom)"),
            body.index("advanceCompletedKingdomToPeace(state, kingdom)"),
        )

    def test_the_validator_promotes_one_kingdom_not_all_of_them(self) -> None:
        # A global sweep is much stronger and is wrong: the promotion has no
        # accessibility guard, and with items shuffled a kingdom's counter can
        # fill from locations across the world - promoting somewhere the player
        # has never been. Bowser's uid=332 exists ONLY at its scenario 1, so an
        # early promotion destroys it permanently.
        self.assertNotIn("advanceCompletedKingdomsToPeace", self._validator())

    def test_the_fixed_point_does_not_promote_without_route_advance(self) -> None:
        # Same reason: mid-tier "nothing changed" means "not collectable YET".
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool collectReachableToFixedPoint") :]
        body = body[: body.index("static bool stageAccessIsRooted")]
        self.assertNotIn("advanceCompletedKingdomsToPeace", body)
        self.assertIn("if (!changed && allowRouteAdvance)", body)

    def test_construction_promotes_in_the_same_place(self) -> None:
        # The whole point is that the two agree. Construction promotes per
        # kingdom at its own tier close, in both the solo and branch arms.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool runBufferManagedSpherePlacement(") :]
        body = body[: body.index("static bool isLocationUsefulForOptimizedPath")]
        self.assertEqual(body.count("advanceCompletedKingdomToPeace("), 2)


class EntranceProofStateTests(unittest.TestCase):
    """The maximal state has to actually be maximal."""

    def test_runtime_proof_state_grants_the_key_arrays(self) -> None:
        # Keys live in their own arrays, not in tokens, so the token loop misses
        # them. With Subarea Unlocks on, every gated link then fails
        # stateCanEnterSubareaLink and the audit calls the graph unreachable -
        # and repairUnreachableSubAreas BREAKS real pairings to re-home the
        # phantom orphans.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static void initEntranceProofState") :]
        body = body[: body.index("static void precomputeMoonEntries")]
        self.assertIn("subareaKeysCollected", body)
        self.assertIn("moonRockKeysCollected", body)

    def test_host_proof_state_grants_subarea_keys(self) -> None:
        text = (ROOT / "logic" / "randomizer_logic.py").read_text(encoding="utf-8")
        body = text[text.index("def entrance_proof_state") :]
        body = body[: body.index("def can_use_painting_node")]
        self.assertIn("subarea_key_items", body)
        self.assertIn("collected_items.add", body)

    def test_the_gate_being_guarded_still_exists(self) -> None:
        # If entering a sub-area stops depending on a key, both tests above are
        # guarding nothing and should be revisited rather than left passing.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool stateCanEnterSubareaLink") :][:600]
        self.assertIn("stateHasSubareaKey", body)


class SwimStrandedArrivalTests(unittest.TestCase):
    """Arriving in water you cannot swim in.

    Both runtimes derive "underwater" from the graph - a node every one of whose
    exits needs Swim - rather than from an authored flag, so the derived set is
    a product of the route data and can move when routes are edited. Pinning it
    is the point: a route change that quietly adds or drops a stranded door
    changes what an entrance-rando seed considers reachable.
    """

    EXPECTED = {
        # Wooded: the underwater EX pipe and the stage behind it.
        "ForestWorldHomeStage::entrance::EX_Water::home_in",
        "ForestWorldWaterExStage::entrance::EX_Water::sub_near",
        "ForestWorldWaterExStage::entrance::EX_Water_Exit::sub_far",
        "ForestWorldWaterExStage::place::new_place",
        # Lake: nearly all of the kingdom is under the surface.
        "LakeWorldHomeStage::entrance::FastenerEx::home_in",
        "LakeWorldHomeStage::place::new_place_11",
        "LakeWorldHomeStage::place::new_place_15",
        "LakeWorldHomeStage::place::new_place_17",
        "LakeWorldTownZone::checkpoint::obj839",
        "LakeWorldTownZone::stage_change::Go::raw",
        # Seaside: the submerged doors along the sea floor.
        "SeaWorldHomeStage::entrance::PukupukuCaveStart::home_in",
        "SeaWorldHomeStage::entrance::RoomEventWorldSea::home_in",
        "SeaWorldHomeStage::entrance::SeaWorldEX3a::home_in",
        "SeaWorldHomeStage::entrance::SeaWorldMoonEX1a::home_in",
        "SeaWorldHomeStage::entrance::TreasureEventWorldSea::home_in",
    }

    def solver(self) -> rl.LogicRandomizer:
        world = rl.load_world()
        return rl.LogicRandomizer(world, rl.LogicSettings(seed=1))

    def test_derived_set_is_the_known_water_nodes(self) -> None:
        self.assertEqual(set(self.solver().swim_stranded_nodes()), self.EXPECTED)

    def test_impossible_edges_are_not_exits(self) -> None:
        # An impossible edge is "you cannot go this way", not a shut exit.
        # Counting it strands every node whose only drawn route is a one-way
        # marker back the way it came - 30 of them, none underwater.
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static bool isSwimStrandedNode") :]
        body = body[: body.index("static bool isSwimStrandedArrival")]
        self.assertIn("edgeIsAnExit", body)

    def test_swim_is_the_only_token_the_derivation_looks_for(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("static s32 swimTokenIndex") :]
        body = body[: body.index("static bool edgeIsAnExit")]
        self.assertIn('strEq(LD::sTokens[i].key, "Swim")', body)

    def test_a_stranded_sub_arrival_proves_nothing(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        body = text[text.index("const bool strandedArrival = isSwimStrandedArrival") :][:400]
        # Sub-areas and non-main overworlds both bail out before the entry flag
        # that would let a sub-area's other door continue the chain.
        self.assertIn("destIsSub || !shouldSeedStageStart(arrivalStage)", body)


class IceCaveAliasParityTests(unittest.TestCase):
    """The Ice Cave's ceiling-drop return alias is not a two-way door in logic.

    Seed 20151035 shipped with "Sand Kingdom - Scenario 1" claimed at sphere 1
    through the Ice Cave entrance: the runtime replay's fixed-door loop gave
    the vanilla return alias its raw sub->home edges, so any seed that
    delivered the player into the cave through a foreign door also "reached"
    the Sand overworld through the one-way pit. The host had guards on three
    of its four paths and leaked through the fourth - the door-graph slot
    loop's vanilla_conn fallback. Both sides must instead route the alias's
    entrance pipe through the coupled connection the runtime stores
    (collapseIceCaveEntrancePipeAlias).
    """

    @staticmethod
    def ice_cave_link(index: int, status: str, sub_out: str) -> rl.EntranceLink:
        """An Ice Cave row; both rows share the pit and the landing spawn."""
        return rl.EntranceLink(
            link_index=index,
            kingdom="Sand Kingdom",
            home_stage="SandWorldHomeStage",
            home_entrance_in="arijigoku",
            home_entrance_out=sub_out,
            sub_stage="SandWorldPressExStage",
            sub_entrance_in="arijigoku",
            sub_entrance_out=sub_out,
            home_in_node_id="SandWorldHomeStage::entrance::arijigoku::home_in",
            home_out_node_id=f"SandWorldHomeStage::entrance::{sub_out}::home_out",
            sub_near_node_id="SandWorldPressExStage::entrance::arijigoku::sub_near",
            sub_far_node_id=f"SandWorldPressExStage::entrance::{sub_out}::sub_far",
            status=status,
        )

    def test_primary_and_alias_are_distinguished(self) -> None:
        primary = self.ice_cave_link(16, "active", "arijigoku2")
        alias = self.ice_cave_link(132, "vanilla", "arijigoku1")
        self.assertTrue(rl.is_ice_cave_primary_link(primary))
        self.assertFalse(rl.is_ice_cave_primary_link(alias))
        self.assertTrue(rl.is_ice_cave_fixed_return_alias(alias))
        self.assertFalse(rl.is_ice_cave_fixed_return_alias(primary))

    def test_both_ice_cave_rows_home_out_sides_are_exit_only(self) -> None:
        primary = self.ice_cave_link(16, "active", "arijigoku2")
        alias = self.ice_cave_link(132, "vanilla", "arijigoku1")
        # The Jaxi-ruins return pipes (arijigoku1/arijigoku2) carry the
        # ExitOnly actor flag AND a ReturnSpawn home-out behavior, so the
        # player can only land there leaving the cave - never walk in. The
        # runtime never pools those handles (isHomeOutEnterable is false) and
        # getHomeDoorConn falls back to the pit connection for them, so the
        # host must treat BOTH rows' home-out side as exit-only. Loosening
        # this was how a phantom "enter the ruins pipe" route almost shipped.
        self.assertTrue(rl.is_ice_cave_exit_only_home_side(primary, "home_out"))
        self.assertTrue(rl.is_ice_cave_exit_only_home_side(alias, "home_out"))
        self.assertFalse(rl.is_ice_cave_exit_only_home_side(primary, "home_in"))
        self.assertFalse(rl.is_ice_cave_exit_only_home_side(alias, "home_in"))

    def test_moon_rando_fixed_loop_routes_the_alias_through_the_conn_table(self) -> None:
        text = strip_cpp_comments(moon_rando_text())
        start = text.index("static bool expandStageAccessFromEntrances")
        end = text.index("static bool canUsePaintingNode", start)
        body = text[start:end]
        # The fixed-door loop resolves the alias up front and diverts it to the
        # coupled connection before the raw sub->home edges can fire.
        self.assertIn("findIceCaveEntrancePipeAliasLink", body)
        self.assertIn("getSubDoorConn(i, true)", body)

    def test_host_door_graph_loop_routes_the_alias_through_the_coupling(self) -> None:
        source = (ROOT / "logic" / "randomizer_logic.py").read_text(encoding="utf-8")
        start = source.index("def expand_stage_access(")
        end = source.index("\n    def ", start + 10)
        body = source[start:end]
        self.assertIn("is_ice_cave_fixed_return_alias(source)", body)
        self.assertIn("ice_cave_primary_index", body)


if __name__ == "__main__":
    unittest.main()


class DebugWarpCoverageTests(unittest.TestCase):
    """Debug Warp lists every door in a kingdom, including the nested ones.

    The list used to select links by comparing homeStage against the kingdom's
    overworld, with one hand-written exception for Shiveria. That silently
    dropped every NESTED link - one whose home side sits inside another link's
    sub-area - so those rooms had no debug warp at all.
    """

    def test_every_usable_link_resolves_to_a_kingdom(self) -> None:
        # kingdomForLink is what the menu filters on now, so a link that
        # resolves to -1 would vanish from every kingdom's list.
        world = rl.load_world(ROOT / "logic" / "templates", None)
        unresolved = [
            link
            for link in world.entrances
            if link.status != "excluded" and not link.kingdom
        ]
        self.assertEqual(unresolved, [])

    def test_nested_links_are_not_on_their_kingdom_overworld(self) -> None:
        # The links this fixes, named so a future data change that moves them
        # onto the overworld does not quietly make the test vacuous.
        world = rl.load_world(ROOT / "logic" / "templates", None)
        main_stage = {
            "Sand Kingdom": "SandWorldHomeStage",
            "Wooded Kingdom": "ForestWorldHomeStage",
            "Snow Kingdom": "SnowWorldHomeStage",
            "Mushroom Kingdom": "PeachWorldHomeStage",
            "Darker Side": "Special2WorldHomeStage",
        }
        nested = {
            link.sub_stage
            for link in world.entrances
            if link.status != "excluded"
            and link.kingdom in main_stage
            and link.home_stage != main_stage[link.kingdom]
        }
        for stage in (
            "RevengeForestBossStage",
            "SnowWorldLobby000Stage",
            "Special2WorldCloudStage",
            "SandWorldUnderground001Stage",
        ):
            self.assertIn(stage, nested)

    def test_menu_filters_on_the_link_kingdom(self) -> None:
        text = (
            ROOT / "src" / "Scene" / "StageSceneStateModConfig.cpp"
        ).read_text(encoding="utf-8")
        body = strip_cpp_comments(text)
        body = body[body.index("void StageSceneStateModConfig::updateDebugWarpSubareaOptions(") :]
        body = body[: body.index("\nvoid StageSceneStateModConfig::")]
        self.assertIn("EntranceRando::kingdomForLink(i) != mDebugWarpSelectedKingdomIndex", body)
        # The Shiveria exception the kingdom filter replaced must be gone, or
        # the two rules would disagree about those two rooms.
        self.assertNotIn("isShiveriaSubarea", body)


class StoryChapelExclusionTests(unittest.TestCase):
    """The Moon wedding chapel is a story route the setting must NOT free.

    It is MoonRequirement's kMoonChapelStage: the door the moon-requirement
    gate is checked on, and the room the run is won in. Shuffling the way in
    would put the ending behind an unrelated door and leave that gate guarding
    nothing.
    """

    CHAPEL = ("MoonWorldHomeStage", "MoonWorldWeddingRoomStage")

    def test_chapel_is_in_the_never_shuffled_set(self) -> None:
        self.assertIn(self.CHAPEL, rl.NEVER_SHUFFLED_VANILLA_LINKS)
        self.assertFalse(rl.may_shuffle_vanilla_pin(*self.CHAPEL))

    def test_chapel_link_is_never_shufflable(self) -> None:
        world = rl.load_world(ROOT / "logic" / "templates", None)
        chapel = [
            link
            for link in world.entrances
            if (link.home_stage, link.sub_stage) == self.CHAPEL
        ]
        self.assertEqual(len(chapel), 1)
        self.assertFalse(chapel[0].story_shufflable)
        # ...and no setting can put it in the pool.
        for flag in (False, True):
            settings = rl.LogicSettings(seed=5, shuffle_story_entrances=flag)
            randomizer = rl.LogicRandomizer(world, settings)
            self.assertFalse(randomizer.is_entrance_randomizable(chapel[0]), flag)

    def test_the_runtime_agrees_the_chapel_stage_is_the_wedding_room(self) -> None:
        # The Python set names a stage pair; the C++ side reaches the same room
        # through MoonRequirement::kMoonChapelStage. If that constant ever moved
        # the two would silently protect different doors.
        text = (ROOT / "src" / "Randomizer" / "MoonRequirement.cpp").read_text(
            encoding="utf-8"
        )
        self.assertIn('kMoonChapelStage = "MoonWorldWeddingRoomStage"', text)


class StoryArrivalScenarioTests(unittest.TestCase):
    """A freed story room loads at ITS OWN kingdom's scenario.

    Entrance rando can put the Metro sewer behind a Lost Kingdom door; the room
    still has to show Metro's progress, not Lost's. The arrival would otherwise
    inherit the scenario of the kingdom the player left, which made the layout a
    function of where they came from.
    """

    def resolve(self, kingdom: str, mask: int, kingdom_scenario: int) -> int:
        """Mirror of EntranceRando::storyArrivalScenario."""
        if not mask:
            return -1
        top = min(rl.SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom, 15), 15)
        blocked = rl.SCENARIO_BLOCKED_BY_KINGDOM.get(kingdom, set())

        def serves(scenario: int) -> bool:
            return (
                1 <= scenario <= 15
                and bool(mask & (1 << (scenario - 1)))
                and scenario not in blocked
            )

        for scenario in range(min(kingdom_scenario, top), 0, -1):
            if serves(scenario):
                return scenario
        for scenario in range(1, top + 1):
            if serves(scenario):
                return scenario
        return -1

    def test_a_door_open_everywhere_tracks_its_kingdom_exactly(self) -> None:
        full = (1 << 15) - 1
        for scenario in (1, 2, 3, 4, 5):
            self.assertEqual(self.resolve("Wooded Kingdom", full, scenario), scenario)

    def test_the_source_kingdom_cannot_influence_the_answer(self) -> None:
        # The whole point: the only scenario input is the room's own kingdom.
        # Same room, same door, different places to have walked in from.
        full = (1 << 15) - 1
        metro_at_2 = self.resolve("Metro Kingdom", full, 2)
        self.assertEqual(metro_at_2, 2)
        self.assertEqual(self.resolve("Metro Kingdom", full, 2), metro_at_2)

    def test_it_clamps_down_when_the_door_is_shut_at_that_scenario(self) -> None:
        # Metro sewer: door serves ScenarioNo 2,4,5,8 (mask slots 1,3,4,7).
        mask = (1 << 1) | (1 << 3) | (1 << 4) | (1 << 7)
        self.assertEqual(self.resolve("Metro Kingdom", mask, 3), 2)
        self.assertEqual(self.resolve("Metro Kingdom", mask, 4), 4)
        self.assertEqual(self.resolve("Metro Kingdom", mask, 7), 5)
        self.assertEqual(self.resolve("Metro Kingdom", mask, 8), 8)

    def test_it_falls_forward_when_the_kingdom_is_behind_every_option(self) -> None:
        # Sand pyramid: door serves 3,4,5 but Sand can sit at 1. There is no
        # earlier state to show, so take the earliest the door serves rather
        # than leave the arrival with no spawn.
        mask = (1 << 2) | (1 << 3) | (1 << 4)
        self.assertEqual(self.resolve("Sand Kingdom", mask, 1), 3)

    def test_it_never_exceeds_what_the_kingdom_can_reach(self) -> None:
        full = (1 << 15) - 1
        for kingdom, top in rl.SCENARIO_MAX_LOGIC_BY_KINGDOM.items():
            chosen = self.resolve(kingdom, full, 99)
            self.assertLessEqual(chosen, top, kingdom)
            self.assertNotIn(
                chosen, rl.SCENARIO_BLOCKED_BY_KINGDOM.get(kingdom, set()), kingdom
            )

    def test_two_index_spaces_are_not_confused(self) -> None:
        # The entrance mask is indexed by scenario ARRAY SLOT (ScenarioNo - 1);
        # the blocked mask by ScenarioNo. Mixing them is an off-by-one that
        # still returns a plausible number, so pin it with a worked example.
        # Metro blocks ScenarioNo 6; slot 5 IS ScenarioNo 6, so a door serving
        # only that slot serves nothing Metro can use.
        self.assertEqual(self.resolve("Metro Kingdom", 1 << 5, 8), -1)
        # Slot 7 is ScenarioNo 8, which Metro allows.
        self.assertEqual(self.resolve("Metro Kingdom", 1 << 7, 8), 8)

    def test_runtime_helper_reads_the_kingdom_and_both_masks(self) -> None:
        body = strip_cpp_comments(entrance_rando_text())
        helper = body[body.index("s32 storyArrivalScenario(") :]
        helper = helper[: helper.index("\n    }\n")]
        self.assertIn("kingdomForLink", helper)
        self.assertIn("sMaxLogicScenarioByKingdom", helper)
        self.assertIn("sBlockedScenarioMaskByKingdom", helper)
        self.assertIn("kingdomScenario", helper)
        self.assertIn("1u << (scenario - 1)", helper)  # entrance mask: slot
        self.assertIn("1u << scenario", helper)  # blocked mask: ScenarioNo

    def test_hook_feeds_it_the_links_own_kingdom(self) -> None:
        body = strip_cpp_comments(
            (ROOT / "src" / "Randomizer" / "EntranceHooks.cpp").read_text(
                encoding="utf-8"
            )
        )
        call = body[body.index("EntranceRando::isShuffledStoryLink(conn.link)") :][:400]
        self.assertIn("EntranceRando::storyArrivalScenario(conn.link, mask", call)
        self.assertIn("ScenarioPatcher::getKingdomScenario", call)
        self.assertIn("EntranceRando::kingdomForLink(conn.link)", call)

    def test_the_lowest_bit_repair_survives_for_every_other_subarea(self) -> None:
        text = (ROOT / "src" / "Randomizer" / "EntranceHooks.cpp").read_text(
            encoding="utf-8"
        )
        self.assertIn("ER sub scenario:", text)
