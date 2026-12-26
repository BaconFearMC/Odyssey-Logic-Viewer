from __future__ import annotations

import unittest

import randomizer_logic as rl


def axes(settings: rl.LogicSettings) -> tuple[str, str, str]:
    return (
        settings.resolved_unlock_pacing(),
        settings.resolved_seed_openness(),
        settings.resolved_seed_difficulty(),
    )


class SeedAxisDefaultTests(unittest.TestCase):
    def test_default_is_standard_on_every_axis(self) -> None:
        settings = rl.LogicSettings(seed=12345)
        self.assertEqual(axes(settings), ("standard", "standard", "standard"))

    def test_standard_is_index_two_on_every_axis(self) -> None:
        # Index 2 being Standard is what makes an unset axis reproduce the
        # historical behaviour, and the placement tables are indexed by it.
        self.assertEqual(rl.UNLOCK_PACINGS[2], "standard")
        self.assertEqual(rl.SEED_OPENNESS_LEVELS[2], "standard")
        self.assertEqual(rl.SEED_DIFFICULTIES[2], "standard")

    def test_levels_resolve_to_their_own_index(self) -> None:
        for level in rl.SEED_OPENNESS_LEVELS[: rl.SEED_AXIS_LEVEL_COUNT]:
            settings = rl.LogicSettings(seed=7, seed_openness=level)
            self.assertEqual(settings.resolved_seed_openness(), level)
            self.assertEqual(
                settings.seed_openness_level(), rl.SEED_OPENNESS_LEVELS.index(level)
            )

    def test_unknown_axis_value_falls_back_to_standard(self) -> None:
        settings = rl.LogicSettings(seed=1, seed_difficulty="nonsense")
        self.assertEqual(settings.resolved_seed_difficulty(), "standard")


class SeedAxisRandomTests(unittest.TestCase):
    def test_random_resolves_to_a_concrete_level(self) -> None:
        settings = rl.LogicSettings(
            seed=99, unlock_pacing="random", seed_openness="random", seed_difficulty="random"
        )
        pacing, openness, difficulty = axes(settings)
        self.assertIn(pacing, rl.UNLOCK_PACINGS[: rl.SEED_AXIS_LEVEL_COUNT])
        self.assertIn(openness, rl.SEED_OPENNESS_LEVELS[: rl.SEED_AXIS_LEVEL_COUNT])
        self.assertIn(difficulty, rl.SEED_DIFFICULTIES[: rl.SEED_AXIS_LEVEL_COUNT])

    def test_random_is_stable_for_a_seed(self) -> None:
        # Resolution must be a pure function of the seed: a reloaded run
        # rebuilds from seed + attempt and has to land on the same levels.
        first = rl.LogicSettings(seed=4242, seed_openness="random")
        second = rl.LogicSettings(seed=4242, seed_openness="random")
        self.assertEqual(
            first.resolved_seed_openness(), second.resolved_seed_openness()
        )

    def test_random_axes_are_independent(self) -> None:
        # Different salts, so the three do not move together across seeds.
        combos = {
            axes(
                rl.LogicSettings(
                    seed=seed,
                    unlock_pacing="random",
                    seed_openness="random",
                    seed_difficulty="random",
                )
            )
            for seed in range(64)
        }
        self.assertGreater(len(combos), 8)


class LegacySeedStyleTests(unittest.TestCase):
    def test_legacy_styles_map_to_documented_axes(self) -> None:
        for style, expected in rl.LEGACY_SEED_STYLE_AXES.items():
            settings = rl.LogicSettings(seed=1, seed_style=style)
            self.assertEqual(
                (
                    settings.unlock_pacing,
                    settings.seed_openness,
                    settings.seed_difficulty,
                ),
                expected,
                style,
            )

    def test_explicit_axis_beats_legacy_style(self) -> None:
        settings = rl.LogicSettings(
            seed=1, seed_style="explorer", seed_openness="claustrophobic"
        )
        self.assertEqual(settings.seed_openness, "claustrophobic")
        # The axes the caller did not pin still come from the style.
        self.assertEqual(settings.seed_difficulty, "hard")

    def test_prioritize_difficult_movement_promotes_to_hard(self) -> None:
        settings = rl.LogicSettings(seed=1, prioritize_difficult_movement=True)
        self.assertEqual(settings.seed_difficulty, "hard")
        # ...and is consumed, so nothing downstream reads it twice.
        self.assertFalse(settings.prioritize_difficult_movement)

    def test_prioritize_difficult_movement_never_lowers_difficulty(self) -> None:
        settings = rl.LogicSettings(
            seed=1, seed_difficulty="brutal", prioritize_difficult_movement=True
        )
        self.assertEqual(settings.seed_difficulty, "brutal")

    def test_prioritize_difficult_movement_pins_an_unresolved_difficulty(self) -> None:
        # "random" sorts above "brutal", so an index compare alone skips it -
        # which is exactly the migrated Mystery style, whose difficulty is random
        # and can roll relaxed. Mirrors
        # Randomizer::applyLegacyPrioritizeDifficultMovement.
        settings = rl.LogicSettings(
            seed=1, seed_difficulty="random", prioritize_difficult_movement=True
        )
        self.assertEqual(settings.seed_difficulty, "hard")

    def test_legacy_mystery_style_plus_checkbox_pins_only_difficulty(self) -> None:
        settings = rl.LogicSettings(
            seed=1, seed_style="mystery", prioritize_difficult_movement=True
        )
        self.assertEqual(settings.seed_difficulty, "hard")
        # The checkbox had no say over the other two, so they stay a mystery.
        self.assertEqual(settings.unlock_pacing, "random")
        self.assertEqual(settings.seed_openness, "random")

    def test_explicit_standard_axis_beats_legacy_style(self) -> None:
        # "standard" is also the default, so this only works because an unset
        # axis is None rather than "standard".
        settings = rl.LogicSettings(
            seed=1, seed_style="explorer", seed_openness="standard"
        )
        self.assertEqual(settings.seed_openness, "standard")
        # ...while an axis the caller never named still comes from the style.
        self.assertEqual(settings.seed_difficulty, "hard")


class ScenarioFloorTests(unittest.TestCase):
    """A blocked scenario is not a gap in the sequence a kingdom walks."""

    def test_blocked_scenarios_do_not_break_the_safe_suffix(self) -> None:
        # Luncheon blocks 4, 5 and 6, and its moons/doors list [1,2,3,7,8].
        # Raw adjacency stops at 7 and floors them to the peace scenario; the
        # kingdom can never BE at 4-6, so the real floor is 1.
        blocked = {4, 5, 6}
        self.assertEqual(
            rl.safe_scenario_floor_from_values([1, 2, 3, 7, 8], blocked.__contains__),
            1,
        )
        # Without the predicate the old raw-adjacency answer is kept, which is
        # right for a caller that never filtered anything out.
        self.assertEqual(rl.safe_scenario_floor_from_values([1, 2, 3, 7, 8]), 7)

    def test_a_real_gap_still_floors(self) -> None:
        # 4 is reachable here, so [1,2,3,7,8] genuinely loses the value at 4.
        self.assertEqual(
            rl.safe_scenario_floor_from_values([1, 2, 3, 7, 8], {5, 6}.__contains__),
            7,
        )

    def test_luncheon_opens_with_more_than_one_moon(self) -> None:
        # The regression this whole thing is about: Luncheon as a Kingdom Rando
        # starting kingdom used to expose exactly one moon at its opening
        # scenario, which left the fill with an empty frontier.
        floor = rl.safe_scenario_floor_for_kingdom("Luncheon Kingdom", "1;2;3;7;8")
        self.assertEqual(floor, 1)

    def test_metro_festival_revisit_scenario_does_not_break_run(self) -> None:
        # Metro's temporary festival-revisit scenario 7 must not break the run:
        # the kingdom never rests at 7, so 8 and 5/4 stay contiguous with the walk.
        self.assertEqual(rl.safe_scenario_floor_for_kingdom("Metro Kingdom", "2;4;5;8;10"), 4)
        self.assertEqual(rl.safe_scenario_floor_for_kingdom("Metro Kingdom", "5;8"), 5)


class EntranceModeTests(unittest.TestCase):
    def test_bool_entrance_rando_is_accepted(self) -> None:
        self.assertEqual(rl.LogicSettings(seed=1, entrance_rando=True).entrance_mode, "coupled")
        self.assertEqual(rl.LogicSettings(seed=1, entrance_rando=False).entrance_mode, "off")

    def test_entrance_rando_bool_tracks_the_mode(self) -> None:
        for mode in rl.ENTRANCE_MODES:
            settings = rl.LogicSettings(seed=1, entrance_mode=mode)
            self.assertEqual(settings.entrance_rando, mode != "off", mode)

    def test_unknown_mode_falls_back_to_coupled(self) -> None:
        self.assertEqual(rl.LogicSettings(seed=1, entrance_mode="chains").entrance_mode, "coupled")


if __name__ == "__main__":
    unittest.main()
