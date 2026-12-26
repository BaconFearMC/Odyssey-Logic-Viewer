#!/usr/bin/env python3
"""Graph-aware SMO randomizer planning.

This module is intentionally host-side. The logic graph is large, editable, and
better suited to pre-generation than to Switch runtime hooks.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from itertools import combinations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

import entrance_doors
import entrance_rando as entrance_rando_module
import subarea_keys
from entrance_fallbacks import arrival_places_player_at_entrance, find_home_fallback
from start_position import (
    NODELESS_START_POSITION_MODES,
    START_POSITION_MODES,
    collect_candidates as collect_start_position_candidates,
    load_node_anchors,
    normalize_start_position_mode,
    shuffled_candidates as shuffled_start_position_candidates,
)

try:
    from .moon_allocation import (
        MoonAllocationError,
        allocate_moons,
        compute_reward_multi_values,
        difficulty_name,
        coin_policy_name,
    )
except ImportError:
    from moon_allocation import (
        MoonAllocationError,
        allocate_moons,
        compute_reward_multi_values,
        difficulty_name,
        coin_policy_name,
    )


WORLD_IDS = {
    "Cap Kingdom": 0,
    "Cascade Kingdom": 1,
    "Sand Kingdom": 2,
    "Wooded Kingdom": 3,
    "Lake Kingdom": 4,
    "Cloud Kingdom": 5,
    "Lost Kingdom": 6,
    "Metro Kingdom": 7,
    "Seaside Kingdom": 8,
    "Snow Kingdom": 9,
    "Luncheon Kingdom": 10,
    "Ruined Kingdom": 11,
    "Bowser's Kingdom": 12,
    "Moon Kingdom": 13,
    "Mushroom Kingdom": 14,
    "Dark Side": 15,
    "Darker Side": 16,
}

KINGDOM_BY_WORLD_ID = {world_id: kingdom for kingdom, world_id in WORLD_IDS.items()}

# Which kingdoms own a warp painting, mirroring Randomizer::PaintingSet. The
# sets are cumulative: a higher one never takes a painting away.
PAINTING_SET_VANILLA = "vanilla"
PAINTING_SET_EXTENDED = "extended"
PAINTING_SET_ALL = "all"
# Custom is not cumulative: the mask is the answer, base-game paintings
# included, which is the one case where a kingdom can lose the painting it
# shipped with. Mirrors Randomizer::PaintingSet_Custom.
PAINTING_SET_CUSTOM = "custom"

# The ten kingdoms the base game ships a painting in. Never gated.
VANILLA_PAINTING_KINGDOMS = frozenset({
    "Cascade Kingdom",
    "Sand Kingdom",
    "Wooded Kingdom",
    "Lake Kingdom",
    "Metro Kingdom",
    "Seaside Kingdom",
    "Snow Kingdom",
    "Luncheon Kingdom",
    "Bowser's Kingdom",
    "Mushroom Kingdom",
})
EXTENDED_PAINTING_KINGDOMS = frozenset({"Cap Kingdom", "Lost Kingdom", "Moon Kingdom"})
ALL_PAINTING_KINGDOMS = frozenset({"Cloud Kingdom", "Ruined Kingdom", "Dark Side"})


ALL_PAINTING_POOL_KINGDOMS = frozenset(
    VANILLA_PAINTING_KINGDOMS | EXTENDED_PAINTING_KINGDOMS | ALL_PAINTING_KINGDOMS
)


def painting_kingdoms(painting_set: str, custom_pool=None) -> frozenset:
    """The kingdoms that own a painting under this setting.

    `custom_pool` is only read under PAINTING_SET_CUSTOM, and is narrowed to the
    kingdoms that can own a painting at all - the runtime's pool mask is over the
    same sixteen.
    """
    if painting_set == PAINTING_SET_CUSTOM:
        if not custom_pool:
            return frozenset()
        return frozenset(set(custom_pool) & ALL_PAINTING_POOL_KINGDOMS)
    kingdoms = set(VANILLA_PAINTING_KINGDOMS)
    if painting_set in (PAINTING_SET_EXTENDED, PAINTING_SET_ALL):
        kingdoms |= EXTENDED_PAINTING_KINGDOMS
    if painting_set == PAINTING_SET_ALL:
        kingdoms |= ALL_PAINTING_KINGDOMS
    return frozenset(kingdoms)

MUSHROOM_KINGDOM = "Mushroom Kingdom"
MUSHROOM_REACHED_TOKEN = "ReachedMushroomKingdom"
FINAL_OBJECTIVE_NODE_ID = "MoonWorldHomeStage::checkpoint::obj1348"

ROUTE_DIFFICULTY_CASUAL = "casual"
ROUTE_DIFFICULTY_ADVANCED = "advanced"
ROUTE_DIFFICULTY_EXPERT = "expert"
ROUTE_DIFFICULTY_GLITCHED = "glitched"
ROUTE_DIFFICULTY_LEVELS = (
    ROUTE_DIFFICULTY_CASUAL,
    ROUTE_DIFFICULTY_ADVANCED,
    ROUTE_DIFFICULTY_EXPERT,
    ROUTE_DIFFICULTY_GLITCHED,
)
# Strictly cumulative: every level allows every option at or below its rank, so
# Glitched is Expert plus the glitch-only options.
ROUTE_DIFFICULTY_RANKS = {
    ROUTE_DIFFICULTY_CASUAL: 0,
    ROUTE_DIFFICULTY_ADVANCED: 1,
    ROUTE_DIFFICULTY_EXPERT: 2,
    ROUTE_DIFFICULTY_GLITCHED: 3,
}

# Retired as a setting: Seed Style is three independent axes now. Kept so old
# CLI invocations and saved configs still resolve - see LEGACY_SEED_STYLE_AXES.
SEED_STYLES = (
    "standard",
    "ability-rush",
    "focused-route",
    "explorer",
    "mystery",
)

# The three placement axes. Index 2 is Standard on every one and reproduces the
# historical behaviour exactly; "random" resolves from the seed alone (a pure
# function, so a reloaded run lands on the same level). Order runs least -> most.
UNLOCK_PACINGS = ("front-loaded", "early", "standard", "late", "back-loaded", "random")
SEED_OPENNESS_LEVELS = (
    "claustrophobic",
    "compact",
    "standard",
    "open",
    "wide-open",
    "random",
)
SEED_DIFFICULTIES = ("relaxed", "easy", "standard", "hard", "brutal", "random")

# Mirrors Randomizer::EntranceRandoMode and ShopLocationMode. "coupled" is the
# old Standard mode; the retired Small/Long Chains modes are Seed Openness now.
ENTRANCE_MODES = ("off", "coupled", "limited", "decoupled")
SHOP_LOCATION_MODES = ("randomized", "swap", "vanilla")

# 5 concrete levels + "random" on each axis; mirrors Randomizer.h.
SEED_AXIS_LEVEL_COUNT = 5

# Simulating a pairing costs one reachability fixed point, so an Expand wiring
# tries at most this many candidates before giving up. Mirrors
# MoonRando::kMaxWireProbes.
WIRE_PROBE_BUDGET = 16

# A door into a kingdom nothing else reaches is worth far more than its raw
# location count: it opens that kingdom's whole route. Mirrors
# MoonRando::kOpensNewKingdomBonus.
OPENS_NEW_KINGDOM_BONUS = 12

# How a legacy Seed Style maps onto (pacing, openness, difficulty). Mirrors
# Randomizer::applyLegacySeedStyle.
LEGACY_SEED_STYLE_AXES = {
    "standard": ("standard", "standard", "standard"),
    "ability-rush": ("early", "standard", "standard"),
    "focused-route": ("standard", "compact", "easy"),
    "explorer": ("standard", "open", "hard"),
    "mystery": ("random", "random", "random"),
}


def mix_seed_style_axis(value: int) -> int:
    value = (value + 0x9E3779B9) & 0xFFFFFFFF
    value = ((value ^ (value >> 16)) * 0x85EBCA6B) & 0xFFFFFFFF
    value = ((value ^ (value >> 13)) * 0xC2B2AE35) & 0xFFFFFFFF
    return (value ^ (value >> 16)) & 0xFFFFFFFF

MAIN_STAGE_BY_KINGDOM = {
    "Cap Kingdom": "CapWorldHomeStage",
    "Cascade Kingdom": "WaterfallWorldHomeStage",
    "Sand Kingdom": "SandWorldHomeStage",
    "Wooded Kingdom": "ForestWorldHomeStage",
    "Lake Kingdom": "LakeWorldHomeStage",
    "Cloud Kingdom": "CloudWorldHomeStage",
    "Lost Kingdom": "ClashWorldHomeStage",
    "Metro Kingdom": "CityWorldHomeStage",
    "Seaside Kingdom": "SeaWorldHomeStage",
    "Snow Kingdom": "SnowWorldHomeStage",
    "Luncheon Kingdom": "LavaWorldHomeStage",
    "Ruined Kingdom": "BossRaidWorldHomeStage",
    "Bowser's Kingdom": "SkyWorldHomeStage",
    "Moon Kingdom": "MoonWorldHomeStage",
    MUSHROOM_KINGDOM: "PeachWorldHomeStage",
    "Dark Side": "Special1WorldHomeStage",
    "Darker Side": "Special2WorldHomeStage",
}

KINGDOM_ORDER = [
    "Cap Kingdom",
    "Cascade Kingdom",
    "Sand Kingdom",
    "Lake Kingdom",
    "Wooded Kingdom",
    "Cloud Kingdom",
    "Lost Kingdom",
    "Metro Kingdom",
    "Snow Kingdom",
    "Seaside Kingdom",
    "Luncheon Kingdom",
    "Ruined Kingdom",
    "Bowser's Kingdom",
    "Moon Kingdom",
]

KINGDOM_TIERS = [
    ("Cap Kingdom",),
    ("Cascade Kingdom",),
    ("Sand Kingdom",),
    ("Lake Kingdom", "Wooded Kingdom"),
    ("Cloud Kingdom",),
    ("Lost Kingdom",),
    ("Metro Kingdom",),
    ("Snow Kingdom", "Seaside Kingdom"),
    ("Luncheon Kingdom",),
    ("Ruined Kingdom",),
    ("Bowser's Kingdom",),
    ("Moon Kingdom",),
]

VANILLA_MOON_REQUIREMENTS = {
    "Cap Kingdom": 0,
    "Cascade Kingdom": 5,
    "Sand Kingdom": 16,
    "Wooded Kingdom": 16,
    "Lake Kingdom": 8,
    "Cloud Kingdom": 0,
    "Lost Kingdom": 10,
    "Metro Kingdom": 20,
    "Seaside Kingdom": 10,
    "Snow Kingdom": 10,
    "Luncheon Kingdom": 18,
    "Ruined Kingdom": 3,
    "Bowser's Kingdom": 8,
    "Moon Kingdom": 0,
}

# Scenario masks use bit N for scenario N (1-based ScenarioNo), so bits 0..15
# cover every scenario a kingdom can reach (the widest is 8). extend_top_scenario
# fills up to this limit when it makes a mask's top open-ended.
#
# This replaces MAX_EDITOR_SCENARIO. The editor used to expose only toggles 1-5,
# so both runtimes ignored an edge's option_scenarios entirely above scenario 5
# on the grounds that the author "could not have excluded it". The editor now
# offers every scenario a kingdom can actually be in, so the mask is honoured at
# every scenario and open-endedness is expressed in the mask itself.
SCENARIO_BIT_LIMIT = 16

# Runtime ScenarioPatcher loads these randomized multi-prize rooms in the
# scenario that contains every prize and promotes their Moon Rock event-flow
# check as well. Their physical locations therefore must not retain the source
# kingdom's scenario gate in host-side seed generation.
PROMOTED_MULTI_PRIZE_SUBAREA_SCENARIOS = {
    "IceWalkerExStage": 4,       # Koopa Walking in Snow
    "FukuwaraiKuriboStage": 4,  # Picture Match: Goomba
    "FukuwaraiMarioStage": 3,   # Picture Match: Mario
    "CityPeopleRoadStage": 10,  # Crowded Alleyway
    # RC Car Champ! is a ShineActorLv2 link that only exists in scenario 8
    # (Metro's Moon Rock scenario); any other scenario leaves the watcher's
    # second prize link unresolved and crashes its init.
    "RadioControlExStage": 8,
}

SCENARIO_START_BY_KINGDOM = {
    kingdom: 1 for kingdom in WORLD_IDS
}
SCENARIO_START_BY_KINGDOM.update({
    "Cap Kingdom": 3,
    "Cascade Kingdom": 1,
    "Lost Kingdom": 3,
    "Moon Kingdom": 2,  # Moon Kingdom starts in scenario 2.
    MUSHROOM_KINGDOM: 2,
    "Dark Side": 2,  # Dark Side starts in scenario 2.
})

# LOGIC-ONLY start-scenario overrides. These adjust how the placement logic
# (this runner + the C++ MoonRando) models a kingdom's starting scenario WITHOUT
# touching the generated sStartScenarioByKingdom table that the in-game
# ScenarioPatcher reads. Cloud Kingdom is only ever visited in scenario 3
# (post-Bowser) + 4 (Moon Rock), but its in-game patcher must stay as-is.
LOGIC_SCENARIO_START_OVERRIDE = {
    "Cloud Kingdom": 3,
}

SCENARIO_PEACE_BY_KINGDOM = {
    "Cap Kingdom": 2,
    "Cascade Kingdom": 2,
    "Sand Kingdom": 3,
    "Wooded Kingdom": 3,
    "Lake Kingdom": 2,
    "Cloud Kingdom": 2,
    "Lost Kingdom": 2,
    "Metro Kingdom": 4,
    "Seaside Kingdom": 2,
    "Snow Kingdom": 2,
    "Luncheon Kingdom": 7,
    "Ruined Kingdom": 2,
    "Bowser's Kingdom": 2,
    "Moon Kingdom": 2,
    MUSHROOM_KINGDOM: 3,
    "Dark Side": 2,
    "Darker Side": 2,
}

SCENARIO_POSTGAME_BY_KINGDOM = {
    "Cap Kingdom": 3,
    "Cascade Kingdom": 3,
    "Sand Kingdom": 4,
    "Wooded Kingdom": 4,
    "Lake Kingdom": 3,
    "Cloud Kingdom": 3,
    "Lost Kingdom": 3,
    "Metro Kingdom": 5,
    "Seaside Kingdom": 3,
    "Snow Kingdom": 3,
    "Luncheon Kingdom": 7,
    "Ruined Kingdom": 3,
    "Bowser's Kingdom": 3,
    "Moon Kingdom": 2,
    MUSHROOM_KINGDOM: 3,
    "Dark Side": 2,
    "Darker Side": 2,
}

SCENARIO_MOON_ROCK_BY_KINGDOM = {
    "Cap Kingdom": 4,
    "Cascade Kingdom": 4,
    "Sand Kingdom": 5,
    "Wooded Kingdom": 5,
    "Lake Kingdom": 4,
    "Cloud Kingdom": 4,
    "Lost Kingdom": 4,
    "Metro Kingdom": 8,
    "Seaside Kingdom": 4,
    "Snow Kingdom": 4,
    "Luncheon Kingdom": 8,
    "Ruined Kingdom": 4,
    "Bowser's Kingdom": 4,
    "Moon Kingdom": 3,
}

# Scripted scenario exceptions: a single (non-triple) story beat that advances
# ScenarioNo in-game without a grand/multi moon. Metro's festival is scripted to
# begin when the player collects the Power Plant beat ("Powering Up the Station")
# and talks to Pauline, putting the kingdom into scenario 3. Keyed by kingdom ->
# the set of story_move_to targets a single story moon is allowed to trigger.
SCRIPTED_SCENARIO_ADVANCE = {
    "Metro Kingdom": {3},
}

SCENARIO_MAX_LOGIC_BY_KINGDOM = {
    kingdom: max(
        SCENARIO_PEACE_BY_KINGDOM.get(kingdom, 1),
        SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom, 1),
        SCENARIO_MOON_ROCK_BY_KINGDOM.get(kingdom, 1),
    )
    for kingdom in WORLD_IDS
}

SCENARIO_BLOCKED_BY_KINGDOM = {
    "Cap Kingdom": {5, 6, 7},
    "Cascade Kingdom": {5, 6, 7, 8},
    "Sand Kingdom": {6, 7, 8},
    "Wooded Kingdom": {6, 7},
    "Lake Kingdom": {5, 6},
    "Lost Kingdom": {5, 6},
    "Metro Kingdom": {6, 9, 10, 11, 12, 13, 14, 15},
    "Seaside Kingdom": {5, 6},
    "Snow Kingdom": {5, 6},
    "Luncheon Kingdom": {4, 5, 6, 9, 10},
    "Bowser's Kingdom": {5, 6},
    "Moon Kingdom": {4, 5},
    MUSHROOM_KINGDOM: {4, 5},
}

# Read by is_scenario_floor_gap: scenarios the kingdom only loads transiently, skipped
# like blocked ones when computing safe floors.
SCENARIO_TEMPORARY_BY_KINGDOM = {
    "Metro Kingdom": {7},
}

# Each Randomized Starting Position probe is a full reachability fixed point, so
# the shuffled candidate pool is walked only this far before giving up and
# falling back to a vanilla start. Mirrors StartPositionRando::kMaxProbes.
START_POSITION_MAX_PROBES = 48

RNG_STREAM_SALTS = {
    "Moon": 0x4D6F6F6E,
    "Entrance": 0x456E7472,
    "Requirement": 0x52657175,
    "Skybox": 0xB0B0CAFE,
    "Music": 0xBEE7BEE7,
    "Logic": 0x10C1C10C,
    "Capture": 0x0CA97A11,
    "Ability": 0xAB1117ED,
    "Painting": 0xFA1171A6,
    "Sphinx": 0x5F1A11A5,
    "Kingdom": 0xD14C0D3D,
    "Chest": 0x43686573,
    "StartPosition": 0x53746172,
    "MoonAllocation": 0x4D416C6C,
}


class Rng:
    def __init__(self, seed: int, stream: str = "Logic") -> None:
        self.state = (seed ^ RNG_STREAM_SALTS.get(stream, 0)) & 0xFFFFFFFF

    def next(self) -> int:
        self.state = (self.state * 1664525 + 1013904223) & 0xFFFFFFFF
        return self.state

    def next_modulo(self, value: int) -> int:
        if value <= 0:
            return 0
        return self.next() % value

    def next_modulo64(self, value: int) -> int:
        """Mirror of MoonRando::nextModulo64: TWO words, then the modulo.

        Weighted picks whose totals can exceed 32 bits draw 64 bits in the
        runtime. The word count is not an implementation detail - it is part of
        the sequence, so a mirror that draws one word here desynchronises every
        later draw. Use this wherever the C++ side calls nextModulo64, and
        next_modulo wherever it calls the plain 32-bit one.
        """
        if value <= 0:
            return 0
        return ((self.next() << 32) | self.next()) % value

    def next_below(self, value: int) -> int:
        """Mirror of Rng::nextBelow: uniform over [0, value) from the HIGH bits.

        next_modulo keeps the generator's weak low bits (next_modulo(2) strictly
        alternates), so new runtime code draws with nextBelow instead and its
        mirror has to as well.
        """
        if value <= 0:
            return 0
        return (self.next() * value) >> 32

    def next_float(self) -> float:
        return (self.next() >> 8) / float(1 << 24)

    def shuffle(self, values: list) -> None:
        for index in range(len(values) - 1, 0, -1):
            other = self.next_modulo(index + 1)
            values[index], values[other] = values[other], values[index]


# Total Moons (Randomizer::RunMode::TotalMoons). The journey kingdoms Cap..Moon;
# every one but the chain's first opens from its own globe moon.
TOTAL_MOONS_KINGDOMS = tuple(
    kingdom for kingdom, world_id in sorted(WORLD_IDS.items(), key=lambda kv: kv[1])
    if world_id <= WORLD_IDS["Moon Kingdom"]
)
# Never a starting kingdom: Moon hosts the chapel, and Cloud's opening is empty.
TOTAL_MOONS_NEVER_START = frozenset({"Moon Kingdom", "Cloud Kingdom"})


def total_moons_chain(seed: int, attempt: int = 0) -> list[str]:
    """Mirror of KingdomRando::buildGlobeChain.

    The start kingdom, then the other thirteen journey kingdoms in a shuffled
    order, one per tier. Only the start matters to gameplay - every other
    kingdom opens from its globe whenever that is found - while the order is the
    generator's construction device: tier k is "done" once the globe for tier
    k + 1 is collected. Drawn with next_below (the runtime's nextBelow) and
    salted with the attempt exactly like the ordinary route.
    """
    seed_for_attempt = (seed ^ ((attempt * 0xA341316C) & 0xFFFFFFFF)) & 0xFFFFFFFF
    # Mixed first (Randomizer::mixSeed): the start is the opening draw, and
    # neighbouring seeds otherwise share it.
    rng = Rng(mix_seed_style_axis((seed_for_attempt ^ 0x544D4348) & 0xFFFFFFFF), "Kingdom")
    starts = [k for k in TOTAL_MOONS_KINGDOMS if k not in TOTAL_MOONS_NEVER_START]
    start = starts[rng.next_below(len(starts))]
    rest = [k for k in TOTAL_MOONS_KINGDOMS if k != start]
    for index in range(len(rest) - 1, 0, -1):
        other = rng.next_below(index + 1)
        rest[index], rest[other] = rest[other], rest[index]
    return [start, *rest]


def initial_scenario_by_kingdom(
    seed: int, kingdom: str, randomized: bool = False
) -> int:
    """Return the scenario the runtime gives ``kingdom`` at seed start.

    Keep this calculation in lockstep with Randomizer::getInitialKingdomScenario:
    the start-state option is generated per kingdom from an independent logic RNG
    stream, so changing the iteration order cannot change another kingdom's state.
    """
    vanilla_start = LOGIC_SCENARIO_START_OVERRIDE.get(
        kingdom, SCENARIO_START_BY_KINGDOM.get(kingdom, 1)
    )
    if not randomized:
        return vanilla_start

    minimum_scenario = vanilla_start
    max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom, -1)
    candidates: list[int] = []

    def add_candidate(scenario: int | None) -> None:
        if scenario is None or scenario <= 0:
            return
        scenario = max(scenario, minimum_scenario)
        if max_scenario >= 0 and scenario > max_scenario:
            scenario = max_scenario
        if scenario < minimum_scenario or scenario in candidates:
            return
        candidates.append(scenario)

    add_candidate(vanilla_start)
    add_candidate(SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom))
    # A missing/negative Moon Rock scenario means this kingdom has no selectable
    # Moon Cube state, matching the runtime's candidate filter.
    add_candidate(SCENARIO_MOON_ROCK_BY_KINGDOM.get(kingdom))
    if not candidates:
        return vanilla_start

    world_id = WORLD_IDS.get(kingdom)
    if world_id is None:
        return vanilla_start
    kingdom_salt = ((world_id + 1) * 0x9E3779B9) & 0xFFFFFFFF
    rng_seed = (seed ^ kingdom_salt ^ 0x53544152) & 0xFFFFFFFF
    return candidates[Rng(rng_seed, "Logic").next_modulo(len(candidates))]


@dataclass
class Requirement:
    mode: str
    alternatives: list[frozenset[str]] = field(default_factory=list)
    raw: str = ""
    # Index-parallel with ``alternatives``: the node-access prerequisites of the
    # same OR option, authored as ``@<node_id>`` atoms in the expression. They are
    # kept out of ``alternatives`` so every existing token consumer (enemy swap
    # gates, item search, capture validation) keeps seeing tokens only.
    node_alternatives: list[frozenset[str]] = field(default_factory=list)
    # Computed once, not a property: every evaluation of every alternative on the
    # reachability hot path consults this, and almost no requirement has node
    # atoms, so it has to be a plain attribute read rather than a scan.
    has_node_requirements: bool = field(init=False, default=False)
    # Index-parallel with ``alternatives``: the maximum health the same OR option
    # needs, authored as a ``MinHp<N>`` atom; 0 means none. Kept off the token
    # list for the same reason node access is.
    min_hp_alternatives: list[int] = field(default_factory=list)
    has_min_hp_requirements: bool = field(init=False, default=False)
    # Index-parallel with ``alternatives``: True when the same OR option costs
    # Mario a life (authored ``RequiresDeath``: a death warp back to a
    # checkpoint, a throw that only lands by dying). Such an option is dropped
    # while a death ends or costs the run - Nuzlocke (hard or Soft) and Limited
    # Lives; see LogicWorld.exclude_death_options.
    death_alternatives: list[bool] = field(default_factory=list)
    has_death_requirements: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self.has_node_requirements = any(self.node_alternatives)
        self.has_min_hp_requirements = any(self.min_hp_alternatives)
        self.has_death_requirements = any(self.death_alternatives)

    def death_alternative(self, index: int) -> bool:
        if 0 <= index < len(self.death_alternatives):
            return self.death_alternatives[index]
        return False

    def death_alternative_satisfied(self, index: int, world: "LogicWorld | None") -> bool:
        if world is None or not world.exclude_death_options:
            return True
        return not self.death_alternative(index)

    def min_hp_alternative(self, index: int) -> int:
        if 0 <= index < len(self.min_hp_alternatives):
            return self.min_hp_alternatives[index]
        return 0

    def min_hp_alternative_satisfied(self, index: int, world: "LogicWorld | None") -> bool:
        # The host runner has no Health Upgrade host table, so it credits one
        # fixed maximum (world.logic_max_hp: the base game's 3 unless the caller
        # says otherwise). The C++ runtime is what grows it as upgrades are
        # collected; see MoonRando.cpp logicMaxHp.
        needed = self.min_hp_alternative(index)
        if needed <= 0 or world is None:
            return True
        return world.logic_max_hp >= needed

    def node_alternative(self, index: int) -> frozenset[str]:
        if 0 <= index < len(self.node_alternatives):
            return self.node_alternatives[index]
        return frozenset()

    def node_alternative_satisfied(
        self, index: int, reachable_nodes: set[str] | None
    ) -> bool:
        # reachable_nodes None means "evaluated without a reachability set" - the
        # maximal-state traversability proofs. Those already grant every token, so
        # granting node access too keeps them answering "is this physically
        # crossable at all" rather than silently going impossible.
        nodes = self.node_alternative(index)
        if not nodes or reachable_nodes is None:
            return True
        return nodes <= reachable_nodes

    def is_satisfied_by(
        self,
        state: "LogicState",
        world: "LogicWorld",
        stage: str | None = None,
        reachable_nodes: set[str] | None = None,
    ) -> bool:
        if self.mode in ("unset", "free"):
            return True
        if self.mode in ("impossible", "raw"):
            return self.mode == "raw" and world.treat_raw_requirements_as_free
        # stage: where the requirement is evaluated; Enemy Swap can remap a
        # stage's capture tokens (world.remap_token), mirroring the C++
        # EnemySwapRando::remapLogicToken call in MoonRando. A token-less
        # full-pool result disables only alternatives that require that token.
        check_nodes = self.has_node_requirements and reachable_nodes is not None
        check_hp = self.has_min_hp_requirements
        check_death = self.has_death_requirements
        return any(
            world.is_requirement_alternative_enabled(stage, alt)
            and (not check_nodes or self.node_alternative_satisfied(index, reachable_nodes))
            and (not check_hp or self.min_hp_alternative_satisfied(index, world))
            and (not check_death or self.death_alternative_satisfied(index, world))
            and all(state.has_token(world.remap_token(stage, token), world) for token in alt)
            for index, alt in enumerate(self.alternatives)
        )


@dataclass
class LogicToken:
    token: str
    token_type: str
    display_name: str
    category: str
    prerequisite: str
    always_unlocked: bool
    requires_any_cap_throw: bool
    can_start_with_seed: bool


@dataclass
class Room:
    stage: str
    kingdom: str
    stage_display_name: str
    area_scope: str


@dataclass
class LogicNode:
    node_id: str
    kingdom: str
    stage: str
    node_type: str
    status: str
    side: str = ""
    scenario_indices: str = ""


@dataclass
class RouteEdge:
    edge_id: str
    from_node_id: str
    to_node_id: str
    kingdom: str
    scenario_mask: int
    requirement: Requirement
    bidirectional: bool
    status: str
    difficulty: str = ROUTE_DIFFICULTY_CASUAL
    option_scenario_masks: tuple[int, ...] = ()


@dataclass
class Moon:
    moon_id: str
    kingdom: str
    stage: str
    stage_display_name: str
    moon_name: str
    obj_id: int
    uid: int
    flags: str
    from_node_id: str
    state_requirement: Requirement
    local_requirement: Requirement
    local_option_scenario_masks: tuple[int, ...]
    scenario_floor: int | None
    scenario_mask: int
    scenario_move_to: int | None
    story_order: int | None
    story_move_to: int | None
    effort_level: str
    local_difficulty: str = ROUTE_DIFFICULTY_CASUAL
    capture_unlocks: list[str] = field(default_factory=list)
    ability_unlocks: list[str] = field(default_factory=list)
    # The home/physical kingdom remains in kingdom. Allocation only changes
    # the credited item kingdom, and the reward-triple override only changes
    # item value; location/scenario compatibility keeps using the fields above.
    reward_is_multi: bool | None = None
    assigned_kingdom: str | None = None
    # Total Moons: the kingdom this moon's globe opens, set by
    # LogicRandomizer.assign_unlocks. A rider like the Moon Rock keys - the moon
    # still counts toward its credited kingdom and the run total.
    globe_kingdom: str | None = None

    @property
    def is_multi(self) -> bool:
        return "ShineFlag_Multi" in self.flags

    @property
    def is_reward_multi(self) -> bool:
        return self.is_multi if self.reward_is_multi is None else self.reward_is_multi

    @property
    def credit_kingdom(self) -> str:
        return self.assigned_kingdom if self.assigned_kingdom is not None else self.kingdom

    @property
    def is_story(self) -> bool:
        return "ShineFlag_Story" in self.flags

    @property
    def is_hint_art(self) -> bool:
        return "ShineFlag_HintArt" in self.flags

    @property
    def is_toadette(self) -> bool:
        return "ShineFlag_Toadette" in self.flags

    @property
    def is_princess_peach(self) -> bool:
        return is_princess_peach_moon(self)

    @property
    def moon_value(self) -> int:
        return 3 if self.is_reward_multi else 1


@dataclass
class EntranceLink:
    link_index: int
    kingdom: str
    home_stage: str
    home_entrance_in: str
    home_entrance_out: str
    sub_stage: str
    sub_entrance_in: str
    sub_entrance_out: str
    home_in_node_id: str
    home_out_node_id: str
    sub_near_node_id: str
    sub_far_node_id: str
    status: str
    # Pinned to vanilla because it is a story/internal route, so Shuffle Story
    # Loading Zones may put it back in the pool. Decided at load time from the
    # RAW authored status: the loader rewrites "excluded" to "vanilla" (an
    # excluded row is still a working two-way door, just not a shuffled one),
    # and those rows are emphatically not story routes.
    story_shufflable: bool = False


def is_ice_cave_link(entrance: EntranceLink) -> bool:
    return (
        entrance.home_stage == "SandWorldHomeStage"
        and entrance.sub_stage == "SandWorldPressExStage"
    )


def is_ice_cave_fixed_return_alias(entrance: EntranceLink) -> bool:
    return (
        is_ice_cave_link(entrance)
        and entrance.status == "vanilla"
        and entrance.sub_entrance_out == "arijigoku1"
    )


def is_ice_cave_primary_link(entrance: EntranceLink) -> bool:
    """The shuffled Ice Cave row: ceiling drop in, Jaxi-ruins pipe out.

    Mirrors EntranceDB::findIceCavePrimaryLink.
    """
    return (
        is_ice_cave_link(entrance)
        and entrance.status == "active"
        and entrance.home_entrance_in == "arijigoku"
        and entrance.sub_entrance_out == "arijigoku2"
    )


def is_ice_cave_exit_only_home_side(entrance: EntranceLink, side: str) -> bool:
    """Both Ice Cave rows' overworld-out side is the Jaxi-ruins return pipe.

    The game marks those pipes exit-only twice over: the rows carry
    DoorSideBehavior_ReturnSpawn and the endpoints (arijigoku1/arijigoku2)
    carry the ExitOnly actor flag, so the player can only LAND there coming
    out of the cave - never walk in. The runtime agrees
    (EntranceDB::isHomeOutEnterable is false), never pools or routes those
    handles, and getHomeDoorConn falls back to the pit connection for them.
    """
    return is_ice_cave_link(entrance) and side == "home_out"


def is_peach_castle_link(entrance: EntranceLink) -> bool:
    """The Mushroom Kingdom castle door, pinned under Toadette Medal mode.

    Mirrors the stage pair EntranceRando::isLinkPinnedToVanilla tests.
    """
    return (
        entrance.home_stage == "PeachWorldHomeStage"
        and entrance.sub_stage == "PeachWorldCastleStage"
    )


# Sub-stages that are shops. Mirrors EntranceRando::isShopSubStage.
SHOP_SUB_STAGES = frozenset({
    "SandWorldShopStage",
    "LakeWorldShopStage",
    "ClashWorldShopStage",
    "CityWorldShop01Stage",
    "SnowWorldShopStage",
    "LavaWorldShopStage",
    "SkyWorldShopStage",
    "MoonWorldShopRoom",
    "PeachWorldShopStage",
})


def is_sand_shop_back_entrance(entrance: EntranceLink) -> bool:
    """Mirrors EntranceRando::isSandShopBackEntrance."""
    return entrance.sub_stage == "SandWorldShopStage" and entrance.home_entrance_in == "bar2"


def is_shop_link(entrance: EntranceLink) -> bool:
    """Mirrors EntranceRando::isShopLink."""
    return entrance.sub_stage in SHOP_SUB_STAGES and not is_sand_shop_back_entrance(entrance)


def is_darker_side_link(entrance: EntranceLink) -> bool:
    """Mirrors EntranceRando::isDarkerSideLink."""
    return (
        entrance.home_stage == "Special2WorldHomeStage"
        and entrance.sub_stage == "Special2WorldLavaStage"
    )


def is_deep_woods_area(entrance: EntranceLink) -> bool:
    """Mirrors EntranceDB::isDeepWoodsArea."""
    return (
        entrance.home_stage == "ForestWorldHomeStage"
        and entrance.sub_stage == "ForestWorldWoodsStage"
    )


# ── Shuffle Story Loading Zones ──────────────────────────────────────────────
#
# A handful of loading zones are authored status "vanilla": the curated data
# pins them so the shuffle never touches them. Most are pinned because they are
# the game's story or internal routes - the Cap tower, the Sand pyramid and
# underground, the Metro sewer and city hall, the Wooded tower and boss arena,
# Shiveria, the Moon capture parade, the Mushroom boss paintings, the Dark Side
# rematch rooms, the Darker Side gauntlet's internal pipes. Shuffle Story
# Loading Zones puts those back into the pool.
#
# The pairs below stay pinned whatever the setting says. Two are structural
# rather than story, and the rest are story routes we deliberately keep:
#
# - The Ice Cave return alias. Its home side is the exit-only return spawn of
#   the Ice Cave entrance pipe, which is itself an ordinary active link; the
#   vanilla row exists to name that return surface, not to be a door.
# - The Darker Side entry warp. The runtime reserves this one itself and hangs
#   a one-way home warp off a root-reachable door (see the Darker Side block
#   in EntranceRando), so it is rejected before the pool check either way.
#   Listed here so the two runtimes agree on the count rather than relying on
#   a later rejection.
# - The Moon wedding chapel. This is MoonRequirement's kMoonChapelStage: the
#   door the moon-requirement gate is checked on, and the room the run is won
#   in. ScenarioPatcher also pins it to scenario 1 unconditionally. Shuffling
#   the way in would put the ending behind an unrelated door and leave that
#   gate guarding nothing.
# - The six painting room -> boss re-fight paintings. The curated area rows say
#   "Painting room to boss refight is intentionally left vanilla for user
#   experience", and the shape makes it more than a preference: each link is
#   same_side/same_side and its home side has exactly ONE endpoint, the
#   PictureStageChange painting itself at (0, 600, -900). There is no return
#   spawn to arrive on, so wiring a door to that home side drops the player
#   straight onto the painting's own trigger and the vanilla transition eats
#   them into the arena before they see the room - two different doors both
#   ending at the boss re-fight. Freeing the sub side has the mirror problem:
#   the arena becomes a destination whose only way out is back through the
#   painting.
#
# generate_runtime_logic.py imports the predicate below rather than restating
# the list, and bakes the verdict into
# LogicData::sEntrances[i].storyShufflable, so the host solver and the C++
# runtime cannot disagree about which doors these are.
NEVER_SHUFFLED_VANILLA_LINKS = frozenset({
    ("SandWorldHomeStage", "SandWorldPressExStage"),
    ("Special2WorldHomeStage", "Special2WorldLavaStage"),
    ("MoonWorldHomeStage", "MoonWorldWeddingRoomStage"),
    ("PeachWorldPictureBossForestStage", "RevengeForestBossStage"),
    ("PeachWorldPictureBossKnuckleStage", "RevengeBossKnuckleStage"),
    ("PeachWorldPictureBossMagmaStage", "RevengeBossMagmaStage"),
    ("PeachWorldPictureBossRaidStage", "RevengeBossRaidStage"),
    ("PeachWorldPictureGiantWanderBossStage", "RevengeGiantWanderBossStage"),
    ("PeachWorldPictureMofumofuStage", "RevengeMofumofuStage"),
})

# (home_stage, sub_stage, home_entrance_in): pinned on the named row only, where
# the stage pair also has a row Shuffle Story Loading Zones may free. The
# Inverted Pyramid's 2D pipes (pyramid02 into the lower interior, pyramid03 into
# the upper) arrive and leave in 2D, on the pyramid's outer wall. Their rows came
# in after the pyramid01/pyramid04 story doors, which stay shufflable; pinning
# these keeps the Story pool, and so every seed using it, as it was.
NEVER_SHUFFLED_VANILLA_LINK_ROWS = frozenset({
    ("SandWorldHomeStage", "SandWorldPyramid000Stage", "pyramid02"),
    ("SandWorldHomeStage", "SandWorldPyramid001Stage", "pyramid03"),
})


# Links whose sub side is ONE interface rather than two doors: an arrival spawn
# the player can never walk into, plus the real departure door. Grouping them is
# what makes the return match - you drop into Shiveria through the ice well and
# leave by the pipe, so entering whatever the pipe pairs with has to put you back
# at the drop, not inside the pipe.
#
# Jaxi Driving (Sand Sphinx) is the same shape, but only on its primary row: the
# overworld drop ("aaa") lands on a PlayerStartObjNoLink, and the "run00" pipe
# beside it is the way back. Split into two doors, the spawn and the pipe were
# wired to two different loading zones, so whatever led into the spawn had no
# return. Its "run00return" row (the far end of the ride) shares the stage pair
# but is a genuine second exit, so that one is matched by home entrance too.
#
# A literal list, not a predicate over endpoint flags: other links share the
# shape (Cap PushBlockEx, the two Sand Press rows - the Ice Cave couples its pipe
# through its return alias instead) and none of them is reported wrong. Mirrors
# EntranceRando::isDirectedSubLink - keep the two in step.
DIRECTED_SUB_LINKS = frozenset({
    ("SnowWorldHomeStage", "SnowWorldTownStage"),
    ("SnowWorldTownStage", "SnowWorldLobby000Stage"),
})

# (home_stage, sub_stage, home_entrance_in): directed only on the named row.
DIRECTED_SUB_LINK_ROWS = frozenset({
    ("SandWorldHomeStage", "SandWorldSphinxExStage", "aaa"),
})


def is_directed_sub_link(
    home_stage: str, sub_stage: str, home_entrance_in: str | None = None
) -> bool:
    """Is this link's sub side a single entrance/exit pair?"""
    if (home_stage, sub_stage) in DIRECTED_SUB_LINKS:
        return True
    return (home_stage, sub_stage, home_entrance_in) in DIRECTED_SUB_LINK_ROWS


def entrance_has_far_door(entrance: "EntranceLink") -> bool:
    """Does the sub-area have a far door of its own to leave by?

    Read from the generated door data (EntranceRando::linkHasFarDoor), not from
    the id columns: Fork Flickin', Roulette Tower and Swinging Along the
    High-Rises have a far door that shares its ChangeStageId with the near one.
    For every other link the two answers are the same.
    """
    return entrance_doors.door_flags_for(entrance.link_index).far_door


def may_shuffle_vanilla_pin(
    home_stage: str, sub_stage: str, home_entrance_in: str | None = None
) -> bool:
    """May Shuffle Story Loading Zones free a vanilla pin between these stages?

    Takes the raw stage names rather than an EntranceLink so the runtime-table
    generator can ask the same question of a CSV row.
    """
    return (
        (home_stage, sub_stage) not in NEVER_SHUFFLED_VANILLA_LINKS
        and (home_stage, sub_stage, home_entrance_in) not in NEVER_SHUFFLED_VANILLA_LINK_ROWS
    )


def find_deep_woods_primary(entrances: "Iterable[EntranceLink]") -> int:
    """Mirrors EntranceDB::findDeepWoodsPrimaryLink: the Jyukai001 drop, else the first."""
    fallback = -1
    for entrance in entrances:
        if entrance.status not in ("active", "vanilla") or not is_deep_woods_area(entrance):
            continue
        if fallback < 0:
            fallback = entrance.link_index
        if entrance.home_entrance_in == "Jyukai001":
            return entrance.link_index
    return fallback


@dataclass
class Placement:
    location_id: str
    item_id: str


@dataclass
class EntrancePlacement:
    source_index: int
    destination_index: int
    is_home_warp: bool = False


@dataclass
class PaintingLink:
    link_id: str
    source_node_id: str
    destination_node_id: str
    bidirectional: bool
    status: str


@dataclass
class PathStep:
    location_id: str
    item_id: str
    reason: str
    sphere: int
    unlocked_tokens: list[str] = field(default_factory=list)


@dataclass
class RandomizationResult:
    placements: list[Placement]
    entrance_placements: list[EntrancePlacement]
    path: list[PathStep]
    warnings: list[str]
    final_objective_reached: bool = False
    final_objective_note: str = ""
    # Doors the fill chose, in order. Anything not listed here was paired by
    # the leftover pass once placement finished.
    entrance_wire_steps: list = field(default_factory=list)


@dataclass
class LogicSettings:
    seed: int
    starting_kingdoms: list[str] = field(default_factory=lambda: ["Cap Kingdom", "Cascade Kingdom"])
    kingdom_order: list[str] = field(default_factory=lambda: list(KINGDOM_ORDER))
    kingdom_tiers: list[tuple[str, ...]] = field(default_factory=lambda: list(KINGDOM_TIERS))
    moon_requirements: dict[str, int] = field(default_factory=lambda: dict(VANILLA_MOON_REQUIREMENTS))
    capture_rando: bool = True
    ability_rando: bool = True
    # Movement Abilities (Randomizer::MoonGravityMode and the four checkboxes).
    # Each names an ability token that only joins the ability reward pool when
    # its own dial asks for it; otherwise the token is granted at the start.
    # Defaults reproduce a seed generated before the page existed.
    # moon_gravity: "unlocked" | "ability_lock" | "moon_requirements"
    #               | "extra_moon_requirements".
    moon_gravity: str = "unlocked"
    swim_lock: bool = False
    grab_lock: bool = False
    jaxi_lock: bool = False
    scooter_lock: bool = False
    rocket_flower_lock: bool = False
    npc_talk_lock: bool = False
    pipe_2d_lock: bool = False
    timer_challenge_lock: bool = False
    # Bonus Abilities: the regular Jump (Randomizer::isJumpLockEnabled). Opt-in;
    # off means SingleJump is granted at the start exactly as it always was. The
    # graph never names SingleJump - it only matters as Double Jump's prerequisite.
    jump_lock: bool = False
    # Bonus Abilities: the Wallet (Randomizer::isWalletLockEnabled). Opt-in; off
    # means Wallet is granted at the start. The graph names it on every gold-coin
    # Crazy Cap purchase (the "Shopping in ..." moons). Purple Wallet has no
    # token at all - purple coins are out of logic - so it needs no dial here.
    wallet_lock: bool = False
    # Bonus Abilities: Paintings and Odyssey Travel
    # (Randomizer::isPaintingsLockEnabled / isOdysseyTravelLockEnabled). Opt-in;
    # off means the token is granted at the start. The graph names neither:
    # LogicRandomizer applies Paintings to every painting link and Odyssey
    # Travel to every kingdom the Odyssey opens (see has_painting_travel /
    # has_odyssey_travel), mirroring MoonRando.
    paintings_lock: bool = False
    odyssey_travel_lock: bool = False
    # Start with a Random Jump: the token the runtime drew (one of SingleJump,
    # Backflip, LongJump, Spin, SideFlip), or None. Granted standalone - a
    # starting Backflip or Long Jump does NOT bring Crouch with it.
    starting_jump: str | None = None
    # "off" | "coupled" | "limited" | "decoupled". The bool spelling is still
    # accepted for compatibility and normalized in __post_init__.
    entrance_mode: str = "coupled"
    entrance_rando: bool | None = None
    # "randomized" | "swap" | "vanilla", mirroring Randomizer::ShopLocationMode.
    shop_locations: str = "randomized"
    # Shuffle Story Loading Zones (Randomizer::isStoryEntranceShuffleEnabled).
    # Adds the story/internal routes the curated data pins to vanilla to the
    # shuffle pool - see NEVER_SHUFFLED_VANILLA_LINKS. Only bites while
    # entrance_mode is not "off", exactly like shop_locations.
    shuffle_story_entrances: bool = False
    # No Logic bypasses capture/ability and trick requirements only. Authored
    # topology, impossible edges, scenarios and physical story order still apply.
    no_logic: bool = False
    logic_difficulty: str = ROUTE_DIFFICULTY_CASUAL
    # Maximum health credited to route options authored with MinHp<N>. The
    # host runner has no Health Upgrade host table, so it is one fixed value:
    # the base game's 3 by default, the Starting Health for a Health Upgrades
    # run (what is guaranteed before any upgrade), 1 for Extreme. The C++
    # runtime grows it with every Health Upgrade moon the logic has collected.
    logic_max_hp: int = 3
    # Drop OR options authored RequiresDeath. The C++ runtime does this whenever
    # Nuzlocke (hard or Soft) or Limited Lives is on; the host runner has no run
    # modes, so the caller says so.
    exclude_death_options: bool = False
    # RETIRED: folded into seed_difficulty, where a value of "hard" reproduces
    # it exactly. Still accepted so old callers keep working; __post_init__
    # promotes it and then forgets it.
    prioritize_difficult_movement: bool = False
    # Subarea Keys (see logic/subarea_keys.py). The C++ runtime is what actually
    # generates seeds, so this side exists to keep the audits' reachability model
    # in step with it. "unlocked" leaves every sub-area open, as before.
    subarea_unlock_mode: str = subarea_keys.MODE_UNLOCKED
    # Carrier moon per key slot, {slot_index: moon_id}. Left empty a slot counts
    # as already held, so merely selecting a mode cannot make an audit report
    # everything unreachable - a caller has to supply the assignment it wants to
    # model.
    subarea_key_items: dict[int, str] = field(default_factory=dict)
    cloud_kingdom_moons_unlock_paintings: bool = False
    # Which kingdoms own a warp painting: "vanilla" (the ten the base game
    # ships), "extended" (+ Cap, Lost, Moon), "all" (+ Cloud, Ruined, Dark
    # Side), or "custom" (painting_pool_kingdoms decides, base-game paintings
    # included). Mirrors Randomizer::PaintingSet. The added paintings exist in
    # painting_links.csv unconditionally, so an audit that does not set this
    # would assume routes the runtime never builds.
    painting_set: str = PAINTING_SET_VANILLA
    # Only read under PAINTING_SET_CUSTOM; mirrors the runtime's pool mask.
    painting_pool_kingdoms: "frozenset | None" = None
    # How many painting PAIRS the seed places, as an offset from the vanilla ten
    # (-6, -3, 0, +3, +6). Mirrors Randomizer::PaintingCount. Clamped to the pool.
    painting_count_offset: int = 0
    # A hand-entered pair count, 0 to the pool size, mirroring
    # Randomizer::PaintingCount_Custom. None means one of the named offsets
    # above is in force instead. Recorded rather than enforced, like
    # painting_count_offset: an audit that wants one specific draw passes the
    # kingdoms it drew in painting_kingdoms, which is the only thing
    # is_painting_node_built reads.
    painting_pairs_custom: "int | None" = None
    # Painting unlocks, mirroring the Painting Unlocks page. Off, every painting
    # the seed places is open from the start. The kingdoms carry the unlocks on
    # their moons; None means the runtime default, Cloud Kingdom alone.
    painting_unlocks_enabled: bool = True
    painting_unlock_kingdoms: "frozenset | None" = None
    # Reallocate if Required: top the unlock kingdoms up out of the wider moon
    # pool so every painting has a moon of its own. Recorded rather than
    # enforced, for the same reason starting_unlocked_paintings is - this
    # auditor does not model the unlock gate at all.
    painting_unlock_reallocation: bool = False
    # The kingdoms the seed actually drew, when a caller wants to audit one
    # specific draw. None means "every kingdom the pool allows", which is what a
    # count that fills the pool produces - and what the default Vanilla/Vanilla
    # pair has always meant.
    painting_kingdoms: "frozenset | None" = None
    # How many painting links the seed opens before any Cloud Kingdom moon is
    # collected (1..7). Mirrors Randomizer::getStartingUnlockedPaintings, and is
    # a floor: PaintingRando raises it to links-minus-Cloud-credits when the seed
    # has more pairs than Cloud has moons to open them with. Recorded rather than
    # enforced here - can_use_painting_node does not model the Cloud unlock gate
    # at all, so this auditor is already strictly more permissive than the
    # runtime on that axis, and lowering it would not make it less so.
    starting_unlocked_paintings: int = 1
    world_peace_requirement: bool = False
    triple_moons_anywhere: bool = False
    starting_tokens: list[str] = field(default_factory=list)
    # The three placement axes. They default to None rather than "standard" so
    # __post_init__ can tell "the caller never named this axis" from "the caller
    # explicitly chose Standard" - a retired seed_style only fills in the axes
    # nobody named, and an explicit Standard has to survive it. Normalized to a
    # real level (never None) by the end of __post_init__.
    #
    # How early captures/abilities enter the critical path.
    unlock_pacing: str | None = None
    # How many simultaneous options the player has, and what kind of doors the
    # entrance fill prefers to wire.
    seed_openness: str | None = None
    # How long and how demanding the completion path is: sphere depth, how far
    # an unlock sits from the gate it opens, and how much of the allowed harder
    # movement is actually required.
    seed_difficulty: str | None = None
    # RETIRED, accepted as an alias: resolved into the three axes above.
    seed_style: str | None = None
    # Moon Rock Keys. NOT modelled as progression - nothing here mirrors
    # MoonRando::buildMoonRockKeys, so the host cannot say which moon carries
    # which kingdom's key. Read only by warn_unmodelled_progression_categories,
    # so a run with it on says out loud that its placement weighting will differ
    # from the runtime instead of quietly disagreeing.
    moon_rock_keys: bool = False
    # Toadette Medal mode. Only its entrance consequence is modelled here: the
    # medal gate lives on the Peach castle door, so the runtime keeps that link
    # vanilla instead of shuffling it (EntranceRando::isLinkPinnedToVanilla).
    toadette_medal_mode: bool = False
    # Enemy/Capture Swap: when on, swappable capture requirements are
    # unavailable (config/enemy_swap_rules.csv; see logic/enemy_swap.py).
    enemy_swap: bool = False
    # ChaosSwapMode values: 0 off, 1 same category, 2 same category + combat,
    # and (props only) 3 the same pool plus deterministic deletion.
    npc_swap: int = 0
    prop_swap: int = 0
    prop_swap_chance: int = 0
    two_d_swap: bool = False
    # Talkatoo relocation (each kingdom's Poetter perch is forced to a
    # non-Poetter replacement and one other placement in the kingdom becomes
    # the bird). Only acts while enemy_swap is also on.
    talkatoo_swap: bool = False
    # Percent chance that a connection or moon the Logic Graph can do without
    # a capture gets one of its Capture Graph alternatives placed. Only acts
    # while enemy_swap is also on.
    alternative_capture_chance: int = 50
    # Preserve configured Policy_Logic capture sources and their matching stage
    # requirements. Defaults off so Chaos may randomize every capture source.
    keep_critical_captures: bool = False
    # Mirrors the gameplay map mode that exposes every kingdom as a travel
    # destination immediately while route progression remains ordered.
    all_kingdoms_start_unlocked: bool = False
    # Mirrors Randomizer::isStartKingdomStateRandoEnabled().
    start_kingdom_state_rando: bool = False
    # Randomized Starting Position (Randomizer::getStartPositionMode): "vanilla",
    # "overworld", "max", or "odyssey". See logic/start_position.py and the
    # transient-access model in LogicRandomizer.apply_start_position. "odyssey"
    # is logic-equivalent to "vanilla"; it only changes where the player is
    # standing when the file opens.
    start_position_mode: str = "vanilla"
    # Attempt salt for the start-position roll, mirroring the per-attempt
    # dependency rebuild the runtime does.
    start_position_attempt: int = 0
    # Attempt salt for the entrance build. EntranceRando::buildRemapTable and
    # beginIncrementalBuild both seed the Entrance stream with
    # seed ^ (attempt * 0x9E3779B9), so a retry reshuffles the doors. Attempt 0
    # xors in nothing, which is why the default matches a plain seed.
    entrance_attempt: int = 0
    # Moon Allocation settings mirror the runtime accessors. The optional
    # aliases accept names used by older host callers without changing the
    # serialized/player-facing values.
    moon_rando_enabled: bool = True
    moon_randomization_enabled: bool | None = None
    moon_reallocation_enabled: bool = False
    randomize_moon_allocation: bool = False
    moon_allocation_difficulty: str | int = "vanilla"
    moon_coin_policy: str | int = "vanilla"
    cap_kingdom_moon_use: str | int = "coins"
    cloud_kingdom_moon_use: str | int = "coins"
    moon_kingdom_moon_use: str | int = "coins"
    # What every kingdom's moons hand out, one 7-bit mask per kingdom, in
    # WorldId order - the host's Randomizer::getKingdomMoonUseMask array. When
    # absent the three scalars above still answer for Cap/Cloud/Moon and the
    # remaining kingdoms fall back to their compiled defaults, so older
    # settings objects keep working unchanged.
    kingdom_moon_use_masks: list[int] | None = None
    cap_moon_use: str | int | None = None
    cloud_moon_use: str | int | None = None
    moon_moon_use: str | int | None = None
    randomize_triple_moons: bool = False
    starting_equipment: str | int = "normal"
    # Randomizer::getStartingThrowCount(). Only 0 vs. not-0 is modelled: 0 is
    # the Custom no-throw start (no starting cap throw at all, so all four sit
    # in the reward pool); anything else keeps the single seeded starting throw.
    starting_throws: int = 1
    # Test/host overrides are intentionally optional; normal seeds use the
    # fixed runtime constants and the configured starting-equipment reduction.
    required_capture_slots: int | None = None
    required_ability_slots: int | None = None
    moon_reallocation: bool | None = None
    enable_moon_reallocation: bool | None = None
    moon_allocation_randomize: bool | None = None
    allocation_difficulty: str | int | None = None
    coin_policy: str | int | None = None
    # Total Moons (Randomizer::RunMode::TotalMoons): the moon total the chapel
    # asks for, or None for an ordinary kingdom-requirement run. When set,
    # __post_init__ replaces the route with the globe chain (total_moons_chain),
    # zeroes every moon requirement, and starts from the chain's first kingdom
    # alone - the settings the runtime hides in that mode are ignored.
    total_moons_target: int | None = None
    # The generation attempt the chain is salted with (KingdomRando::rebuild's
    # attempt), for auditing one specific runtime attempt.
    total_moons_attempt: int = 0
    # {kingdom: moon_id}: which moon carries each kingdom's globe. Left empty,
    # assign_unlocks picks carriers itself; the runtime's buildKingdomGlobes is
    # not mirrored draw for draw, so an audit of one real seed passes these.
    kingdom_globe_items: dict[str, str] = field(default_factory=dict)

    @property
    def total_moons(self) -> bool:
        return self.total_moons_target is not None

    def __post_init__(self) -> None:
        self.logic_difficulty = normalize_route_difficulty(self.logic_difficulty, preserve_invalid=False)
        if self.total_moons_target is not None:
            # Mirrors the runtime's effective settings in this mode: Kingdom
            # Order, Journey Length, World Peace and every requirement setting
            # are hidden and neutral, and the map options that open kingdoms
            # from the start read as Visited.
            chain = total_moons_chain(self.seed, self.total_moons_attempt)
            self.kingdom_order = list(chain)
            self.kingdom_tiers = [(kingdom,) for kingdom in chain]
            self.starting_kingdoms = [chain[0]]
            self.moon_requirements = {kingdom: 0 for kingdom in WORLD_IDS}
            self.world_peace_requirement = False
            self.all_kingdoms_start_unlocked = False
            self.moon_rando_enabled = True

        # entrance_rando used to be a bool. Accept it, then speak only in modes.
        if self.entrance_rando is not None:
            self.entrance_mode = "coupled" if self.entrance_rando else "off"
        if self.entrance_mode not in ENTRANCE_MODES:
            self.entrance_mode = "coupled"
        self.entrance_rando = self.entrance_mode != "off"
        if self.shop_locations not in SHOP_LOCATION_MODES:
            self.shop_locations = "randomized"

        # A caller that still passes seed_style gets it expanded into the axes,
        # unless it also set an axis explicitly - an explicit choice always wins.
        if self.seed_style is not None:
            style = self.seed_style if self.seed_style in SEED_STYLES else "standard"
            pacing, openness, difficulty = LEGACY_SEED_STYLE_AXES[style]
            if self.unlock_pacing is None:
                self.unlock_pacing = pacing
            if self.seed_openness is None:
                self.seed_openness = openness
            if self.seed_difficulty is None:
                self.seed_difficulty = difficulty

        if self.unlock_pacing not in UNLOCK_PACINGS:
            self.unlock_pacing = "standard"
        if self.seed_openness not in SEED_OPENNESS_LEVELS:
            self.seed_openness = "standard"
        if self.seed_difficulty not in SEED_DIFFICULTIES:
            self.seed_difficulty = "standard"

        # The retired checkbox behaved exactly like seed_difficulty "hard".
        # Only promote: a difficulty that is already harder wins.
        #
        # "random" sits at the END of SEED_DIFFICULTIES, above "brutal", so a
        # bare index compare silently skips it - and that is exactly the migrated
        # Mystery case, whose difficulty axis is random and can roll relaxed. The
        # old checkbox applied independently of the style and always masked casual
        # alternatives, so an unresolved difficulty is not evidence of anything
        # harder and gets pinned like any level below hard. Mirrors
        # Randomizer::applyLegacyPrioritizeDifficultMovement.
        if self.prioritize_difficult_movement:
            if (
                self.seed_difficulty == "random"
                or SEED_DIFFICULTIES.index(self.seed_difficulty)
                < SEED_DIFFICULTIES.index("hard")
            ):
                self.seed_difficulty = "hard"
            self.prioritize_difficult_movement = False
        self.start_position_mode = normalize_start_position_mode(self.start_position_mode)
        if self.moon_randomization_enabled is not None:
            self.moon_rando_enabled = bool(self.moon_randomization_enabled)
        if self.moon_reallocation is not None:
            self.moon_reallocation_enabled = bool(self.moon_reallocation)
        if self.enable_moon_reallocation is not None:
            self.moon_reallocation_enabled = bool(self.enable_moon_reallocation)
        if self.moon_allocation_randomize is not None:
            self.randomize_moon_allocation = bool(self.moon_allocation_randomize)
        if self.allocation_difficulty is not None:
            self.moon_allocation_difficulty = self.allocation_difficulty
        if self.coin_policy is not None:
            self.moon_coin_policy = self.coin_policy
        if self.cap_moon_use is not None:
            self.cap_kingdom_moon_use = self.cap_moon_use
        if self.cloud_moon_use is not None:
            self.cloud_kingdom_moon_use = self.cloud_moon_use
        if self.moon_moon_use is not None:
            self.moon_kingdom_moon_use = self.moon_moon_use

    def _resolve_axis(self, value: str, names: tuple[str, ...], salt: int) -> str:
        # "random" resolves from the seed alone, with a per-axis salt so the
        # three stay independent. Deliberately NOT a draw from a generator
        # stream: a reloaded run rebuilds from seed + attempt and has to land on
        # the same level. Mirrors Randomizer::getResolved*.
        if value != "random":
            return value
        return names[mix_seed_style_axis(self.seed ^ salt) % SEED_AXIS_LEVEL_COUNT]

    def resolved_unlock_pacing(self) -> str:
        return self._resolve_axis(self.unlock_pacing, UNLOCK_PACINGS, 0xA341316C)

    def resolved_seed_openness(self) -> str:
        return self._resolve_axis(self.seed_openness, SEED_OPENNESS_LEVELS, 0xC8013EA4)

    def resolved_seed_difficulty(self) -> str:
        return self._resolve_axis(self.seed_difficulty, SEED_DIFFICULTIES, 0xAD90777D)

    def unlock_pacing_level(self) -> int:
        return UNLOCK_PACINGS.index(self.resolved_unlock_pacing())

    def seed_openness_level(self) -> int:
        return SEED_OPENNESS_LEVELS.index(self.resolved_seed_openness())

    def seed_difficulty_level(self) -> int:
        return SEED_DIFFICULTIES.index(self.resolved_seed_difficulty())


class LogicState:
    def __init__(self, settings: LogicSettings, world: "LogicWorld") -> None:
        self.accessible_kingdoms = (
            set(WORLD_IDS)
            if settings.all_kingdoms_start_unlocked
            else set(settings.starting_kingdoms)
        )
        self.accessible_stages = {MAIN_STAGE_BY_KINGDOM[k] for k in self.accessible_kingdoms if k in MAIN_STAGE_BY_KINGDOM}
        self.tokens = {token.token for token in world.tokens.values() if token.always_unlocked}
        if not settings.ability_rando:
            self.tokens.update(token.token for token in world.tokens.values() if token.token_type == "ability")
        # A Movement Ability whose dial is off is granted even with ability rando
        # on, matching MoonRando::initState - the fill must not route around a
        # lock nobody asked for.
        self.tokens.update(
            token for token in MOVEMENT_ABILITY_TOKENS
            if token in world.tokens and movement_ability_granted(settings, token)
        )
        if not settings.capture_rando:
            self.tokens.update(token.token for token in world.tokens.values() if token.token_type == "capture")
        def grant_starting_token(token_name: str) -> None:
            token = world.tokens.get(token_name)
            if not token or token_name in self.tokens:
                return
            prerequisite = normalize_prerequisite(token.prerequisite)
            if prerequisite:
                grant_starting_token(prerequisite)
            self.tokens.add(token_name)
        for token_name in settings.starting_tokens:
            grant_starting_token(token_name)
        # The starting jump is owned standalone, so it skips grant_starting_token's
        # prerequisite walk and has_token skips it too (see starting_jump there).
        self.starting_jump = settings.starting_jump if settings.jump_lock else None
        if self.starting_jump and self.starting_jump in world.tokens:
            self.tokens.add(self.starting_jump)
        self.kingdom_scenarios = {
            kingdom: initial_scenario_by_kingdom(
                settings.seed, kingdom, settings.start_kingdom_state_rando
            )
            for kingdom in WORLD_IDS
        }
        self.moon_counts = {kingdom: 0 for kingdom in WORLD_IDS}
        self.story_counts = {kingdom: 0 for kingdom in WORLD_IDS}
        # Seed-selected post-game/Moon Rock starts already include the matching
        # state events. This mirrors MoonRando::initState so a randomized start
        # does not make the host runner replay story beats the save already has.
        for kingdom in WORLD_IDS:
            initial_scenario = self.kingdom_scenarios[kingdom]
            peace_token = f"WorldPeace_{world.develop_name(kingdom)}"
            if initial_scenario >= SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom, 0):
                if peace_token in world.tokens:
                    self.tokens.add(peace_token)
                self.story_counts[kingdom] = world.story_totals.get(kingdom, 0)

            moon_rock_scenario = SCENARIO_MOON_ROCK_BY_KINGDOM.get(kingdom)
            moon_rock_token = f"MoonRockActive_{world.develop_name(kingdom)}"
            if (
                moon_rock_scenario is not None
                and initial_scenario >= moon_rock_scenario
                and moon_rock_token in world.tokens
            ):
                self.tokens.add(moon_rock_token)

            # A kingdom with no story moons has world peace trivially (Cap,
            # Cloud, Lost, and the already-post-game special kingdoms).
            if world.story_totals.get(kingdom, 0) <= 0 and peace_token in world.tokens:
                self.tokens.add(peace_token)
        self.collected_items: set[str] = set()
        self.collected_locations: set[str] = set()
        self.accessible_nodes: set[str] = set()
        self.accessible_sub_entries: set[tuple[int, str]] = set()

        starting_cap_throw = (
            world.pick_starting_cap_throw(settings.seed)
            if settings.ability_rando and getattr(settings, "starting_throws", 1) > 0
            else None
        )
        if starting_cap_throw:
            self.tokens.add(starting_cap_throw)
        # Odyssey Travel: without it only the starting kingdom is reachable at
        # the start (MoonRando::unlockKingdom). The others wait here until the
        # token is held - see LogicRandomizer.release_pending_odyssey_kingdoms.
        self.odyssey_pending: set[str] = set()
        if not has_odyssey_travel(settings, self.tokens, world):
            home = odyssey_home_kingdom(settings)
            self.odyssey_pending = {k for k in self.accessible_kingdoms if k != home}
            self.accessible_kingdoms -= self.odyssey_pending
            self.accessible_stages = {
                MAIN_STAGE_BY_KINGDOM[k] for k in self.accessible_kingdoms if k in MAIN_STAGE_BY_KINGDOM
            }
        for kingdom in self.accessible_kingdoms:
            self.grant_kingdom_access(kingdom, world)

    def copy(self) -> "LogicState":
        clone = object.__new__(LogicState)
        clone.accessible_kingdoms = set(self.accessible_kingdoms)
        clone.accessible_stages = set(self.accessible_stages)
        clone.tokens = set(self.tokens)
        clone.kingdom_scenarios = dict(self.kingdom_scenarios)
        clone.moon_counts = dict(self.moon_counts)
        clone.story_counts = dict(self.story_counts)
        clone.collected_items = set(self.collected_items)
        clone.collected_locations = set(self.collected_locations)
        clone.accessible_nodes = set(self.accessible_nodes)
        clone.accessible_sub_entries = set(self.accessible_sub_entries)
        clone.starting_jump = self.starting_jump
        clone.odyssey_pending = set(getattr(self, "odyssey_pending", ()))
        return clone

    def mark_kingdom_reached(self, kingdom: str) -> None:
        if kingdom == MUSHROOM_KINGDOM:
            self.tokens.add(MUSHROOM_REACHED_TOKEN)

    def grant_kingdom_access(self, kingdom: str, world: "LogicWorld") -> None:
        self.accessible_kingdoms.add(kingdom)
        access_token = f"KingdomAccess_{world.develop_name(kingdom)}"
        if access_token in world.tokens:
            self.tokens.add(access_token)
        self.mark_kingdom_reached(kingdom)

    def has_token(self, token_name: str, world: "LogicWorld") -> bool:
        token = world.tokens.get(token_name)
        if not token:
            return False

        if token.token_type == "event":
            return token_name in self.tokens

        if token_name not in self.tokens:
            return False

        prerequisite = normalize_prerequisite(token.prerequisite)
        # The starting jump is owned standalone (MoonRando's sStartingJumpToken).
        if (
            prerequisite
            and token_name != getattr(self, "starting_jump", None)
            and not self.has_token(prerequisite, world)
        ):
            return False

        if token.requires_any_cap_throw:
            return any(cap_throw in self.tokens for cap_throw in world.starting_cap_throw_tokens)

        return True

    def collect(self, item: Moon, world: "LogicWorld") -> list[str]:
        """Collect a randomized ITEM: contributes its kingdom's moon count and any
        capture/ability unlock tokens. Story/scenario progression is physical and
        lives in collect_location."""
        if item.moon_id in self.collected_items:
            return []

        self.collected_items.add(item.moon_id)
        credited_kingdom = item.credit_kingdom
        self.moon_counts[credited_kingdom] = (
            self.moon_counts.get(credited_kingdom, 0) + item.moon_value
        )

        unlocked: list[str] = []
        for token in [*item.capture_unlocks, *item.ability_unlocks]:
            if token not in self.tokens:
                self.tokens.add(token)
                unlocked.append(token)

        # Total Moons: a globe opens its kingdom the moment it is collected, in
        # every replay (MoonRando::collectItem -> unlockKingdom).
        if item.globe_kingdom:
            self.grant_kingdom_access(item.globe_kingdom, world)
            main_stage = MAIN_STAGE_BY_KINGDOM.get(item.globe_kingdom)
            if main_stage:
                self.accessible_stages.add(main_stage)

        return unlocked

    def collect_location(self, location: Moon, item: Moon | None, world: "LogicWorld") -> list[str]:
        """Physical collection: story/scenario progression follows the LOCATION
        (defeating Spewart advances Wooded no matter which item was credited there)."""
        if location.moon_id in self.collected_locations:
            return []

        self.collected_locations.add(location.moon_id)

        unlocked: list[str] = []
        # A kingdom's scenario only moves forward when the player collects a multi
        # ("triple") moon — the grand moon that completes a story beat. Single story
        # moons (seals, barriers, band members, ...) count toward world peace but are
        # sub-objectives that never bump ScenarioNo. Post-peace, the Moon Rock drives
        # advancement instead. So gate the per-moon scenario advance on is_multi; the
        # story-count / world-peace bookkeeping stays unconditional.
        if location.scenario_move_to is not None and location.is_multi:
            self.advance_scenario(location.kingdom, location.scenario_move_to)

        if location.is_story and self.is_next_story_moon(location):
            if location.story_order is None:
                self.story_counts[location.kingdom] = self.story_counts.get(location.kingdom, 0) + 1
            else:
                self.story_counts[location.kingdom] = location.story_order + 1
            if location.story_move_to is not None and location.is_multi:
                self.advance_scenario(location.kingdom, location.story_move_to)
            elif (
                location.story_move_to is not None
                and location.story_move_to in SCRIPTED_SCENARIO_ADVANCE.get(location.kingdom, frozenset())
            ):
                # Scripted scenario exception (e.g. Metro festival): a single story
                # beat advances ScenarioNo without a triple moon.
                self.advance_scenario(location.kingdom, location.story_move_to)

            if world.story_totals.get(location.kingdom, 0) > 0 and self.story_counts[location.kingdom] >= world.story_totals[location.kingdom]:
                self.advance_scenario(location.kingdom, SCENARIO_POSTGAME_BY_KINGDOM.get(location.kingdom))
                token = f"WorldPeace_{world.develop_name(location.kingdom)}"
                if token in world.tokens and token not in self.tokens:
                    self.tokens.add(token)
                    unlocked.append(token)

        if item is not None:
            unlocked.extend(self.collect(item, world))

        return unlocked

    def is_next_story_moon(self, item: Moon) -> bool:
        if not item.is_story:
            return False
        if item.story_order is None:
            return True
        return self.story_counts.get(item.kingdom, 0) == item.story_order

    def advance_scenario(self, kingdom: str, scenario: int | None) -> bool:
        if scenario is None or scenario <= 0:
            return False
        scenario = normalize_scenario_target(kingdom, scenario)
        if scenario is None:
            return False
        current = self.kingdom_scenarios.get(kingdom, SCENARIO_START_BY_KINGDOM.get(kingdom, 1))
        if scenario <= current:
            return False
        self.kingdom_scenarios[kingdom] = scenario
        return True

    def grant_token(self, token: str, world: "LogicWorld") -> bool:
        if token not in world.tokens or token in self.tokens:
            return False
        self.tokens.add(token)
        return True

    def refresh_reachable_events(self, world: "LogicWorld", reachable_nodes: set[str]) -> list[str]:
        unlocked: list[str] = []
        for node_id in reachable_nodes:
            token = world.event_token_by_node.get(node_id)
            if not token:
                continue
            for kingdom in WORLD_IDS:
                if token != f"MoonRockActive_{world.develop_name(kingdom)}":
                    continue
                if f"WorldPeace_{world.develop_name(kingdom)}" not in self.tokens:
                    continue
                if token in world.tokens and token not in self.tokens:
                    self.tokens.add(token)
                    unlocked.append(token)
                    self.advance_scenario(kingdom, SCENARIO_MOON_ROCK_BY_KINGDOM.get(kingdom))
        return unlocked


class LogicWorld:
    def __init__(
        self,
        tokens: list[LogicToken],
        rooms: list[Room],
        nodes: list[LogicNode],
        edges: list[RouteEdge],
        moons: list[Moon],
        entrances: list[EntranceLink],
        painting_links: list[PaintingLink] | None = None,
    ) -> None:
        self.tokens = {token.token: token for token in tokens}
        if MUSHROOM_REACHED_TOKEN not in self.tokens:
            self.tokens[MUSHROOM_REACHED_TOKEN] = LogicToken(
                token=MUSHROOM_REACHED_TOKEN,
                token_type="event",
                display_name="Reached Mushroom Kingdom",
                category="Progression",
                prerequisite="",
                always_unlocked=False,
                requires_any_cap_throw=False,
                can_start_with_seed=False,
            )
        self.rooms = {room.stage: room for room in rooms}
        self.nodes = {node.node_id: node for node in nodes}
        self.event_token_by_node = {
            node.node_id: node.node_id.rsplit("::event::", 1)[-1]
            for node in nodes
            if node.node_type == "state_event" and "::event::" in node.node_id
        }
        self.edges = apply_default_bidirectionality(edges)
        self.moons = {moon.moon_id: moon for moon in moons}
        self.moon_allocation_result = None
        self.moon_allocation_settings = None
        self.entrances = entrances
        self.painting_links = painting_links or []
        self.treat_raw_requirements_as_free = True
        # Maximum health credited to MinHp<N> route options. LogicRandomizer
        # overwrites it from LogicSettings.logic_max_hp.
        self.logic_max_hp = VANILLA_MAX_HP
        # True drops RequiresDeath options. LogicRandomizer overwrites it from
        # LogicSettings.exclude_death_options.
        self.exclude_death_options = False
        # (logic stage, original capture token) -> replacement capture token,
        # built per seed/attempt by apply_enemy_swap(); empty = identity.
        self.enemy_swap_remap: dict[tuple[str, str], str] = {}
        self.enemy_swap_config = None
        self.enemy_swap_assignment: tuple[int, ...] = ()
        self.enemy_swap_witnesses: tuple[str, ...] = ()
        # Enemy/Capture chaos makes captures unreliable for logic. When active,
        # a capture token that can be swapped away is treated as unavailable
        # (remap_token returns a disabled sentinel), so capture-only routes are
        # impossible; captures in reliable_captures stay usable, as does any
        # (stage, token) with no authored gate in gated_stage_tokens -- vanilla
        # until gated, scoped per physical stage. Mirrors
        # EnemySwapRando::remapLogicToken / isReliableCaptureToken.
        self.captures_unreliable = False
        self.reliable_captures: set[str] = set()
        self.gated_stage_tokens: set[tuple[str, str]] = set()
        self.keep_critical_captures = False
        # moon_local_<uid> / moon_state_<uid> -> the moon's stage: Capture
        # Graph rows key moon targets by the moon's own stage.
        self.moon_target_stages: dict[str, str] = {}
        self.edges_by_source: dict[str, list[RouteEdge]] = {}
        self.stage_has_routes: dict[str, bool] = {}
        self.multi_overworld_stages = find_multi_overworld_stages(rooms)
        self.starting_cap_throw_tokens = [
            token.token for token in tokens if token.token_type == "ability" and token.can_start_with_seed
        ]
        self.story_totals = count_story_moons(moons)

        # Nodes that can be reached through the graph; everything else is treated as
        # free from the stage entry (no edges = free, matching the C++ engine).
        self.nodes_with_incoming_edges: set[str] = set()
        for edge in self.edges:
            self.edges_by_source.setdefault(edge.from_node_id, []).append(edge)
            if edge.bidirectional and edge.to_node_id != edge.from_node_id:
                self.edges_by_source.setdefault(edge.to_node_id, []).append(edge)
            if edge.status != "excluded":
                self.nodes_with_incoming_edges.add(edge.to_node_id)
                if edge.bidirectional:
                    self.nodes_with_incoming_edges.add(edge.from_node_id)
            from_stage = self.nodes.get(edge.from_node_id, LogicNode("", "", "", "", "")).stage
            to_stage = self.nodes.get(edge.to_node_id, LogicNode("", "", "", "", "")).stage
            if from_stage:
                self.stage_has_routes[from_stage] = True
            if to_stage:
                self.stage_has_routes[to_stage] = True

    def is_capture_reliable(self, stage: str | None, token: str) -> bool:
        """Whether Enemy/Capture chaos leaves this capture usable by logic.

        Mirrors EnemySwapRando::isReliableCaptureToken. A capture that can
        never be swapped away is always reliable. Otherwise it is reliable in
        a given stage unless a gate was authored for that exact (stage,
        token) pair -- vanilla until gated, scoped per physical stage.
        ``stage=None`` checks across every stage (used by mandatory-item
        decisions that are not tied to one place), matching a gate in any
        stage. When a gate does apply, the keep-critical-captures difficulty
        setting can still exempt it.
        """
        if token in self.reliable_captures:
            return True
        gated = (
            any(gate_token == token for _, gate_token in self.gated_stage_tokens)
            if stage is None else
            (stage, token) in self.gated_stage_tokens
        )
        if not gated:
            return True
        return self.keep_critical_captures

    def remap_token(self, stage: str | None, token: str) -> str:
        remapped = token
        if self.enemy_swap_remap and stage:
            remapped = self.enemy_swap_remap.get((stage, token), token)
        # Route and moon checks read the Capture Graph through
        # logic_capture_satisfied. Other capture requirements keep this
        # conservative remap behavior.
        if self.captures_unreliable:
            from enemy_swap import is_disabled_capture_token

            if not is_disabled_capture_token(remapped):
                entry = self.tokens.get(remapped)
                if (entry is not None and entry.token_type == "capture"
                        and not self.is_capture_reliable(stage, remapped)):
                    from enemy_swap import disabled_capture_token, is_stage_locked_capture

                    if stage and is_stage_locked_capture(stage, remapped):
                        return remapped

                    return disabled_capture_token(stage or "", remapped)
        return remapped

    def is_requirement_alternative_enabled(
        self, stage: str | None, alternative: Iterable[str]
    ) -> bool:
        """Whether Enemy Swap left every token in this logic path available."""
        from enemy_swap import is_disabled_capture_token

        return not any(
            is_disabled_capture_token(self.remap_token(stage, token))
            for token in alternative
        )

    def edge_stage(self, edge: "RouteEdge") -> str | None:
        node = self.nodes.get(edge.from_node_id)
        if node:
            return node.stage
        return edge.from_node_id.split("::", 1)[0] or None

    def moon_capture_edge(
        self, moon: "Moon", is_state_requirement: bool
    ) -> "RouteEdge":
        """Make the non-traversal gate target for one moon requirement.

        The runtime generator emits the same self-edge IDs for capture-gate
        assignment. Keeping this edge out of ``self.edges`` is intentional:
        moon access must not create a graph connection or mark a stage routed.
        """
        requirement = (
            moon.state_requirement
            if is_state_requirement else moon.local_requirement
        )
        return RouteEdge(
            edge_id=f"moon_{'state' if is_state_requirement else 'local'}_{moon.uid}",
            from_node_id=moon.from_node_id or f"{moon.stage}::start",
            to_node_id=moon.from_node_id or f"{moon.stage}::start",
            kingdom=moon.kingdom,
            scenario_mask=0,
            requirement=requirement,
            bidirectional=True,
            status="",
            difficulty=(
                ROUTE_DIFFICULTY_CASUAL
                if is_state_requirement else moon.local_difficulty
            ),
            option_scenario_masks=(
                () if is_state_requirement
                else moon.local_option_scenario_masks
            ),
        )

    def apply_enemy_swap(
        self, seed: int, attempt: int = 0, keep_critical_captures: bool = False,
        enemy_enabled: bool = True,
        npc_mode: int = 0, prop_mode: int = 0,
        prop_chance: int = 0, two_d_enabled: bool = False,
        talkatoo_enabled: bool = False,
        alternative_chance: int = 0,
        logic_difficulty: str = ROUTE_DIFFICULTY_CASUAL,
    ) -> None:
        """Construct and install the deterministic assignment for a seed attempt.

        This mirrors EnemySwapRando::buildRemapTable: Capture Graph witnesses
        are solved constructively before unconstrained placements receive
        their versioned hash-derived values. No shared RNG stream advances.
        """
        from enemy_swap import load_swap_config

        config = load_swap_config()
        assignment = config.build_assignment(
            seed,
            attempt,
            enemy_enabled=enemy_enabled,
            npc_mode=npc_mode,
            prop_mode=prop_mode,
            prop_chance=prop_chance,
            two_d_enabled=two_d_enabled,
            talkatoo_enabled=talkatoo_enabled,
            alternative_chance=alternative_chance,
            logic_difficulty=logic_difficulty,
            keep_critical_captures=keep_critical_captures,
        )
        self.enemy_swap_config = config
        self.enemy_swap_assignment = assignment.entities
        self.enemy_swap_witnesses = assignment.witness_ids
        self.enemy_swap_remap = config.build_stage_token_remap(seed, attempt)
        self.captures_unreliable = enemy_enabled
        self.reliable_captures = set(config.reliable_captures)
        self.gated_stage_tokens = set(config.gated_stage_tokens)
        self.keep_critical_captures = keep_critical_captures
        self.moon_target_stages = {}
        for moon in self.moons.values():
            if moon.uid >= 0:
                self.moon_target_stages[f"moon_local_{moon.uid}"] = moon.stage
                self.moon_target_stages[f"moon_state_{moon.uid}"] = moon.stage

    def clear_enemy_swap(self) -> None:
        self.enemy_swap_remap = {}
        self.enemy_swap_config = None
        self.enemy_swap_assignment = ()
        self.enemy_swap_witnesses = ()
        self.captures_unreliable = False
        self.reliable_captures = set()
        self.gated_stage_tokens = set()
        self.keep_critical_captures = False
        self.moon_target_stages = {}

    def capture_target_stage(self, edge: "RouteEdge") -> str:
        """The map a capture target's Capture Graph rows are filed under."""
        return self.moon_target_stages.get(edge.edge_id) \
            or self.edge_stage(edge) or ""

    def logic_capture_satisfied(
        self,
        edge: "RouteEdge",
        token: str,
        state: LogicState,
        scenario: int,
    ) -> bool:
        """Whether a capture the Logic Graph names on this target is usable.

        A capture the enemy randomizer never touches in this map (unreviewed,
        reliable or stage-locked) only needs the token. A reviewed one also
        needs its Capture Graph objects to really be that capture under this
        seed's assignment. Mirrors EnemySwapRando::routeCaptureObjectsMatch.
        """
        stage = self.capture_target_stage(edge)
        from enemy_swap import is_stage_locked_capture

        if self.is_capture_reliable(stage, token) \
                or is_stage_locked_capture(stage, token):
            return state.has_token(token, self)
        if not self.capture_objects_match(edge, token, scenario):
            return False
        return state.has_token(token, self)

    def capture_objects_match(
        self, edge: "RouteEdge", token: str, scenario: int
    ) -> bool:
        config = self.enemy_swap_config
        if config is None or not self.enemy_swap_assignment:
            return False
        index = config.logic_requirement_by_key.get(
            (self.capture_target_stage(edge), edge.edge_id, token))
        if index is None:
            return False
        return config.requirement_matches(
            config.object_requirements[index],
            self.enemy_swap_assignment,
            scenario,
        )

    def capture_alternatives(self, edge: "RouteEdge") -> tuple:
        """Capture Graph alternatives on this target, when the enemy
        randomizer is on; empty otherwise."""
        if not self.captures_unreliable:
            return ()
        config = self.enemy_swap_config
        if config is None or not self.enemy_swap_assignment:
            return ()
        indices = config.alternatives_by_target.get(
            (self.capture_target_stage(edge), edge.edge_id), ())
        return tuple(config.object_requirements[index] for index in indices)

    def alternative_objects_match(self, requirement, scenario: int) -> bool:
        return self.enemy_swap_config.requirement_matches(
            requirement, self.enemy_swap_assignment, scenario)

    def edge_has_node_alternatives(self, edge: "RouteEdge") -> bool:
        return any(
            requirement.extra_nodes
            for requirement in self.capture_alternatives(edge)
        )

    def develop_name(self, kingdom: str) -> str:
        if kingdom == "Bowser's Kingdom":
            return "Bowsers"
        if kingdom == "Dark Side":
            return "Dark"
        if kingdom == "Darker Side":
            return "Darker"
        return kingdom.split(" Kingdom")[0].replace("'", "").replace(" ", "")

    def pick_starting_cap_throw(self, seed: int) -> str | None:
        if not self.starting_cap_throw_tokens:
            return None
        rng = Rng(seed, "Ability")
        return self.starting_cap_throw_tokens[rng.next_modulo(len(self.starting_cap_throw_tokens))]

    def moon_pool(self, settings: LogicSettings) -> list[Moon]:
        return [
            moon
            for moon in self.moons.values()
            if is_moon_pool_eligible(moon, settings.capture_rando, settings.ability_rando)
        ]

    def location_pool(self, settings: LogicSettings) -> list[Moon]:
        return self.moon_pool(settings)


class LogicRandomizer:
    def __init__(self, world: LogicWorld, settings: LogicSettings) -> None:
        self.world = world
        self.settings = settings
        self.world.logic_max_hp = max(MIN_HP_MIN, min(MIN_HP_MAX, int(settings.logic_max_hp)))
        self.world.exclude_death_options = bool(settings.exclude_death_options)
        self.rng = Rng(settings.seed, "Logic")
        self.warnings: list[str] = []
        self.progression_item_ids: set[str] = set()
        self.location_spheres: dict[str, int] = {}
        # Seed Difficulty C3 fill state (mirrors MoonRando.cpp
        # sDifficultFillLevel / sCasualFallbackActive). -1 = not in a fill.
        self.difficult_fill_level = -1
        self.difficult_fill_active = False
        self.casual_fallback_active = False
        # Unlock Pacing carrier cap: the sphere the last discretionary unlock
        # carrier was placed in, or -1.
        self.pacing_carrier_sphere = -1
        # Doors the fill wired, in order, for the spoiler.
        self.wire_steps: list[dict] = []
        # Randomized Starting Position: chosen once per seed by
        # choose_start_position, None for a vanilla start.
        self.start_node: str | None = None
        # The incremental door pairing for this seed, or None when Entrance
        # Rando is off. Between begin() and finalize() the door graph is
        # PARTIAL, which is what lets the fill reason about a door before
        # deciding where it goes.
        self.entrance_build: "entrance_rando_module.EntranceBuild | None" = None
        # Pure functions of the data + logic difficulty, so they are memoized
        # for the whole run: the builder asks about every door.
        self._home_side_reachable_cache: dict[tuple[int, bool], bool] = {}
        self._sub_traversable_cache: dict[tuple[int, bool], bool] = {}
        self._stage_local_cache: dict[tuple[str, tuple[str, ...] | None], set[str]] = {}
        self._sub_area_location_stages: set[str] | None = None
        # {stage: [moon_id]}, built on first use for the door-opening score.
        self._moons_by_stage: dict[str, list[str]] | None = None

    def mask_casual_methods(self) -> bool:
        """Whether the fill should refuse casual alternatives outright.

        Only Hard and Brutal mask; Relaxed and Easy PREFER casual instead (see
        prefers_casual_expansion). Construction-only either way - validation and
        every post-generation consumer re-evaluate with all allowed methods.
        """
        return self.difficult_fill_active and not self.casual_fallback_active

    def prefers_hard_expansion(self) -> bool:
        return self.difficult_fill_level >= 3

    def prefers_casual_expansion(self) -> bool:
        return 0 <= self.difficult_fill_level <= 1

    def pacing_allows_carrier(self, current_sphere: int) -> bool:
        """Late/Back-Loaded cap how often a discretionary unlock carrier lands.

        A weight alone still lets a lucky run of draws front-load the moveset;
        the cap is what actually stretches it out. Mirrors
        MoonRando::pacingAllowsCarrier.
        """
        spheres = (0, 0, 0, 1, 2)[self.settings.unlock_pacing_level()]
        if spheres <= 0 or self.pacing_carrier_sphere < 0:
            return True
        return current_sphere - self.pacing_carrier_sphere >= spheres

    def note_pacing_carrier(self, item: Moon, current_sphere: int) -> None:
        # Deliberately captures/abilities only: this mirrors
        # MoonRando::notePacingCarrierPlaced, which tests sMoonUnlockTokenCounts
        # (the unlock TOKENS) and not the wider itemHasProgressUnlock. Same for
        # the carrier weight in pick_high_buffer_compatible_item.
        if item.capture_unlocks or item.ability_unlocks:
            self.pacing_carrier_sphere = current_sphere

    def carries_progress_unlock(self, item: Moon) -> bool:
        """Mirror of MoonRando::itemHasProgressUnlock.

        WIDER than "has a capture or ability token": the runtime also counts a
        moon that unlocks a Cloud Kingdom painting, a Moon Rock key, or a
        sub-area key. Getting this predicate wrong changes which placements the
        host will accept, so the categories this side cannot see are reported
        by warn_unmodelled_progression_categories rather than silently ignored.

        NARROWER in one place, for the same reason the runtime is: Enemy/Capture
        chaos makes a swappable capture unusable by route logic, so its lock item
        opens nothing and must not be scored as progression. Only a capture that
        can never be swapped away (Mini Rocket / Spark Pylon) still counts, which
        is the isReliableCaptureToken(nullptr, ...) arm of itemHasProgressUnlock
        and the same rule assign_capture_unlocks already applies when it decides
        which capture carriers land in progression_item_ids.
        """
        if item.ability_unlocks or item.globe_kingdom:
            return True
        if item.capture_unlocks and (
            not self.settings.enemy_swap
            or any(
                self.world.is_capture_reliable(None, token)
                for token in item.capture_unlocks
            )
        ):
            return True
        return item.moon_id in self.subarea_key_carrier_ids()

    def subarea_key_carrier_ids(self) -> set[str]:
        """Moons carrying a sub-area key, i.e. MoonRando::itemIsSubareaKey."""
        if self.settings.subarea_unlock_mode == subarea_keys.MODE_UNLOCKED:
            return set()
        return {
            moon_id
            for moon_id in self.settings.subarea_key_items.values()
            if moon_id is not None
        }

    def warn_unmodelled_progression_categories(self) -> None:
        """Say so when a progression category this side cannot classify is on.

        itemHasProgressUnlock also covers Cloud Kingdom painting unlocks and
        Moon Rock keys. Neither has a host model: nothing here knows which moon
        owns which painting slot or which kingdom's key, so those moons are
        scored as ordinary filler while the runtime treats them as progression.
        The results still hold for every other axis - this only warns.
        """
        if (self.settings.cloud_kingdom_moons_unlock_paintings
                or (self.settings.painting_unlocks_enabled
                    and self.settings.painting_unlock_kingdoms)):
            self.warnings.append(
                "Painting unlocks are NOT modelled as progression by the host "
                "solver (MoonRando::moonUnlocksCloudPainting has no mirror here). "
                "Placement weighting for those moons will differ from the runtime."
            )
        if self.settings.moon_rock_keys:
            self.warnings.append(
                "Moon Rock key carriers are NOT modelled as progression by the host "
                "solver (MoonRando::buildMoonRockKeys has no mirror here, so nothing "
                "knows which moon holds which kingdom's key). Placement weighting for "
                "those moons will differ from the runtime."
            )

    def randomize(self) -> RandomizationResult:
        # Enemy Swap changes which capture each stage's requirements name, so it
        # must be resolved before any reachability is evaluated (the C++ engine
        # rebuilds EnemySwapRando in the same dependency pass).
        if (
            self.settings.enemy_swap
            or self.settings.npc_swap
            or self.settings.prop_swap
            or self.settings.two_d_swap
            or self.settings.talkatoo_swap
        ):
            self.world.apply_enemy_swap(
                self.settings.seed,
                keep_critical_captures=self.settings.keep_critical_captures,
                enemy_enabled=self.settings.enemy_swap,
                npc_mode=self.settings.npc_swap,
                prop_mode=self.settings.prop_swap,
                two_d_enabled=self.settings.two_d_swap,
                talkatoo_enabled=self.settings.talkatoo_swap,
                alternative_chance=max(
                    0, min(100, self.settings.alternative_capture_chance)),
                prop_chance=self.settings.prop_swap_chance,
                logic_difficulty=self.settings.logic_difficulty,
            )
        else:
            self.world.clear_enemy_swap()
        # Match MoonRando's preprocessing order: reward values are settled
        # first, then credited kingdoms, then capture/ability role builders.
        compute_reward_multi_values(
            self.world,
            self.settings.seed,
            self.settings.randomize_triple_moons,
        )
        self.world.moon_allocation_result = allocate_moons(
            self.world,
            self.settings,
            seed=self.settings.seed,
        )
        self.world.moon_allocation_settings = self.settings
        if not self.world.moon_allocation_result.success:
            raise MoonAllocationError(self.world.moon_allocation_result.failure)
        self.assign_unlocks()
        # Open the door pairing. Only the pools exist at this point - the fill
        # decides the wiring itself, one door at a time, and closes it out at
        # the end of buffer_managed_sphere_placement.
        self.entrance_build = self.build_entrance_build()
        # Last dependency before placement, matching the runtime ordering: the
        # walk-back proof reads the starting equipment assign_unlocks just
        # settled. It runs against the vanilla stand-in for doors the fill has
        # not chosen yet (see can_start_at_node); the choice is re-checked
        # against the real wiring once the build is finalized.
        self.choose_start_position({})
        placements, path, final_objective_reached, final_objective_note = (
            self.buffer_managed_sphere_placement([])
        )
        # Now that every door is wired, flatten the graph for the spoiler.
        entrances = self.build_entrance_mapping()
        return RandomizationResult(
            placements,
            entrances,
            path,
            self.warnings,
            final_objective_reached,
            final_objective_note,
            list(self.entrance_build.wire_steps) if self.entrance_build else [],
        )

    def total_moons_objective(self, state: LogicState) -> tuple[bool, int, bool]:
        """Mirror of MoonRando::isTotalMoonsObjectiveMet: (met, total, chapel).

        Moon Kingdom open (its globe or the start), the Wedding Hall checkpoint
        reachable, and at least the target in moons - every credited moon counts,
        triples at three. The caller keeps Mushroom's post-route unlock out of
        the state: at runtime it only opens after the game is cleared.
        """
        total = sum(state.moon_counts.values())
        chapel = FINAL_OBJECTIVE_NODE_ID in self.reachable_nodes(state)
        met = (
            "Moon Kingdom" in state.accessible_kingdoms
            and chapel
            and total >= int(self.settings.total_moons_target or 0)
        )
        return met, total, chapel

    def is_final_objective_reachable(
        self,
        state: LogicState,
        all_unlocks_reachable: bool,
    ) -> bool:
        if self.settings.total_moons:
            return all_unlocks_reachable and self.total_moons_objective(state)[0]
        final_kingdom = self.settings.kingdom_order[-1] if self.settings.kingdom_order else "Moon Kingdom"
        final_requirement = self.settings.moon_requirements.get(final_kingdom, 0)
        return (
            all_unlocks_reachable
            and final_kingdom in state.accessible_kingdoms
            and state.moon_counts.get(final_kingdom, 0) >= final_requirement
            and FINAL_OBJECTIVE_NODE_ID in self.reachable_nodes(state)
        )

    def assign_unlocks(self) -> None:
        self.progression_item_ids.clear()
        for moon in self.world.moons.values():
            moon.capture_unlocks.clear()
            moon.ability_unlocks.clear()
        if self.settings.capture_rando:
            self.assign_capture_unlocks()
        if self.settings.ability_rando:
            self.assign_ability_unlocks()
        # itemHasProgressUnlock counts a sub-area key carrier as progression, and
        # can_enter_subarea_link already gates on holding it - so the fill has to
        # treat it as one too, or it will happily bury the key behind its own door.
        self.progression_item_ids.update(self.subarea_key_carrier_ids())
        self.assign_kingdom_globes()
        self.warn_unmodelled_progression_categories()

    def assign_kingdom_globes(self) -> None:
        """Total Moons globe carriers, one per chain kingdom after the start.

        Mirrors the SHAPE of MoonRando::buildKingdomGlobes - a single-value,
        non-story moon that is not a key carrier (capture, ability and other
        reward carriers are allowed: they pay both), preferring one credited to the
        kingdom it opens - but not its draws: an audit of a specific runtime seed
        passes settings.kingdom_globe_items instead.
        """
        for moon in self.world.moons.values():
            moon.globe_kingdom = None
        if not self.settings.total_moons:
            return
        pool = {moon.moon_id for moon in self.world.moon_pool(self.settings)}
        carriers = self.subarea_key_carrier_ids()
        rng = Rng(self.settings.seed, "Moon")
        taken: set[str] = set()
        for kingdom in self.settings.kingdom_order[1:]:
            chosen = self.settings.kingdom_globe_items.get(kingdom)
            if chosen is None:
                def candidate(moon: Moon, require_credit: bool) -> bool:
                    return (
                        moon.moon_id in pool
                        and moon.moon_id not in taken
                        and moon.moon_id not in carriers
                        and not moon.is_reward_multi
                        and not moon.is_story
                        and not moon.is_hint_art
                        # A capture/ability/reward carrier may carry a globe
                        # too; collecting it pays both.
                        and (not require_credit or moon.credit_kingdom == kingdom)
                    )
                for require_credit in (True, False):
                    options = sorted(
                        moon.moon_id for moon in self.world.moons.values()
                        if candidate(moon, require_credit)
                    )
                    if options:
                        chosen = options[rng.next_below(len(options))]
                        break
            if chosen is None or chosen not in self.world.moons:
                self.warnings.append(f"Total Moons: no moon could carry the {kingdom} globe.")
                continue
            self.world.moons[chosen].globe_kingdom = kingdom
            taken.add(chosen)
            self.progression_item_ids.add(chosen)

    def total_moons_next_kingdom(self, kingdom: str) -> str | None:
        """The chain kingdom after this one, or None for the last."""
        order = self.settings.kingdom_order
        if kingdom not in order:
            return None
        index = order.index(kingdom)
        return order[index + 1] if index + 1 < len(order) else None

    def kingdom_globe_item(self, kingdom: str) -> Moon | None:
        for moon in self.world.moons.values():
            if moon.globe_kingdom == kingdom:
                return moon
        return None

    def is_kingdom_globe_collected(self, state: LogicState, kingdom: str) -> bool:
        if self.settings.kingdom_order and kingdom == self.settings.kingdom_order[0]:
            return True
        globe = self.kingdom_globe_item(kingdom)
        return globe is not None and globe.moon_id in state.collected_items

    def uncollected_globe_count(self, state: LogicState) -> int:
        """Globes the chain still owes."""
        return sum(
            1 for kingdom in self.settings.kingdom_order[1:]
            if not self.is_kingdom_globe_collected(state, kingdom)
        )

    def reserved_globe_slots(self, state: LogicState, next_kingdom: str | None) -> int:
        """Mirror of MoonRando::countReservedGlobeSlots.

        The next globe, plus every other uncollected globe whose kingdom the
        state can already reach another way (loading zone, painting): opening
        such a kingdom adds no fresh slots, so its globe needs room in what is
        left. An unreached kingdom brings its own slots when its globe opens it.
        """
        return sum(
            1 for kingdom in self.settings.kingdom_order[1:]
            if not self.is_kingdom_globe_collected(state, kingdom)
            and (kingdom == next_kingdom or kingdom in state.accessible_kingdoms)
        )

    def remaining_requirement(self, state: LogicState, kingdom: str) -> int:
        """Mirror of MoonRando::countUnplacedRequirements."""
        if self.settings.total_moons:
            following = self.total_moons_next_kingdom(kingdom)
            return 1 if following and not self.is_kingdom_globe_collected(state, following) else 0
        return max(
            0,
            self.settings.moon_requirements.get(kingdom, 0)
            - state.moon_counts.get(kingdom, 0),
        )

    def assign_capture_unlocks(self) -> None:
        capture_tokens = [token.token for token in self.world.tokens.values() if token.token_type == "capture"]
        capture_rng = Rng(self.settings.seed, "Capture")
        capture_rng.shuffle(capture_tokens)

        # Chaos makes all swappable captures unavailable to logic. Only a
        # capture that cannot be swapped away still needs a guaranteed
        # progression slot (Mini Rocket / Spark Pylon). stage=None checks
        # reliability across every stage, since a capture-lock item is not tied
        # to one specific place.
        def is_mandatory(token: str) -> bool:
            return (
                not self.settings.enemy_swap
                or self.world.is_capture_reliable(None, token)
            )

        # The runtime orders the reward pool required-first after its shuffle
        # (CaptureRando::buildRemapTable), so a host pool too small for the
        # whole lock pool drops optional captures and never mandatory ones.
        # Same partition here, preserving the shuffled order inside each group.
        capture_tokens = [token for token in capture_tokens if is_mandatory(token)] + [
            token for token in capture_tokens if not is_mandatory(token)
        ]

        # The capture assignment pool matches C++ isMushroomMoon
        mushroom_moons = [
            moon for moon in self.world.moons.values()
            if moon.credit_kingdom == "Mushroom Kingdom"
            and is_moon_pool_eligible(moon, True, self.settings.ability_rando)
        ]

        index = 0
        first_copy: set[str] = set()
        for moon in mushroom_moons:
            for _ in range(moon.moon_value):
                if not capture_tokens:
                     return
                token = capture_tokens[index % len(capture_tokens)]
                moon.capture_unlocks.append(token)
                if is_mandatory(token) and token not in first_copy:
                    first_copy.add(token)
                    self.progression_item_ids.add(moon.moon_id)
                index += 1

        # A host pool shorter than the token list leaves the tail with no moon
        # anywhere in the seed. The runtime grants those free at run start
        # (CaptureRando::applyStartingEquipment); model that as starting tokens
        # so logic does not route around an unlock the player already holds.
        for token in capture_tokens[index:]:
            if token not in self.settings.starting_tokens:
                self.settings.starting_tokens.append(token)

    def assign_ability_unlocks(self) -> None:
        ability_rng = Rng(self.settings.seed, "Ability")
        starting = None
        if self.world.starting_cap_throw_tokens:
            starting = self.world.starting_cap_throw_tokens[
                ability_rng.next_modulo(len(self.world.starting_cap_throw_tokens))
            ]
            # A no-throw start still makes the draw (as C++ buildRemapTable
            # does) so later rolls on this stream are unchanged, but grants
            # nothing: the drawn throw stays in the reward pool below.
            if getattr(self.settings, "starting_throws", 1) <= 0:
                starting = None
            elif starting not in self.settings.starting_tokens:
                self.settings.starting_tokens.append(starting)

        # Matches C++ isAbilityMoon.
        moon_slots: list[Moon] = []
        for moon in self.world.moons.values():
            if (
                moon.credit_kingdom not in {"Dark Side", "Darker Side"}
                or not is_moon_pool_eligible(moon, True, True)
            ):
                continue
            moon_slots.extend([moon] * moon.moon_value)
        ability_rng.shuffle(moon_slots)

        abilities = [
            token.token
            for token in self.world.tokens.values()
            if token.token_type == "ability"
            and not token.always_unlocked
            and token.token != starting
            # Owned from the start, so it needs no host (C++ rewardOrder skips
            # isStartingJump the same way).
            and not (self.settings.jump_lock and token.token == self.settings.starting_jump)
            # A Movement Ability only needs a host when its dial puts it in
            # the pool; the rest are already owned (see initial grant above).
            and (
                token.token not in MOVEMENT_ABILITY_TOKENS
                or movement_ability_in_pool(self.settings, token.token)
            )
        ]
        ability_rng.shuffle(abilities)

        if not abilities:
            return

        first_copy: set[str] = set()
        for index, moon in enumerate(moon_slots):
            token = abilities[index % len(abilities)]
            moon.ability_unlocks.append(token)
            if token not in first_copy:
                first_copy.add(token)
                self.progression_item_ids.add(moon.moon_id)

    def sub_area_has_locations(self, entrance: EntranceLink) -> bool:
        """Whether the link sub-area holds any moon at all.

        Lets the entrance fill tell a pocket worth exploring from a bare dead
        end - two very different things to hand a player under low openness.
        Mirrors MoonRando::linkSubAreaHasLocations.
        """
        if self._sub_area_location_stages is None:
            self._sub_area_location_stages = {
                moon.stage for moon in self.world.moons.values() if moon.stage
            }
        return entrance.sub_stage in self._sub_area_location_stages

    def _single_stage_proof_state(self, stage: str, seed_nodes: tuple[str, ...] = ()):
        """Maximal state with exactly one stage open.

        Every token, widest scenario, but only ``stage`` accessible - so the
        ordinary reachability machinery answers "is this room walkable" without
        following any door out of it. Reusing that machinery rather than a
        hand-rolled walk is the point: a second notion of reachability here
        would disagree with the one the fill uses, and the builder would hand
        the fill doors it can never actually open.
        """
        state = self.entrance_proof_state()
        state.accessible_stages = {stage}
        state.accessible_nodes = set(seed_nodes)
        return state

    def entrance_home_side_unconditionally_reachable(
        self, entrance: EntranceLink, out_side: bool
    ) -> bool:
        """Can the player walk to this home-side door from a standing start?

        Restricted to the door own home stage, so it answers "is this a
        free-standing root", not "is this kingdom enterable". Being on the
        kingdom main stage is NOT sufficient by itself: some doors sit inside
        another sub-area, or behind in-kingdom progression.

        Mirrors MoonRando::isEntranceHomeSideUnconditionallyReachable.
        """
        key = (entrance.link_index, out_side)
        cached = self._home_side_reachable_cache.get(key)
        if cached is not None:
            return cached

        node_id = entrance.home_out_node_id if out_side else entrance.home_in_node_id
        result = False
        if node_id and node_id in self.world.nodes:
            stage = self.world.nodes[node_id].stage
            # A nested door lives inside another link sub-area and can only be a
            # root if that sub-area is itself a kingdom main stage.
            if stage in MAIN_STAGE_BY_KINGDOM.values():
                state = self._single_stage_proof_state(stage)
                side = "home_out" if out_side else "home_in"
                result = side in self.reachable_home_entrance_sides(
                    entrance, state, self.reachable_nodes(state)
                )

        self._home_side_reachable_cache[key] = result
        return result

    def entrance_sub_traversable(self, entrance: EntranceLink, from_far_side: bool) -> bool:
        """Can a player entering this sub-area at one side reach the other?

        Same single-stage maximal proof. Used so a chain never has to cross a
        room the player cannot actually walk through.
        Mirrors MoonRando::canEntranceSubBeTraversed.
        """
        key = (entrance.link_index, from_far_side)
        cached = self._sub_traversable_cache.get(key)
        if cached is not None:
            return cached

        entry = entrance.sub_far_node_id if from_far_side else entrance.sub_near_node_id
        exit_node = entrance.sub_near_node_id if from_far_side else entrance.sub_far_node_id
        result = False
        if entry and exit_node and entry in self.world.nodes:
            stage = self.world.nodes[entry].stage
            state = self._single_stage_proof_state(stage, (entry,))
            reachable = self.reachable_nodes(state)
            result = exit_node in reachable and self.entrance_node_usable_in_scenario(
                exit_node, state
            )

        self._sub_traversable_cache[key] = result
        return result

    def build_entrance_build(self) -> "entrance_rando_module.EntranceBuild":
        """Open an incremental door pairing for this seed.

        With Entrance Rando off the build still exists, but nothing is in the
        shuffle pool: every door then answers with its vanilla connection, which
        is exactly the unrandomized layout. Modelling "off" as an empty build
        rather than no build at all keeps ONE code path through
        expand_stage_access - the alternative silently left every loading zone
        leading nowhere.
        """
        off = self.settings.entrance_mode == "off"
        entrance_seed = (
            self.settings.seed ^ ((self.settings.entrance_attempt * 0x9E3779B9) & 0xFFFFFFFF)
        ) & 0xFFFFFFFF
        # Which doors a link HAS comes from the generated entrance data, not
        # from guessing at the endpoint id columns. The runtime asks
        # EntranceDB/EntranceDB2 the same four questions, and the id heuristic
        # this replaced disagreed with it on ~60 of 160 links - it saw every
        # landing-only ReturnSpawn as a second poolable overworld door, and it
        # gave a HomeIn door to links that have no enterable home side at all
        # (the Jaxi return, whose homeInEndpoint is simply -1).
        doors = entrance_doors.door_flags_for
        build = entrance_rando_module.EntranceBuild(
            self.world.entrances,
            Rng(entrance_seed, "Entrance"),
            openness_level=self.settings.seed_openness_level(),
            mode=self.settings.entrance_mode,
            is_randomizable=(lambda link: False) if off else self.is_entrance_randomizable,
            has_far_door=lambda link: doors(link.link_index).far_door,
            has_home_in_door=lambda link: doors(link.link_index).home_in_enterable,
            has_home_out_door=lambda link: doors(link.link_index).home_out_enterable,
            has_home_out_surface=lambda link: doors(link.link_index).home_out_surface,
            home_side_reachable=self.entrance_home_side_unconditionally_reachable,
            sub_traversable=self.entrance_sub_traversable,
            sub_has_locations=self.sub_area_has_locations,
            is_directed_sub=lambda link: is_directed_sub_link(
                link.home_stage, link.sub_stage, link.home_entrance_in
            ),
        )
        build.begin()

        # HONEST LIMITATION. The C++ runtime builds Limited and Decoupled with
        # their own one-shot builders (buildLimitedConnections /
        # buildDecoupledConnections); this mirror does not have them yet:
        #
        #  * "limited" is approximated by filtering candidate targets to the
        #    same kingdom, which gives a similar shape but not the same
        #    whole-loading-zone permutation.
        #  * "decoupled" is NOT modelled at all - pair_doors always writes both
        #    directions here, so this side behaves like "coupled". Its defining
        #    property (backing out of a door lands you somewhere new) is absent.
        #
        # Say so loudly rather than hand back a spoiler that looks right and is
        # not. Coupled and off are faithful.
        if self.settings.entrance_mode == "decoupled":
            self.warnings.append(
                "Decoupled entrances are NOT modelled by the host solver - it paired "
                "them symmetrically, i.e. as Coupled. Entrance output for this mode "
                "does not match the runtime; use the console spoiler instead."
            )
        elif self.settings.entrance_mode == "limited":
            self.warnings.append(
                "Limited entrances are approximated by the host solver (same-kingdom "
                "target filter, not the runtime whole-loading-zone permutation). "
                "Entrance output for this mode is indicative only."
            )
        return build
    def build_entrance_mapping(self) -> list[EntrancePlacement]:
        """Link-level view of the door pairing, for the spoiler and the result.

        The authoritative model is the door graph in ``self.entrance_build``;
        this flattens it to "entering link A lands you at link B", which is what
        the spoiler and RandomizationResult have always spoken. A door with no
        pairing yet (the fill has not chosen it) is simply absent.
        """
        active = [link for link in self.world.entrances if self.is_entrance_randomizable(link)]
        fixed = [
            link
            for link in self.world.entrances
            if link.status == "vanilla"
            # A story route Shuffle Story Loading Zones freed is in `active`
            # above; it must not also report itself as an identity pairing.
            and not self.is_entrance_randomizable(link)
            and self.entrance_has_valid_home_side(link)
            and self.entrance_has_valid_sub_side(link)
        ]
        identity = [
            EntrancePlacement(link.link_index, link.link_index) for link in fixed
        ]
        if self.entrance_build is None or self.settings.entrance_mode == "off":
            return [
                EntrancePlacement(link.link_index, link.link_index) for link in active
            ] + identity

        result: list[EntrancePlacement] = []
        for link in active:
            door = entrance_rando_module.make_door(
                link.link_index, entrance_rando_module.DoorSlot.HOME_IN
            )
            conn = self.entrance_build.conn_for(door)
            if not conn.is_set():
                continue
            is_home_warp = conn.kind in (
                entrance_rando_module.ConnKind.HOME_IN,
                entrance_rando_module.ConnKind.HOME_OUT,
            )
            result.append(EntrancePlacement(link.link_index, conn.link, is_home_warp))
        return result + identity

    def entrance_conn_arrival(
        self, state: LogicState, conn
    ) -> bool:
        """Mark where ``conn`` lands the player. Mirrors addAccessibleEntranceConn.

        The arrival side comes from the connection KIND, not from an assumption
        that every door leads to a sub-area: a pipe can genuinely drop you in
        another kingdom overworld.
        """
        if not conn.is_set():
            return False
        by_index = {link.link_index: link for link in self.world.entrances}
        destination = by_index.get(conn.link)
        if destination is None:
            return False

        kind = conn.kind
        if kind in (
            entrance_rando_module.ConnKind.HOME_IN,
            entrance_rando_module.ConnKind.HOME_OUT,
        ):
            return self.add_entrance_destination(
                state,
                source=destination,
                destination=destination,
                from_far_side=False,
                is_home_warp=True,
                home_side="home_out"
                if kind is entrance_rando_module.ConnKind.HOME_OUT
                else "home_in",
            )
        return self.add_entrance_destination(
            state,
            source=destination,
            destination=destination,
            from_far_side=kind is entrance_rando_module.ConnKind.SUB_FAR,
            is_home_warp=False,
        )

    def requires_route_story_completion(self, kingdom: str) -> bool:
        # Route progression no longer requires collecting Bowser's grand moon.
        # Add future authored departure blockers here if that changes.
        # NOTE: do NOT gate this on world_peace_requirement — that forces a full
        # per-kingdom story proof inside every buffer-loop iteration and makes
        # generation take unacceptably long (mirrors MoonRando.cpp).
        return False

    def is_route_kingdom(self, kingdom: str) -> bool:
        return any(kingdom in tier for tier in self.settings.kingdom_tiers)

    def update_frontier_spheres(
        self,
        state: LogicState,
        unfilled: set[str],
        entrance_lookup: dict[int, EntrancePlacement],
        frontier: list[int | bool],
    ) -> list[Moon]:
        reachable = self.reachable_locations(state, unfilled, entrance_lookup)
        newly_reachable = [
            location for location in reachable
            if location.moon_id not in self.location_spheres
        ]
        if newly_reachable:
            if bool(frontier[1]):
                frontier[0] = int(frontier[0]) + 1
            for location in newly_reachable:
                self.location_spheres[location.moon_id] = int(frontier[0])
        if reachable:
            frontier[1] = True
        return reachable

    def can_place_item_at_location(self, item: Moon, location: Moon) -> bool:
        return (
            self.settings.triple_moons_anywhere
            or location.is_multi == item.is_reward_multi
        )

    def pick_depth_weighted_location(
        self,
        item: Moon,
        locations: list[Moon],
        gate_kingdom: str | None = None,
    ) -> Moon | None:
        """Weight candidate locations by sphere depth and unlock separation.

        gate_kingdom is the kingdom whose progression this placement serves, or
        None when the caller has no such context (the weighting then reduces to
        pure sphere depth).
        """
        compatible = [
            location for location in locations
            if self.can_place_item_at_location(item, location)
        ]
        if not compatible:
            return None
        known = [
            self.location_spheres[location.moon_id]
            for location in compatible
            if location.moon_id in self.location_spheres
        ]
        minimum = min(known, default=0)
        provisional = max(known, default=minimum - 1) + 1
        relative_depths = [
            self.location_spheres.get(location.moon_id, provisional) - minimum
            for location in compatible
        ]
        maximum = max(relative_depths, default=0)
        # Seed Difficulty C1: Relaxed inverts the exponent so shallow,
        # already-open locations win; Brutal cubes it so the item lands as deep
        # as the frontier allows. Mirrors MoonRando::depthWeightForLocation.
        level = self.settings.seed_difficulty_level()
        if level == 0:
            exponents = [maximum - depth for depth in relative_depths]
        elif level == 1:
            exponents = [(maximum - depth) // 2 for depth in relative_depths]
        elif level == 3:
            exponents = [depth * 2 for depth in relative_depths]
        elif level == 4:
            exponents = [depth * 3 for depth in relative_depths]
        else:
            exponents = list(relative_depths)

        # Seed Difficulty C2: an unlock carrier is pulled toward (Relaxed) or
        # away from (Brutal) the kingdom whose gate it opens.
        if gate_kingdom is not None and self.carries_progress_unlock(item):
            near_bonus = (3, 1, 0, 0, 0)[level]
            far_bonus = (0, 0, 0, 1, 3)[level]
            exponents = [
                exponent + (near_bonus if location.kingdom == gate_kingdom else far_bonus)
                for exponent, location in zip(exponents, compatible)
            ]

        weights = [1 << min(max(exponent, 0), 30) for exponent in exponents]
        total = sum(weights)
        pick = self.rng.next_modulo64(total)
        for location, weight in zip(compatible, weights):
            if pick < weight:
                return location
            pick -= weight
        return None

    def pick_even_location(
        self,
        item: Moon,
        locations: list[Moon],
        placements: list[Placement],
    ) -> Moon | None:
        compatible = [
            location for location in locations
            if self.can_place_item_at_location(item, location)
        ]
        if not compatible:
            return None
        distribution: Counter[tuple[str, str]] = Counter(
            (
                self.world.moons[placement.location_id].kingdom,
                self.world.moons[placement.item_id].credit_kingdom,
            )
            for placement in placements
        )
        best = min(
            distribution[(location.kingdom, item.credit_kingdom)]
            for location in compatible
        )
        candidates = [
            location for location in compatible
            if distribution[(location.kingdom, item.credit_kingdom)] == best
        ]
        return candidates[self.rng.next_modulo(len(candidates))]

    def pick_random_compatible_item(
        self,
        unplaced: set[str],
        reachable: list[Moon],
        *,
        progression_only: bool = False,
    ) -> Moon | None:
        if not reachable:
            return None
        has_single = any(not location.is_multi for location in reachable)
        has_multi = any(location.is_multi for location in reachable)
        candidates = [
            self.world.moons[item_id]
            for item_id in sorted(unplaced)
            if (not progression_only or item_id in self.progression_item_ids)
            # Total Moons globes are placed only by their chain tier.
            and not self.world.moons[item_id].globe_kingdom
            and (
                self.settings.triple_moons_anywhere
                or (self.world.moons[item_id].is_reward_multi and has_multi)
                or (not self.world.moons[item_id].is_reward_multi and has_single)
            )
        ]
        if not candidates:
            return None
        return candidates[self.rng.next_modulo(len(candidates))]

    def pick_high_buffer_compatible_item(
        self,
        unplaced: set[str],
        reachable: list[Moon],
        current_sphere: int = 0,
    ) -> Moon | None:
        pacing = self.settings.unlock_pacing_level()
        if pacing == 2:
            return self.pick_random_compatible_item(unplaced, reachable)

        if not reachable:
            return None

        has_single = any(not location.is_multi for location in reachable)
        has_multi = any(location.is_multi for location in reachable)

        # Relative weight of an unlock carrier against an ordinary moon.
        # Mirrors MoonRando::pickHighBufferCompatibleItem.
        carrier_weight = (8, 3, 1, 1, 1)[pacing]
        plain_weight = (1, 1, 1, 3, 8)[pacing]
        allow_carrier = self.pacing_allows_carrier(current_sphere)

        candidates: list[Moon] = []
        weights: list[int] = []
        for item_id in sorted(unplaced):
            moon = self.world.moons[item_id]
            if moon.globe_kingdom:
                continue
            if not (
                self.settings.triple_moons_anywhere
                or (moon.is_reward_multi and has_multi)
                or (not moon.is_reward_multi and has_single)
            ):
                continue
            carrier = bool(moon.capture_unlocks or moon.ability_unlocks)
            if carrier and not allow_carrier:
                continue
            candidates.append(moon)
            weights.append(carrier_weight if carrier else plain_weight)

        total = sum(weights)
        if candidates and total > 0:
            pick = self.rng.next_modulo64(total)
            for moon, weight in zip(candidates, weights):
                if pick < weight:
                    self.note_pacing_carrier(moon, current_sphere)
                    return moon
                pick -= weight
        # The cap or the slot filter left nothing; never stall over pacing.
        return self.pick_random_compatible_item(unplaced, reachable)

    def buffer_thresholds(self) -> tuple[int, int, int]:
        """(high, low, low-expansion) buffer widths, by Seed Openness.

        Mirrors MoonRando::highBufferThreshold and friends. A low-openness seed
        keeps working inside the pool it already has; a high-openness one pushes
        the frontier outward constantly.

        The RUNTIME IS AUTHORITATIVE for these numbers: MoonRando is what
        actually generates a player's seed, and this mirror only has to predict
        it. Standard (index 2) is kHighBufferThreshold / kLowBufferThreshold /
        kLowBufferExpansionThreshold = 10 / 3 / 6 in MoonRando.cpp; when those
        constants move, these tuples follow them, never the other way round.
        """
        openness = self.settings.seed_openness_level()
        high = (12, 10, 10, 14, 16)[openness]
        low = (8, 6, 3, 2, 1)[openness]
        expansion = (12, 10, 6, 4, 3)[openness]
        # Front-loaded pacing expands via unlocks far more eagerly; back-loaded
        # far less. Keep it at least 1 so the branch can still fire.
        #
        # ``expansion`` is a THRESHOLD the remaining requirement has to clear
        # (``remaining > expansion_backlog`` in run_buffer_for_kingdom), so
        # "expand more eagerly" means a SMALLER number: front-loaded divides,
        # back-loaded multiplies. Mirrors MoonRando::lowBufferExpansionThreshold.
        pacing = self.settings.unlock_pacing_level()
        expansion = expansion * (1, 1, 1, 2, 4)[pacing] // (4, 2, 1, 1, 1)[pacing]
        return (high, low, max(expansion, 1))

    def pick_globe_location(
        self, item: Moon, reachable: list[Moon], tier_kingdom: str
    ) -> Moon | None:
        """Mirror of MoonRando::pickKingdomGlobeLocation (globe spread).

        The tighter Seed Openness levels keep the globe in the kingdom the chain
        just opened; the open levels pick a kingdom first, uniformly, then a slot
        in it; Standard flips between the two per globe.
        """
        openness = self.settings.seed_openness_level()
        scatter = openness >= 3 or (openness == 2 and self.rng.next_below(2) != 0)
        compatible = [loc for loc in reachable if self.can_place_item_at_location(item, loc)]
        if not scatter:
            local = [loc for loc in compatible if loc.kingdom == tier_kingdom]
            return self.pick_depth_weighted_location(item, local or reachable, tier_kingdom)
        hosts: list[str] = []
        for location in reachable:
            if location.kingdom not in hosts and self.can_place_item_at_location(item, location):
                hosts.append(location.kingdom)
        if not hosts:
            return None
        host = hosts[self.rng.next_below(len(hosts))]
        pool = [loc for loc in compatible if loc.kingdom == host]
        return pool[self.rng.next_below(len(pool))] if pool else None

    def pick_required_moon_for_kingdom(
        self,
        state: LogicState,
        kingdom: str,
        unplaced: set[str],
        reachable: list[Moon],
    ) -> Moon | None:
        remaining = self.remaining_requirement(state, kingdom)
        if remaining <= 0:
            return None
        if self.settings.total_moons:
            following = self.total_moons_next_kingdom(kingdom)
            globe = self.kingdom_globe_item(following) if following else None
            if globe is None or globe.moon_id not in unplaced:
                return None
            if any(self.can_place_item_at_location(globe, location) for location in reachable):
                return globe
            return None
        single_slots = sum(not location.is_multi for location in reachable)
        multi_slots = sum(location.is_multi for location in reachable)
        single_items = [
            self.world.moons[item_id]
            for item_id in sorted(unplaced)
            if self.world.moons[item_id].credit_kingdom == kingdom
            and not self.world.moons[item_id].is_reward_multi
        ]
        multi_items = [
            self.world.moons[item_id]
            for item_id in sorted(unplaced)
            if self.world.moons[item_id].credit_kingdom == kingdom
            and self.world.moons[item_id].is_reward_multi
        ]
        self.rng.shuffle(single_items)
        self.rng.shuffle(multi_items)

        total_slots = len(reachable)
        available_multi_slots = total_slots if self.settings.triple_moons_anywhere else multi_slots
        best: tuple[int, int, int, int] | None = None
        for multi in range(min(available_multi_slots, len(multi_items)) + 1):
            available_single_slots = (
                min(total_slots - multi, len(single_items))
                if self.settings.triple_moons_anywhere
                else min(single_slots, len(single_items))
            )
            for single in range(available_single_slots + 1):
                value = multi * 3 + single
                if value < remaining:
                    continue
                candidate = (multi + single, value - remaining, multi, single)
                if best is None or candidate[:2] < best[:2]:
                    best = candidate
        if best is None:
            return None
        _, _, planned_multi, planned_single = best
        choose_multi = planned_multi > 0 and (
            planned_single <= 0
            or self.rng.next_modulo(planned_multi + planned_single) < planned_multi
        )
        pool = multi_items if choose_multi else single_items
        if not pool:
            return None
        return pool[self.rng.next_modulo(len(pool))]

    def is_kingdom_story_reachable(
        self,
        state: LogicState,
        kingdom: str,
        unfilled: set[str],
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
    ) -> bool:
        if (
            not self.requires_route_story_completion(kingdom)
            or state.story_counts.get(kingdom, 0)
            >= self.world.story_totals.get(kingdom, 0)
        ):
            return True
        sim = state.copy()
        placed_by_location = {
            placement.location_id: placement.item_id for placement in placements
        }
        consider = (
            set(unfilled) | set(placed_by_location)
        ) - sim.collected_locations
        changed = True
        while changed:
            changed = False
            for location in self.reachable_locations(sim, consider, entrance_lookup):
                item_id = placed_by_location.get(location.moon_id)
                sim.collect_location(
                    location,
                    self.world.moons[item_id] if item_id else None,
                    self.world,
                )
                consider.discard(location.moon_id)
                changed = True
            sim.refresh_reachable_events(self.world, self.reachable_nodes(sim))
        return (
            sim.story_counts.get(kingdom, 0)
            >= self.world.story_totals.get(kingdom, 0)
        )

    def is_story_driver(
        self, state: LogicState, location: Moon, kingdom: str
    ) -> bool:
        if location.kingdom != kingdom:
            return False
        if location.is_story and state.is_next_story_moon(location):
            return True
        current = state.kingdom_scenarios.get(
            kingdom, SCENARIO_START_BY_KINGDOM.get(kingdom, 1)
        )
        if location.is_multi and (location.scenario_move_to or -1) > current:
            return True
        return (location.story_move_to or -1) > current

    def materialize_kingdom_story(
        self,
        state: LogicState,
        kingdom: str,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        path: list[PathStep],
        entrance_lookup: dict[int, EntrancePlacement],
        frontier: list[int | bool],
    ) -> bool:
        target = self.world.story_totals.get(kingdom, 0)
        while state.story_counts.get(kingdom, 0) < target:
            reachable = self.update_frontier_spheres(
                state, unfilled, entrance_lookup, frontier
            )
            drivers = [
                location for location in reachable
                if self.is_story_driver(state, location, kingdom)
            ]
            if not drivers:
                return False
            location = drivers[self.rng.next_modulo(len(drivers))]
            item = self.pick_random_compatible_item(unplaced, [location])
            if not item:
                return False
            path.append(
                self.place_and_collect(
                    state,
                    item,
                    location,
                    unfilled,
                    unplaced,
                    placements,
                    entrance_lookup,
                    self.location_spheres[location.moon_id],
                    "story progression",
                )
            )
        return True

    def run_buffer_for_kingdom(
        self,
        state: LogicState,
        kingdom: str,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        path: list[PathStep],
        entrance_lookup: dict[int, EntrancePlacement],
        frontier: list[int | bool],
    ) -> bool:
        high_buffer, low_buffer, expansion_backlog = self.buffer_thresholds()
        fallback_floor: int | None = None
        while True:
            # Release the "completely stuck" casual fallback once a placement
            # landed under it (or when a previous phase left it active), resuming
            # the strict difficult-movement fill. Mirrors settleCasualFallback.
            if self.casual_fallback_active and (
                fallback_floor is None or len(placements) > fallback_floor
            ):
                self.casual_fallback_active = False
                fallback_floor = None
            reachable = self.update_frontier_spheres(
                state, unfilled, entrance_lookup, frontier
            )
            remaining = self.remaining_requirement(state, kingdom)
            needs_story = (
                self.requires_route_story_completion(kingdom)
                and state.story_counts.get(kingdom, 0)
                < self.world.story_totals.get(kingdom, 0)
            )
            if remaining <= 0 and not needs_story:
                return True

            if remaining <= 0 and needs_story:
                if self.is_kingdom_story_reachable(
                    state, kingdom, unfilled, placements, entrance_lookup
                ):
                    if self.materialize_kingdom_story(
                        state,
                        kingdom,
                        unfilled,
                        unplaced,
                        placements,
                        path,
                        entrance_lookup,
                        frontier,
                    ):
                        continue
                    if self.mask_casual_methods():
                        self.casual_fallback_active = True
                        fallback_floor = len(placements)
                        continue
                    return False
                steps = self.expand_frontier(
                    state,
                    unfilled,
                    unplaced,
                    placements,
                    entrance_lookup,
                    int(frontier[0]),
                    kingdom,
                    frontier,
                )
                if steps is None:
                    if self.mask_casual_methods():
                        self.casual_fallback_active = True
                        fallback_floor = len(placements)
                        continue
                    return False
                path.extend(steps)
                continue

            has_single_item = any(
                not self.world.moons[item_id].is_reward_multi for item_id in unplaced
            )
            has_multi_item = any(
                self.world.moons[item_id].is_reward_multi for item_id in unplaced
            )
            available = (
                len(reachable)
                if self.settings.triple_moons_anywhere
                and (has_single_item or has_multi_item)
                else sum(
                    (location.is_multi and has_multi_item)
                    or (not location.is_multi and has_single_item)
                    for location in reachable
                )
            )
            # Total Moons: globes never ride on filler draws, so the slack is
            # measured against every globe that will need room in what is left
            # (MoonRando::countReservedGlobeSlots), not only this tier's.
            reserved = (
                self.reserved_globe_slots(state, self.total_moons_next_kingdom(kingdom))
                if self.settings.total_moons else remaining
            )
            buffer = available - reserved

            # Total Moons: one globe per tier, so a zero buffer is an exact fit
            # for it (MoonRando::runBufferForKingdom's totalMoonsExactFit).
            if buffer < 0 or (buffer == 0 and not self.settings.total_moons):
                steps = self.expand_frontier(
                    state,
                    unfilled,
                    unplaced,
                    placements,
                    entrance_lookup,
                    int(frontier[0]),
                    kingdom,
                    frontier,
                )
                if steps is None:
                    if self.mask_casual_methods():
                        self.casual_fallback_active = True
                        fallback_floor = len(placements)
                        continue
                    return False
                path.extend(steps)
                continue

            if buffer > high_buffer:
                # Plenty of slack: spend some of it on a door rather than another
                # moon, so the door graph is chosen THROUGHOUT the run instead of
                # all at once in the tail. How often, and what kind of door, is
                # the whole of Seed Openness: a claustrophobic seed seals pockets
                # and dead ends, a wide-open one keeps handing out ways into
                # other kingdoms.
                if self.should_wire_at_high_buffer():
                    intent = "compact" if self.settings.seed_openness_level() <= 1 else "fill"
                    if self.wire_entrance_for_frontier(state, unfilled, frontier, intent):
                        continue
                item = self.pick_high_buffer_compatible_item(
                    unplaced, reachable, int(frontier[0])
                )
                location = (
                    self.pick_depth_weighted_location(item, reachable, kingdom)
                    if item else None
                )
                if not item or not location:
                    if self.mask_casual_methods():
                        self.casual_fallback_active = True
                        fallback_floor = len(placements)
                        continue
                    return False
                path.append(
                    self.place_and_collect(
                        state,
                        item,
                        location,
                        unfilled,
                        unplaced,
                        placements,
                        entrance_lookup,
                        self.location_spheres[location.moon_id],
                        "buffer placement",
                    )
                )
                continue

            if buffer > low_buffer or remaining > expansion_backlog:
                # Optional: a miss falls through to the required moon. In Total
                # Moons that is a globe, itself the expansion, so only single
                # carriers are tried here (mirrors runBufferForKingdom).
                steps = self.expand_frontier(
                    state,
                    unfilled,
                    unplaced,
                    placements,
                    entrance_lookup,
                    int(frontier[0]),
                    kingdom,
                    frontier,
                    max_bundle_size=1 if self.settings.total_moons else 3,
                )
                # [] means it wired a door rather than placing an unlock, so
                # test for None - an empty list is still a successful expansion.
                if steps is not None:
                    path.extend(steps)
                    continue

            item = self.pick_required_moon_for_kingdom(
                state, kingdom, unplaced, reachable
            )
            is_globe = bool(item and item.globe_kingdom)
            location = (
                (self.pick_globe_location(item, reachable, kingdom)
                 if is_globe
                 else self.pick_depth_weighted_location(item, reachable, kingdom))
                if item else None
            )
            if item and location:
                path.append(
                    self.place_and_collect(
                        state,
                        item,
                        location,
                        unfilled,
                        unplaced,
                        placements,
                        entrance_lookup,
                        self.location_spheres[location.moon_id],
                        "kingdom globe" if is_globe else "moon requirement",
                    )
                )
                continue

            # A single/multi mismatch can make the raw buffer positive while the
            # required native set is not placeable. One last expansion - by
            # whichever move opens the most - before rejecting.
            steps = self.expand_frontier(
                state,
                unfilled,
                unplaced,
                placements,
                entrance_lookup,
                int(frontier[0]),
                kingdom,
                frontier,
            )
            if steps is None:
                if self.mask_casual_methods():
                    self.casual_fallback_active = True
                    fallback_floor = len(placements)
                    continue
                return False
            path.extend(steps)

    def collect_preplaced_reachable(
        self,
        state: LogicState,
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
    ) -> None:
        placed = {
            placement.location_id: placement.item_id for placement in placements
        }
        changed = True
        while changed:
            changed = False
            remaining = set(placed) - state.collected_locations
            for location in self.reachable_locations(
                state, remaining, entrance_lookup
            ):
                state.collect_location(
                    location, self.world.moons[placed[location.moon_id]], self.world
                )
                changed = True
            state.refresh_reachable_events(self.world, self.reachable_nodes(state))

    def place_remaining_progress_evenly(
        self,
        state: LogicState,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        path: list[PathStep],
        entrance_lookup: dict[int, EntrancePlacement],
        frontier: list[int | bool],
    ) -> bool:
        fallback_floor: int | None = None
        while any(item_id in self.progression_item_ids for item_id in unplaced):
            if self.casual_fallback_active and (
                fallback_floor is None or len(placements) > fallback_floor
            ):
                self.casual_fallback_active = False
                fallback_floor = None
            reachable = self.update_frontier_spheres(
                state, unfilled, entrance_lookup, frontier
            )
            if not reachable:
                # A door may still open somewhere to put these.
                if self.wire_entrance_for_frontier(state, unfilled, frontier, "expand"):
                    continue
                if self.mask_casual_methods():
                    self.casual_fallback_active = True
                    fallback_floor = len(placements)
                    continue
                return False

            # Keep spending doors through the tail as well. Whatever is left at
            # finalize gets paired blind, so a door the fill can place while it
            # still has a frontier to reason about is a better door.
            if self.entrance_build is not None and self.entrance_build.subareas:
                if self.wire_entrance_for_frontier(state, unfilled, frontier, "fill"):
                    continue

            item = self.pick_random_compatible_item(
                unplaced, reachable, progression_only=True
            )
            placed_progress = item is not None
            placement_candidates = reachable
            if item is None:
                story_drivers = [
                    location for location in reachable
                    if self.is_story_driver(state, location, location.kingdom)
                ]
                if story_drivers:
                    placement_candidates = story_drivers
                item = self.pick_random_compatible_item(
                    unplaced, placement_candidates
                )
                if item is None and placement_candidates is not reachable:
                    placement_candidates = reachable
                    item = self.pick_random_compatible_item(
                        unplaced, placement_candidates
                    )
            location = (
                self.pick_even_location(item, placement_candidates, placements)
                if item else None
            )
            if not item or not location:
                if self.mask_casual_methods():
                    self.casual_fallback_active = True
                    fallback_floor = len(placements)
                    continue
                return False
            path.append(
                self.place_and_collect(
                    state,
                    item,
                    location,
                    unfilled,
                    unplaced,
                    placements,
                    entrance_lookup,
                    self.location_spheres[location.moon_id],
                    "progression tail" if placed_progress else "tail expansion",
                )
            )
            self.update_frontier_spheres(
                state, unfilled, entrance_lookup, frontier
            )
        return True

    def fill_remaining_evenly(
        self,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
    ) -> None:
        items = [self.world.moons[item_id] for item_id in sorted(unplaced)]
        self.rng.shuffle(items)
        for item in items:
            locations = [
                self.world.moons[location_id]
                for location_id in sorted(unfilled)
                if self.can_place_item_at_location(
                    item, self.world.moons[location_id]
                )
            ]
            location = self.pick_even_location(item, locations, placements)
            if not location:
                continue
            placements.append(Placement(location.moon_id, item.moon_id))
            unfilled.remove(location.moon_id)
            unplaced.remove(item.moon_id)
        if unfilled or unplaced:
            self.warnings.append(
                "Moon pool and location pool sizes did not match during even fill."
            )

    def buffer_managed_sphere_placement(
        self, entrances: list[EntrancePlacement]
    ) -> tuple[list[Placement], list[PathStep], bool, str]:
        state = LogicState(self.settings, self.world)
        unfilled = {
            location.moon_id for location in self.world.location_pool(self.settings)
        }
        unplaced = {
            item.moon_id for item in self.world.moon_pool(self.settings)
        }
        placements: list[Placement] = []
        path: list[PathStep] = []
        entrance_lookup = {
            placement.source_index: placement for placement in entrances
        }
        self.location_spheres.clear()
        frontier: list[int | bool] = [0, False]
        # The strict difficult-movement mask applies to construction only; it is
        # released below before validation, which must prove beatability with
        # every method the selected difficulty allows (mirrors MoonRando.cpp).
        # Seed Difficulty C3. On Casual or No Logic there is nothing harder to
        # require, so the axis no-ops entirely (-1 = not in a fill).
        self.difficult_fill_level = (
            -1
            if (self.settings.no_logic
                or self.settings.logic_difficulty == ROUTE_DIFFICULTY_CASUAL)
            else self.settings.seed_difficulty_level()
        )
        self.difficult_fill_active = self.difficult_fill_level >= 3
        self.casual_fallback_active = False
        self.pacing_carrier_sphere = -1
        self.apply_start_position(state, entrance_lookup)
        self.expand_stage_access(
            state, entrance_lookup, self.reachable_nodes(state)
        )

        success = True
        for tier_index, tier in enumerate(self.settings.kingdom_tiers):
            if not tier:
                continue
            if tier_index > 0 and not self.is_route_prefix_complete(state, tier_index - 1):
                self.warnings.append(
                    f"Route tier {tier_index - 1} was incomplete before tier {tier_index}."
                )
                success = False
                break

            if len(tier) == 2:
                base_state = state.copy()
                base_sphere = int(frontier[0])
                branch_states: list[LogicState] = []
                branch_frontiers: list[list[int | bool]] = []
                for kingdom in tier:
                    branch_state = base_state.copy()
                    self.unlock_kingdom(branch_state, kingdom)
                    self.expand_stage_access(branch_state, entrance_lookup)
                    self.collect_preplaced_reachable(
                        branch_state, placements, entrance_lookup
                    )
                    branch_frontier: list[int | bool] = [
                        base_sphere, bool(frontier[1])
                    ]
                    if not self.run_buffer_for_kingdom(
                        branch_state,
                        kingdom,
                        unfilled,
                        unplaced,
                        placements,
                        path,
                        entrance_lookup,
                        branch_frontier,
                    ):
                        self.warnings.append(
                            f"Buffer engine could not independently satisfy {kingdom}."
                        )
                        success = False
                        break
                    branch_states.append(branch_state)
                    branch_frontiers.append(branch_frontier)
                if not success:
                    break
                state = base_state
                for branch_state in branch_states:
                    self.merge_state_progress(state, branch_state)
                frontier[0] = max(
                    [base_sphere]
                    + [int(branch[0]) for branch in branch_frontiers]
                )
                frontier[1] = any(bool(branch[1]) for branch in branch_frontiers)
                continue

            kingdom = tier[0]
            self.unlock_kingdom(state, kingdom)
            self.expand_stage_access(state, entrance_lookup)
            self.collect_preplaced_reachable(state, placements, entrance_lookup)
            if not self.run_buffer_for_kingdom(
                state,
                kingdom,
                unfilled,
                unplaced,
                placements,
                path,
                entrance_lookup,
                frontier,
            ):
                self.warnings.append(f"Buffer engine could not satisfy {kingdom}.")
                success = False
                break

        if success and self.is_tier_complete(
            state, len(self.settings.kingdom_tiers) - 1
        ):
            self.unlock_kingdom(state, MUSHROOM_KINGDOM)
            self.expand_stage_access(state, entrance_lookup)
            self.collect_preplaced_reachable(state, placements, entrance_lookup)

        if success and not self.place_remaining_progress_evenly(
            state,
            unfilled,
            unplaced,
            placements,
            path,
            entrance_lookup,
            frontier,
        ):
            self.warnings.append(
                "One or more capture/ability unlocks lacked a reachable slot."
            )
            success = False

        # The fill is done choosing doors. Everything it never got to is paired
        # now, which is where the door graph stops being partial: from here on
        # the reachability model sees the finished table, exactly as the runtime
        # and every post-generation consumer will.
        if self.entrance_build is not None:
            self.entrance_build.finalize()

            # Repair unreachable sub-areas HERE, before anything reads the
            # wiring. all_entrance_destinations_reachable rewrites the pairing,
            # so it has to run ahead of revalidate_start_node, the final replay
            # and validate_final_placement - otherwise those three all judge a
            # table that no longer exists, and a repair that makes the objective
            # reachable never gets noticed. Mirrors the same ordering in
            # MoonRando::runBufferManagedSpherePlacement.
            #
            # The return value is deliberately ignored. The C++ side briefly made
            # this a hard rejection and every attempt failed: unreachable
            # sub-areas are the norm, not an exception - a vanilla unshuffled
            # topology already leaves 6 of 124 links unreachable. Keep the two
            # runtimes agreeing that this does not veto a seed.
            if self.settings.entrance_rando:
                self.all_entrance_destinations_reachable(entrance_lookup)

            # The start was chosen against the vanilla stand-in; now that the
            # real wiring exists, prove the player can still walk back out.
            if not self.revalidate_start_node():
                # Do not keep a start the player cannot walk out of. Rejecting
                # the whole seed over it is too expensive, so take the same
                # fallback choose_start_position takes when every probe fails:
                # the ordinary Odyssey drop-off, which is always walkable.
                # Mirrors StartPositionRando::demoteToVanillaDropoff.
                #
                # It has to happen before the final replay below, which re-seeds
                # through apply_start_position and so judges the demoted start.
                self.start_node = None
                self.warnings.append(
                    "The randomized starting position could not reach its kingdom "
                    "overworld under the wiring this seed produced; fell back to "
                    "the vanilla drop-off."
                )

        self.fill_remaining_evenly(unfilled, unplaced, placements)

        # Construction is done: validation and the final replay evaluate with
        # every allowed method again, so a seed that needed the casual fallback
        # still validates as beatable.
        self.difficult_fill_active = False
        self.casual_fallback_active = False

        placed_by_location = {
            placement.location_id: placement.item_id for placement in placements
        }
        final_state = LogicState(self.settings, self.world)
        self.apply_start_position(final_state, entrance_lookup)
        remaining = set(placed_by_location)
        self.collect_reachable_to_fixed_point(
            final_state, remaining, placed_by_location, entrance_lookup
        )
        final_kingdom = (
            self.settings.kingdom_order[-1]
            if self.settings.kingdom_order else "Moon Kingdom"
        )
        final_requirement = self.settings.moon_requirements.get(final_kingdom, 0)
        if self.settings.total_moons:
            # The objective counts only what is reachable before game clear (the
            # replay above never opens Mushroom in this mode); the unlock check
            # then opens Mushroom, since a capture may legitimately sit there.
            objective_met, total, chapel = self.total_moons_objective(final_state)
            post_game = final_state.copy()
            self.unlock_kingdom(post_game, MUSHROOM_KINGDOM)
            self.collect_reachable_to_fixed_point(
                post_game, set(remaining), placed_by_location, entrance_lookup
            )
            all_unlocks_reachable = self.progression_item_ids.issubset(
                post_game.collected_items
            )
            final_objective_reached = success and all_unlocks_reachable and objective_met
            target = int(self.settings.total_moons_target or 0)
            if final_objective_reached:
                final_objective_note = (
                    f"Moon Kingdom is unlocked, {total}/{target} moons are proven "
                    f"before game clear, {FINAL_OBJECTIVE_NODE_ID} is reachable, and "
                    "every mandatory unlock is proven reachable."
                )
            else:
                final_objective_note = (
                    f"Total Moons objective unmet (moon kingdom "
                    f"{'Moon Kingdom' in final_state.accessible_kingdoms}, chapel {chapel}, "
                    f"{total}/{target} moons, unlocks {all_unlocks_reachable})."
                )
                self.warnings.append(final_objective_note)
        else:
            all_unlocks_reachable = self.progression_item_ids.issubset(
                final_state.collected_items
            )
            final_objective_reached = success and self.is_final_objective_reachable(
                final_state, all_unlocks_reachable
            )
            if final_objective_reached:
                final_objective_note = (
                    f"{final_kingdom} is reachable with its {final_requirement}-moon "
                    f"requirement, {FINAL_OBJECTIVE_NODE_ID} is reachable, and every "
                    "mandatory capture/ability unlock is proven reachable."
                )
            else:
                final_objective_note = (
                    "Buffer-managed placement did not prove the final objective and "
                    "every mandatory capture/ability unlock."
                )
                self.warnings.append(final_objective_note)

        if final_objective_reached and not self.validate_final_placement(
            placements, entrance_lookup
        ):
            final_objective_reached = False
            final_objective_note = (
                "Independent forward validation rejected the completed placement."
            )
            self.warnings.append(final_objective_note)

        # No dedicated world-peace simulation here, by design (mirrors MoonRando.cpp):
        # the construction state can hold story beats collected out of story order
        # (no story credit, never re-collectable), so a post-fill peace sim rejects
        # beatable seeds over a modeling artifact. validate_final_placement's fresh
        # replay already proves every kingdom reachable, every capture/ability
        # collectable, and the chapel objective reachable — with those, world peace
        # completes naturally in story order in-game.

        return (
            placements,
            path,
            final_objective_reached,
            final_objective_note,
        )

    def collect_reachable_to_fixed_point(
        self,
        state: LogicState,
        remaining: set[str],
        placed_by_location: dict[str, str],
        entrance_lookup: dict[int, EntrancePlacement],
        allow_route_advance: bool = True,
    ) -> None:
        """Collect everything reachable, optionally advancing the route as it goes.

        Pass allow_route_advance=False when the caller is *proving* a specific
        tier's requirement. Otherwise the fixed point opens later kingdoms
        mid-proof and the requirement is then satisfied by moons that were only
        reachable after that advance — which is exactly how an unplayable route
        passes validation.
        """
        changed = True
        while changed:
            changed = False
            if allow_route_advance:
                self.advance_kingdom_order(state)
            reachable = self.reachable_locations(state, remaining, entrance_lookup)
            for location in reachable:
                item_id = placed_by_location.get(location.moon_id)
                if not item_id:
                    continue
                state.collect_location(location, self.world.moons[item_id], self.world)
                remaining.discard(location.moon_id)
                changed = True

    def validate_branch_order(
        self,
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
        branch_mask: int,
    ) -> bool:
        state = LogicState(self.settings, self.world)
        self.apply_start_position(state, entrance_lookup)
        placed_by_location = {placement.location_id: placement.item_id for placement in placements}
        remaining = set(placed_by_location)
        branch_index = 0

        for tier_index, tier in enumerate(self.settings.kingdom_tiers):
            if tier_index > 0 and not self.is_route_prefix_complete(state, tier_index - 1):
                return False
            order = list(tier)
            if len(order) == 2:
                if (branch_mask >> branch_index) & 1:
                    order.reverse()
                branch_index += 1
            for kingdom in order:
                self.unlock_kingdom(state, kingdom)
                # This walk already unlocks each tier in order, so the fixed
                # point must not advance the route on its own: the requirement
                # below has to be proven against exactly the unlocks the game
                # would have granted at this point, and nothing further.
                self.collect_reachable_to_fixed_point(
                    state, remaining, placed_by_location, entrance_lookup,
                    allow_route_advance=False,
                )
                if not self.is_kingdom_requirement_met(state, kingdom):
                    return False

        self.collect_reachable_to_fixed_point(state, remaining, placed_by_location, entrance_lookup)
        # Total Moons: the objective is proven here, before Mushroom opens
        # (MoonRando::validateBranchOrder does the same).
        if self.settings.total_moons and not self.total_moons_objective(state.copy())[0]:
            return False
        self.unlock_kingdom(state, MUSHROOM_KINGDOM)
        self.collect_reachable_to_fixed_point(state, remaining, placed_by_location, entrance_lookup)
        if any(item_id not in state.collected_items for item_id in self.progression_item_ids):
            return False
        # No world-peace scenario check here, by design (mirrors MoonRando.cpp):
        # peace follows from the guarantees above plus in-game story ordering.
        return True

    def validate_final_placement(
        self,
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
    ) -> bool:
        locations = self.world.location_pool(self.settings)
        items = self.world.moon_pool(self.settings)
        if len(placements) != len(locations) or len({p.location_id for p in placements}) != len(locations):
            return False
        if {p.item_id for p in placements} != {item.moon_id for item in items}:
            return False
        for placement in placements:
            if not self.can_place_item_at_location(
                self.world.moons[placement.item_id],
                self.world.moons[placement.location_id],
            ):
                return False

        branch_count = sum(1 for tier in self.settings.kingdom_tiers if len(tier) == 2)
        return all(
            self.validate_branch_order(placements, entrance_lookup, branch_mask)
            for branch_mask in range(1 << branch_count)
        )

    def place_reachability_unlock(
        self,
        state: LogicState,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
        sphere: int,
        kingdom: str,
        *,
        frontier: list[int | bool] | None = None,
        evaluate_only: bool = False,
        max_bundle_size: int = 3,
    ) -> list | None:
        """Find (and normally place) an unlock bundle that widens the frontier.

        With evaluate_only the bundle is returned as (item_id, location_id)
        pairs and nothing is committed, so the caller can compare it against an
        entrance wiring before choosing. self._last_unlock_gain carries how much
        it opens. Mirrors findReachabilityUnlock in MoonRando.cpp.
        """
        self._last_unlock_gain = 0
        before = len(self.reachable_locations(state, unfilled, entrance_lookup))
        before_stages = len(state.accessible_stages)
        before_story = state.story_counts.get(kingdom, 0)
        relevant_tokens: set[str] = set()
        difficult_tokens: set[str] = set()

        def add_missing_route(edge: RouteEdge, current_scenario: int) -> None:
            relevant_tokens.update(
                missing_route_requirement_tokens(
                    edge,
                    current_scenario,
                    state,
                    self.world,
                    self.settings.logic_difficulty,
                    prioritize_difficult=self.mask_casual_methods(),
                    difficult_tokens=difficult_tokens,
                    reachable_nodes=reachable_nodes,
                )
            )

        reachable_nodes = self.reachable_nodes(state)
        for edge in self.world.edges:
            current_scenario = state.kingdom_scenarios.get(
                edge.kingdom,
                SCENARIO_START_BY_KINGDOM.get(edge.kingdom, 1),
            )
            if edge.scenario_mask and not scenario_mask_contains(edge.scenario_mask, current_scenario):
                continue
            if not any_option_scenario_allowed(edge.option_scenario_masks, current_scenario):
                continue
            if edge.from_node_id in reachable_nodes and edge.to_node_id not in reachable_nodes:
                add_missing_route(edge, current_scenario)
            if edge.bidirectional and edge.to_node_id in reachable_nodes and edge.from_node_id not in reachable_nodes:
                add_missing_route(edge, current_scenario)
        for location_id in unfilled:
            moon = self.world.moons[location_id]
            if moon.stage not in state.accessible_stages:
                continue
            current_scenario = state.kingdom_scenarios.get(
                moon.kingdom,
                SCENARIO_START_BY_KINGDOM.get(moon.kingdom, 1),
            )
            relevant_tokens.update(missing_route_requirement_tokens(
                self.world.moon_capture_edge(moon, True),
                current_scenario,
                state,
                self.world,
                self.settings.logic_difficulty,
                prioritize_difficult=self.mask_casual_methods(),
                difficult_tokens=difficult_tokens,
                reachable_nodes=reachable_nodes,
            ))
            relevant_tokens.update(missing_route_requirement_tokens(
                self.world.moon_capture_edge(moon, False),
                current_scenario,
                state,
                self.world,
                self.settings.logic_difficulty,
                prioritize_difficult=self.mask_casual_methods(),
                difficult_tokens=difficult_tokens,
                reachable_nodes=reachable_nodes,
            ))

        cap_throws = set(self.world.starting_cap_throw_tokens)

        def supports_tokens(item: Moon, tokens: set[str]) -> bool:
            for candidate in [*item.capture_unlocks, *item.ability_unlocks]:
                for required in tokens:
                    # A derived token (AnyThrow) is never an item of its own:
                    # any cap throw opens it. Mirrors MoonRando.cpp
                    # tokenSupportsMissingToken.
                    if candidate in cap_throws and is_any_cap_throw_derived(
                        self.world.tokens.get(required)
                    ):
                        return True
                    token_name = required
                    for _ in range(len(self.world.tokens)):
                        if candidate == token_name:
                            return True
                        token = self.world.tokens.get(token_name)
                        if not token:
                            break
                        token_name = normalize_prerequisite(token.prerequisite)
                        if not token_name:
                            break
            return False

        candidates = [
            self.world.moons[item_id]
            for item_id in sorted(unplaced)
            if item_id in self.progression_item_ids
            and supports_tokens(self.world.moons[item_id], relevant_tokens)
        ]
        if not candidates:
            return None
        self.rng.shuffle(candidates)
        if self.prefers_hard_expansion() or self.prefers_casual_expansion():
            # Order the expansion by which movement tier it opens. Hard/Brutal
            # try candidates supplying a token some Advanced/Expert alternative
            # is missing FIRST; Relaxed/Easy try them LAST, so the route grows
            # through methods the player can execute casually. Stable within the
            # shuffle either way (mirrors placeReachabilityUnlock ordering).
            hard_first = self.prefers_hard_expansion()
            candidates.sort(
                key=lambda item: 0
                if supports_tokens(item, difficult_tokens) == hard_first
                else 1
            )

        search_nodes = 0
        for bundle_size in range(1, min(max_bundle_size, len(candidates)) + 1):
            for bundle in combinations(candidates, bundle_size):
                search_nodes += 1
                if search_nodes > 8192:
                    self.warnings.append("Progression bundle search exhausted its 8192-node budget.")
                    return None

                simulated = state.copy()
                simulated_unfilled = set(unfilled)
                chosen: list[tuple[Moon, Moon]] = []
                for item in bundle:
                    now_reachable = self.reachable_locations(simulated, simulated_unfilled, entrance_lookup)
                    compatible = [
                        location
                        for location in now_reachable
                        if self.can_place_item_at_location(item, location)
                    ]
                    if not compatible:
                        break
                    location = self.pick_depth_weighted_location(
                        item, compatible, kingdom
                    )
                    if not location:
                        break
                    simulated.collect_location(location, item, self.world)
                    simulated_unfilled.remove(location.moon_id)
                    chosen.append((item, location))

                if len(chosen) != bundle_size:
                    continue
                after = len(self.reachable_locations(simulated, simulated_unfilled, entrance_lookup))
                location_gain = after - before
                topology_gain = len(simulated.accessible_stages) - before_stages
                story_gain = simulated.story_counts.get(kingdom, 0) > before_story
                if location_gain <= 0 and topology_gain <= 0 and not story_gain:
                    continue
                # How much this opens, not merely whether it opens anything -
                # the entrance side has to be weighed against it on this scale.
                gain = max(location_gain, 0)
                if topology_gain > 0:
                    gain += 1
                if story_gain:
                    gain += 1
                self._last_unlock_gain = gain

                if evaluate_only:
                    # Hand the bundle back unplaced so the caller can decide
                    # whether a door beats it.
                    return [(item.moon_id, location.moon_id) for item, location in chosen]

                steps: list[PathStep] = []
                for item, location in chosen:
                    if frontier is not None:
                        self.update_frontier_spheres(
                            state, unfilled, entrance_lookup, frontier
                        )
                    placement_sphere = self.location_spheres.get(
                        location.moon_id,
                        int(frontier[0]) if frontier is not None else sphere,
                    )
                    steps.append(
                        self.place_and_collect(
                            state,
                            item,
                            location,
                            unfilled,
                            unplaced,
                            placements,
                            entrance_lookup,
                            placement_sphere,
                            "unlock" if bundle_size == 1 else "unlock bundle",
                        )
                    )
                return steps

        return None

    def place_and_collect(
        self,
        state: LogicState,
        item: Moon,
        location: Moon,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
        sphere: int,
        reason: str,
    ) -> PathStep:
        placements.append(Placement(location.moon_id, item.moon_id))
        unfilled.remove(location.moon_id)
        unplaced.remove(item.moon_id)
        unlocked = state.collect_location(location, item, self.world)
        self.expand_stage_access(state, entrance_lookup, self.reachable_nodes(state))
        unlocked.extend(state.refresh_reachable_events(self.world, self.reachable_nodes(state)))
        return PathStep(location.moon_id, item.moon_id, reason, sphere, unlocked)

    def is_kingdom_requirement_met(self, state: LogicState, kingdom: str) -> bool:
        # Total Moons: a chain tier is done once the globe opening the next tier
        # is in hand (MoonRando::isKingdomRequirementMet).
        if self.settings.total_moons:
            if kingdom not in state.accessible_kingdoms:
                return False
            following = self.total_moons_next_kingdom(kingdom)
            return following is None or self.is_kingdom_globe_collected(state, following)
        if (
            kingdom not in state.accessible_kingdoms
            or state.moon_counts.get(kingdom, 0)
            < self.settings.moon_requirements.get(kingdom, 0)
        ):
            return False
        return (
            not self.requires_route_story_completion(kingdom)
            or state.story_counts.get(kingdom, 0)
            >= self.world.story_totals.get(kingdom, 0)
        )

    def is_tier_complete(self, state: LogicState, tier_index: int) -> bool:
        if tier_index < 0 or tier_index >= len(self.settings.kingdom_tiers):
            return False
        return all(self.is_kingdom_requirement_met(state, kingdom) for kingdom in self.settings.kingdom_tiers[tier_index])

    def is_route_prefix_complete(self, state: LogicState, tier_index: int) -> bool:
        """Is every tier from 0 through tier_index done?

        The route is a chain, so this — not is_tier_complete on the single
        preceding tier — is what gates opening the tier after it. Checking one
        link lets an Entrance Rando door bridge into the middle of the route:
        a kingdom reached early through a loading zone accumulates its moons
        normally (which is legitimate), and its full counter would then open the
        NEXT tier even though an earlier one, including the starting kingdom, is
        still short. The game cannot do that — KingdomProgress advances strictly
        by route index and tryCompleteFrontier only ever completes the kingdom
        the player is standing in once it is the current frontier.
        """
        return all(
            self.is_tier_complete(state, index) for index in range(tier_index + 1)
        )

    def merge_state_progress(self, destination: LogicState, source: LogicState) -> None:
        destination.accessible_kingdoms.update(source.accessible_kingdoms)
        destination.accessible_stages.update(source.accessible_stages)
        destination.accessible_nodes.update(source.accessible_nodes)
        destination.accessible_sub_entries.update(source.accessible_sub_entries)
        destination.tokens.update(source.tokens)

        for kingdom, scenario in source.kingdom_scenarios.items():
            if scenario > destination.kingdom_scenarios.get(kingdom, 0):
                destination.kingdom_scenarios[kingdom] = scenario
        for kingdom, story_count in source.story_counts.items():
            if story_count > destination.story_counts.get(kingdom, 0):
                destination.story_counts[kingdom] = story_count

        destination.collected_locations.update(source.collected_locations)
        for item_id in source.collected_items - destination.collected_items:
            item = self.world.moons.get(item_id)
            destination.collected_items.add(item_id)
            if item:
                credited_kingdom = item.credit_kingdom
                destination.moon_counts[credited_kingdom] = (
                    destination.moon_counts.get(credited_kingdom, 0)
                    + item.moon_value
                )

    def advance_kingdom_order(self, state: LogicState) -> None:
        # Total Moons: only the starting kingdom opens by route; every other one
        # opens from its globe inside LogicState.collect, and Mushroom (opened by
        # a completed ordinary route) stays shut.
        if self.settings.total_moons:
            order = self.settings.kingdom_order
            if order and order[0] not in state.accessible_kingdoms:
                self.unlock_kingdom(state, order[0])
            return
        changed = True
        while changed:
            changed = False
            for tier_index, tier in enumerate(self.settings.kingdom_tiers):
                if not tier:
                    continue

                # "changed" only when the kingdom really opened: without
                # Odyssey Travel unlock_kingdom parks it instead, and counting
                # that as a change would spin this loop forever (MoonRando's
                # advanceKingdomOrder uses unlockKingdom's return the same way).
                if tier_index == 0:
                    if len(tier) == 1 and tier[0] not in state.accessible_kingdoms:
                        self.unlock_kingdom(state, tier[0])
                        changed |= tier[0] in state.accessible_kingdoms
                    continue

                if not self.is_route_prefix_complete(state, tier_index - 1):
                    continue

                if len(tier) == 1:
                    if tier[0] not in state.accessible_kingdoms:
                        self.unlock_kingdom(state, tier[0])
                        changed |= tier[0] in state.accessible_kingdoms
                    continue

                if len(tier) != 2:
                    continue

                first, second = tier
                if first in state.accessible_kingdoms and self.is_kingdom_requirement_met(state, first) and second not in state.accessible_kingdoms:
                    self.unlock_kingdom(state, second)
                    changed |= second in state.accessible_kingdoms
                if second in state.accessible_kingdoms and self.is_kingdom_requirement_met(state, second) and first not in state.accessible_kingdoms:
                    self.unlock_kingdom(state, first)
                    changed |= first in state.accessible_kingdoms

    def release_pending_odyssey_kingdoms(self, state: LogicState) -> bool:
        """Grant every kingdom parked by unlock_kingdom once Odyssey Travel is held.

        Mirrors MoonRando::releasePendingOdysseyKingdoms, which the reachability
        fixed point runs; here expand_stage_access runs it on every pass.
        """
        pending = getattr(state, "odyssey_pending", None)
        if not pending or not has_odyssey_travel(self.settings, state.tokens, self.world):
            return False
        before = set(state.accessible_stages)
        kingdoms = sorted(pending)
        pending.clear()
        for kingdom in kingdoms:
            self.unlock_kingdom(state, kingdom)
        return before != state.accessible_stages

    def unlock_kingdom(self, state: LogicState, kingdom: str) -> None:
        # Odyssey Travel: every kingdom but the starting one is flown to, which
        # the globe refuses until the token is held. Park it rather than drop
        # it, exactly like MoonRando::unlockKingdom.
        if (
            not has_odyssey_travel(self.settings, state.tokens, self.world)
            and kingdom != odyssey_home_kingdom(self.settings)
        ):
            if not hasattr(state, "odyssey_pending"):
                state.odyssey_pending = set()
            state.odyssey_pending.add(kingdom)
        else:
            state.grant_kingdom_access(kingdom, self.world)
            stage = MAIN_STAGE_BY_KINGDOM.get(kingdom)
            if stage:
                self.add_accessible_stage(state, stage)

    def add_accessible_stage(self, state: LogicState, stage: str) -> None:
        state.accessible_stages.add(stage)
        room = self.world.rooms.get(stage)
        if room:
            state.grant_kingdom_access(room.kingdom, self.world)
            main_stage = MAIN_STAGE_BY_KINGDOM.get(room.kingdom)
            if main_stage:
                state.accessible_stages.add(main_stage)

    def add_accessible_node(self, state: LogicState, node_id: str) -> None:
        node = self.world.nodes.get(node_id)
        if not node:
            return
        state.accessible_nodes.add(node_id)
        self.add_accessible_stage(state, node.stage)

    # ── Randomized Starting Position ────────────────────────────────────────
    # Mirrors seedStartNode / canStartAtNode / applyRandomizedStartPosition in
    # MoonRando.cpp. See logic/start_position.py for candidate enumeration.

    def place_player_at_node(self, state: LogicState, node_id: str) -> None:
        """Mark a node and its stage accessible, and nothing more.

        Deliberately NOT add_accessible_node: that routes through
        add_accessible_stage, which also hands over the stage's kingdom and that
        kingdom's main overworld. Every ordinary caller has already walked in
        from somewhere, so the promotion is harmless there - but standing inside
        a sub-area is not the same as being able to reach the kingdom it happens
        to live in, and granting that to a randomized start would over-estimate
        reachability and let the fill build unbeatable seeds. Matches
        MoonRando::addAccessibleStageWithTrace, which only marks a kingdom
        accessible when the stage IS that kingdom's main stage.
        """
        node = self.world.nodes.get(node_id)
        if not node:
            return

        state.accessible_nodes.add(node_id)
        if node.stage:
            state.accessible_stages.add(node.stage)
            if node.stage in MAIN_STAGE_BY_KINGDOM.values():
                room = self.world.rooms.get(node.stage)
                if room:
                    state.grant_kingdom_access(room.kingdom, self.world)

    def seed_start_node(self, state: LogicState, node_id: str) -> None:
        """Put the player at ``node_id``: the node itself, plus - when it sits
        inside a sub-area - that sub-area's doors as available ways out.

        ``accessible_sub_entries`` normally records which side of a sub-area you
        entered from, which is what lets a chain leave through the *other* door.
        A player who simply starts in the room has both of its doors physically
        available to him however he got there, so record both. Route
        requirements still decide whether he can walk to either one.
        """
        node = self.world.nodes.get(node_id)
        if not node:
            return

        self.place_player_at_node(state, node_id)
        for link in self.world.entrances:
            if link.sub_stage == node.stage:
                state.accessible_sub_entries.add((link.link_index, "near"))
                state.accessible_sub_entries.add((link.link_index, "far"))

    def opening_walk_state(
        self,
        node_id: str,
        entrance_lookup: dict[int, EntrancePlacement],
        base_state: LogicState | None = None,
    ) -> tuple[LogicState, set[str]]:
        """The state reachable from ``node_id`` with nothing but the starting
        equipment, plus its reachable-node set."""
        opening = base_state.copy() if base_state is not None else LogicState(self.settings, self.world)
        # MUST wipe physical position first. The LogicState constructor grants
        # settings.starting_kingdoms, whose main stage is exactly the stage
        # can_start_at_node asks about - so without this the answer is "yes"
        # before the start node is even seeded and every candidate passes.
        # Tokens, scenarios and collected state stay: those are what he owns,
        # not where he is standing. Mirrors MoonRando::canStartAtNode.
        opening.accessible_kingdoms = set()
        opening.accessible_stages = set()
        opening.accessible_nodes = set()
        opening.accessible_sub_entries = set()
        self.seed_start_node(opening, node_id)

        while True:
            before = set(opening.accessible_stages)
            self.expand_stage_access(opening, entrance_lookup, self.reachable_nodes(opening))
            reachable_nodes = self.expand_cross_stage_route_access(opening)
            event_unlocks = opening.refresh_reachable_events(self.world, reachable_nodes)
            if before == opening.accessible_stages and not event_unlocks:
                break
        return opening, reachable_nodes

    def can_start_at_node(
        self, node_id: str, entrance_lookup: dict[int, EntrancePlacement], required_stage: str
    ) -> bool:
        # Entrances the fallback table hands to the Odyssey (lava pits, an
        # infinite fall, ...) are not standable starts. See
        # start_node_safe_from_odyssey_fallback.
        base = LogicState(self.settings, self.world)
        if not self.start_node_safe_from_odyssey_fallback(node_id, base):
            return False

        # This proof normally runs before the fill has wired a single door, so
        # without the vanilla stand-in it would see a world with no loading
        # zones and reject nearly every candidate. The chosen start is
        # re-checked against the real wiring in revalidate_start_node.
        build = self.entrance_build
        assume = build is not None and build.active
        if assume:
            build.assume_vanilla_for_unwired = True
        try:
            opening, _ = self.opening_walk_state(node_id, entrance_lookup, base)
        finally:
            if assume:
                build.assume_vanilla_for_unwired = False
        return required_stage in opening.accessible_stages

    def start_node_safe_from_odyssey_fallback(
        self, node_id: str, opening: LogicState | None = None
    ) -> bool:
        """Whether a start node can be stood on in every scenario its kingdom can
        be in from the opening onward.

        Most entrances absent in a scenario are still fine to stand on (their
        EntranceFallbacks row places Mario at the entrance, or there is no row).
        The few authored ``Mode_Odyssey`` are lethal there - Luncheon's lava-lift
        pipes, Metro's infinite fall, Bowser's jizo statues - and the opening
        spawn / Return to Start never take that Odyssey detour. Checked over
        every reachable scenario, not just the opening, because the start node
        is seeded as permanently reachable. Mirrors
        MoonRando::isStartNodeSafeFromOdysseyFallback.
        """
        node = self.world.nodes.get(node_id)
        if not node:
            return False
        anchors = getattr(self, "_start_anchor_cache", None)
        if anchors is None:
            anchors = load_node_anchors()
            self._start_anchor_cache = anchors
        anchor = anchors.get(node_id)
        if not anchor or not anchor.change_stage_id:
            return True
        room = self.world.rooms.get(node.stage)
        if not room:
            return True
        state = opening if opening is not None else LogicState(self.settings, self.world)
        start = state.kingdom_scenarios.get(
            room.kingdom, SCENARIO_START_BY_KINGDOM.get(room.kingdom, 1)
        )
        for scenario in range(max(start, 1), 16):
            if is_scenario_blocked(room.kingdom, scenario):
                continue
            fallback = find_home_fallback(node.stage, anchor.change_stage_id, scenario)
            if fallback and fallback.mode == "Mode_Odyssey":
                return False
        return True

    def revalidate_start_node(self) -> bool:
        """Does the chosen start still work against the FINAL wiring?

        Wiring is not monotone against the vanilla stand-in - a door that led
        home before may lead elsewhere now - so this genuinely has to be re-run
        once the build is finalized. Mirrors MoonRando::revalidateStartNode.
        """
        if not self.start_node or self.entrance_build is None:
            return True
        start_kingdom = (
            self.settings.kingdom_order[0] if self.settings.kingdom_order else "Cap Kingdom"
        )
        main_stage = MAIN_STAGE_BY_KINGDOM.get(start_kingdom)
        if not main_stage:
            return True
        return self.can_start_at_node(self.start_node, {}, main_stage)

    def stages_linked_from_kingdom(
        self, kingdom: str, entrance_lookup: dict[int, EntrancePlacement]
    ) -> set[str]:
        """Stages reachable FROM ``kingdom``'s overworld with only the starting
        equipment - the sub-area chains that actually hang off that kingdom's own
        doors under this seed's shuffle.

        This is the forward direction, and it is what bounds the Max start pool.
        It is not the same as "a path back to the kingdom exists": with entrances
        shuffled the two can pick out completely different sets of sub-areas.
        Mirrors MoonRando::computeStagesLinkedFromKingdom.
        """
        state = LogicState(self.settings, self.world)
        # Only this kingdom's overworld: the constructor may unlock others
        # (Cascade, or every kingdom under all_kingdoms_start_unlocked), and their
        # chains are not "linked from" the starting overworld.
        state.accessible_kingdoms = set()
        state.accessible_stages = set()
        state.accessible_nodes = set()
        state.accessible_sub_entries = set()
        self.unlock_kingdom(state, kingdom)

        while True:
            before = set(state.accessible_stages)
            self.expand_stage_access(state, entrance_lookup, self.reachable_nodes(state))
            reachable_nodes = self.expand_cross_stage_route_access(state)
            event_unlocks = state.refresh_reachable_events(self.world, reachable_nodes)
            if before == state.accessible_stages and not event_unlocks:
                break
        return set(state.accessible_stages)

    def choose_start_position(
        self, entrance_lookup: dict[int, EntrancePlacement]
    ) -> str | None:
        """Pick the start node for this seed, or None for a vanilla start."""
        self.start_node = None
        mode = normalize_start_position_mode(self.settings.start_position_mode)
        # "odyssey" starts inside the ship, which is not a logic node and whose
        # only exit is the vanilla drop-off point - nothing for the logic to seed.
        if mode in NODELESS_START_POSITION_MODES:
            return None

        start_kingdom = (
            self.settings.kingdom_order[0]
            if self.settings.kingdom_order
            else "Cap Kingdom"
        )
        main_stage = MAIN_STAGE_BY_KINGDOM.get(start_kingdom)
        if not main_stage:
            return None

        anchors = load_node_anchors()
        linked_stages = (
            self.stages_linked_from_kingdom(start_kingdom, entrance_lookup)
            if mode == "max"
            else set()
        )
        candidates = collect_start_position_candidates(
            self.world,
            anchors,
            mode,
            main_stage,
            set(MAIN_STAGE_BY_KINGDOM.values()),
            linked_stages,
        )
        if not candidates:
            self.warnings.append(
                f"Randomized Starting Position found no candidate nodes in {start_kingdom}."
            )
            return None

        ordered = shuffled_start_position_candidates(
            candidates, self.settings.seed, self.settings.start_position_attempt, Rng
        )
        # Accept the first candidate that proves its way back out. Each probe is a
        # full fixed point, so cap the work the way the runtime does rather than
        # walking a pool of 1300 on a hopeless configuration.
        for node_id in ordered[:START_POSITION_MAX_PROBES]:
            if node_id is None:
                return None  # the Odyssey drop-off won the roll
            if self.can_start_at_node(node_id, entrance_lookup, main_stage):
                self.start_node = node_id
                return node_id

        self.warnings.append(
            f"Randomized Starting Position: no candidate could reach the {start_kingdom} "
            f"overworld; using the vanilla start."
        )
        return None

    def apply_start_position(
        self, state: LogicState, entrance_lookup: dict[int, EntrancePlacement]
    ) -> None:
        """Seed the start node into a freshly built ``state``.

        The start node is permanently reachable: the map's Return to Start warp
        can always put the player back on it, exactly like a checkpoint flag.
        (This replaced an earlier "temporary opening access" model - without a
        way back, standing somewhere at t=0 would not have let the player return
        with items collected elsewhere.)
        """
        del entrance_lookup  # kept for symmetry with the rest of the fill API
        if self.start_node:
            self.seed_start_node(state, self.start_node)

    def expand_stage_access(
        self,
        state: LogicState,
        entrance_lookup: dict[int, EntrancePlacement],
        reachable_nodes: set[str] | None = None,
    ) -> None:
        changed = True
        by_index = {link.link_index: link for link in self.world.entrances}
        if reachable_nodes is None:
            reachable_nodes = self.reachable_nodes(state)
        while changed:
            changed = self.release_pending_odyssey_kingdoms(state)
            build = self.entrance_build
            for entrance in self.world.entrances:
                if entrance.status == "excluded":
                    continue

                for source_side in self.reachable_home_entrance_sides(entrance, state, reachable_nodes):
                    if build is not None:
                        # Door graph: each overworld side follows its OWN
                        # connection, and an unwired door leads nowhere. That is
                        # the whole point of the incremental build - the fill has
                        # to decide a door before it opens anything.
                        slot = (
                            entrance_rando_module.DoorSlot.HOME_OUT
                            if source_side == "home_out"
                            else entrance_rando_module.DoorSlot.HOME_IN
                        )
                        door = entrance_rando_module.make_door(entrance.link_index, slot)
                        changed |= self.entrance_conn_arrival(
                            state, self.door_conn(entrance, door)
                        )
                        continue

                    mapped = entrance_lookup.get(entrance.link_index)
                    if not mapped:
                        continue
                    destination = by_index.get(mapped.destination_index)
                    if not destination:
                        continue
                    changed |= self.add_entrance_destination(
                        state,
                        source=entrance,
                        destination=destination,
                        from_far_side=source_side == "home_out",
                        is_home_warp=mapped.is_home_warp,
                    )

            if self.settings.entrance_rando:
                for source in self.world.entrances:
                    if source.status == "excluded":
                        continue

                    if build is not None:
                        # Once the player is standing inside a sub-area, EVERY
                        # door in it that they can walk to is usable - not just
                        # the one the builder happened to call the forward exit.
                        # Each follows its own connection, so a one-way room
                        # still keeps its authored direction: the side the
                        # player cannot reach is simply never usable.
                        for slot in (
                            entrance_rando_module.DoorSlot.SUB_NEAR,
                            entrance_rando_module.DoorSlot.SUB_FAR,
                        ):
                            door = entrance_rando_module.make_door(source.link_index, slot)
                            if is_ice_cave_fixed_return_alias(source):
                                # The coupled return half of the Ice Cave
                                # ceiling drop, not a two-way room: the shared
                                # landing spawn is no door at all, and the
                                # entrance pipe follows the shuffled row's near
                                # door (collapseIceCaveEntrancePipeAlias) - it
                                # never surfaces at the alias's own home side.
                                if slot is not entrance_rando_module.DoorSlot.SUB_FAR:
                                    continue
                                if not self.door_currently_usable(door, state, reachable_nodes):
                                    continue
                                primary = self.ice_cave_primary_index()
                                if primary is None:
                                    continue
                                coupled = self.door_conn(
                                    self.world.entrances[primary],
                                    entrance_rando_module.make_door(
                                        primary, entrance_rando_module.DoorSlot.SUB_NEAR
                                    ),
                                )
                                changed |= self.entrance_conn_arrival(state, coupled)
                                continue
                            if not self.door_currently_usable(door, state, reachable_nodes):
                                continue
                            changed |= self.entrance_conn_arrival(
                                state, self.door_conn(source, door)
                            )
                        continue

                    exit_side = self.subarea_forward_exit_side(source, state, reachable_nodes)
                    if exit_side is None:
                        continue

                    mapped = entrance_lookup.get(source.link_index)
                    if not mapped:
                        continue
                    destination = by_index.get(mapped.destination_index)
                    if not destination:
                        continue
                    changed |= self.add_entrance_destination(
                        state,
                        source=source,
                        destination=destination,
                        from_far_side=False,
                        is_home_warp=mapped.is_home_warp,
                    )

            # Fixed (vanilla / non-shuffled) doors are physically two-way: once the
            # inside of a subarea is reachable, the player can walk back out to the
            # door's own home-side nodes. The editor records this as the "Entrance/
            # return" pair (home_in + home_out), but the engine previously only ever
            # propagated home->sub. Without this, a home-side node reachable only by
            # emerging from a subarea (e.g. the inverted-pyramid top, SandWorld's
            # new_place_2) was unreachable. Shuffled 'active' doors route their exit
            # through the entrance-rando block above, so they are skipped here.
            if reachable_nodes is not None:
                for link in self.world.entrances:
                    if link.status == "excluded":
                        continue
                    if self.settings.entrance_rando and (
                        link.status == "active"
                        # A story route Shuffle Story Loading Zones freed routes
                        # its exit through the entrance-rando block above too.
                        or self.is_shuffled_story_link(link)
                    ):
                        continue
                    if self.settings.entrance_rando and is_ice_cave_fixed_return_alias(link):
                        # This row describes the entrance pipe's coupled return
                        # half. It must not independently expose a second
                        # home-side destination in randomized logic.
                        continue
                    before_nodes = set(state.accessible_nodes)
                    # Preserve the physical side pairing for linear fixed rooms:
                    # near returns to home-in and far returns to home-out. Crediting
                    # both home nodes from either sub node bypasses the room's
                    # authored traversal requirement (notably Top-Hat Tower).
                    paired_returns = (
                        (link.sub_near_node_id, link.home_in_node_id),
                        (link.sub_far_node_id, link.home_out_node_id),
                    )
                    for sub_node, home_node in paired_returns:
                        if (
                            sub_node
                            and sub_node in reachable_nodes
                            and home_node
                            and home_node in self.world.nodes
                        ):
                            self.add_accessible_node(state, home_node)
                    changed |= before_nodes != state.accessible_nodes

            # Paintings bonus ability: every painting stays shut without it.
            if reachable_nodes is not None and has_painting_travel(self.settings, state.tokens, self.world):
                for painting in self.world.painting_links:
                    if painting.status == "excluded":
                        continue
                    # Both ends have to be built: walking out of a painting that
                    # exists into one that does not is not a route either.
                    if not self.is_painting_node_built(painting.source_node_id):
                        continue
                    if not self.is_painting_node_built(painting.destination_node_id):
                        continue
                    if self.can_use_painting_node(painting.source_node_id, state, reachable_nodes):
                        before_stages = set(state.accessible_stages)
                        before_nodes = set(state.accessible_nodes)
                        if painting.destination_node_id in self.world.nodes:
                            self.add_accessible_node(state, painting.destination_node_id)
                        else:
                            dest_stage = painting.destination_node_id.split("::")[0] if "::" in painting.destination_node_id else painting.destination_node_id
                            if dest_stage:
                                self.add_accessible_stage(state, dest_stage)
                        changed |= before_stages != state.accessible_stages or before_nodes != state.accessible_nodes
                    if painting.bidirectional and self.can_use_painting_node(painting.destination_node_id, state, reachable_nodes):
                        before_stages = set(state.accessible_stages)
                        before_nodes = set(state.accessible_nodes)
                        if painting.source_node_id in self.world.nodes:
                            self.add_accessible_node(state, painting.source_node_id)
                        else:
                            src_stage = painting.source_node_id.split("::")[0] if "::" in painting.source_node_id else painting.source_node_id
                            if src_stage:
                                self.add_accessible_stage(state, src_stage)
                        changed |= before_stages != state.accessible_stages or before_nodes != state.accessible_nodes

            # A kingdom whose painting the seed did not draw can lose the only
            # way into the checkpoint that painting arrived at. The runtime hands
            # that checkpoint over once the kingdom reaches World Peace
            # (PaintingRando::tryGrantStrandedArrivalCheckpoint, mirrored in
            # MoonRando::expandWorldPeacePaintingCheckpoints), so an audit
            # without this rule reports those moons unreachable for a narrowed
            # pool when the runtime does not.
            if reachable_nodes is not None:
                for kingdom, node_id in self.painting_arrival_checkpoints().items():
                    if node_id in reachable_nodes:
                        continue
                    if kingdom in self.selected_painting_kingdoms():
                        continue
                    peace = f"WorldPeace_{self.world.develop_name(kingdom)}"
                    if peace not in state.tokens:
                        continue
                    before_nodes = set(state.accessible_nodes)
                    self.add_accessible_node(state, node_id)
                    changed |= before_nodes != state.accessible_nodes

            if changed and reachable_nodes is not None:
                reachable_nodes = self.reachable_nodes(state)

    def add_entrance_destination(
        self,
        state: LogicState,
        source: EntranceLink,
        destination: EntranceLink,
        from_far_side: bool,
        is_home_warp: bool,
        home_side: str | None = None,
    ) -> bool:
        """Mark where a door lands the player.

        home_side pins WHICH overworld surface a home arrival uses ("home_in" or
        "home_out"). The door graph knows exactly which one - a connection kind
        names a side - so it always passes this; the older callers leave it None
        and keep the historical "prefer the out side" behaviour.
        """
        before_stages = set(state.accessible_stages)
        before_nodes = set(state.accessible_nodes)
        before_entries = set(state.accessible_sub_entries)

        if is_home_warp:
            if home_side is not None:
                use_out_side = home_side == "home_out"
            else:
                use_out_side = bool(destination.home_out_node_id)
            arrival_node = destination.home_out_node_id if use_out_side else destination.home_in_node_id
            stranded = self.is_swim_stranded_arrival(arrival_node, state)

            # Landing in water with no way to swim out of it. Only a kingdom's
            # main overworld has the Odyssey parked in it to be bubbled back to
            # (MovementAbilityLock's Retreat_OdysseyHere); anywhere else the arrival
            # proves nothing at all.
            if stranded and not self.is_kingdom_main_stage(destination.home_stage):
                return False

            if (
                not stranded
                and arrival_node
                and self.is_node_active(arrival_node, state)
                and (
                    self.entrance_node_usable_in_scenario(arrival_node, state)
                    or self.home_arrival_places_player_at_entrance(destination, use_out_side, state)
                )
            ):
                self.add_accessible_node(state, arrival_node)
            else:
                # Either the entrance is missing this scenario, or the arrival
                # dropped the player in water they cannot swim in. Both hand
                # them to the Odyssey, so only the stage's default start is
                # proven - not the entrance's own node.
                self.add_accessible_stage(state, destination.home_stage)

            return before_stages != state.accessible_stages or before_nodes != state.accessible_nodes

        arrival_node = destination.sub_far_node_id if from_far_side else destination.sub_near_node_id
        # A sub-area has no Odyssey to be bubbled to, so the player is held in
        # the recovery bubble until they warp out of the stage from the map. The
        # arrival proves nothing: not the node, not the stage, and not the entry
        # side below, which is what would let the sub-area's other door continue
        # the chain.
        if self.is_swim_stranded_arrival(arrival_node, state):
            return False
        if arrival_node:
            if not self.is_node_active(arrival_node, state):
                return before_stages != state.accessible_stages or before_nodes != state.accessible_nodes
            self.add_accessible_node(state, arrival_node)
            if arrival_node not in state.accessible_nodes:
                return before_stages != state.accessible_stages or before_nodes != state.accessible_nodes
        elif destination.sub_stage:
            self.add_accessible_stage(state, destination.sub_stage)

        entry_side = "far" if from_far_side else "near"
        state.accessible_sub_entries.add((destination.link_index, entry_side))

        return (
            before_stages != state.accessible_stages
            or before_nodes != state.accessible_nodes
            or before_entries != state.accessible_sub_entries
        )

    def can_use_entrance(self, entrance: EntranceLink, state: LogicState, reachable_nodes: set[str]) -> bool:
        return bool(self.reachable_home_entrance_sides(entrance, state, reachable_nodes))

    def deep_woods_primary_index(self) -> int:
        """Cached mirror of EntranceDB::findDeepWoodsPrimaryLink."""
        primary = getattr(self, "_deep_woods_primary", None)
        if primary is None:
            primary = find_deep_woods_primary(self.world.entrances)
            self._deep_woods_primary = primary
        return primary

    def ice_cave_primary_index(self) -> int | None:
        """Cached mirror of EntranceDB::findIceCavePrimaryLink."""
        cached = getattr(self, "_ice_cave_primary", None)
        if cached is None:
            cached = next(
                (
                    link.link_index
                    for link in self.world.entrances
                    if is_ice_cave_primary_link(link)
                ),
                -1,
            )
            self._ice_cave_primary = cached
        return None if cached < 0 else cached

    def is_shuffled_story_link(self, entrance: EntranceLink) -> bool:
        """A vanilla-pinned story route that Shuffle Story Loading Zones frees.

        Mirrors EntranceRando::isShuffledStoryLink. Nothing is shuffled while
        Loading Zones is Off, so the setting says nothing there.
        """
        return (
            entrance.story_shufflable
            and self.settings.shuffle_story_entrances
            and self.settings.entrance_mode != "off"
        )

    def is_entrance_randomizable(self, entrance: EntranceLink) -> bool:
        """Mirror of EntranceRando::isRandomizableLink.

        The generic validity checks below are NOT the whole rule. The runtime
        also holds several links out of the general pool because it wires them
        itself, and a host pool that includes them shuffles doors the runtime
        never shuffles - so every exclusion there has to exist here too.
        """
        if entrance.status != "active" and not self.is_shuffled_story_link(entrance):
            return False

        # The Darker Side link is reserved: the runtime hangs its own home warp
        # off a root-reachable door instead of pairing it like anything else.
        if is_darker_side_link(entrance):
            return False

        # Shop Locations owns these doors unless it is set to Randomized:
        # Vanilla pins them (isLinkPinnedToVanilla) and Swap permutes them among
        # themselves after the builder finishes (wireShopSwap). Either way they
        # are out of the general pool.
        if self.settings.shop_locations != "randomized" and is_shop_link(entrance):
            return False

        # Deep Woods has two physical ceiling drops but ONE player-facing
        # entrance. The primary row owns the shuffle slot; the secondary is a
        # source alias the runtime collapses onto it after the build.
        if is_deep_woods_area(entrance) and entrance.link_index != self.deep_woods_primary_index():
            return False

        # Toadette Medal mode gates the run on the Peach castle door, so the
        # runtime pins that link to vanilla (isLinkPinnedToVanilla) instead of
        # shuffling it. A host pool that still contains it shuffles a door the
        # runtime never shuffles.
        if self.settings.toadette_medal_mode and is_peach_castle_link(entrance):
            return False

        return self.entrance_has_valid_home_side(entrance) and self.entrance_has_valid_sub_side(entrance)

    def entrance_has_valid_home_side(self, entrance: EntranceLink) -> bool:
        candidates = [entrance.home_in_node_id]
        if (
            entrance.home_entrance_out
            and entrance.home_entrance_out != entrance.home_entrance_in
            and not is_ice_cave_exit_only_home_side(entrance, "home_out")
        ):
            candidates.append(entrance.home_out_node_id)
        return any(self.node_can_exist_in_logic_scenarios(node_id) for node_id in candidates)

    def entrance_has_valid_sub_side(self, entrance: EntranceLink) -> bool:
        candidates = [entrance.sub_near_node_id]
        if entrance.sub_entrance_out and entrance.sub_entrance_out != entrance.sub_entrance_in:
            candidates.append(entrance.sub_far_node_id)
        return any(self.node_can_exist_in_logic_scenarios(node_id) for node_id in candidates)

    def node_can_exist_in_logic_scenarios(self, node_id: str) -> bool:
        if not node_id:
            return True
        node = self.world.nodes.get(node_id)
        if not node or node.status == "excluded":
            return node is None

        scenarios = scenario_mask(node.scenario_indices)
        if not scenarios:
            return True

        room = self.world.rooms.get(node.stage)
        if not room:
            return True

        floor = node_scenario_floor_for_kingdom(node.node_type, room.kingdom, node.scenario_indices)
        if floor is not None:
            max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(room.kingdom)
            return max_scenario is None or floor <= max_scenario

        max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(room.kingdom)
        if max_scenario is None:
            return any(
                not is_scenario_blocked(room.kingdom, scenario)
                for scenario in range(32)
                if scenario_mask_contains(scenarios, scenario)
            )
        return any(
            not is_scenario_blocked(room.kingdom, scenario)
            for scenario in range(max_scenario + 1)
            if scenario_mask_contains(scenarios, scenario)
        )

    # ── Swim-stranded arrival nodes ─────────────────────────────────────────
    # Mirror of MoonRando's isSwimStrandedNode / isSwimStrandedArrival.

    def swim_stranded_nodes(self) -> frozenset[str]:
        """Nodes whose every exit needs Swim - in practice, deep water.

        Derived rather than authored: nothing in the data marks a node
        "underwater", but the routes leaving one already say Swim is the only
        way off it. The test is deliberately generous - an exit counts as free
        whenever ANY of its OR options omits Swim, whatever else that option
        asks for - so a node that is merely Swim-gated among other options does
        not count. A node with no exits at all is not stranded: the graph never
        claimed anything about leaving it, and reading silence as a wall would
        cut off real arrivals.
        """
        cached = getattr(self, "_swim_stranded_nodes", None)
        if cached is not None:
            return cached

        def usable_without_swim(requirement: Requirement) -> bool:
            if requirement.mode != "custom":
                return True
            return any("Swim" not in alt for alt in requirement.alternatives)

        has_exit: set[str] = set()
        has_free_exit: set[str] = set()
        for edge in self.world.edges:
            # An impossible edge is an authored "you cannot go this way", not an
            # exit that happens to be shut. Counting it would strand every node
            # whose only drawn routes are one-way markers back the way they came.
            if edge.requirement.mode == "impossible":
                continue
            free = usable_without_swim(edge.requirement)
            # A one-way edge is an exit for its from-side only; a two-way one
            # leaves from either end.
            ends = [edge.from_node_id]
            if edge.bidirectional:
                ends.append(edge.to_node_id)
            for node_id in ends:
                if not node_id:
                    continue
                has_exit.add(node_id)
                if free:
                    has_free_exit.add(node_id)

        cached = frozenset(has_exit - has_free_exit)
        self._swim_stranded_nodes = cached
        return cached

    def is_kingdom_main_stage(self, stage: str) -> bool:
        """Mirror of MoonRando's shouldSeedStageStart: the kingdom's overworld."""
        room = self.world.rooms.get(stage)
        if not room:
            return False
        return MAIN_STAGE_BY_KINGDOM.get(room.kingdom) == stage

    def is_swim_stranded_arrival(self, node_id: str, state: LogicState) -> bool:
        """Whether landing at this node leaves the player in unswimmable water.

        Only the arrival matters: a stranded node reached on foot was reached
        through one of its own Swim edges, so Swim was already owned.
        """
        if not node_id:
            return False
        if state.has_token("Swim", self.world):
            return False
        return node_id in self.swim_stranded_nodes()

    def entrance_node_usable_in_scenario(self, node_id: str, state: LogicState) -> bool:
        """Whether an entrance's loading-zone object physically exists in the
        kingdom's CURRENT scenario, so it can be *used to leave*.

        This is the only place node scenario data gates traversal. Plain nodes,
        checkpoints, and arriving at a node (spawning in from another subarea)
        are never gated by scenario: you can be standing on a loading zone that
        does not yet exist as an exit, you just can't take it out of the kingdom
        until its scenario arrives. Mirrors node_can_exist_in_logic_scenarios
        (which asks "ever") but resolves against the live kingdom scenario.
        Empty/absent scenario data => always usable."""
        if not node_id:
            return True
        node = self.world.nodes.get(node_id)
        if not node or node.status == "excluded":
            return True
        scenarios = scenario_mask(node.scenario_indices)
        if not scenarios:
            return True
        room = self.world.rooms.get(node.stage)
        if not room:
            return True
        current = state.kingdom_scenarios.get(
            room.kingdom,
            SCENARIO_START_BY_KINGDOM.get(room.kingdom, 1),
        )
        floor = node_scenario_floor_for_kingdom(node.node_type, room.kingdom, node.scenario_indices)
        if floor is not None:
            return current >= floor
        return scenario_mask_contains(scenarios, current)

    def home_arrival_places_player_at_entrance(
        self,
        destination: EntranceLink,
        use_out_side: bool,
        state: LogicState,
    ) -> bool:
        """Whether ARRIVING at a home-side entrance that is absent in the target
        kingdom's current scenario still leaves Mario standing on it.

        EntranceFallbacks.h authors this per entrance and per scenario: an
        explicit vanilla override, forced coordinates, or a generated fake
        pipe/moon pipe all place him at the loading zone, so its node is
        reached. Only Mode_Odyssey - and an unauthored entrance, which the
        runtime resolves the same way - actually costs him the node.

        This is strictly about arriving. Using a loading zone to *leave* stays
        gated by entrance_node_usable_in_scenario alone: a pipe generated for
        arrivals is not an exit back out. Mirrors MoonRando.cpp's
        homeArrivalPlacesPlayerAtEntrance.
        """
        room = self.world.rooms.get(destination.home_stage)
        if not room:
            return False
        scenario = state.kingdom_scenarios.get(
            room.kingdom,
            SCENARIO_START_BY_KINGDOM.get(room.kingdom, 1),
        )
        change_id = (
            destination.home_entrance_out if use_out_side else destination.home_entrance_in
        )
        return arrival_places_player_at_entrance(
            destination.home_stage, change_id, scenario
        )

    def subarea_key_db(self) -> "subarea_keys.SubareaKeyDB":
        db = getattr(self, "_subarea_key_db", None)
        if db is None:
            # A story route Shuffle Story Loading Zones frees takes its kingdom's
            # key (mirrors SubareaKeyDB::isGatedLink), so the set belongs to the DB.
            shuffled = frozenset(
                link.link_index for link in self.world.entrances if self.is_shuffled_story_link(link)
            )
            db = subarea_keys.SubareaKeyDB(shuffled_story_links=shuffled)
            self._subarea_key_db = db
        return db

    def can_enter_subarea_link(self, state: LogicState, entrance: EntranceLink) -> bool:
        """Mirror of MoonRando::canEnterSubareaLink.

        Keys on the link's HOME side - the door the player physically touches -
        so entrance rando never changes which key a door asks for. Only entering
        is gated; emerging stays free, or a player dropped inside a sub-area by
        the shuffle would be stranded there.
        """
        mode = self.settings.subarea_unlock_mode
        if mode == subarea_keys.MODE_UNLOCKED:
            return True
        slot = self.subarea_key_db().slot_for_link(mode, entrance.link_index)
        if slot < 0:
            return True
        carrier = self.settings.subarea_key_items.get(slot)
        if carrier is None:
            return True
        return carrier in state.collected_items

    def reachable_home_entrance_sides(
        self,
        entrance: EntranceLink,
        state: LogicState,
        reachable_nodes: set[str] | None,
    ) -> list[str]:
        if is_ice_cave_fixed_return_alias(entrance):
            return []
        if entrance.home_stage not in state.accessible_stages:
            return []
        if not self.can_enter_subarea_link(state, entrance):
            return []

        candidates = [("home_in", entrance.home_in_node_id)]
        if (
            entrance.home_entrance_out
            and entrance.home_entrance_out != entrance.home_entrance_in
            and not is_ice_cave_exit_only_home_side(entrance, "home_out")
        ):
            candidates.append(("home_out", entrance.home_out_node_id))

        if not self.world.stage_has_routes.get(entrance.home_stage, False):
            return [
                side
                for side, node_id in candidates
                if (not node_id or self.is_node_active(node_id, state))
                and self.entrance_node_usable_in_scenario(node_id, state)
            ]

        if reachable_nodes is None:
            return []
        if not any(node_id for _, node_id in candidates):
            return ["home_in"]
        return [
            side
            for side, node_id in candidates
            if node_id
            and node_id in reachable_nodes
            and self.entrance_node_usable_in_scenario(node_id, state)
        ]

    def can_use_subarea_forward_exit(
        self,
        entrance: EntranceLink,
        state: LogicState,
        reachable_nodes: set[str] | None,
    ) -> bool:
        if is_ice_cave_fixed_return_alias(entrance):
            return False
        if not entrance_has_far_door(entrance):
            return False
        if entrance.sub_stage not in state.accessible_stages:
            return False

        exit_nodes = [entrance.sub_far_node_id]
        if (entrance.link_index, "far") in state.accessible_sub_entries:
            exit_nodes.append(entrance.sub_near_node_id)

        if not self.world.stage_has_routes.get(entrance.sub_stage, False):
            return any(
                (not node_id or self.is_node_active(node_id, state))
                and self.entrance_node_usable_in_scenario(node_id, state)
                for node_id in exit_nodes
            )

        return bool(
            reachable_nodes is not None
            and any(
                node_id
                and node_id in reachable_nodes
                and self.entrance_node_usable_in_scenario(node_id, state)
                for node_id in exit_nodes
            )
        )

    def door_conn(self, entrance: EntranceLink, door: int):
        """Where this door leads, honouring what the shuffle actually owns.

        A link the shuffle never touches (status "vanilla", or excluded by a
        game mode) keeps its own two sides wired to each other - it is a normal
        two-way room, just not a shuffled one. Only a randomizable door can be
        "not decided yet".
        """
        build = self.entrance_build
        if build is None:
            return entrance_rando_module.Conn()
        # A link the shuffle never touches - and every link when Entrance Rando
        # is off - keeps its own two sides wired to each other.
        if self.settings.entrance_mode == "off" or not self.is_entrance_randomizable(entrance):
            return build.vanilla_conn(door)
        return build.conn_for(door)

    def door_kingdom(self, door: int) -> str | None:
        """Which kingdom a door physically sits in."""
        link = self.world.entrances[entrance_rando_module.door_link(door)]
        if entrance_rando_module.door_is_home_side(door):
            return link.kingdom
        node = self.world.nodes.get(link.sub_near_node_id)
        return node.kingdom if node else link.kingdom

    def door_currently_usable(
        self, door: int, state: LogicState, reachable_nodes: set[str] | None
    ) -> bool:
        """Could the player walk through this door right now?

        Applies exactly the gates expand_stage_access applies, so a door the
        fill treats as an available source is one the reachability proof would
        also let it use. Mirrors MoonRando::isDoorCurrentlyUsable.
        """
        link = self.world.entrances[entrance_rando_module.door_link(door)]
        slot = entrance_rando_module.door_slot(door)
        if slot is entrance_rando_module.DoorSlot.HOME_IN:
            return "home_in" in self.reachable_home_entrance_sides(link, state, reachable_nodes)
        if slot is entrance_rando_module.DoorSlot.HOME_OUT:
            return "home_out" in self.reachable_home_entrance_sides(link, state, reachable_nodes)
        # Leaving through a sub-side door is scenario-gated by that door, the
        # same rule the overworld sides get.
        node_id = (
            link.sub_far_node_id
            if slot is entrance_rando_module.DoorSlot.SUB_FAR
            else link.sub_near_node_id
        )
        if not node_id:
            return False
        if not self.entrance_node_usable_in_scenario(node_id, state):
            return False
        if not self.world.stage_has_routes.get(link.sub_stage, False):
            return link.sub_stage in state.accessible_stages
        return reachable_nodes is not None and node_id in reachable_nodes

    def door_arrival_stage(self, door: int) -> str:
        """Which stage a door lands you in."""
        link = self.world.entrances[entrance_rando_module.door_link(door)]
        return (
            link.home_stage
            if entrance_rando_module.door_is_home_side(door)
            else link.sub_stage
        )

    def score_door_opening(self, state: LogicState, unfilled: set[str], target_door: int) -> int:
        """How much of the world this door would hand the player.

        THE number Seed Openness steers, so it has to be available for every
        wiring decision and not just the rare stuck one. Computed without a
        reachability fixed point: a door into a stage the player can already
        reach opens nothing new, otherwise the locations physically in that
        stage are what it hands over. An approximation - some of those still
        need tokens - but monotone in the right direction, exact for the common
        "this sub-area is closed off entirely" case, and cheap enough to ask
        about every candidate. Mirrors MoonRando::scoreDoorOpening.
        """
        stage = self.door_arrival_stage(target_door)
        if not stage or stage in state.accessible_stages:
            return 0

        if self._moons_by_stage is None:
            self._moons_by_stage = {}
            for moon in self.world.moons.values():
                if moon.stage:
                    self._moons_by_stage.setdefault(moon.stage, []).append(moon.moon_id)

        count = sum(
            1 for moon_id in self._moons_by_stage.get(stage, ()) if moon_id in unfilled
        )
        # A door into a kingdom nothing else reaches is worth far more than its
        # location count suggests: it opens that kingdom's whole route.
        kingdom = self.door_kingdom(target_door)
        if kingdom and kingdom not in state.accessible_kingdoms:
            count += OPENS_NEW_KINGDOM_BONUS
        return count

    def opening_weight_multiplier(self, score: int) -> int:
        """Turn that score into a draw weight.

        This is where Seed Openness stops being a chain-length knob and becomes
        what it claims to be: how much the seed hands you at once.

        Deliberately GENTLE. The term has to matter, but it must not swamp the
        door-class and distance weights: an earlier version scaled up to 25x and
        was pathological at both ends - closed seeds wired nothing but dead ends
        and thrashed, open seeds burned every door immediately. Whole range is
        1..3.
        """
        openness = self.settings.seed_openness_level()
        if openness <= 1:
            return 2 if score == 0 else 1
        if openness == 2:
            return 1
        return 1 + min(score, 6) * (openness - 2) // 3

    def wire_distance_weight(self, source_door: int, target_door: int) -> int:
        """Seed Difficulty C5: how much the far side should be somewhere else.

        Relaxed keeps a door and its destination in the same kingdom so
        exploring stays local; Brutal throws the player across the map, which is
        what produces the long back-and-forth routes.
        """
        level = self.settings.seed_difficulty_level()
        source_kingdom = self.door_kingdom(source_door)
        target_kingdom = self.door_kingdom(target_door)
        if not source_kingdom or not target_kingdom:
            return 1
        near = (4, 2, 1, 1, 1)[level]
        far = (1, 1, 1, 2, 4)[level]
        return near if source_kingdom == target_kingdom else far

    def locations_opened_by_wiring(
        self,
        state: LogicState,
        unfilled: set[str],
        source_door: int,
        target_door: int,
    ) -> int:
        """How many unplaced locations a pairing would expose.

        Seeds the arrival the pairing would produce and lets the ordinary fixed
        point propagate from it, which is precisely what the reachability pass
        does once the pairing is real.
        """
        build = self.entrance_build
        simulated = state.copy()
        self.entrance_conn_arrival(simulated, build.conn_for_door_target(target_door))
        return len(self.reachable_locations(simulated, unfilled, {}))

    # What a door has to open, as a percentage of the unlock it is competing
    # with, before it is taken instead. Claustrophobic demands four times as
    # much; Wide Open takes a door that is merely comparable. Standard is tuned
    # so the resulting graph keeps the character the one-shot builder produced.
    DOOR_PRICE_PERCENT = (400, 250, 150, 100, 75)

    def door_price_percent(self) -> int:
        return self.DOOR_PRICE_PERCENT[self.settings.seed_openness_level()]

    def expand_frontier(
        self,
        state: LogicState,
        unfilled: set[str],
        unplaced: set[str],
        placements: list[Placement],
        entrance_lookup: dict[int, EntrancePlacement],
        sphere: int,
        kingdom: str,
        frontier: list,
        max_bundle_size: int = 3,
    ) -> list[PathStep] | None:
        """Widen the frontier by whichever move opens the most.

        Three ways to do it - grant an ability, grant a capture, or wire an
        unused loading zone - weighed on one scale: how many still-unplaced
        locations each exposes given the tools the player actually holds. They
        used to be a fixed ladder, so a door was never chosen while any unlock
        at all still helped, however little.

        They are not the same currency, which is the trap: an unlock spends a
        location out of a finite pool, a door spends a door. On a pure "what
        opens most" comparison doors are effectively free and win every time,
        and the fill wires the whole graph on the first few low buffers - which
        is pathological, measured. Seed Openness is what prices them.

        Mirrors MoonRando::expandFrontier.
        """
        bundle = self.place_reachability_unlock(
            state, unfilled, unplaced, placements, entrance_lookup, sphere, kingdom,
            frontier=frontier, evaluate_only=True, max_bundle_size=max_bundle_size,
        )
        unlock_gain = self._last_unlock_gain if bundle else 0

        wiring = self.find_entrance_wiring(state, unfilled, "expand")

        def commit_unlock() -> list[PathStep] | None:
            """Place the bundle that was already found.

            NOT a re-run of the search: that would pay the most expensive call
            in the fill twice per decision, and because the search shuffles its
            candidates the second run could pick a different bundle - or none -
            than the one the caller just weighed.
            """
            if not bundle:
                return None
            steps: list[PathStep] = []
            for item_id, location_id in bundle:
                self.update_frontier_spheres(state, unfilled, entrance_lookup, frontier)
                placement_sphere = self.location_spheres.get(location_id, int(frontier[0]))
                steps.append(
                    self.place_and_collect(
                        state,
                        self.world.moons[item_id],
                        self.world.moons[location_id],
                        unfilled,
                        unplaced,
                        placements,
                        entrance_lookup,
                        placement_sphere,
                        "unlock" if len(bundle) == 1 else "unlock bundle",
                    )
                )
            return steps

        if bundle and not wiring:
            return commit_unlock()
        if wiring and not bundle:
            return [] if self.commit_entrance_wiring(state, unfilled, frontier, wiring) else None
        if not bundle and not wiring:
            return None

        # Both available: the door has to clear its price to be worth a door
        # rather than a moon placement.
        required = max(unlock_gain, 1) * self.door_price_percent() // 100
        if wiring["gain"] >= required and self.commit_entrance_wiring(
            state, unfilled, frontier, wiring
        ):
            return []
        return commit_unlock()

    def should_wire_at_high_buffer(self) -> bool:
        """Should this high-buffer iteration spend its slack on a door?

        Openness sets the rate; the open-door reserve inside the wiring move is
        what stops it running the pool dry, so this only has to decide how
        often. Mirrors MoonRando::shouldWireAtHighBuffer.
        """
        chance = (2, 2, 3, 4, 5)[self.settings.seed_openness_level()]
        return self.rng.next_modulo(8) < chance

    def find_entrance_wiring(
        self,
        state: LogicState,
        unfilled: set[str],
        intent: str,
    ) -> dict | None:
        """The pairing the entrance side would make, and how much it opens.

        Nothing is committed, so the caller can weigh it against an unlock.
        Mirrors findEntranceWiring in MoonRando.cpp.
        """
        build = self.entrance_build
        if build is None or not build.active or not build.subareas:
            return None

        reachable_nodes = self.reachable_nodes(state)

        # Only doors the player can stand at right now may seed a pairing. One
        # that is not yet reachable stays in the pool for a later sphere, or
        # falls to the leftover pairing at finalize.
        sources = [
            (door, is_chain_exit)
            for door, is_chain_exit in build.unwired_sources()
            if self.door_currently_usable(door, state, reachable_nodes)
        ]
        if not sources:
            return None

        openness = self.settings.seed_openness_level()
        # Seed Openness keeps this many reachable doors standing unexplored.
        # Being stuck outranks keeping options in reserve, so Expand ignores it.
        if intent != "expand" and len(sources) <= entrance_rando_module.open_door_reserve(openness):
            return None

        # Draw the source weighted between the two pools: a chain exit continues
        # the chain it belongs to, a kingdom entrance starts a new one. This is
        # the old chain-length bias, now owned by Seed Openness.
        chain_weight, kingdom_weight = entrance_rando_module.chain_bias(openness)
        source_weights = [
            chain_weight if is_chain_exit else kingdom_weight for _, is_chain_exit in sources
        ]
        total = sum(source_weights)
        if total <= 0:
            return None
        pick = self.rng.next_modulo64(total)
        source_door = sources[0][0]
        for (door, _), weight in zip(sources, source_weights):
            if pick < weight:
                source_door = door
                break
            pick -= weight

        targets = build.unwired_targets(source_door)
        if not targets:
            return None

        # Weight every candidate by what kind of place it is (Seed Openness),
        # how far away it is (Seed Difficulty), and - the point of the whole
        # exercise - HOW MUCH IT ACTUALLY OPENS. That last term is scored for
        # every candidate on every wiring, not just when the fill is stuck:
        # steering the number of locations a door hands over is exactly what
        # Seed Openness is for, and a weight that ignores it reduces this back
        # to a blind shuffle with extra steps.
        weights: list[int] = []
        for target in targets:
            door_class = build.classify_target(target)
            score = self.score_door_opening(state, unfilled, target)
            weight = (
                entrance_rando_module.door_class_weight(door_class, openness)
                * self.wire_distance_weight(source_door, target)
                * self.opening_weight_multiplier(score)
            )
            if intent == "compact":
                # Deliberately spend the door on something that opens little or
                # nothing. Only fall back to the rest if there is nothing else.
                # Divide out the openness multiplier first - it already leans
                # this way at low openness, and both stacked wired nothing but
                # dead ends.
                weight = entrance_rando_module.door_class_weight(
                    door_class, openness
                ) * self.wire_distance_weight(source_door, target)
                weight = weight * 4 if score == 0 else 1
            elif intent == "expand":
                # Stuck: a door that opens nothing is no use at all here.
                weight = weight * (1 + score) if score > 0 else 0
            weights.append(weight if intent == "expand" else max(weight, 1))
        if sum(weights) <= 0:
            return None

        baseline = (
            len(self.reachable_locations(state.copy(), unfilled, {}))
            if intent == "expand"
            else 0
        )
        remaining = [i for i in range(len(targets)) if weights[i] > 0]
        probe_budget = WIRE_PROBE_BUDGET if intent == "expand" else 1
        chosen = -1
        measured_gain = -1
        for _ in range(probe_budget):
            total = sum(weights[i] for i in remaining)
            if total <= 0:
                break
            pick = self.rng.next_modulo64(total)
            index = remaining[0]
            for i in remaining:
                if pick < weights[i]:
                    index = i
                    break
                pick -= weights[i]

            if intent != "expand":
                chosen = index
                break
            opened = self.locations_opened_by_wiring(
                state, unfilled, source_door, targets[index]
            )
            if opened > baseline:
                chosen = index
                measured_gain = opened - baseline
                break
            # Did not open anything; drop it from the draw and try another.
            remaining.remove(index)
        if chosen < 0:
            return None

        return {
            "source_door": source_door,
            "target_door": targets[chosen],
            "door_class": build.classify_target(targets[chosen]),
            "intent": intent,
            # What the caller weighs this against, and it MUST be the same
            # measurement an unlock reports: the delta in reachable locations.
            #
            # score_door_opening is not that. It counts every unfilled location
            # in a closed stage and adds a flat bonus for opening a kingdom, so
            # it runs 10-40 where an unlock delta runs 1-5. Using it here made a
            # door beat an unlock essentially always, and the fill then spent
            # every low buffer wiring a door - which places no moon, so the
            # buffer never recovered. Fine for WEIGHTING the draw, useless as a
            # common currency.
            "gain": measured_gain,
        }

    def commit_entrance_wiring(
        self, state: LogicState, unfilled: set[str], frontier: list, wiring: dict
    ) -> bool:
        build = self.entrance_build
        if build is None or not build.commit_wiring(
            wiring["source_door"], wiring["target_door"]
        ):
            return False
        # The door is real now: refresh so the sphere counter and the state
        # events see the wider world immediately.
        self.expand_stage_access(state, {}, self.reachable_nodes(state))
        build.record_wire_step(
            wiring["source_door"], wiring["target_door"], int(frontier[0]),
            wiring["door_class"], wiring["intent"],
        )
        return True

    def wire_entrance_for_frontier(
        self,
        state: LogicState,
        unfilled: set[str],
        frontier: list,
        intent: str,
    ) -> bool:
        """Wire one door outright, for callers that need not weigh it."""
        wiring = self.find_entrance_wiring(state, unfilled, intent)
        if not wiring:
            return False
        return self.commit_entrance_wiring(state, unfilled, frontier, wiring)
    def subarea_forward_exit_side(
        self,
        entrance: EntranceLink,
        state: LogicState,
        reachable_nodes: set[str] | None,
    ) -> str | None:
        """WHICH door leaves this sub-area forward: "far", "near", or None.

        can_use_subarea_forward_exit answers the same question as a bool; the
        door graph needs the side as well, because each door has its own
        connection. Same gates in the same order, so the two never disagree.
        Mirrors MoonRando::calcSubareaForwardExitDoor.
        """
        if is_ice_cave_fixed_return_alias(entrance):
            return None
        if not entrance_has_far_door(entrance):
            return None
        if entrance.sub_stage not in state.accessible_stages:
            return None

        has_routes = self.world.stage_has_routes.get(entrance.sub_stage, False)

        def usable(node_id: str) -> bool:
            if not self.entrance_node_usable_in_scenario(node_id, state):
                return False
            if not has_routes:
                return not node_id or self.is_node_active(node_id, state)
            return bool(node_id and reachable_nodes is not None and node_id in reachable_nodes)

        # The far side is the natural forward exit; the near side only becomes
        # one for a player who arrived at the far side.
        if usable(entrance.sub_far_node_id):
            return "far"
        if (entrance.link_index, "far") in state.accessible_sub_entries and usable(
            entrance.sub_near_node_id
        ):
            return "near"
        return None

    def all_entrance_destinations_reachable(
        self,
        entrance_lookup: dict[int, EntrancePlacement],
    ) -> bool:
        missing = self.unreachable_entrance_links(entrance_lookup)
        if not missing:
            return True

        # Repair before reporting. Every leftover pairing at finalize joined two
        # doors that were already reachable, so breaking one of those and giving
        # half of it to an orphan costs nothing: the orphan becomes reachable,
        # and the door it displaced is picked up by the other half of the swap.
        if self.entrance_build is not None:
            repaired = self.entrance_build.repair_unreachable(missing)
            if repaired:
                missing = self.unreachable_entrance_links(entrance_lookup)
                if not missing:
                    return True

        sample = ", ".join(str(index) for index in sorted(missing)[:5])
        suffix = "..." if len(missing) > 5 else ""
        self.warnings.append(
            f"Could not prove every randomized entrance destination reachable from an overworld entrance "
            f"({len(missing)} missing: {sample}{suffix})."
        )
        return False

    def unreachable_entrance_links(
        self, entrance_lookup: dict[int, EntrancePlacement]
    ) -> list[int]:
        """Randomizable links whose sub-area nothing can reach, under maximal state."""
        proof_state = self.entrance_proof_state()
        self.expand_stage_access(proof_state, entrance_lookup, self.reachable_nodes(proof_state))
        if self.entrance_build is not None:
            candidates = [
                link.link_index
                for link in self.world.entrances
                if self.is_entrance_randomizable(link)
            ]
        else:
            candidates = [
                placement.destination_index
                for placement in entrance_lookup.values()
                if not placement.is_home_warp
            ]
        return [
            index
            for index in sorted(set(candidates))
            if (index, "near") not in proof_state.accessible_sub_entries
            and (index, "far") not in proof_state.accessible_sub_entries
        ]

    def entrance_proof_state(self) -> LogicState:
        """The MAXIMAL state: everything a player could ever hold.

        Used for structural questions like "is this sub-area reachable from any
        overworld entrance at all", so anything missing from it reads as a
        permanent gate and turns a reachable link into a reported orphan.
        Mirrors MoonRando::initEntranceProofState.
        """
        state = LogicState(self.settings, self.world)
        state.tokens.update(self.world.tokens)
        # Sub-area keys are moon ITEMS, not tokens, so the grant above never
        # supplied them and every gated link failed can_enter_subarea_link. On
        # the runtime side the same omission reported 115 of 123 links
        # unreachable on a Per Kingdom + Type seed, against 3 with the option off.
        for moon_id in self.settings.subarea_key_items.values():
            if moon_id is not None:
                state.collected_items.add(moon_id)
        for kingdom in WORLD_IDS:
            state.accessible_kingdoms.add(kingdom)
            state.mark_kingdom_reached(kingdom)
            stage = MAIN_STAGE_BY_KINGDOM.get(kingdom)
            if stage:
                state.accessible_stages.add(stage)
            max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom)
            if max_scenario is not None:
                state.kingdom_scenarios[kingdom] = max_scenario
        return state

    def selected_painting_kingdoms(self) -> frozenset:
        """The kingdoms that own a painting in this seed.

        The pool says which are eligible and the count how many of them are
        drawn; an explicit painting_kingdoms is one specific draw to audit. With
        no explicit set the whole pool is taken, which is what a count that fills
        the pool produces - and what Vanilla/Vanilla has always meant.
        """
        if self.settings.painting_kingdoms is not None:
            return frozenset(self.settings.painting_kingdoms)
        return painting_kingdoms(
            self.settings.painting_set, self.settings.painting_pool_kingdoms)

    def painting_arrival_checkpoints(self) -> dict:
        """Kingdom -> the checkpoint its painting's "Come" side arrives at, for
        the kingdoms where that painting is the ONLY traversable way in.

        The same derivation generate_runtime_logic.py writes into
        sPaintingArrivalCheckpointByKingdom / sPaintingArrivalExclusiveByKingdom,
        read off the same edges so the two cannot drift. Cached: the graph does
        not change within a run.
        """
        if getattr(self, "_painting_arrival_checkpoints", None) is not None:
            return self._painting_arrival_checkpoints

        def traversable(edge) -> bool:
            # A route the graph marks impossible is not a way in - most of these
            # are the one-way "Reverse of ..." rows the editor writes. The
            # generator reads the raw column; here the expression is already
            # parsed, so the same answer comes off requirement.mode.
            return edge.requirement.mode != "impossible" \
                and (edge.status or "").strip() != "excluded"

        found: dict = {}
        for edge in self.world.edges:
            source = edge.from_node_id
            target = edge.to_node_id
            if "::stage_change::Come::raw" not in source:
                continue
            if "::checkpoint::" not in target:
                continue
            if target not in self.world.nodes or not traversable(edge):
                continue
            kingdom = self.world.nodes[target].kingdom
            if kingdom in found:
                continue
            # Exclusive only when no OTHER traversable edge reaches it; Snow's
            # also has a movement-tech route in, so it is never stranded.
            exclusive = not any(
                other.to_node_id == target
                and "::stage_change::Come::raw" not in other.from_node_id
                and traversable(other)
                for other in self.world.edges
            )
            if exclusive:
                found[kingdom] = target

        self._painting_arrival_checkpoints = found
        return found

    def is_painting_node_built(self, node_id: str) -> bool:
        """Whether the seed's Paintings setting actually places this painting.

        Mirrors MoonRando::isPaintingNodeBuilt. painting_links.csv carries every
        kingdom that CAN own one, so without this an audit would prove routes
        through paintings the runtime never builds.
        """
        node = self.world.nodes.get(node_id)
        if node is None:
            return True
        return node.kingdom in self.selected_painting_kingdoms()

    def can_use_painting_node(self, node_id: str, state: LogicState, reachable_nodes: set[str]) -> bool:
        # Paintings are always enabled regardless of scenario or stage accessibility.
        # The only gate is cloud_kingdom_moons_unlock_paintings, which is not yet
        # modeled per-painting in the logic (the runtime handles it correctly).
        if not self.is_painting_node_built(node_id):
            return False
        if node_id not in self.world.nodes:
            return True
        return node_id in reachable_nodes and self.is_node_active(node_id, state)

    def expand_cross_stage_route_access(self, state: LogicState) -> set[str]:
        reachable_nodes = self.reachable_nodes(state)
        reached_stages = {
            self.world.nodes[node_id].stage
            for node_id in reachable_nodes
            if node_id in self.world.nodes and self.world.nodes[node_id].stage
        }
        for stage in reached_stages - state.accessible_stages:
            self.add_accessible_stage(state, stage)
        return reachable_nodes

    def reachable_locations(
        self,
        state: LogicState,
        unfilled: set[str],
        entrance_lookup: dict[int, EntrancePlacement],
    ) -> list[Moon]:
        while True:
            before = set(state.accessible_stages)
            self.expand_stage_access(state, entrance_lookup, self.reachable_nodes(state))
            reachable_nodes = self.expand_cross_stage_route_access(state)
            event_unlocks = state.refresh_reachable_events(self.world, reachable_nodes)
            if before == state.accessible_stages and not event_unlocks:
                break

        result = []
        for location_id in unfilled:
            moon = self.world.moons[location_id]
            if not self.is_location_reachable(moon, state, reachable_nodes):
                continue
            result.append(moon)
        result.sort(key=lambda moon: (moon.kingdom, moon.stage, moon.moon_name, moon.moon_id))
        return result

    def reachable_nodes(self, state: LogicState) -> set[str]:
        reachable: set[str] = set()
        queue: list[str] = []

        for node_id in state.accessible_nodes:
            if node_id in self.world.nodes and self.is_node_active(node_id, state):
                reachable.add(node_id)
                queue.append(node_id)

        for stage in state.accessible_stages:
            start = f"{stage}::start"
            if start in self.world.nodes and self.should_seed_stage_start(stage) and self.is_node_active(start, state):
                reachable.add(start)
                queue.append(start)

            for node in self.world.nodes.values():
                if (
                    node.stage == stage
                    and node.status != "excluded"
                    and node.node_type == "stage_start"
                    and self.should_seed_stage_start(stage)
                    and self.is_node_active(node.node_id, state)
                ):
                    if node.node_id not in reachable:
                        reachable.add(node.node_id)
                        queue.append(node.node_id)

            if not self.world.stage_has_routes.get(stage, False):
                # A stage with no authored routes is locally free once its stage
                # access has been proven. No Logic does not invent topology.
                for node in self.world.nodes.values():
                    if node.stage == stage and node.status != "excluded" and self.is_node_active(node.node_id, state):
                        reachable.add(node.node_id)
            # In a routed stage only the stage_start (seeded above), arrival nodes
            # (accessible_nodes) and edge-reachable nodes count. A node with no incoming
            # edge stays unreachable ("impossible"), matching the C++ runtime
            # (MoonRando.computeReachableNodes seeds only stage_start).

        # Source nodes holding an edge whose only unmet requirement is node access.
        # They are revisited rather than dropped: reaching more nodes can open those
        # edges later in the same sweep, so reachability is a monotone fixed point
        # instead of a single BFS pass.
        deferred: set[str] = set()

        def relax(node_id: str) -> None:
            for edge in self.world.edges_by_source.get(node_id, []):
                if edge.status == "excluded":
                    continue
                current_scenario = state.kingdom_scenarios.get(
                    edge.kingdom,
                    SCENARIO_START_BY_KINGDOM.get(edge.kingdom, 1),
                )
                if edge.scenario_mask != 0 and not scenario_mask_contains(
                    edge.scenario_mask, current_scenario
                ):
                    continue
                if edge.requirement.mode == "impossible":
                    continue
                if self.settings.no_logic:
                    if not any_option_scenario_allowed(edge.option_scenario_masks, current_scenario):
                        continue
                elif not route_requirement_satisfied(
                    edge,
                    state,
                    self.world,
                    self.settings.logic_difficulty,
                    current_scenario,
                    prioritize_difficult=self.mask_casual_methods(),
                    reachable_nodes=reachable,
                ):
                    if edge.requirement.has_node_requirements \
                            or self.world.edge_has_node_alternatives(edge):
                        deferred.add(node_id)
                    continue
                if edge.from_node_id == node_id:
                    next_node_id = edge.to_node_id
                elif edge.bidirectional and edge.to_node_id == node_id:
                    next_node_id = edge.from_node_id
                else:
                    continue
                if not self.is_node_active(next_node_id, state):
                    continue
                if next_node_id not in reachable:
                    reachable.add(next_node_id)
                    queue.append(next_node_id)

        while queue:
            relax(queue.pop(0))

        while deferred:
            retry, deferred = deferred, set()
            before = len(reachable)
            for node_id in retry:
                relax(node_id)
            while queue:
                relax(queue.pop(0))
            if len(reachable) == before:
                break

        return reachable

    def should_seed_stage_start(self, stage: str) -> bool:
        room = self.world.rooms.get(stage)
        if not room:
            return True
        return room.area_scope != "subarea" or stage in MAIN_STAGE_BY_KINGDOM.values()

    def is_node_active(self, node_id: str, state: LogicState) -> bool:
        # Location/entrance NODES are always present. Scenario restrictions live
        # on route edges (option_scenarios) and on moons/moon-rock, never on the
        # nodes themselves. Gating node presence by scenario created deadlocks:
        # e.g. the MoonRockActive_<K> node carries the very scenario it unlocks,
        # so it could never be reached to trigger that scenario's advance.
        node = self.world.nodes.get(node_id)
        return bool(node) and node.status != "excluded"

    def is_location_reachable(self, moon: Moon, state: LogicState, reachable_nodes: set[str]) -> bool:
        # Costume-gated doors are always open, so CostumeStage moons are never
        # locked behind an outfit.
        if not self.has_stage_access_for_location(moon, state, reachable_nodes):
            return False
        if moon.is_princess_peach and not state.has_token(MUSHROOM_REACHED_TOKEN, self.world):
            return False
        if moon.story_order is not None and state.story_counts.get(moon.kingdom, 0) < moon.story_order:
            return False
        is_promoted_multi_prize_subarea = (
            moon.stage in PROMOTED_MULTI_PRIZE_SUBAREA_SCENARIOS
        )
        # Scenario gating is a FLOOR, not a window: the game keeps these moons
        # available once their scenario has been reached. An exact mask makes
        # location reachability non-monotone, so a kingdom advancing past a
        # single-bit window deletes the location from the graph and strands
        # whatever item still needed a slot of that type. Mirrors the
        # floor-first gate in MoonRando::isLocationReachable.
        if not is_promoted_multi_prize_subarea:
            current = state.kingdom_scenarios.get(moon.kingdom, 1)
            if moon.scenario_floor is not None:
                if current < moon.scenario_floor:
                    return False
            elif moon.scenario_mask and not scenario_mask_contains(
                moon.scenario_mask, current
            ):
                return False
        # In a routed stage a moon must be anchored to a node reachable through the
        # graph. An empty from_node (or one that isn't reachable) means the spot is
        # unauthored/unreachable -> impossible, so stale data can't silently leave a
        # moon free (this is the gap that let "Pest Problem" skip its Sherm requirement).
        if self.world.stage_has_routes.get(moon.stage, False) and (
            not moon.from_node_id or moon.from_node_id not in reachable_nodes
        ):
            return False
        current_scenario = state.kingdom_scenarios.get(
            moon.kingdom,
            SCENARIO_START_BY_KINGDOM.get(moon.kingdom, 1),
        )
        if not any_option_scenario_allowed(moon.local_option_scenario_masks, current_scenario):
            return False
        if self.settings.no_logic:
            return True
        if not route_requirement_satisfied(
            self.world.moon_capture_edge(moon, True),
            state,
            self.world,
            self.settings.logic_difficulty,
            current_scenario,
            prioritize_difficult=self.mask_casual_methods(),
            reachable_nodes=reachable_nodes,
        ):
            return False
        if not route_requirement_satisfied(
            self.world.moon_capture_edge(moon, False),
            state,
            self.world,
            self.settings.logic_difficulty,
            current_scenario,
            prioritize_difficult=self.mask_casual_methods(),
            reachable_nodes=reachable_nodes,
        ):
            return False
        return True

    def has_stage_access_for_location(self, moon: Moon, state: LogicState, reachable_nodes: set[str]) -> bool:
        # Rule: a stage is reachable only if it is connected to something we have
        # proven access to -- either it was reached directly (accessible_stages) or a
        # node inside it is graph-reachable. A stage with no modeled connection (no
        # entrance, painting, route, or stage_change link wired into the graph) is NOT
        # reachable. There is deliberately no "the kingdom is open, so assume it" fall-
        # back: that crutch handed out phantom access to relocated door sub-areas and
        # to unmodeled stage_change arenas (boss rematches), producing unbeatable seeds.
        # Locations that legitimately need a still-unmodeled transition will surface as
        # unreachable and are tracked for a later authoring pass.
        if moon.stage in state.accessible_stages:
            return True

        if any(
            self.world.nodes[node_id].stage == moon.stage
            for node_id in reachable_nodes
            if node_id in self.world.nodes
        ):
            return True

        return False

NODE_REQUIREMENT_PREFIX = "@"

# Minimum-health atoms: ``MinHp<N>``, N = 1..6 (the largest gauge the game
# draws). A plain identifier on purpose, so every tokenizer that reads these
# expressions accepts it unchanged; parse_requirement splits it out of the
# alternative before tokens are validated. Mirrors requirements.ts.
MIN_HP_ATOM_PREFIX = "MinHp"
MIN_HP_MIN = 1
MIN_HP_MAX = 6
VANILLA_MAX_HP = 3
_MIN_HP_ATOM = re.compile(r"^MinHp(\d+)$")


def min_hp_from_atom(atom: str) -> int:
    """The N of a ``MinHp<N>`` atom, or 0 when the atom is not one."""
    match = _MIN_HP_ATOM.match(atom)
    return int(match.group(1)) if match else 0


def is_min_hp_atom(atom: str) -> bool:
    return _MIN_HP_ATOM.match(atom) is not None


# Death atom: ``RequiresDeath`` marks an OR option that only works by losing a
# life (death warp to a checkpoint, a throw that reaches one by dying). A plain
# identifier for the same reason MinHp<N> is. Mirrors requirements.ts.
DEATH_ATOM = "RequiresDeath"


def is_death_atom(atom: str) -> bool:
    return atom == DEATH_ATOM


def is_node_requirement_atom(atom: str) -> bool:
    return atom.startswith(NODE_REQUIREMENT_PREFIX)


def node_requirement_atom(node_id: str) -> str:
    return f"{NODE_REQUIREMENT_PREFIX}{node_id}"


def parse_requirement(
    expression: str,
    token_set: Iterable[str],
    node_set: Iterable[str] | None = None,
) -> Requirement:
    """Parse one authored requirement expression into DNF.

    Atoms are either logic tokens (abilities, captures, events) or node-access
    prerequisites written ``@<node_id>``: the option only counts once the player
    can reach that node. ``node_set`` validates the referenced ids; passing None
    accepts them unchecked, for callers that hold no node table.
    """
    raw = (expression or "").strip()
    if not raw:
        return Requirement("unset", raw=expression or "")
    if raw.lower() == "free":
        return Requirement("free", raw=expression)
    if raw.lower() == "impossible":
        return Requirement("impossible", raw=expression)

    try:
        # Tokenizing is inside the try too: a bad character (or a bare "@") must
        # degrade to a raw requirement like a parse error does, not raise.
        dnf = ast_to_dnf(RequirementParser(raw).parse())
    except ValueError:
        return Requirement("raw", raw=expression)

    alternatives = [
        frozenset(
            atom for atom in alt
            if not is_node_requirement_atom(atom)
            and not is_min_hp_atom(atom)
            and not is_death_atom(atom)
        )
        for alt in dnf
    ]
    node_alternatives = [
        frozenset(atom[1:] for atom in alt if is_node_requirement_atom(atom))
        for alt in dnf
    ]
    min_hp_values = [
        [min_hp_from_atom(atom) for atom in alt if is_min_hp_atom(atom)]
        for alt in dnf
    ]
    if any(not MIN_HP_MIN <= value <= MIN_HP_MAX for values in min_hp_values for value in values):
        return Requirement("raw", raw=expression)
    # Several on one option collapse to the strictest.
    min_hp_alternatives = [max(values, default=0) for values in min_hp_values]
    death_alternatives = [any(is_death_atom(atom) for atom in alt) for alt in dnf]

    known = set(token_set)
    if any(token not in known for alt in alternatives for token in alt):
        return Requirement("raw", raw=expression)
    if node_set is not None:
        known_nodes = set(node_set)
        if any(node not in known_nodes for alt in node_alternatives for node in alt):
            return Requirement("raw", raw=expression)
    return Requirement(
        "custom", alternatives, expression, node_alternatives, min_hp_alternatives,
        death_alternatives=death_alternatives,
    )


class RequirementParser:
    def __init__(self, expression: str) -> None:
        self.tokens = tokenize_requirement(expression)
        self.index = 0

    def parse(self):
        node = self.parse_or()
        if self.index != len(self.tokens):
            raise ValueError(f"Unexpected token {self.tokens[self.index]}")
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.peek() == "|":
            self.index += 1
            node = ("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_primary()
        while self.peek() == "&":
            self.index += 1
            node = ("and", node, self.parse_primary())
        return node

    def parse_primary(self):
        token = self.peek()
        if token is None:
            raise ValueError("Unexpected end of expression")
        if token == "(":
            self.index += 1
            node = self.parse_or()
            if self.peek() != ")":
                raise ValueError("Missing closing parenthesis")
            self.index += 1
            return node
        if token in (")", "&", "|"):
            raise ValueError(f"Unexpected token {token}")
        self.index += 1
        return ("token", token)

    def peek(self) -> str | None:
        if self.index >= len(self.tokens):
            return None
        return self.tokens[self.index]


def tokenize_requirement(expression: str) -> list[str]:
    tokens: list[str] = []
    index = 0
    while index < len(expression):
        char = expression[index]
        if char.isspace():
            index += 1
            continue
        if char in "()&|":
            tokens.append(char)
            index += 1
            continue
        # Node-access atom: "@" plus a node id, which also contains ":".
        if char == NODE_REQUIREMENT_PREFIX:
            start = index
            index += 1
            while index < len(expression) and (
                expression[index].isalnum() or expression[index] in "_:"
            ):
                index += 1
            if index == start + 1:
                raise ValueError("Empty node reference")
            tokens.append(expression[start:index])
            continue
        if char.isalnum() or char == "_":
            start = index
            while index < len(expression) and (expression[index].isalnum() or expression[index] == "_"):
                index += 1
            tokens.append(expression[start:index])
            continue
        raise ValueError(f"Invalid character near {expression[index:index + 10]!r}")
    return tokens


def ast_to_dnf(ast) -> list[frozenset[str]]:
    kind = ast[0]
    if kind == "token":
        return [frozenset([ast[1]])]
    if kind == "or":
        return ast_to_dnf(ast[1]) + ast_to_dnf(ast[2])

    result = []
    for left in ast_to_dnf(ast[1]):
        for right in ast_to_dnf(ast[2]):
            result.append(frozenset([*left, *right]))
    return result


def load_world(input_dir: Path | None = None, project_json: Path | None = None) -> LogicWorld:
    if project_json:
        return load_project_world(project_json)
    if not input_dir:
        input_dir = Path(__file__).parent / "templates"
    return load_csv_world(input_dir)


def load_csv_world(input_dir: Path) -> LogicWorld:
    tables = {
        "logic_tokens": read_csv(input_dir / "logic_tokens.csv"),
        "rooms": read_csv(input_dir / "rooms.csv"),
        "logic_nodes": read_csv(input_dir / "logic_nodes.csv"),
        "route_edges": read_csv(input_dir / "route_edges.csv"),
        "moon_access": read_csv(input_dir / "moon_access.csv"),
        "entrance_links": read_csv(input_dir / "entrance_links.csv"),
        "painting_links": read_csv(input_dir / "painting_links.csv"),
    }
    return build_world_from_rows(tables)


def load_project_world(project_json: Path) -> LogicWorld:
    project = json.loads(project_json.read_text(encoding="utf-8"))
    workspace = project["workspace"] if "workspace" in project else project
    tables = {
        "logic_tokens": workspace.get("logicTokens", []),
        "rooms": workspace.get("rooms", []),
        "logic_nodes": workspace.get("logicNodes", []),
        "route_edges": workspace.get("routeEdges", []),
        "moon_access": workspace.get("moonAccess", []),
        "entrance_links": read_csv(Path(__file__).parent / "templates" / "entrance_links.csv"),
        "painting_links": read_csv(Path(__file__).parent / "templates" / "painting_links.csv"),
    }
    return build_world_from_rows(tables)


def build_world_from_rows(tables: dict[str, list[dict[str, str]]]) -> LogicWorld:
    token_rows = tables["logic_tokens"]
    token_set = {row["token"] for row in token_rows}
    story_order, story_move_to = infer_story_progression(tables["moon_access"])
    scenario_gated_subarea_stages = randomized_subarea_moon_rock_stages(
        tables["moon_access"], tables["entrance_links"]
    )

    tokens = [
        LogicToken(
            token=row["token"],
            token_type=row.get("token_type", ""),
            display_name=row.get("display_name", "") or row["token"],
            category=row.get("category", ""),
            prerequisite=row.get("prerequisite", ""),
            always_unlocked=parse_bool(row.get("always_unlocked", "")),
            requires_any_cap_throw=parse_bool(row.get("requires_any_cap_throw", "")),
            can_start_with_seed=parse_bool(row.get("can_start_with_seed", "")),
        )
        for row in token_rows
    ]
    rooms = [
        Room(row["stage"], row.get("kingdom", ""), row.get("stage_display_name", ""), row.get("area_scope", ""))
        for row in tables["rooms"]
        if row.get("stage")
    ]
    nodes = [
        LogicNode(
            row["node_id"],
            row.get("kingdom", ""),
            row.get("stage", ""),
            row.get("node_type", ""),
            row.get("status", ""),
            row.get("side", ""),
            node_scenario_indices_to_scenario_no(row.get("scenario_indices", "")),
        )
        for row in tables["logic_nodes"]
        if row.get("node_id")
    ]
    # Node-access atoms (@<node_id>) are validated against the authored node table,
    # so a stale reference degrades to a "raw" requirement instead of silently
    # gating on a node that no longer exists.
    node_set = {node.node_id for node in nodes}
    edges = []
    for row in tables["route_edges"]:
        if not row.get("from_node_id") or not row.get("to_node_id"):
            continue
        requirement = parse_requirement(row.get("requirement_expr", ""), token_set, node_set)
        scenario_masks = option_scenario_masks(
            row.get("option_scenarios", ""),
            requirement_option_count(requirement),
        )
        edges.append(RouteEdge(
            edge_id=row.get("edge_id", ""),
            from_node_id=row.get("from_node_id", ""),
            to_node_id=row.get("to_node_id", ""),
            kingdom=row.get("kingdom", ""),
            scenario_mask=combined_option_scenario_mask(scenario_masks),
            requirement=requirement,
            bidirectional=parse_bool(row.get("bidirectional", "")),
            status=row.get("status", ""),
            difficulty=normalize_route_difficulty_field(
                row.get("difficulty", ""),
                row.get("requirement_expr", ""),
                token_set,
            ),
            option_scenario_masks=scenario_masks,
        ))
    moons = []
    for row in tables["moon_access"]:
        if not row.get("moon_id"):
            continue
        local_requirement = parse_requirement(row.get("requirement_expr", ""), token_set, node_set)
        moons.append(Moon(
            moon_id=row["moon_id"],
            kingdom=row.get("kingdom", ""),
            stage=row.get("stage", ""),
            stage_display_name=row.get("stage_display_name", ""),
            moon_name=row.get("moon_name", ""),
            obj_id=parse_int(row.get("obj_id", ""), -1),
            uid=parse_int(row.get("uid", ""), -1),
            flags=row.get("flags", ""),
            from_node_id=row.get("from_node_id", ""),
            state_requirement=parse_requirement(row.get("state_requirement_expr", ""), token_set, node_set),
            local_requirement=local_requirement,
            local_option_scenario_masks=option_scenario_masks(
                row.get("option_scenarios", ""),
                requirement_option_count(local_requirement),
            ),
            scenario_floor=moon_scenario_floor_for_kingdom(
                row.get("kingdom", ""),
                row.get("shine_info_available_scenarios", ""),
                row["moon_id"] in story_order or parse_optional_int(row.get("scenario_move_to", "")) is not None,
                row.get("stage", "") in scenario_gated_subarea_stages,
            ),
            scenario_mask=scenario_mask(row.get("shine_info_available_scenarios", "")),
            scenario_move_to=parse_optional_int(row.get("scenario_move_to", "")),
            story_order=story_order.get(row["moon_id"]),
            story_move_to=story_move_to.get(row["moon_id"]),
            effort_level=row.get("effort_level", ""),
            local_difficulty=normalize_route_difficulty_field(
                row.get("difficulty", ""),
                row.get("requirement_expr", ""),
                token_set,
            ),
        ))
    entrances = []
    for row in tables["entrance_links"]:
        if not row.get("link_index"):
            continue
        entrances.append(
            EntranceLink(
                link_index=len(entrances),
                kingdom=row.get("kingdom", ""),
                home_stage=row.get("home_stage", ""),
                home_entrance_in=row.get("home_entrance_in", ""),
                home_entrance_out=row.get("home_entrance_out", ""),
                sub_stage=row.get("sub_stage", ""),
                sub_entrance_in=row.get("sub_entrance_in", ""),
                sub_entrance_out=row.get("sub_entrance_out", ""),
                home_in_node_id=row.get("home_in_node_id", ""),
                home_out_node_id=row.get("home_out_node_id", ""),
                sub_near_node_id=row.get("sub_near_node_id", ""),
                sub_far_node_id=row.get("sub_far_node_id", ""),
                # Every loading zone takes you to its (vanilla or shuffled)
                # destination; none "stops working". "excluded" was a legacy way to
                # drop a door from reachability, but that is identical to "vanilla"
                # for the shuffle pool and wrongly removed a working two-way door
                # from logic. Treat it as vanilla: reachable two-way, not shuffled.
                # One-way doors are expressed via node route-edge restrictions.
                status="vanilla" if row.get("status", "") == "excluded" else row.get("status", ""),
                story_shufflable=(
                    row.get("status", "") == "vanilla"
                    and may_shuffle_vanilla_pin(
                        row.get("home_stage", ""),
                        row.get("sub_stage", ""),
                        row.get("home_entrance_in", ""),
                    )
                ),
            )
        )
    painting_links = [
        PaintingLink(
            link_id=row.get("link_id", ""),
            source_node_id=row.get("source_node_id", ""),
            destination_node_id=row.get("destination_node_id", ""),
            bidirectional=parse_bool(row.get("bidirectional", "true")),
            status=row.get("status", ""),
        )
        for row in tables.get("painting_links", [])
        if row.get("source_node_id") and row.get("destination_node_id")
    ]
    return LogicWorld(tokens, rooms, nodes, edges, moons, entrances, painting_links)


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_json_result(path: Path, world: LogicWorld, result: RandomizationResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "placements": [
            {
                "location_moon_id": placement.location_id,
                "item_moon_id": placement.item_id,
            }
            for placement in result.placements
        ],
        "entrances": [
            {
                "source_index": placement.source_index,
                "destination_index": placement.destination_index,
                "is_home_warp": placement.is_home_warp,
            }
            for placement in result.entrance_placements
        ],
        "path": [
            {
                "sphere": step.sphere,
                "location_moon_id": step.location_id,
                "item_moon_id": step.item_id,
                "reason": step.reason,
                "unlocked_tokens": step.unlocked_tokens,
            }
            for step in result.path
        ],
        "warnings": result.warnings,
        "moon_allocation": (
            world.moon_allocation_result.as_dict()
            if world.moon_allocation_result is not None
            else None
        ),
        "final_objective": {
            "reached": result.final_objective_reached,
            "note": result.final_objective_note,
        },
    }
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def write_spoiler(path: Path, world: LogicWorld, result: RandomizationResult, seed: int) -> None:
    from enemy_swap import DELETED_PLACEMENT_ENTITY

    path.parent.mkdir(parents=True, exist_ok=True)
    placements = {placement.location_id: placement.item_id for placement in result.placements}
    entrances_by_source = {placement.source_index: placement for placement in result.entrance_placements}
    entrance_by_index = {entrance.link_index: entrance for entrance in world.entrances}

    lines = [f"=== SMO Randomizer Logic Spoiler ===", f"Seed: {seed}", ""]
    allocation = world.moon_allocation_result
    if allocation is not None:
        lines.append("=== Moon Allocation ===")
        allocation_settings = world.moon_allocation_settings
        if allocation.active and allocation_settings is not None:
            lines.append(
                f"Allocation: "
                f"{difficulty_name(allocation_settings.moon_allocation_difficulty)}/"
                f"{coin_policy_name(allocation_settings.moon_coin_policy)}"
            )
        else:
            lines.append("Allocation: Off")
        if allocation.failure is not None:
            lines.append(f"Failure: {allocation.failure.message}")
        elif allocation.summaries:
            for kingdom, summary in allocation.summaries.items():
                special = ""
                if summary.special_kind != 0:
                    special = (
                        f" | {summary.special_kind}="
                        f"{summary.special_capacity}/{summary.special_minimum}"
                    )
                lines.append(
                    f"  {kingdom}: entries={summary.assigned_entries} "
                    f"value={summary.assigned_value} "
                    f"minimum={summary.minimum_value}"
                    f"{special}"
                )
        else:
            lines.append("  Allocation: Off")
        lines.append(f"Role layout hash: {allocation.role_layout_hash}")
        lines.append("")
    lines.append("=== Moon Placements by Final Location ===")
    for kingdom in sorted({moon.kingdom for moon in world.moons.values() if moon.moon_id in placements}):
        lines.append("")
        lines.append(f"{kingdom}:")
        for location in sorted(
            [moon for moon in world.moons.values() if moon.kingdom == kingdom and moon.moon_id in placements],
            key=lambda moon: (moon.stage, moon.moon_name, moon.moon_id),
        ):
            item = world.moons[placements[location.moon_id]]
            suffix = unlock_suffix(world, item)
            lines.append(
                f"  {item.moon_name} - {item.credit_kingdom}{suffix} "
                f"@ {location.moon_name}"
            )

    def entrance_has_forward_exit(link: EntranceLink) -> bool:
        # A sub-area chains onward only when it has a far exit of its own (same
        # condition the C++ chain-fill shuffle and resolveExit use).
        return entrance_has_far_door(link)

    def describe_entrance_chain(first: EntranceLink, first_is_home_warp: bool) -> str:
        # Follow the far-exit chain: entering a sub-area whose far exit is
        # remapped leads into the next sub-area, and so on until a sub with no
        # far exit (dead end), an overworld surface, or a loop.
        parts: list[str] = []
        visited: set[int] = set()
        destination: EntranceLink | None = first
        is_home_warp = first_is_home_warp
        while destination:
            parts.append(describe_entrance_destination(world, destination, is_home_warp))
            if is_home_warp or not destination.sub_stage:
                break  # surfaced at an overworld
            if not entrance_has_forward_exit(destination):
                parts[-1] += " [dead end]"
                break
            if destination.link_index in visited:
                parts[-1] += " [loops]"
                break
            visited.add(destination.link_index)
            mapped = entrances_by_source.get(destination.link_index)
            next_index = mapped.destination_index if mapped else destination.link_index
            if next_index == destination.link_index:
                # Identity mapping (non-randomized link): the far exit is vanilla
                # and surfaces back at its own home overworld.
                parts.append(stage_display(world, destination.home_stage))
                break
            is_home_warp = mapped.is_home_warp if mapped else False
            destination = entrance_by_index.get(next_index)
        return " -> ".join(parts)

    lines.append("")
    lines.append("=== Entrance Randomizer ===")

    # The doors the fill chose, in the order it chose them. Deliberately its own
    # block rather than folded into the itinerary: these carry the CONSTRUCTION
    # sphere counter, which is a different numbering from the playthrough
    # spheres (that is a second, independent replay).
    if result.entrance_wire_steps:
        lines.append("")
        lines.append("--- Doors chosen during placement ---")
        lines.append(
            "  Listed in the order the fill wired them. Any door not listed here"
        )
        lines.append(
            "  was paired by the leftover pass once placement finished."
        )
        last_sphere = None
        for step in result.entrance_wire_steps:
            if step.sphere != last_sphere:
                lines.append(f"  Sphere {step.sphere}:")
                last_sphere = step.sphere
            source = world.entrances[entrance_rando_module.door_link(step.source_door)]
            target = world.entrances[entrance_rando_module.door_link(step.target_door)]
            source_stage = (
                source.home_stage
                if entrance_rando_module.door_is_home_side(step.source_door)
                else source.sub_stage
            )
            target_stage = (
                target.home_stage
                if entrance_rando_module.door_is_home_side(step.target_door)
                else target.sub_stage
            )
            lines.append(
                f"    {stage_display(world, source_stage)} "
                f"({entrance_rando_module.door_slot(step.source_door).name.lower()}) -> "
                f"{stage_display(world, target_stage)} "
                f"({entrance_rando_module.door_slot(step.target_door).name.lower()})"
                f"  [{step.door_class.name.lower()}, {step.intent}]"
            )

    current_home = None
    for entrance in sorted(
        [link for link in world.entrances if link.status != "excluded"],
        key=lambda link: (link.home_stage, link.link_index),
    ):
        if entrance.home_stage != current_home:
            current_home = entrance.home_stage
            lines.append("")
            lines.append(f"{stage_display(world, current_home)}:")
        mapped = entrances_by_source.get(entrance.link_index)
        destination = entrance_by_index.get(mapped.destination_index) if mapped else entrance
        if not destination:
            continue
        lines.append(
            f"  {stage_display(world, entrance.home_stage)} {entrance.home_entrance_in} -> "
            f"{describe_entrance_chain(destination, mapped.is_home_warp if mapped else False)}"
        )

    lines.append("")
    lines.append("=== Painting Links ===")
    active_paintings = [painting for painting in world.painting_links if painting.status != "excluded"]
    if not active_paintings:
        lines.append("No painting links are defined.")
    for painting in active_paintings:
        arrow = "<->" if painting.bidirectional else "->"
        lines.append(
            f"  {describe_painting_node(world, painting.source_node_id)} "
            f"{arrow} {describe_painting_node(world, painting.destination_node_id)}"
        )

    lines.append("")
    lines.append("=== Enemy/Capture Assignment ===")
    if world.enemy_swap_config is None or not world.enemy_swap_assignment:
        lines.append("Enemy/Capture Swap is disabled.")
    else:
        lines.append("Capture Graph witnesses (target@scenario:rule):")
        if world.enemy_swap_witnesses:
            lines.extend(f"  {witness}" for witness in world.enemy_swap_witnesses)
        else:
            lines.append("  No Capture Graph rule needed placing.")
        lines.append("Changed placements:")
        changed = 0
        for placement, entity_index in zip(
            world.enemy_swap_config.placements,
            world.enemy_swap_assignment,
        ):
            if entity_index == placement.entity:
                continue
            if entity_index == DELETED_PLACEMENT_ENTITY:
                lines.append(
                    f"  {placement.stage}:{placement.object_id} "
                    f"({placement.unit_config_name}) -> [deleted]"
                )
                changed += 1
                continue
            if entity_index < 0:
                continue
            entity = world.enemy_swap_config.entities[entity_index]
            lines.append(
                f"  {placement.stage}:{placement.object_id} "
                f"({placement.unit_config_name}) -> "
                f"{entity.friendly_name} ({entity.name})"
            )
            changed += 1
        if changed == 0:
            lines.append("  No placements changed.")

    lines.append("")
    lines.append("=== Suggested Progress Path ===")
    if not result.path:
        lines.append("No required progress placements were needed or the graph could not prove a path.")
    for step in result.path:
        item = world.moons[step.item_id]
        location = world.moons[step.location_id]
        unlocks = f" | unlocks: {', '.join(step.unlocked_tokens)}" if step.unlocked_tokens else ""
        lines.append(
            f"{step.sphere:03d}. {location.kingdom}: collect {item.moon_name} "
            f"at {location.moon_name} ({step.reason}){unlocks}"
        )

    lines.append("")
    lines.append("=== Final Objective ===")
    lines.append("Proven" if result.final_objective_reached else "Not proven")
    if result.final_objective_note:
        lines.append(result.final_objective_note)

    if result.warnings:
        lines.append("")
        lines.append("=== Warnings ===")
        lines.extend(f"- {warning}" for warning in result.warnings)

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def unlock_suffix(world: LogicWorld, moon: Moon) -> str:
    tokens = [*moon.capture_unlocks, *moon.ability_unlocks]
    if not tokens:
        return ""
    names = [world.tokens.get(token).display_name if token in world.tokens else token for token in tokens]
    return f" ({', '.join(names)})"


def describe_entrance_destination(world: LogicWorld, entrance: EntranceLink, is_home_warp: bool) -> str:
    if is_home_warp:
        return f"Home Warp to {stage_display(world, entrance.home_stage)}"
    # Deep Woods is presented as its own region even though its entrances live
    # in Wooded Kingdom's overworld (mirrors the C++ spoiler).
    region = "Deep Woods" if entrance.sub_stage == "ForestWorldWoodsStage" else stage_display(world, entrance.home_stage)
    return f"{region}: {entrance.sub_stage} ({entrance.sub_entrance_in})"


def describe_painting_node(world: LogicWorld, node_id: str) -> str:
    node = world.nodes.get(node_id)
    if not node:
        return node_id
    return f"{stage_display(world, node.stage)} ({node_id})"


def stage_display(world: LogicWorld, stage: str) -> str:
    room = world.rooms.get(stage)
    if room and room.stage_display_name:
        return room.stage_display_name
    for kingdom, main_stage in MAIN_STAGE_BY_KINGDOM.items():
        if stage == main_stage:
            return kingdom
    return stage


# P-Switches, Cappy Flowers, Scarecrows and Notes: what used to be the single
# TimerChallenge ability. All four answer to settings.timer_challenge_lock.
TIMED_OBJECT_TOKENS = ("PSwitch", "CapFlower", "Scarecrow", "Notes")

# Token key -> the Movement Abilities dial that governs it. Mirrors
# AbilityRando's isMovementAbilityId/isMovementAbilityInPool: an ability listed
# here is withheld only when its own dial asks, whatever Locked Abilities says.
#
# SingleJump, Wallet, Paintings and OdysseyTravel are here too: each answers to
# its own Bonus Abilities dial (AbilityRando's isDialAbilityId) and is granted
# whenever that dial is off.
MOVEMENT_ABILITY_TOKENS = (
    "MoonLowGravity", "Swim", "Grab", "Jaxi", "Bike", "RocketFlower", "NpcTalk",
    "Pipe2D", "PSwitch", "CapFlower", "Scarecrow", "Notes", "SingleJump", "Wallet",
    "Paintings", "OdysseyTravel",
)


def movement_ability_in_pool(settings: "LogicSettings", token: str) -> bool:
    """Whether this Movement Ability is a reward the fill has to place."""
    if token == "MoonLowGravity":
        return settings.moon_gravity == "ability_lock"
    if token == "Swim":
        return settings.swim_lock
    if token == "Grab":
        return settings.grab_lock
    if token == "Jaxi":
        return settings.jaxi_lock
    if token == "Bike":
        return settings.scooter_lock
    if token == "RocketFlower":
        return settings.rocket_flower_lock
    if token == "NpcTalk":
        return settings.npc_talk_lock
    if token == "Pipe2D":
        return settings.pipe_2d_lock
    # The four timed-object abilities (split from the old TimerChallenge) share
    # the one Locked Timer Challenges dial.
    if token in TIMED_OBJECT_TOKENS:
        return settings.timer_challenge_lock
    if token == "SingleJump":
        return settings.jump_lock
    if token == "Wallet":
        return settings.wallet_lock
    if token == "Paintings":
        return settings.paintings_lock
    if token == "OdysseyTravel":
        return settings.odyssey_travel_lock
    return False


# The travel Bonus Abilities gate structure rather than authored requirements,
# so they are asked about directly. Both read "held" under No Logic (which drops
# ability requirements wholesale) and when the token is missing from the tables,
# like MoonRando's hasPaintingsTravel / hasOdysseyTravel.
def has_painting_travel(settings: "LogicSettings", tokens: set[str], world: "LogicWorld") -> bool:
    return settings.no_logic or "Paintings" not in world.tokens or "Paintings" in tokens


def has_odyssey_travel(settings: "LogicSettings", tokens: set[str], world: "LogicWorld") -> bool:
    return settings.no_logic or "OdysseyTravel" not in world.tokens or "OdysseyTravel" in tokens


def odyssey_home_kingdom(settings: "LogicSettings") -> str:
    """The kingdom reachable without the Odyssey: KingdomRando::getStartingWorldId."""
    if settings.kingdom_tiers and settings.kingdom_tiers[0]:
        return settings.kingdom_tiers[0][0]
    return "Cap Kingdom"


def movement_ability_granted(settings: "LogicSettings", token: str) -> bool:
    """Whether the settings hand this Movement Ability over from the start.

    Deliberately not the negation of movement_ability_in_pool: low gravity under
    either moon-count mode is in neither set, because it is earned from a moon
    total rather than granted or placed.
    """
    if token not in MOVEMENT_ABILITY_TOKENS:
        return False
    if token == "MoonLowGravity":
        return settings.moon_gravity == "unlocked"
    return not movement_ability_in_pool(settings, token)


def is_moon_pool_eligible(moon: Moon, capture_rando_enabled: bool, ability_rando_enabled: bool) -> bool:
    # Achievement (Toadette) moons are the only excluded category. Hint-art moons and
    # the special kingdoms' moons are always in the pool; when a special kingdom's
    # feature toggle is off, its moon items pay filler coins at runtime instead.
    if moon.uid == 0 or moon.obj_id < 0:
        return False
    if moon.is_toadette:
        return False
    return True


def apply_default_bidirectionality(edges: list[RouteEdge]) -> list[RouteEdge]:
    for edge in edges:
        has_reverse = any(
            candidate is not edge
            and candidate.from_node_id == edge.to_node_id
            and candidate.to_node_id == edge.from_node_id
            for candidate in edges
        )
        edge.bidirectional = not has_reverse
    return edges


def normalize_route_difficulty(value: str, preserve_invalid: bool = True) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in ROUTE_DIFFICULTY_RANKS:
        return normalized
    if normalized in {"easy", "low"}:
        return ROUTE_DIFFICULTY_CASUAL
    if normalized in {"medium", "mid"}:
        return ROUTE_DIFFICULTY_ADVANCED
    if normalized == "hard":
        return ROUTE_DIFFICULTY_EXPERT
    if normalized in {"glitch", "glitches"}:
        return ROUTE_DIFFICULTY_GLITCHED
    if preserve_invalid and normalized:
        return normalized
    return ROUTE_DIFFICULTY_CASUAL


def normalize_route_difficulty_field(value: str, requirement_expr: str, token_set: Iterable[str]) -> str:
    requirement = parse_requirement(requirement_expr, token_set)
    option_count = len(requirement.alternatives) if requirement.mode == "custom" else 1
    difficulties = route_option_difficulties(value, option_count)
    if all(difficulty == difficulties[0] for difficulty in difficulties):
        return difficulties[0]
    return ";".join(difficulties)


def route_difficulty_allowed(route_difficulty: str, logic_difficulty: str) -> bool:
    route_rank = ROUTE_DIFFICULTY_RANKS.get(normalize_route_difficulty(route_difficulty, preserve_invalid=False), 0)
    logic_rank = ROUTE_DIFFICULTY_RANKS.get(normalize_route_difficulty(logic_difficulty, preserve_invalid=False), 0)
    return route_rank <= logic_rank


def route_option_difficulties(value: str, option_count: int) -> list[str]:
    count = max(1, option_count)
    parts = [
        normalize_route_difficulty(part)
        for part in str(value or "").split(";")
        if part.strip()
    ]
    if not parts:
        return [ROUTE_DIFFICULTY_CASUAL] * count
    if len(parts) == 1:
        return parts * count
    return [
        parts[index] if index < len(parts) else ROUTE_DIFFICULTY_CASUAL
        for index in range(count)
    ]


def route_option_difficulty(value: str, option_index: int) -> str:
    parts = [
        normalize_route_difficulty(part)
        for part in str(value or "").split(";")
        if part.strip()
    ]
    if not parts:
        return ROUTE_DIFFICULTY_CASUAL
    if len(parts) == 1:
        return parts[0]
    if 0 <= option_index < len(parts):
        return parts[option_index]
    return ROUTE_DIFFICULTY_CASUAL


def requirement_option_count(requirement: Requirement) -> int:
    return max(1, len(requirement.alternatives) if requirement.mode == "custom" else 1)


def extend_top_scenario(mask: int) -> int:
    """Make the highest checked scenario open-ended ("sticky top").

    Authored option_scenarios list the scenarios a path works in. Anything at or
    above the HIGHEST checked scenario stays available, because a route that
    still works at the last scenario an author ticked has no reason to close
    later. Gaps BELOW that top are preserved: they are deliberate (Metro excludes
    scenario 3 for its festival state, Luncheon and Sand exclude 2), and filling
    them would silently re-open routes the author shut.

    This replaces the old MAX_EDITOR_SCENARIO hack, which ignored the mask
    entirely above scenario 5 because the editor could not express 6+. The editor
    now exposes every scenario a kingdom can reach, so the mask is honoured at
    all scenarios and the top simply never closes. Mask 0 stays unrestricted.
    """
    if mask <= 0:
        return 0
    top = mask.bit_length() - 1
    for bit in range(top, SCENARIO_BIT_LIMIT):
        mask |= 1 << bit
    return mask


def option_scenario_masks(value: str, option_count: int) -> tuple[int, ...]:
    """Parse editor option scenarios.

    Commas separate scenarios for one requirement alternative; semicolons
    separate alternatives. A single group applies to every alternative, matching
    the graph editor. Mask 0 means unrestricted.

    Bit N is scenario N (1-based ScenarioNo), matching scenario_mask_contains
    here and MoonRando::scenarioMaskContains. The parsed mask is passed through
    extend_top_scenario, so every consumer - this runner, the generated
    LogicData.h, and the tracker - sees the same sticky-top semantics without
    needing a special case of its own.
    """
    count = max(1, option_count)
    raw = str(value or "").strip()
    if not raw:
        return (0,) * count

    groups = raw.split(";")

    def parse_group(group: str) -> int:
        mask = 0
        for part in group.split(","):
            scenario = parse_int(part.strip(), -1)
            if 0 <= scenario < 32:
                mask |= 1 << scenario
        return extend_top_scenario(mask)

    parsed = [parse_group(group) for group in groups]
    if len(parsed) == 1:
        return (parsed[0],) * count
    return tuple(parsed[index] if index < len(parsed) else 0 for index in range(count))


def combined_option_scenario_mask(masks: Iterable[int]) -> int:
    combined = 0
    saw_mask = False
    for mask in masks:
        saw_mask = True
        if mask == 0:
            return 0
        combined |= mask
    return combined if saw_mask else 0


def option_scenario_allowed(masks: tuple[int, ...], option_index: int, scenario: int) -> bool:
    # No scenario ceiling here: the masks are already sticky-topped by
    # extend_top_scenario, so a high scenario is allowed because the mask says
    # so, not because we gave up on checking it.
    if not masks or scenario < 0:
        return True
    index = option_index if len(masks) > 1 else 0
    if index < 0 or index >= len(masks):
        return True
    mask = masks[index]
    return mask == 0 or scenario_mask_contains(mask, scenario)


def any_option_scenario_allowed(masks: tuple[int, ...], scenario: int) -> bool:
    return not masks or any(option_scenario_allowed(masks, index, scenario) for index in range(len(masks)))


def requirement_satisfied_for_scenario(
    requirement: Requirement,
    masks: tuple[int, ...],
    current_scenario: int,
    state: LogicState,
    world: LogicWorld,
    stage: str | None = None,
    reachable_nodes: set[str] | None = None,
) -> bool:
    if requirement.mode in ("unset", "free"):
        return option_scenario_allowed(masks, 0, current_scenario)
    if requirement.mode == "impossible":
        return False
    if requirement.mode == "raw":
        return world.treat_raw_requirements_as_free and option_scenario_allowed(
            masks, 0, current_scenario
        )
    check_nodes = requirement.has_node_requirements and reachable_nodes is not None
    check_hp = requirement.has_min_hp_requirements
    check_death = requirement.has_death_requirements
    return any(
        option_scenario_allowed(masks, index, current_scenario)
        and world.is_requirement_alternative_enabled(stage, alternative)
        and (not check_nodes or requirement.node_alternative_satisfied(index, reachable_nodes))
        and (not check_hp or requirement.min_hp_alternative_satisfied(index, world))
        and (not check_death or requirement.death_alternative_satisfied(index, world))
        and all(state.has_token(world.remap_token(stage, token), world) for token in alternative)
        for index, alternative in enumerate(requirement.alternatives)
    )


def missing_requirement_tokens_for_scenario(
    requirement: Requirement,
    masks: tuple[int, ...],
    current_scenario: int,
    state: LogicState,
    world: LogicWorld,
    stage: str | None = None,
    reachable_nodes: set[str] | None = None,
) -> set[str]:
    if requirement.mode != "custom":
        return set()
    check_nodes = requirement.has_node_requirements and reachable_nodes is not None
    check_hp = requirement.has_min_hp_requirements
    check_death = requirement.has_death_requirements
    return {
        remapped
        for index, alternative in enumerate(requirement.alternatives)
        if option_scenario_allowed(masks, index, current_scenario)
        and world.is_requirement_alternative_enabled(stage, alternative)
        and (not check_nodes or requirement.node_alternative_satisfied(index, reachable_nodes))
        and (not check_hp or requirement.min_hp_alternative_satisfied(index, world))
        and (not check_death or requirement.death_alternative_satisfied(index, world))
        for token in alternative
        for remapped in (world.remap_token(stage, token),)
        if not state.has_token(remapped, world)
    }


CAPTURE_DIFFICULTY_NAMES = (
    ROUTE_DIFFICULTY_CASUAL,
    ROUTE_DIFFICULTY_ADVANCED,
    ROUTE_DIFFICULTY_EXPERT,
    ROUTE_DIFFICULTY_GLITCHED,
)


def alternative_difficulty(requirement) -> str:
    return CAPTURE_DIFFICULTY_NAMES[
        max(0, min(len(CAPTURE_DIFFICULTY_NAMES) - 1, requirement.difficulty))
    ]


def alternative_open(
    requirement,
    current_scenario: int,
    logic_difficulty: str,
    reachable_nodes: set[str] | None,
) -> bool:
    """Scenario, difficulty and place checks for one Capture Graph
    alternative -- everything except its tokens and objects."""
    if not option_scenario_allowed(
        (requirement.scenario_mask,), 0, current_scenario
    ):
        return False
    if not route_difficulty_allowed(
        alternative_difficulty(requirement), logic_difficulty
    ):
        return False
    if reachable_nodes is not None and any(
        node not in reachable_nodes for node in requirement.extra_nodes
    ):
        return False
    return True


def requirement_has_eligible_difficult_option(
    edge: RouteEdge,
    current_scenario: int,
    logic_difficulty: str,
    reachable_nodes: set[str] | None = None,
    world: "LogicWorld | None" = None,
) -> bool:
    """Whether this evaluation offers a scenario-eligible alternative harder than
    casual yet still allowed. Only then does Prioritize Difficult Movement ignore
    the casual alternatives: Advanced never consults Expert methods, while Expert
    keeps Advanced ones and Glitched keeps both. A Capture Graph alternative
    only counts when its objects really are the capture this seed, so masking
    never leaves a route that isn't physically there. Mirrors MoonRando.cpp
    hasEligibleDifficultOption."""
    requirement = edge.requirement
    option_count = (
        len(requirement.alternatives) if requirement.mode == "custom" else 1
    )
    check_nodes = requirement.has_node_requirements and reachable_nodes is not None
    for index in range(option_count):
        difficulty = route_option_difficulty(edge.difficulty, index)
        if difficulty == ROUTE_DIFFICULTY_CASUAL:
            continue
        if not route_difficulty_allowed(difficulty, logic_difficulty):
            continue
        if check_nodes and not requirement.node_alternative_satisfied(index, reachable_nodes):
            continue
        # A harder option the player lacks the health for cannot stand in for
        # the casual ones either.
        if requirement.has_min_hp_requirements \
                and not requirement.min_hp_alternative_satisfied(index, world):
            continue
        if requirement.has_death_requirements \
                and not requirement.death_alternative_satisfied(index, world):
            continue
        if option_scenario_allowed(
            edge.option_scenario_masks, index, current_scenario
        ):
            return True
    if world is not None and requirement.mode == "custom":
        for alternative in world.capture_alternatives(edge):
            if alternative.difficulty == 0:
                continue
            if alternative_open(alternative, current_scenario,
                                logic_difficulty, reachable_nodes) \
                    and world.alternative_objects_match(
                        alternative, current_scenario):
                return True
    return False


def missing_route_requirement_tokens(
    edge: RouteEdge,
    current_scenario: int,
    state: LogicState,
    world: LogicWorld,
    logic_difficulty: str,
    prioritize_difficult: bool = False,
    difficult_tokens: set[str] | None = None,
    reachable_nodes: set[str] | None = None,
) -> set[str]:
    """Edge-aware counterpart to route_requirement_satisfied for item search.

    When ``difficult_tokens`` is given, tokens missing on harder-than-casual
    alternatives are also collected there (the sphere-expansion priority tier
    for Prioritize Difficult Movement)."""
    requirement = edge.requirement
    if requirement.mode != "custom":
        return set()
    missing: set[str] = set()
    stage = world.edge_stage(edge)
    skip_casual = prioritize_difficult and requirement_has_eligible_difficult_option(
        edge, current_scenario, logic_difficulty, reachable_nodes, world
    )
    check_nodes = requirement.has_node_requirements and reachable_nodes is not None

    def note(token: str, difficult_option: bool) -> None:
        missing.add(token)
        if difficult_tokens is not None and difficult_option:
            difficult_tokens.add(token)

    for index, alternative in enumerate(requirement.alternatives):
        if not option_scenario_allowed(
            edge.option_scenario_masks, index, current_scenario
        ):
            continue
        option_difficulty = route_option_difficulty(edge.difficulty, index)
        if not route_difficulty_allowed(option_difficulty, logic_difficulty):
            continue
        if skip_casual and option_difficulty == ROUTE_DIFFICULTY_CASUAL:
            continue
        # An option still waiting on a node the player cannot reach yet is not
        # opened by any item, so its tokens are not useful progression here.
        if check_nodes and not requirement.node_alternative_satisfied(index, reachable_nodes):
            continue
        # Nor is one the player lacks the health for: no item raises it here.
        if requirement.has_min_hp_requirements \
                and not requirement.min_hp_alternative_satisfied(index, world):
            continue
        if requirement.has_death_requirements \
                and not requirement.death_alternative_satisfied(index, world):
            continue
        difficult_option = option_difficulty != ROUTE_DIFFICULTY_CASUAL
        for token in alternative:
            entry = world.tokens.get(token)
            if (
                world.captures_unreliable
                and entry is not None
                and entry.token_type == "capture"
            ):
                target_stage = world.capture_target_stage(edge)
                from enemy_swap import is_stage_locked_capture

                if world.is_capture_reliable(target_stage, token) \
                        or is_stage_locked_capture(target_stage, token):
                    if not state.has_token(token, world):
                        note(token, difficult_option)
                elif world.capture_objects_match(edge, token, current_scenario) \
                        and not state.has_token(token, world):
                    # Only worth an item when the objects really are the
                    # capture this seed; otherwise no item opens the option.
                    note(token, difficult_option)
                continue
            remapped = world.remap_token(stage, token)
            if not state.has_token(remapped, world):
                note(remapped, difficult_option)

    for alternative in world.capture_alternatives(edge):
        if not alternative_open(alternative, current_scenario,
                                logic_difficulty, reachable_nodes):
            continue
        if skip_casual and alternative.difficulty == 0:
            continue
        if not world.alternative_objects_match(alternative, current_scenario):
            continue
        difficult_option = alternative.difficulty != 0
        if not state.has_token(alternative.capture_token, world):
            note(alternative.capture_token, difficult_option)
        for token in alternative.extra_tokens:
            remapped = world.remap_token(stage, token)
            if not state.has_token(remapped, world):
                note(remapped, difficult_option)
    return missing


def route_requirement_satisfied(
    edge: RouteEdge,
    state: LogicState,
    world: LogicWorld,
    logic_difficulty: str,
    current_scenario: int,
    prioritize_difficult: bool = False,
    reachable_nodes: set[str] | None = None,
) -> bool:
    requirement = edge.requirement
    if requirement.mode in ("unset", "free"):
        return option_scenario_allowed(edge.option_scenario_masks, 0, current_scenario) and route_difficulty_allowed(
            route_option_difficulty(edge.difficulty, 0), logic_difficulty
        )
    if requirement.mode == "impossible":
        return False
    if requirement.mode == "raw":
        return (
            world.treat_raw_requirements_as_free
            and option_scenario_allowed(edge.option_scenario_masks, 0, current_scenario)
            and route_difficulty_allowed(route_option_difficulty(edge.difficulty, 0), logic_difficulty)
        )

    edge_stage = world.edge_stage(edge)
    skip_casual = prioritize_difficult and requirement_has_eligible_difficult_option(
        edge, current_scenario, logic_difficulty, reachable_nodes, world
    )
    check_nodes = requirement.has_node_requirements and reachable_nodes is not None
    for index, alternative in enumerate(requirement.alternatives):
        if not option_scenario_allowed(edge.option_scenario_masks, index, current_scenario):
            continue
        option_difficulty = route_option_difficulty(edge.difficulty, index)
        if not route_difficulty_allowed(option_difficulty, logic_difficulty):
            continue
        if skip_casual and option_difficulty == ROUTE_DIFFICULTY_CASUAL:
            continue
        if check_nodes and not requirement.node_alternative_satisfied(index, reachable_nodes):
            continue
        if requirement.has_min_hp_requirements \
                and not requirement.min_hp_alternative_satisfied(index, world):
            continue
        if requirement.has_death_requirements \
                and not requirement.death_alternative_satisfied(index, world):
            continue
        if all(
            world.logic_capture_satisfied(edge, token, state, current_scenario)
            if (
                world.captures_unreliable
                and world.tokens.get(token) is not None
                and world.tokens[token].token_type == "capture"
            )
            else state.has_token(world.remap_token(edge_stage, token), world)
            for token in alternative
        ):
            return True

    # Capture Graph alternatives: extra OR options that exist only when the
    # enemy randomizer really put their capture on their objects this seed.
    for alternative in world.capture_alternatives(edge):
        if not alternative_open(alternative, current_scenario,
                                logic_difficulty, reachable_nodes):
            continue
        if skip_casual and alternative.difficulty == 0:
            continue
        if not state.has_token(alternative.capture_token, world):
            continue
        if not all(
            state.has_token(world.remap_token(edge_stage, token), world)
            for token in alternative.extra_tokens
        ):
            continue
        if world.alternative_objects_match(alternative, current_scenario):
            return True
    return False


def find_multi_overworld_stages(rooms: Iterable[Room]) -> set[str]:
    stages_by_kingdom: dict[str, list[str]] = {}
    for room in rooms:
        if room.area_scope != "overworld":
            continue
        stages_by_kingdom.setdefault(room.kingdom, []).append(room.stage)

    return {
        stage
        for stages in stages_by_kingdom.values()
        if len(stages) > 1
        for stage in stages
    }


def node_uses_scenario_floor(node: LogicNode) -> bool:
    return node.node_type in {
        "stage_start",
        "home_entrance",
        "substage_entrance",
        "checkpoint",
        "custom_place",
        "stage_change",
    }


def is_princess_peach_moon(moon: Moon) -> bool:
    name = moon.moon_name.strip()
    return name.startswith("Peach in ") or name == "Princess Peach, Home Again!"


def safe_scenario_floor(value: str) -> int | None:
    values = sorted({parse_int(part, -1) for part in split_semicolon(value) if parse_int(part, -1) >= 0})
    return safe_scenario_floor_from_values(values)


def safe_scenario_floor_for_kingdom(kingdom: str, value: str) -> int | None:
    raw_values = [
        scenario
        for scenario in (parse_int(part, -1) for part in split_semicolon(value))
        if scenario >= 0
    ]
    if not raw_values:
        return None

    max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom)
    values = sorted({
        scenario
        for scenario in raw_values
        if (max_scenario is None or scenario <= max_scenario) and not is_scenario_blocked(kingdom, scenario)
    })
    if not values:
        return (max_scenario + 1) if max_scenario is not None else None
    return safe_scenario_floor_from_values(
        values, lambda scenario: is_scenario_floor_gap(kingdom, scenario)
    )


def min_scenario_floor_for_kingdom(kingdom: str, value: str) -> int | None:
    raw_values = [
        scenario
        for scenario in (parse_int(part, -1) for part in split_semicolon(value))
        if scenario >= 0
    ]
    if not raw_values:
        return None

    max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom)
    values = sorted({
        scenario
        for scenario in raw_values
        if (max_scenario is None or scenario <= max_scenario) and not is_scenario_blocked(kingdom, scenario)
    })
    if not values:
        return (max_scenario + 1) if max_scenario is not None else None
    return values[0]


def node_scenario_floor_for_kingdom(node_type: str, kingdom: str, value: str) -> int | None:
    if node_type == "checkpoint":
        return min_scenario_floor_for_kingdom(kingdom, value)
    return safe_scenario_floor_for_kingdom(kingdom, value)


def randomized_subarea_moon_rock_stages(
    moon_rows: Iterable[dict[str, str]],
    entrance_rows: Iterable[dict[str, str]],
) -> set[str]:
    """Return shuffled subareas whose room mixes ordinary and Moon Rock moons.

    These rooms must be entered in their kingdom's Moon Rock scenario so the
    room's scenario archive exposes both moons.  Do not apply that rule to
    every subarea: most rooms either have no Moon Rock moon or are already
    correctly represented by their normal ShineInfo scenario data.
    """
    shuffled_stages = {
        row.get("sub_stage", "")
        for row in entrance_rows
        if row.get("status") == "active" and row.get("sub_stage", "")
    }
    moons_by_stage: dict[str, list[dict[str, str]]] = {}
    for row in moon_rows:
        stage = row.get("stage", "")
        if stage in shuffled_stages:
            moons_by_stage.setdefault(stage, []).append(row)

    return {
        stage
        for stage, rows in moons_by_stage.items()
        if any(row.get("shine_info_is_moon_rock", "").lower() == "true" for row in rows)
        and any(row.get("shine_info_is_moon_rock", "").lower() != "true" for row in rows)
    }


def moon_scenario_floor_for_kingdom(
    kingdom: str,
    value: str,
    advances_progression: bool,
    force_moon_rock_scenario: bool = False,
) -> int | None:
    """Story moons and scenario-advancing moons gate their own progression: the
    safe-suffix floor would demand a scenario only they can unlock (e.g. Luncheon's
    first story moon getting floor 8), so they use their earliest scenario instead.
    The scenario mask still applies at collection time."""
    if advances_progression:
        floor = min_scenario_floor_for_kingdom(kingdom, value)
    else:
        floor = safe_scenario_floor_for_kingdom(kingdom, value)

    if force_moon_rock_scenario:
        moon_rock_scenario = SCENARIO_MOON_ROCK_BY_KINGDOM.get(kingdom)
        if moon_rock_scenario is not None:
            floor = max(floor or moon_rock_scenario, moon_rock_scenario)
    return floor


def safe_scenario_floor_from_values(
    values: list[int], is_blocked=None
) -> int | None:
    """Start of the final run of scenarios in which the thing stays present.

    ``is_blocked`` matters more than it looks. The caller has ALREADY removed the
    kingdom's blocked and above-max scenarios from ``values``, so raw integer
    adjacency is the wrong contiguity test: a kingdom can never sit at a blocked
    scenario, so two survivors separated only by blocked ones are adjacent in the
    sequence the kingdom actually walks. Reading that as a gap floors the value to
    the far side of it.

    That is not hypothetical. Luncheon blocks scenarios 4, 5 and 6, and its moons
    and doors typically list [1, 2, 3, 7, 8]; raw adjacency stops at 7 and floors
    them to Luncheon's PEACE scenario. It put 32 of 68 moons and 73 of 90 door
    nodes behind post-peace when every one of them is there the moment you arrive
    - which is what made Luncheon unusable as a Kingdom Rando starting kingdom.

    Pass ``is_blocked`` whenever the kingdom is known. Without it the old raw
    adjacency is kept, which is right for a caller that has no kingdom context and
    therefore has not filtered anything out either.
    """
    if not values:
        return None

    floor = values[-1]
    for index in range(len(values) - 2, -1, -1):
        if is_blocked is None:
            adjacent = values[index] == floor - 1
        else:
            # Empty range when the two are already consecutive, so all() is True.
            adjacent = all(
                is_blocked(scenario) for scenario in range(values[index] + 1, floor)
            )
        if not adjacent:
            break
        floor = values[index]
    return floor


def scenario_mask(value: str) -> int:
    mask = 0
    for part in str(value or "").replace(",", ";").split(";"):
        scenario = parse_int(part, -1)
        if 0 <= scenario < 32:
            mask |= 1 << scenario
    return mask


def node_scenario_indices_to_scenario_no(value: str) -> str:
    """StageData-derived node scenario_indices are 0-based scenario-array indices, but
    they are compared against kingdom scenarios in 1-based ScenarioNo space (the space
    moons use via shine_info_available_scenarios). Shift index -> ScenarioNo (+1)."""
    parts = []
    for part in split_semicolon(value):
        scenario = parse_int(part, -1)
        if scenario >= 0:
            parts.append(str(scenario + 1))
    return ";".join(parts)


def scenario_mask_contains(mask: int, scenario: int) -> bool:
    return 0 <= scenario < 32 and bool(mask & (1 << scenario))


def is_scenario_blocked(kingdom: str, scenario: int) -> bool:
    max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom)
    return (
        (max_scenario is not None and scenario > max_scenario)
        or scenario in SCENARIO_BLOCKED_BY_KINGDOM.get(kingdom, set())
    )


def is_scenario_floor_gap(kingdom: str, scenario: int) -> bool:
    """A scenario the kingdom never rests at, for the safe-floor contiguity walk:
    blocked ones, plus temporary ones (Metro's festival revisit, 7) that only load
    transiently. Treating 7 as a break floored every Metro moon listed in 2/4/5/8
    to the Moon Rock scenario."""
    return is_scenario_blocked(kingdom, scenario) or scenario in SCENARIO_TEMPORARY_BY_KINGDOM.get(kingdom, set())


def normalize_scenario_target(kingdom: str, scenario: int) -> int | None:
    if scenario <= 0:
        return None
    if scenario == SCENARIO_PEACE_BY_KINGDOM.get(kingdom):
        scenario = SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom, scenario)
    max_scenario = SCENARIO_MAX_LOGIC_BY_KINGDOM.get(kingdom)
    if max_scenario is not None and scenario > max_scenario:
        scenario = max_scenario
    if is_scenario_blocked(kingdom, scenario):
        return None
    return scenario


def min_accessible_scenario(kingdom: str, value: str) -> int | None:
    values = [
        scenario
        for scenario in (parse_int(part, -1) for part in split_semicolon(value))
        if scenario > 0 and not is_scenario_blocked(kingdom, scenario)
    ]
    return min(values) if values else None


def story_sort_key(row: dict[str, str]) -> tuple[int, int, int]:
    return (
        parse_int(row.get("shine_info_hint_idx", ""), 9999),
        parse_int(row.get("shine_info_main_scenario_no", ""), 9999),
        parse_int(row.get("uid", ""), 9999),
    )


def infer_story_progression(rows: list[dict[str, str]]) -> tuple[dict[str, int], dict[str, int]]:
    by_kingdom: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        if "ShineFlag_Story" not in row.get("flags", ""):
            continue
        by_kingdom.setdefault(row.get("kingdom", ""), []).append(row)

    story_order: dict[str, int] = {}
    story_move_to: dict[str, int] = {}
    for kingdom, story_rows in by_kingdom.items():
        ordered = sorted(story_rows, key=story_sort_key)
        for index, row in enumerate(ordered):
            moon_id = row.get("moon_id", "")
            if not moon_id:
                continue
            story_order[moon_id] = index
            if index + 1 < len(ordered):
                target = min_accessible_scenario(kingdom, ordered[index + 1].get("shine_info_available_scenarios", ""))
            else:
                target = SCENARIO_POSTGAME_BY_KINGDOM.get(kingdom)
            normalized = normalize_scenario_target(kingdom, target or -1)
            if normalized is not None:
                story_move_to[moon_id] = normalized
    return story_order, story_move_to


def split_semicolon(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def count_story_moons(moons: Iterable[Moon]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for moon in moons:
        if moon.is_story:
            totals[moon.kingdom] = totals.get(moon.kingdom, 0) + 1
    return totals


def previous_kingdom(kingdom: str, order: list[str]) -> str | None:
    try:
        index = order.index(kingdom)
    except ValueError:
        return None
    if index <= 0:
        return None
    return order[index - 1]


def is_any_cap_throw_derived(token: "LogicToken | None") -> bool:
    """A derived token held while any cap throw is (AnyThrow)."""
    return (
        token is not None
        and token.token_type == "derived"
        and token.requires_any_cap_throw
    )


def normalize_prerequisite(prerequisite: str) -> str:
    if not prerequisite or prerequisite == "kNoPrerequisite":
        return ""
    if prerequisite.startswith("AbilityId_"):
        return prerequisite.removeprefix("AbilityId_")
    return prerequisite


def parse_bool(value: str) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def parse_int(value: str, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def parse_optional_int(value: str) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def make_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate graph-aware SMO randomizer logic output.")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--input", type=Path, default=Path(__file__).parent / "templates")
    parser.add_argument("--project", type=Path, help="Logic editor project JSON export.")
    parser.add_argument("--output-json", type=Path, default=Path("logic/out/logic_result.json"))
    parser.add_argument("--spoiler", type=Path, default=Path("logic/out/SpoilerLog.txt"))
    parser.add_argument("--no-entrance-rando", action="store_true")
    parser.add_argument("--no-capture-rando", action="store_true")
    parser.add_argument("--no-ability-rando", action="store_true")
    parser.add_argument(
        "--moon-allocation",
        choices=("off", "easy", "vanilla", "hard", "expert", "max"),
        default="off",
        help="Enable full moon allocation at the selected difficulty",
    )
    parser.add_argument(
        "--moon-coin-policy",
        choices=("vanilla", "standard", "ability-rush"),
        default="vanilla",
        help="Destination policy for classified Moon Coin items",
    )
    parser.add_argument("--moon-rock-keys", action="store_true",
                        help="Moon Rock Keys are on (host-unmodelled; warns rather than "
                             "silently disagreeing with the runtime)")
    parser.add_argument("--toadette-medal-mode", action="store_true",
                        help="Toadette Medal mode: pins the Peach castle door to vanilla")
    parser.add_argument("--enemy-swap", action="store_true",
                        help="Resolve Enemy/Capture Swap placements and capture gates")
    parser.add_argument("--npc-swap", type=int, choices=(0, 1, 2), default=0,
                        help="NPC swap mode: 0 off, 1 NPCs only, 2 NPCs or combat")
    parser.add_argument("--prop-swap", type=int, choices=(0, 1, 2, 3), default=0,
                        help="Prop swap mode: 0 off, 1 props, 2 props/combat, "
                             "3 props/combat with 25% deletion")
    parser.add_argument("--prop-swap-chance", type=int, default=0,
                        help="Prop participation percentage (0-100)")
    parser.add_argument("--alternative-capture-chance", type=int, default=50,
                        help="percent chance a capture-free connection or moon "
                             "gets one of its Capture Graph alternatives placed")
    parser.add_argument("--two-d-swap", action="store_true",
                        help="Shuffle 2D section enemies among themselves")
    parser.add_argument("--keep-critical-captures", action="store_true",
                        help="Keep configured logic capture sources vanilla under Enemy/Capture Swap")
    parser.add_argument("--logic-difficulty", choices=ROUTE_DIFFICULTY_LEVELS, default=ROUTE_DIFFICULTY_CASUAL)
    parser.add_argument("--logic-max-hp", type=int, default=VANILLA_MAX_HP, metavar="HP",
                        help="Maximum health credited to MinHp route options (default 3, the base "
                             "game; pass the Starting Health for a Health Upgrades run, 1 for Extreme)")
    parser.add_argument("--exclude-death-options", action="store_true",
                        help="Drop RequiresDeath route/moon options, as Nuzlocke and Limited Lives do")
    parser.add_argument("--all-kingdoms-start-unlocked", action="store_true",
                        help="Make every kingdom available to logic at seed start while preserving route order")
    parser.add_argument("--randomize-start-kingdom-state", action="store_true",
                        help="Use the seed-selected initial scenario for each kingdom")
    # default=None, not "standard": Settings uses "unset" to decide which axes a
    # retired --seed-style is allowed to fill in, so passing the default
    # explicitly here would make an explicit --seed-openness standard
    # indistinguishable from omitting it.
    parser.add_argument("--unlock-pacing", choices=UNLOCK_PACINGS, default=None,
                        help="How early captures and abilities enter the critical path "
                             "(default: standard)")
    parser.add_argument("--seed-openness", choices=SEED_OPENNESS_LEVELS, default=None,
                        help="How many options the seed offers, and what kind of doors "
                             "the entrance fill prefers to wire (default: standard)")
    parser.add_argument("--seed-difficulty", choices=SEED_DIFFICULTIES, default=None,
                        help="Path length, how far an unlock sits from the gate it opens, "
                             "and how much of the allowed harder movement is required "
                             "(default: standard)")
    parser.add_argument("--entrance-mode", choices=ENTRANCE_MODES, default=None,
                        help="How loading zones pair up (overrides --no-entrance-rando)")
    # Retired, accepted so existing invocations keep working.
    parser.add_argument("--prioritize-difficult-movement", action="store_true",
                        help="Retired: equivalent to --seed-difficulty hard")
    parser.add_argument("--seed-style", choices=SEED_STYLES, default=None,
                        help="Retired: resolved into the three axes above")
    parser.add_argument("--start-position", choices=START_POSITION_MODES, default="vanilla",
                        help="Where a new save opens: at the Odyssey (vanilla), at a sub-area "
                             "exit in the first kingdom (overworld), or anywhere it can walk "
                             "back from (max)")
    parser.add_argument("--starting-throws", type=int, default=1, choices=range(0, 5),
                        help="Starting cap throws (Custom starting equipment); 0 starts with none.")
    parser.add_argument("--total-moons", type=int, default=None, metavar="TARGET",
                        help="Total Moons run mode: kingdoms open from globe moons and the "
                             "chapel asks for TARGET moons in total")
    parser.add_argument("--total-moons-attempt", type=int, default=0,
                        help="Generation attempt the Total Moons globe chain is salted with")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = make_arg_parser().parse_args(argv)
    world = load_world(args.input, args.project)
    allocation_enabled = args.moon_allocation != "off"
    settings = LogicSettings(
        seed=args.seed,
        entrance_mode=(
            args.entrance_mode
            if args.entrance_mode is not None
            else ("off" if args.no_entrance_rando else "coupled")
        ),
        capture_rando=not args.no_capture_rando,
        ability_rando=not args.no_ability_rando,
        moon_reallocation_enabled=allocation_enabled,
        randomize_moon_allocation=allocation_enabled,
        moon_allocation_difficulty=(
            "vanilla" if args.moon_allocation == "off" else args.moon_allocation
        ),
        moon_coin_policy=args.moon_coin_policy,
        logic_difficulty=args.logic_difficulty,
        logic_max_hp=args.logic_max_hp,
        exclude_death_options=args.exclude_death_options,
        all_kingdoms_start_unlocked=args.all_kingdoms_start_unlocked,
        start_kingdom_state_rando=args.randomize_start_kingdom_state,
        start_position_mode=args.start_position,
        prioritize_difficult_movement=args.prioritize_difficult_movement,
        unlock_pacing=args.unlock_pacing,
        seed_openness=args.seed_openness,
        seed_difficulty=args.seed_difficulty,
        seed_style=args.seed_style,
        moon_rock_keys=args.moon_rock_keys,
        toadette_medal_mode=args.toadette_medal_mode,
        enemy_swap=args.enemy_swap,
        npc_swap=args.npc_swap,
        prop_swap=args.prop_swap,
        prop_swap_chance=max(0, min(100, args.prop_swap_chance)),
        two_d_swap=args.two_d_swap,
        alternative_capture_chance=max(0, min(100, args.alternative_capture_chance)),
        keep_critical_captures=args.keep_critical_captures,
        starting_throws=args.starting_throws,
        total_moons_target=args.total_moons,
        total_moons_attempt=args.total_moons_attempt,
    )
    result = LogicRandomizer(world, settings).randomize()
    write_json_result(args.output_json, world, result)
    write_spoiler(args.spoiler, world, result, args.seed)

    for warning in result.warnings:
        print(f"warning: {warning}")
    print(f"wrote {args.output_json}")
    print(f"wrote {args.spoiler}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
