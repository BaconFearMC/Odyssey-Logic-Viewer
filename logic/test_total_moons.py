from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import randomizer_logic as rl


# Total Moons (Randomizer::RunMode::TotalMoons): every journey kingdom but the
# chain's first opens from its own globe moon, and the chapel asks for a run-wide
# moon total. These pin the host mirror of that model - MoonRando's collectItem /
# isKingdomRequirementMet / advanceKingdomOrder / isTotalMoonsObjectiveMet and
# KingdomRando::buildGlobeChain - without a full generation.
class TotalMoonsChainTests(unittest.TestCase):
    def test_chain_is_a_permutation_of_the_journey(self) -> None:
        for seed in range(1, 40):
            chain = rl.total_moons_chain(seed)
            self.assertEqual(sorted(chain), sorted(rl.TOTAL_MOONS_KINGDOMS))
            self.assertEqual(14, len(chain))

    def test_start_is_never_moon_or_cloud(self) -> None:
        for seed in range(1, 400):
            self.assertNotIn(rl.total_moons_chain(seed)[0], rl.TOTAL_MOONS_NEVER_START)

    def test_neighbouring_seeds_do_not_share_one_start(self) -> None:
        # The opening draw reads the generator's high bits, which barely move
        # between neighbouring seeds unless the seed is mixed first - seeds 1..3
        # all opened in Sand before Randomizer::mixSeed was applied.
        starts = {rl.total_moons_chain(seed)[0] for seed in range(1, 11)}
        self.assertGreater(len(starts), 3)

    def test_chain_is_deterministic_and_attempt_salted(self) -> None:
        self.assertEqual(rl.total_moons_chain(1234), rl.total_moons_chain(1234))
        self.assertTrue(any(
            rl.total_moons_chain(1234, attempt) != rl.total_moons_chain(1234)
            for attempt in range(1, 6)
        ))


class TotalMoonsSettingsTests(unittest.TestCase):
    def test_settings_become_the_globe_chain(self) -> None:
        settings = rl.LogicSettings(seed=77, total_moons_target=256)
        chain = rl.total_moons_chain(77)
        self.assertEqual(chain, settings.kingdom_order)
        self.assertEqual([(kingdom,) for kingdom in chain], settings.kingdom_tiers)
        self.assertEqual([chain[0]], settings.starting_kingdoms)
        self.assertTrue(all(value == 0 for value in settings.moon_requirements.values()))
        self.assertFalse(settings.world_peace_requirement)
        self.assertFalse(settings.all_kingdoms_start_unlocked)

    def test_hidden_requirement_settings_are_ignored(self) -> None:
        """The runtime hides these rows in Total Moons and generation ignores
        them, so two setups differing only there must describe the same run."""
        plain = rl.LogicSettings(seed=5, total_moons_target=256)
        noisy = rl.LogicSettings(
            seed=5,
            total_moons_target=256,
            moon_requirements={kingdom: 40 for kingdom in rl.WORLD_IDS},
            world_peace_requirement=True,
            all_kingdoms_start_unlocked=True,
            kingdom_tiers=list(rl.KINGDOM_TIERS),
        )
        for field in ("kingdom_order", "kingdom_tiers", "starting_kingdoms",
                      "moon_requirements", "world_peace_requirement",
                      "all_kingdoms_start_unlocked"):
            self.assertEqual(getattr(plain, field), getattr(noisy, field), field)

    def test_ordinary_runs_are_untouched(self) -> None:
        settings = rl.LogicSettings(seed=77)
        self.assertFalse(settings.total_moons)
        self.assertEqual(list(rl.KINGDOM_TIERS), settings.kingdom_tiers)


class TotalMoonsLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.world = rl.load_world(Path(__file__).parent / "templates", None)

    def make(self, seed: int = 31, target: int = 256) -> tuple[rl.LogicRandomizer, rl.LogicState]:
        settings = rl.LogicSettings(seed=seed, total_moons_target=target, entrance_mode="off")
        randomizer = rl.LogicRandomizer(self.world, settings)
        randomizer.assign_unlocks()
        return randomizer, rl.LogicState(settings, self.world)

    def tearDown(self) -> None:
        # assign_unlocks writes the globe roles onto the shared world's moons.
        for moon in self.world.moons.values():
            moon.globe_kingdom = None

    def test_every_chain_kingdom_after_the_start_has_one_globe(self) -> None:
        randomizer, _ = self.make()
        order = randomizer.settings.kingdom_order
        carriers = {}
        for kingdom in order[1:]:
            globe = randomizer.kingdom_globe_item(kingdom)
            self.assertIsNotNone(globe, kingdom)
            self.assertFalse(globe.is_reward_multi, kingdom)
            self.assertIn(globe.moon_id, randomizer.progression_item_ids)
            carriers[globe.moon_id] = kingdom
        self.assertEqual(13, len(carriers))
        self.assertIsNone(randomizer.kingdom_globe_item(order[0]))

    def test_only_the_start_is_open_at_the_beginning(self) -> None:
        randomizer, state = self.make()
        order = randomizer.settings.kingdom_order
        route_open = state.accessible_kingdoms & set(rl.TOTAL_MOONS_KINGDOMS)
        self.assertEqual({order[0]}, route_open)

    def test_a_globe_opens_exactly_its_kingdom(self) -> None:
        randomizer, state = self.make()
        order = randomizer.settings.kingdom_order
        target = order[5]
        state.collect(randomizer.kingdom_globe_item(target), self.world)
        self.assertIn(target, state.accessible_kingdoms)
        self.assertIn(rl.MAIN_STAGE_BY_KINGDOM[target], state.accessible_stages)
        for other in order[1:]:
            if other != target:
                self.assertNotIn(other, state.accessible_kingdoms, other)

    def test_an_out_of_order_globe_opens_immediately(self) -> None:
        """The chain is a construction device, not a rule the player follows."""
        randomizer, state = self.make()
        last = randomizer.settings.kingdom_order[-1]
        state.collect(randomizer.kingdom_globe_item(last), self.world)
        self.assertIn(last, state.accessible_kingdoms)

    def test_the_route_never_opens_a_kingdom_by_tier(self) -> None:
        randomizer, state = self.make()
        order = randomizer.settings.kingdom_order
        # Even with a pile of moons everywhere, no kingdom opens without its
        # globe - and Mushroom, which a completed ordinary route opens, stays shut.
        for kingdom in rl.WORLD_IDS:
            state.moon_counts[kingdom] = 99
        randomizer.advance_kingdom_order(state)
        self.assertNotIn(order[1], state.accessible_kingdoms)
        for kingdom in order[1:]:
            state.collect(randomizer.kingdom_globe_item(kingdom), self.world)
        randomizer.advance_kingdom_order(state)
        self.assertNotIn(rl.MUSHROOM_KINGDOM, state.accessible_kingdoms)

    def test_a_tier_is_done_once_the_next_globe_is_held(self) -> None:
        randomizer, state = self.make()
        order = randomizer.settings.kingdom_order
        self.assertFalse(randomizer.is_kingdom_requirement_met(state, order[0]))
        self.assertEqual(1, randomizer.remaining_requirement(state, order[0]))
        state.collect(randomizer.kingdom_globe_item(order[1]), self.world)
        self.assertTrue(randomizer.is_kingdom_requirement_met(state, order[0]))
        self.assertEqual(0, randomizer.remaining_requirement(state, order[0]))
        # The last tier owes nothing once it is open.
        state.collect(randomizer.kingdom_globe_item(order[-1]), self.world)
        self.assertTrue(randomizer.is_kingdom_requirement_met(state, order[-1]))

    def test_globe_slots_are_reserved_for_the_whole_chain(self) -> None:
        randomizer, state = self.make()
        order = randomizer.settings.kingdom_order
        self.assertEqual(13, randomizer.uncollected_globe_count(state))
        state.collect(randomizer.kingdom_globe_item(order[3]), self.world)
        self.assertEqual(12, randomizer.uncollected_globe_count(state))

    def test_the_objective_is_the_moon_total(self) -> None:
        randomizer, state = self.make(target=200)
        randomizer.unlock_kingdom(state, "Moon Kingdom")
        # Isolate the count from movement: pretend the chapel is reachable.
        randomizer.reachable_nodes = lambda _state: {rl.FINAL_OBJECTIVE_NODE_ID}
        state.moon_counts = {kingdom: 0 for kingdom in rl.WORLD_IDS}
        state.moon_counts["Sand Kingdom"] = 150
        state.moon_counts[rl.MUSHROOM_KINGDOM] = 49  # capture carriers count too
        self.assertFalse(randomizer.total_moons_objective(state)[0])
        state.moon_counts["Dark Side"] = 1
        met, total, chapel = randomizer.total_moons_objective(state)
        self.assertTrue(met)
        self.assertEqual(200, total)
        self.assertTrue(chapel)

    def test_the_objective_needs_moon_kingdom_open(self) -> None:
        randomizer, state = self.make(target=1)
        randomizer.reachable_nodes = lambda _state: {rl.FINAL_OBJECTIVE_NODE_ID}
        state.moon_counts["Sand Kingdom"] = 50
        if "Moon Kingdom" not in state.accessible_kingdoms:
            self.assertFalse(randomizer.total_moons_objective(state)[0])


if __name__ == "__main__":
    unittest.main()
