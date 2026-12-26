from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import randomizer_logic as rl


# Route progression is a chain: the globe only ever completes the kingdom the
# player is standing in, and only when it is the current frontier
# (KingdomProgress::tryCompleteFrontier). So tier N may open only once every
# tier before it is done -- not merely tier N-1.
#
# Entrance Rando makes that distinction load-bearing. A door can drop the player
# into a mid-route kingdom long before its turn, which is legitimate and must
# keep working: moons collected there bank toward that kingdom's counter exactly
# as the game credits them. What must NOT happen is that kingdom's full counter
# opening the tier after it while an earlier tier is still short.
class RouteTierOrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.world = rl.load_world(Path(__file__).parent / "templates", None)

    def make(
        self, lake_moons: int, bowsers_moons: int
    ) -> tuple[rl.LogicRandomizer, rl.LogicState]:
        """Seed 47788477's opening: Lake -> Bowser's -> Lost, Bowser's reached
        early through a Lake entrance and already holding its full quota."""
        settings = rl.LogicSettings(
            seed=47788477,
            starting_kingdoms=["Lake Kingdom"],
            kingdom_tiers=[
                ("Lake Kingdom",),
                ("Bowser's Kingdom",),
                ("Lost Kingdom",),
            ],
            moon_requirements={
                **rl.VANILLA_MOON_REQUIREMENTS,
                "Lake Kingdom": 9,
                "Bowser's Kingdom": 6,
                "Lost Kingdom": 3,
            },
        )
        randomizer = rl.LogicRandomizer(self.world, settings)
        state = rl.LogicState(settings, self.world)
        randomizer.unlock_kingdom(state, "Lake Kingdom")
        # The Entrance Rando door, not a route unlock: reaching the overworld
        # stage is all a shuffled loading zone gives you.
        randomizer.add_accessible_stage(
            state, rl.MAIN_STAGE_BY_KINGDOM["Bowser's Kingdom"]
        )
        state.moon_counts["Lake Kingdom"] = lake_moons
        state.moon_counts["Bowser's Kingdom"] = bowsers_moons
        return randomizer, state

    def test_banking_moons_behind_an_entrance_is_allowed(self) -> None:
        """The premise the bug rides on is itself legitimate and stays true."""
        _, state = self.make(lake_moons=4, bowsers_moons=6)
        self.assertIn("Bowser's Kingdom", state.accessible_kingdoms)
        self.assertEqual(6, state.moon_counts["Bowser's Kingdom"])

    def test_later_tier_stays_shut_while_an_earlier_tier_is_short(self) -> None:
        """Bowser's 6/6 must not open Lost while Lake sits at 4/9."""
        randomizer, state = self.make(lake_moons=4, bowsers_moons=6)
        randomizer.advance_kingdom_order(state)
        self.assertNotIn(
            "Lost Kingdom",
            state.accessible_kingdoms,
            "Lost opened while Lake (route index 0) was still 4/9 -- the game's "
            "frontier can never leave Lake, so this route is unplayable.",
        )

    def test_tier_opens_once_every_earlier_tier_is_complete(self) -> None:
        """Positive control: the ordinary chain must still advance."""
        randomizer, state = self.make(lake_moons=9, bowsers_moons=6)
        randomizer.advance_kingdom_order(state)
        self.assertIn("Lost Kingdom", state.accessible_kingdoms)

    def test_starting_kingdom_requirement_gates_the_whole_route(self) -> None:
        """With the start kingdom short, nothing downstream opens at all."""
        randomizer, state = self.make(lake_moons=8, bowsers_moons=6)
        state.moon_counts["Lost Kingdom"] = 99
        randomizer.advance_kingdom_order(state)
        self.assertNotIn("Lost Kingdom", state.accessible_kingdoms)


if __name__ == "__main__":
    unittest.main()
