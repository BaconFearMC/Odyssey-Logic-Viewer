"""Shared Enemy/Capture Swap data model and deterministic assignment helpers.

The curated entity catalog, generated placement inventory, authored swap
rules, and the graph-authored Capture Graph are deliberately separate:

* config/enemy_swap_entities.csv
* config/enemy_capture_map.csv
* config/enemy_swap_rules.csv
* logic/templates/capture_requirements.csv
* logic/templates/capture_requirement_objects.csv
* logic/templates/capture_locks.csv

tools/generate_enemy_swap_db.py imports this module to emit the console
database. logic/randomizer_logic.py imports it so host reachability uses the
same assignment rules. Generated files are never authoritative.
"""

from __future__ import annotations

import csv
import itertools
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
TEMPLATES_DIR = ROOT / "logic" / "templates"

U32 = 0xFFFFFFFF

# Prop targets need enough physical presence to stand on their own when moved
# away from their authored terrain.  Collisionless decorations at least one
# metre wide and very wide/shallow terrain overlays are source-only. Explicit
# gameplay props requested for the pool remain eligible despite their shape.
LARGE_COLLISIONLESS_PROP_FOOTPRINT = 1000
FLAT_WIDE_PROP_MIN_FOOTPRINT = 1000
FLAT_WIDE_PROP_MAX_HEIGHT = 600
FLAT_WIDE_PROP_ASPECT = 4
# A prop whose collision does not describe its model is the same defect twice
# over: the player walks through what they can see, and what they can see is
# nowhere near where the collision says it is. PeachWorldHomeFountain is the
# clearest case -- a 2280-unit fountain behind a 65-unit collision box -- and a
# bare model with no collision mesh at all is the degenerate version of it.
# Small collisionless actors (KickStone, BlowObjFootBall, birds) are exempt by
# size: they are physics/ambient objects, not scenery pretending to be solid.
BROKEN_COLLISION_MIN_MODEL_SPAN = 300
BROKEN_COLLISION_COVERAGE = 3
# Terrain dressing: ankle-high, and at least twice as broad as it is tall on
# both horizontal axes. Height has to be the Y axis and not simply the
# thinnest one -- a sign board, a banner and a wall poster are all thin sheets
# too, and they stand upright rather than lying on the ground.
LOW_OVERLAY_MAX_HEIGHT = 60
LOW_OVERLAY_ASPECT = 2
PROP_SHAPE_FILTER_EXCEPTIONS = frozenset({
    "CityWorldHomeFrame000",
    "CityWorldHomeSwingParts000",
    "SandWorldHomeIce000",
    "SandWorldHomeIce001",
    "SandWorldHomeIce002",
    "SandWorldHomeIce003",
    "SandWorldHomeIcePillar000",
    "SandWorldHomeIcePillar001",
    "SandWorldHomeIcePillar002",
    "SandWorldHomeIcePillar003",
    "SandWorldHomeIcePillar004",
    "CrystalBreakableIce",
    "CrystalSmallBreakableIce",
})

# Bump whenever assignment ordering, hashing, or memory eligibility changes.
ASSIGNMENT_DATA_VERSION = 14
MEMORY_DATA_VERSION = 2
ATTEMPT_SALT = 0x165667B1
DOMAIN_SALT = 0xA11CE5D2
ANY_SALT = 0x27220A95
PROP_SALT = 0xB5297A4D
PROP_DELETE_SALT = 0xD31E7E5B
PROP_DELETE_CHANCE_PERCENT = 25
SKIP_SALT = 0x7F4A9C2D
TOKEN_MIX = 0x9E3779B1
TALKATOO_SALT = 0x7A11C100
# Rolls whether a target without Logic Graph captures gets one of its
# alternative captures placed (alternative_chance). Mirrored in
# EnemySwapRando.cpp as kAlternativeSalt.
ALTERNATIVE_SALT = 0xA17E5A1D
# Scenario value meaning "whatever scenario": bonus alternatives are decided
# once for the whole seed, so every member counts as present.
BONUS_SCENARIO = -1
# EnemySwapRando.cpp walks a target's Logic Graph options plus its
# alternatives in fixed-size scratch arrays.
MAX_TARGET_CANDIDATES = 64
DISABLED_CAPTURE_TOKEN_PREFIX = "__enemy_swap_disabled__:"

# A route that names a capture token often needs a second actor on the same
# stage to be usable at all -- a Lava Bubble is only a route if the Magmato
# it bounces off is still there. When a logic route names the token, these
# companion entities are pinned vanilla in that stage ahead of the random
# fill. Mirrored by nothing on the runtime side: the pin flows into the
# emitted rules as ordinary keep rows.
COMPANION_TOKEN_ENTITIES = {"Bubble": ("Pecho",)}

POLICY_KEEP = "keep"
POLICY_RANDOMIZE = "randomize"
# Source compatibility aliases. Parsed records always use POLICY_RANDOMIZE.
POLICY_ANY = POLICY_RANDOMIZE
POLICY_LOGIC = POLICY_RANDOMIZE
LEGACY_RANDOMIZE_POLICIES = frozenset({"any", "logic", POLICY_RANDOMIZE})

MATCH_ALL = "all"
MATCH_ANY = "any"
MATCH_AT_LEAST = "at_least"
# Requires exactly 1 witness (same floor as MATCH_ANY) but additionally caps
# how many of the gate's own members may resolve to the replacement token at
# minimum_count -- once that cap is reached, the unconstrained-placement
# random fill excludes the replacement token from the domain of this gate's
# remaining members, guaranteeing no coincidental duplicate from the same
# physical pool.
MATCH_AT_MOST = "at_most"
# Logic rows only: no object in the map provides the Logic Graph capture.
MATCH_NONE = "none"
MATCH_MODES = frozenset({
    MATCH_ALL, MATCH_ANY, MATCH_AT_LEAST, MATCH_AT_MOST, MATCH_NONE,
})

REQUIREMENT_LOGIC = "logic"
REQUIREMENT_ALTERNATIVE = "alternative"
MAX_PLACEMENT_SCENARIO = 15
# Highest scenario bit a mask can carry, mirroring
# randomizer_logic.SCENARIO_BIT_LIMIT (the generated LogicData.h masks stop
# there too).
SCENARIO_BIT_LIMIT = 16

# Which source domain a spawn restriction applies to. Kept in step with the
# runtime's EnemySwapDB::SourceMask. The restrictions themselves were measured
# on console; see logic/reports/enemy_swap_audit/FINDINGS.md for where the rows
# in config/enemy_spawn_restrictions.csv came from.
SOURCE_MASK_COMBAT = 1 << 0
SOURCE_MASK_NPC = 1 << 1
SOURCE_MASK_BOTH = SOURCE_MASK_COMBAT | SOURCE_MASK_NPC

FAILURE_NONE = 0
FAILURE_UNSATISFIED_CONSTRAINTS = 1
FAILURE_WITNESS_VERIFICATION = 2
FAILURE_MEMORY_BUDGET = 3
FAILURE_SPAWN_RESTRICTED = 4

# These are deliberately conservative fallbacks for the legacy archive-only
# CSV. They are not presented as measurements: a complete stock romfs and a
# runtime audit can replace them with measured values without changing the
# evaluator or its generated ABI.
UNKNOWN_RESOURCE_BYTES = 2 * 1024 * 1024
DEFAULT_INSTANCE_BYTES = {
    "capture": (512 * 1024, 128 * 1024),
    "enemy": (384 * 1024, 96 * 1024),
    "enemy2d": (256 * 1024, 64 * 1024),
    "generator": (256 * 1024, 128 * 1024),
    "npc": (512 * 1024, 128 * 1024),
    "prop": (128 * 1024, 32 * 1024),
}

# GpuMemAllocator owns monotonic ModelUBO and ShaderOptionUBO arenas.  Unlike
# the stage heaps, allocations from these arenas are not reclaimed between
# individual actor creations, so runtime admission must leave enough room for
# the target model and for vanilla models created later in the scene.  Audit
# promotion can replace these conservative category defaults with measured
# per-target values from enemy_swap_costs.csv.
DEFAULT_GPU_BYTES = {
    "capture": (512 * 1024, 256 * 1024),
    "enemy": (384 * 1024, 192 * 1024),
    "enemy2d": (256 * 1024, 128 * 1024),
    "generator": (1024 * 1024, 512 * 1024),
    "npc": (512 * 1024, 256 * 1024),
    "prop": (256 * 1024, 128 * 1024),
}


# Chaos swap modes. Mirrors Randomizer::ChaosSwapMode in
# include/Randomizer/Randomizer.h; the values are persisted in save headers, so
# they must not be reordered. Mode 3 preserves mode 2's target pool and adds
# deterministic deletion for props.
SWAP_MODE_OFF = 0
SWAP_MODE_SAME_CATEGORY = 1
SWAP_MODE_WITH_COMBAT = 2
SWAP_MODE_WITH_DELETION = 3
NPC_SWAP_MODES = (
    SWAP_MODE_OFF, SWAP_MODE_SAME_CATEGORY, SWAP_MODE_WITH_COMBAT,
)
PROP_SWAP_MODES = NPC_SWAP_MODES + (SWAP_MODE_WITH_DELETION,)

# Mirrors EnemySwapRando::kDeletedPlacementEntity. Unlike -1 (no assignment),
# this is an intentional result: the actor factory must return no actor.
DELETED_PLACEMENT_ENTITY = -2


DEFAULT_GENERATOR_PEAK_BYTES = 4 * 1024 * 1024

DIFFICULTY_RANK = {
    "casual": 0,
    "advanced": 1,
    "expert": 2,
    "glitched": 3,
}
MAX_DIFFICULTY_RANK = max(DIFFICULTY_RANK.values())

STAGE_LOCKED_CAPTURES = frozenset({
    ("KaronWingTowerStage", "KaronWing"),
})


def is_stage_locked_capture(logic_stage: str, capture_token: str) -> bool:
    return (logic_stage, capture_token) in STAGE_LOCKED_CAPTURES


def disabled_capture_token(logic_stage: str, capture_token: str) -> str:
    return f"{DISABLED_CAPTURE_TOKEN_PREFIX}{logic_stage}:{capture_token}"


def is_disabled_capture_token(token: str) -> bool:
    return token.startswith(DISABLED_CAPTURE_TOKEN_PREFIX)


def fnv1a(text: str) -> int:
    value = 2166136261
    for byte in text.encode("utf-8"):
        value = ((value ^ byte) * 16777619) & U32
    return value


def mix(value: int) -> int:
    value = (value + 0x9E3779B9) & U32
    value = ((value ^ (value >> 16)) * 0x85EBCA6B) & U32
    value = ((value ^ (value >> 13)) * 0xC2B2AE35) & U32
    return (value ^ (value >> 16)) & U32


def swap_base(seed: int, attempt: int) -> int:
    return (seed ^ ((attempt * ATTEMPT_SALT) & U32) ^ DOMAIN_SALT) & U32


def _parse_bool(value: str) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "y")


def _parse_scenario_mask(value: str) -> int:
    value = (value or "").strip()
    if not value:
        return U32
    result = 0
    for item in value.replace("|", ";").split(";"):
        item = item.strip()
        if not item:
            continue
        try:
            scenario = int(item)
        except ValueError:
            continue
        if 0 <= scenario < 32:
            result |= 1 << scenario
    return result or U32


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _requirement_dnf(expression: str) -> list[tuple[str, ...]]:
    """Parse the graph editor's &, |, and parenthesis grammar into DNF."""
    raw = (expression or "").strip()
    if not raw or raw.lower() in {"free", "impossible"}:
        return []
    tokens: list[str] = []
    pattern = re.compile(r"\s*(@[A-Za-z0-9_:]+|[A-Za-z0-9_]+|[()&|])\s*")
    cursor = 0
    while cursor < len(raw):
        match = pattern.match(raw, cursor)
        if not match:
            raise ValueError(
                f"invalid requirement near '{raw[cursor:cursor + 12]}'"
            )
        tokens.append(match.group(1))
        cursor = match.end()
    index = 0

    def parse_primary():
        nonlocal index
        if index >= len(tokens):
            raise ValueError("unexpected end of requirement")
        token = tokens[index]
        if token == "(":
            index += 1
            node = parse_or()
            if index >= len(tokens) or tokens[index] != ")":
                raise ValueError("missing ')' in requirement")
            index += 1
            return node
        if token in {")", "&", "|"}:
            raise ValueError(f"unexpected token '{token}'")
        index += 1
        return ("token", token)

    def parse_and():
        nonlocal index
        node = parse_primary()
        while index < len(tokens) and tokens[index] == "&":
            index += 1
            node = ("and", node, parse_primary())
        return node

    def parse_or():
        nonlocal index
        node = parse_and()
        while index < len(tokens) and tokens[index] == "|":
            index += 1
            node = ("or", node, parse_and())
        return node

    ast = parse_or()
    if index != len(tokens):
        raise ValueError(f"unexpected token '{tokens[index]}'")

    def to_dnf(node) -> list[set[str]]:
        kind = node[0]
        if kind == "token":
            return [{node[1]}]
        left = to_dnf(node[1])
        right = to_dnf(node[2])
        if kind == "or":
            return left + right
        return [a | b for a in left for b in right]

    return [
        tuple(sorted(alternative))
        for alternative in to_dnf(ast)
    ]


def _requirement_dnf_split(
    expression: str,
) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """_requirement_dnf with each option split into (tokens, node ids)."""
    return [
        (
            tuple(atom for atom in alternative if not atom.startswith("@")),
            tuple(atom[1:] for atom in alternative if atom.startswith("@")),
        )
        for alternative in _requirement_dnf(expression)
    ]


def _extend_top_scenario(mask: int) -> int:
    """Make the highest checked scenario open-ended ("sticky top").

    Mirrors randomizer_logic.extend_top_scenario, which the generated
    LogicData.h option masks already go through: a route that still works at
    the last scenario an author ticked has no reason to close later. Without
    it this mirror reads the same authored column as a narrower mask than the
    runtime does and builds a different constraint set.
    """

    if mask <= 0:
        return 0
    for bit in range(mask.bit_length() - 1, SCENARIO_BIT_LIMIT):
        mask |= 1 << bit
    return mask


def _scenario_list_mask(value: str) -> int:
    """Bit N per 1-based ScenarioNo N, for a ';'/','-separated list.

    Plain membership, with no sticky top: this reads recorded scenario lists
    (a moon's shine_info_available_scenarios), not authored route options.
    """

    mask = 0
    for item in (value or "").replace(",", ";").split(";"):
        try:
            scenario = int(item.strip())
        except ValueError:
            continue
        if 0 <= scenario < 32:
            mask |= 1 << scenario
    return mask


def _restrict_option_mask(mask: int, restrict: int) -> int:
    """Narrow one option's scenario mask to `restrict`.

    Mask 0 means unrestricted, so an empty intersection cannot be written as
    0: bit 0 (ScenarioNo 0, which no kingdom ever has) stands for "no scenario
    at all" instead.
    """

    if restrict <= 0:
        return mask
    return ((mask or restrict) & restrict) or 1


def _option_scenario_masks(value: str, option_count: int) -> list[int]:
    raw = (value or "").strip()
    if not raw:
        return [0] * max(1, option_count)

    def parse_group(group: str) -> int:
        mask = 0
        for item in group.split(","):
            try:
                scenario = int(item.strip())
            except ValueError:
                continue
            if 0 <= scenario < 32:
                mask |= 1 << scenario
        return _extend_top_scenario(mask)

    parsed = [parse_group(group) for group in raw.split(";")]
    if len(parsed) == 1:
        return parsed * max(1, option_count)
    return [
        parsed[index] if index < len(parsed) else 0
        for index in range(max(1, option_count))
    ]


def _option_difficulties(value: str, option_count: int) -> list[int]:
    parsed = [
        DIFFICULTY_RANK.get(item.strip().lower(), 0)
        for item in (value or "").split(";")
        if item.strip()
    ]
    if not parsed:
        return [0] * max(1, option_count)
    if len(parsed) == 1:
        return parsed * max(1, option_count)
    return [
        parsed[index] if index < len(parsed) else 0
        for index in range(max(1, option_count))
    ]


@dataclass(frozen=True)
class SwapEntity:
    index: int
    name: str
    friendly_name: str
    class_name: str
    category: str
    capture_token: str
    swap_out: bool
    any_pool: bool
    prop_footprint: int = 0
    prop_height: int = 0
    prop_solid: bool = False
    # Raw axis extents of the collision mesh and of the model, both zero when
    # the archive has neither. Unlike footprint/height these are never a
    # clipping sphere, so a flat decal still reads as flat.
    prop_collision_axes: tuple[int, int, int] = (0, 0, 0)
    prop_model_axes: tuple[int, int, int] = (0, 0, 0)

    @property
    def prop_spatial_known(self) -> bool:
        return self.prop_footprint > 0 and self.prop_height > 0

    @property
    def combat_target(self) -> bool:
        return self.any_pool and self.category.lower() in {
            "capture", "enemy", "generator",
        }

    @property
    def menu_target(self) -> bool:
        return self.any_pool and self.category.lower() in {
            "capture", "enemy",
        }

    @property
    def prop_collision_span(self) -> int:
        return max(self.prop_collision_axes)

    @property
    def prop_model_span(self) -> int:
        return max(self.prop_model_axes)

    @property
    def prop_collision_is_broken(self) -> bool:
        """Whether the model is large and the collision does not describe it."""

        if self.prop_model_span < BROKEN_COLLISION_MIN_MODEL_SPAN:
            return False
        return (
            self.prop_collision_span * BROKEN_COLLISION_COVERAGE
            < self.prop_model_span
        )

    @property
    def prop_is_low_overlay(self) -> bool:
        """Whether the prop lies flat on the ground rather than standing on it.

        The collision box wins when the actor has one: it is what Mario stands
        on, and a manhole cover with a knee-high collision volume is still
        terrain dressing. It is also the box whose Y axis is reliably up --
        collision meshes are authored in placement space, while a model box
        comes out of the skeleton and a few actors are modelled lying down.
        Falling back to the model covers the collisionless decorations, whose
        footprint/height would otherwise come from a symmetric clipping sphere
        and never look flat at all.
        """

        width, height, depth = (
            self.prop_collision_axes if self.prop_collision_span > 0
            else self.prop_model_axes
        )
        if height <= 0 or min(width, depth) <= 0:
            return False
        return (
            height < LOW_OVERLAY_MAX_HEIGHT
            and min(width, depth) >= height * LOW_OVERLAY_ASPECT
        )

    @property
    def prop_target_eligible(self) -> bool:
        if self.category.lower() != "prop":
            return True
        if not self.prop_spatial_known:
            return False
        if (
            not self.prop_solid
            and self.prop_footprint >= LARGE_COLLISIONLESS_PROP_FOOTPRINT
        ):
            return False
        if self.prop_collision_is_broken:
            return False
        if self.name in PROP_SHAPE_FILTER_EXCEPTIONS:
            return True
        if self.prop_is_low_overlay:
            return False
        if (
            self.prop_footprint >= FLAT_WIDE_PROP_MIN_FOOTPRINT
            and self.prop_height <= FLAT_WIDE_PROP_MAX_HEIGHT
            and self.prop_footprint
                >= self.prop_height * FLAT_WIDE_PROP_ASPECT
        ):
            return False
        return True

    @property
    def full_actor_target(self) -> bool:
        # Every category that can be built as a replacement actor. NPCs and
        # props are only ever reachable through their own category's swap mode
        # (see mode_domain), but the runtime still needs the flag set to be
        # allowed to construct them at all.
        return (
            self.any_pool
            and self.prop_target_eligible
            and self.category.lower() in {
                "capture", "enemy", "generator", "npc", "prop", "enemy2d",
            }
        )


@dataclass(frozen=True)
class SwapPlacement:
    index: int
    stage: str
    logic_stage: str
    object_id: str
    unit_config_name: str
    entity: int
    category: str
    capture_token: str
    scenario_mask: int
    list_name: str = ""
    layer: str = ""
    x: str = ""
    y: str = ""
    z: str = ""
    event_name: str = ""
    # Inside a stage's 2DMoveArea volume. Such a placement only works on the
    # section's flat plane, so it answers to the 2D checkbox and draws from
    # the 2D pool whatever its own category is.
    two_d_area: bool = False
    # Owning kingdom from logic_nodes.csv (blank = unknown). Relocation
    # features (Talkatoo) work per kingdom; unknown-kingdom placements are
    # never candidates.
    kingdom: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return self.stage, self.object_id

    @property
    def runtime_source_safe(self) -> bool:
        if self.category != "npc":
            return True
        event_name = self.event_name.strip().lower()
        return (
            not event_name
            or event_name == "none"
            or "onlyballoon" in event_name
        )


@dataclass(frozen=True)
class SwapRule:
    index: int
    placement: int
    policy: str
    pool: tuple[int, ...] = ()


@dataclass(frozen=True)
class CaptureObjectRequirement:
    """One Capture Graph object rule: which placements provide a capture.

    kind == REQUIREMENT_LOGIC: the capture is named by the target's Logic Graph
    requirement, and these are the objects that actually give it. match_mode
    MATCH_NONE records that no object in the map does.

    kind == REQUIREMENT_ALTERNATIVE: an extra OR option on the target -- the
    capture (plus extra_tokens / extra_nodes) works there once enough of the
    members resolve to it.
    """

    index: int
    requirement_id: str
    kind: str
    kingdom: str
    logic_stage: str
    target_id: str
    capture_token: str
    match_mode: str
    minimum_count: int
    members: tuple[int, ...]
    # Alternatives only. difficulty is a DIFFICULTY_RANK value; scenario_mask
    # uses route-option bits (bit N = ScenarioNo N, 0 = unrestricted), already
    # clamped to the scenarios the target itself can be evaluated in.
    difficulty: int = 0
    scenario_mask: int = 0
    extra_tokens: tuple[str, ...] = ()
    extra_nodes: tuple[str, ...] = ()
    notes: str = ""

    @property
    def is_alternative(self) -> bool:
        return self.kind == REQUIREMENT_ALTERNATIVE

    @property
    def capture_only(self) -> bool:
        return not self.extra_tokens and not self.extra_nodes

    def required_count(self) -> int:
        if self.match_mode == MATCH_ALL:
            return len(self.members)
        if self.match_mode in (MATCH_ANY, MATCH_AT_MOST):
            return 1
        if self.match_mode == MATCH_NONE:
            return 0
        return self.minimum_count

    def maximum_count(self) -> int | None:
        """Cap on how many of this rule's members may resolve to the capture
        (MATCH_AT_MOST only); minimum_count is repurposed to hold it. None
        means no cap."""
        return self.minimum_count if self.match_mode == MATCH_AT_MOST else None


@dataclass(frozen=True)
class RouteCaptureOption:
    # Logic object rules this Logic Graph option needs witnessed: one per
    # reviewed capture it names, ordered by capture token.
    requirements: tuple[int, ...]
    scenario_mask: int
    difficulty: int
    # True when every token in this alternative (not just the ones needing a
    # rule) is a capture and it needs no node -- e.g. "Frog" alone, not
    # "Frog & WallJump". Such an option existed as a capture-only solution
    # before randomization, so one capture-only candidate on a requirement must
    # always stay satisfiable independent of the selected logic difficulty (see
    # solve()).
    is_capture_only: bool = False


@dataclass(frozen=True)
class RouteCaptureConstraint:
    target_id: str
    kingdom: str
    logic_stage: str
    options: tuple[RouteCaptureOption, ...]
    # Alternative object rules on this target, ordered by requirement_id.
    alternatives: tuple[int, ...] = ()


class UnsatisfiedCaptureGates(RuntimeError):
    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


class MemoryBudgetExceeded(UnsatisfiedCaptureGates):
    """The resolved assignment would exhaust an authored stage budget."""

    def __init__(self, message: str, *, stage: str, scenario: int,
                 extra_resource_bytes: int, max_extra_resource_bytes: int,
                 extra_scene_bytes: int, max_extra_scene_bytes: int) -> None:
        super().__init__(message, FAILURE_MEMORY_BUDGET)
        self.stage = stage
        self.scenario = scenario
        self.extra_resource_bytes = extra_resource_bytes
        self.max_extra_resource_bytes = max_extra_resource_bytes
        self.extra_scene_bytes = extra_scene_bytes
        self.max_extra_scene_bytes = max_extra_scene_bytes


class SpawnRestrictionViolated(UnsatisfiedCaptureGates):
    """The resolved assignment places an entity where the audit forbids it."""

    def __init__(self, message: str, *, stage: str, scenario: int,
                 entity: int, count: int, max_instances: int) -> None:
        super().__init__(message, FAILURE_SPAWN_RESTRICTED)
        self.stage = stage
        self.scenario = scenario
        self.entity = entity
        self.count = count
        self.max_instances = max_instances


@dataclass(frozen=True)
class EntityMemoryCost:
    """Per-entity memory data shared by host evaluation and code generation.

    ``resource_keys`` and ``resource_key_bytes`` are parallel arrays. A key is
    charged once per stage/scenario, while instance fields are charged for
    every live placement. Keeping the resource table separate is important
    for variants such as TRexPatrol that share an archive with TRex.
    """

    first_resource_bytes: int
    first_instance_bytes: int
    additional_instance_bytes: int
    generator_peak_bytes: int
    resource_keys: tuple[str, ...]
    resource_key_bytes: tuple[int, ...]
    heap_domain: str
    measurement_status: str
    confidence: str
    measured: bool
    model_ubo_bytes: int = 512 * 1024
    shader_option_ubo_bytes: int = 256 * 1024

    @property
    def bounded(self) -> bool:
        return (
            self.first_resource_bytes > 0
            and self.first_instance_bytes > 0
            and self.additional_instance_bytes > 0
            and (self.generator_peak_bytes > 0)
            and self.model_ubo_bytes > 0
            and self.shader_option_ubo_bytes > 0
            and bool(self.resource_keys)
            and len(self.resource_keys) == len(self.resource_key_bytes)
            and all(value > 0 for value in self.resource_key_bytes)
        )


@dataclass(frozen=True)
class StageMemoryBudget:
    stage: str
    scenario: int
    max_extra_resource_bytes: int
    max_extra_scene_bytes: int
    reserve_resource_bytes: int
    reserve_scene_bytes: int


def scenario_mask_bit(scenario: int) -> int:
    """Placement scenario_mask bit for a 1-based game ScenarioNo.

    Placement masks are 0-based (bit 0 is ScenarioNo 1) while the game and
    every recorded measurement report a 1-based ScenarioNo. Getting this wrong
    selects a neighbouring scenario's placements silently, so the conversion
    lives in one place.
    """

    return 1 << (scenario - 1) if scenario >= 1 else 0


@dataclass(frozen=True)
class SpawnRestriction:
    """One audited "do not place entity X here" exception.

    Keyed on the physical stage and the 1-based ScenarioNo the failure was
    observed in, never widened to the entity as a whole. A row is an exception;
    no row means the placement is allowed by compatibility data.
    """

    stage: str
    scenario: int
    entity: int
    source_mask: int
    max_instances: int
    reason: str
    status: str

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"

    @property
    def scenario_bit(self) -> int:
        return scenario_mask_bit(self.scenario)

    def covers(self, source_mask: int) -> bool:
        return bool(self.source_mask & source_mask)

    def applies_to(self, placement: "SwapPlacement") -> bool:
        """Whether this placement is inside the restricted stage+scenario.

        A restriction names the physical stage, but placements inside an
        embedded zone carry the zone as ``stage`` and the physical stage only
        as ``logic_stage`` -- CityWorldFactory01Zone/obj632 is in
        CityWorldFactoryStage. Both have to match the recorded stage or the
        restriction covers nothing.
        """

        if placement.stage != self.stage and placement.logic_stage != self.stage:
            return False
        return bool(placement.scenario_mask & self.scenario_bit)


@dataclass(frozen=True)
class MemoryUsage:
    stage: str
    scenario: int
    vanilla_resource_bytes: int
    resolved_resource_bytes: int
    vanilla_scene_bytes: int
    resolved_scene_bytes: int

    @property
    def extra_resource_bytes(self) -> int:
        return self.resolved_resource_bytes - self.vanilla_resource_bytes

    @property
    def extra_scene_bytes(self) -> int:
        return self.resolved_scene_bytes - self.vanilla_scene_bytes


@dataclass(frozen=True)
class ResolvedAssignment:
    entities: tuple[int, ...]
    # "<target_id>@<scenario>:<requirement_id>", in solve order; bonus
    # alternatives use "@any".
    witness_ids: tuple[str, ...]


def reliable_capture_tokens(entities: Iterable[SwapEntity]) -> set[str]:
    producible: set[str] = set()
    swappable: set[str] = set()
    for entity in entities:
        if not entity.capture_token:
            continue
        producible.add(entity.capture_token)
        if entity.swap_out:
            swappable.add(entity.capture_token)
    return producible - swappable


@dataclass
class SwapConfig:
    entities: list[SwapEntity]
    placements: list[SwapPlacement]
    rules: list[SwapRule]
    object_requirements: list[CaptureObjectRequirement]
    any_pool: list[int]
    menu_pool: list[int]
    npc_pool: list[int]
    prop_pool: list[int]
    two_d_pool: list[int]
    entity_by_name: dict[str, int]
    placement_by_key: dict[tuple[str, str], int]
    # (logic_stage, target_id, capture_token) -> logic object rule, for
    # reviewed (map, capture) pairs only.
    logic_requirement_by_key: dict[tuple[str, str, str], int]
    # (logic_stage, target_id) -> alternative object rules, by requirement_id.
    alternatives_by_target: dict[tuple[str, str], tuple[int, ...]]
    route_constraints: list[RouteCaptureConstraint]
    # Targets with alternatives but no reviewed Logic Graph capture, in
    # target order: candidates for the alternative_chance pass.
    bonus_targets: tuple[tuple[str, str, tuple[int, ...]], ...] = ()
    # (kingdom, target_id, logic_stage, capture_token) slots left unreviewed
    # in a map where some other slot for that capture is reviewed -- the
    # to-do list that keeps the capture vanilla there.
    ungated_logic_captures: tuple[tuple[str, str, str, str], ...] = ()
    # Every unreviewed slot, reviewed neighbours or not.
    unreviewed_logic_captures: tuple[tuple[str, str, str, str], ...] = ()
    # (logic_stage, capture_token) pairs whose every slot is reviewed; only
    # these are randomized for logic.
    gated_stage_tokens: set[tuple[str, str]] = field(default_factory=set)
    locked_placements: frozenset[int] = frozenset()
    # Rule members opted into forcing by the Capture Graph itself.
    forceable_members: frozenset[int] = frozenset()
    reliable_captures: set[str] = field(default_factory=set)
    # (logic_stage, capture_token) -> placements pinned vanilla because logic
    # names the capture and no gate opts that stage into randomization.
    pinned_captures: dict[tuple[str, str], int] = field(default_factory=dict)
    # (logic_stage, entity name) -> placements pinned vanilla because logic
    # names a capture token they accompany (COMPANION_TOKEN_ENTITIES).
    companion_pins: dict[tuple[str, str], int] = field(default_factory=dict)
    # Placements whose randomize rule one of the two pins above turned into a
    # keep (EnemySwapDB::sLogicPinnedPlacements).
    logic_pinned_placements: frozenset[int] = frozenset()
    memory_costs: dict[int, EntityMemoryCost] = field(default_factory=dict)
    stage_memory_budgets: tuple[StageMemoryBudget, ...] = ()
    memory_data_available: bool = False
    spawn_restrictions: tuple[SpawnRestriction, ...] = ()

    def prop_spatial_compatible(
        self, source_entity_index: int, target_entity_index: int
    ) -> bool:
        """Whether a prop target preserves the source's structural scale.

        The runtime uses the same source placement transform for the target,
        so comparing the actors' unscaled dimensions also compares their
        effective dimensions: the placement scale cancels from both ratios.
        Combat candidates in the explicit WithCombat mode are intentionally
        outside this prop-only safety contract.
        """

        if not (0 <= source_entity_index < len(self.entities)) \
                or not (0 <= target_entity_index < len(self.entities)):
            return False
        if source_entity_index == target_entity_index:
            return True
        source = self.entities[source_entity_index]
        target = self.entities[target_entity_index]
        if source.category != "prop" or target.category != "prop":
            return True
        if not source.prop_spatial_known or not target.prop_spatial_known:
            return False
        if source.prop_solid != target.prop_solid:
            return False

        def within_factor_two(left: int, right: int) -> bool:
            return left <= right * 2 and right <= left * 2

        return (
            within_factor_two(source.prop_footprint, target.prop_footprint)
            and within_factor_two(source.prop_height, target.prop_height)
        )

    def restrictions_for(
        self, placement: SwapPlacement, entity_index: int,
        source_mask: int = SOURCE_MASK_BOTH,
    ) -> list[SpawnRestriction]:
        """Every restriction that would govern this entity at this placement.

        Mirrors ``EnemySwapRando::spawnRestricted``. Keep the two in step: a
        divergence silently desynchronises host and runtime assignments.
        """

        return [
            restriction for restriction in self.spawn_restrictions
            if restriction.entity == entity_index
            and restriction.covers(source_mask)
            and restriction.applies_to(placement)
        ]

    def spawn_restriction_violations(
        self, resolved_entities: Sequence[int]
    ) -> list[tuple[SpawnRestriction, int]]:
        """Every restriction the resolved assignment exceeds, with its count."""

        if not self.spawn_restrictions:
            return []
        violations: list[tuple[SpawnRestriction, int]] = []
        for restriction in self.spawn_restrictions:
            count = sum(
                1 for placement in self.placements
                if restriction.applies_to(placement)
                and resolved_entities[placement.index] == restriction.entity
            )
            if count > restriction.max_instances:
                violations.append((restriction, count))
        return violations

    def _memory_instance_bytes(self, entity_index: int,
                               count: int) -> int:
        if count <= 0:
            return 0
        cost = self.memory_costs.get(entity_index)
        if cost is None:
            return 0
        entity = self.entities[entity_index]
        if entity.category == "generator":
            return cost.generator_peak_bytes * count
        return cost.first_instance_bytes + (
            max(0, count - 1) * cost.additional_instance_bytes
        )

    def _memory_usage_for(self, values: Sequence[int], stage: str,
                          scenario: int) -> tuple[int, int]:
        counts = [0] * len(self.entities)
        resources: dict[str, int] = {}
        for placement in self.placements:
            if placement.stage != stage:
                continue
            if not (placement.scenario_mask & (1 << scenario)):
                continue
            entity_index = values[placement.index]
            if entity_index < 0 or entity_index >= len(self.entities):
                continue
            cost = self.memory_costs.get(entity_index)
            if cost is None:
                continue
            counts[entity_index] += 1
            for key, size in zip(cost.resource_keys, cost.resource_key_bytes):
                resources[key] = max(resources.get(key, 0), size)
        resource_bytes = sum(resources.values())
        scene_bytes = sum(
            self._memory_instance_bytes(entity_index, count)
            for entity_index, count in enumerate(counts)
        )
        return resource_bytes, scene_bytes

    def memory_usage(self, resolved_entities: Sequence[int], stage: str,
                     scenario: int) -> MemoryUsage:
        vanilla = [placement.entity for placement in self.placements]
        vanilla_resource, vanilla_scene = self._memory_usage_for(
            vanilla, stage, scenario
        )
        resolved_resource, resolved_scene = self._memory_usage_for(
            resolved_entities, stage, scenario
        )
        return MemoryUsage(
            stage=stage,
            scenario=scenario,
            vanilla_resource_bytes=vanilla_resource,
            resolved_resource_bytes=resolved_resource,
            vanilla_scene_bytes=vanilla_scene,
            resolved_scene_bytes=resolved_scene,
        )

    def memory_budget_violations(
        self, resolved_entities: Sequence[int]
    ) -> list[tuple[StageMemoryBudget, MemoryUsage]]:
        if not self.memory_data_available or not self.stage_memory_budgets:
            return []
        violations = []
        for budget in self.stage_memory_budgets:
            usage = self.memory_usage(
                resolved_entities, budget.stage, budget.scenario
            )
            if (
                usage.extra_resource_bytes + budget.reserve_resource_bytes
                > budget.max_extra_resource_bytes
                or usage.extra_scene_bytes + budget.reserve_scene_bytes
                > budget.max_extra_scene_bytes
            ):
                violations.append((budget, usage))
        return violations

    def validate_spawn_restrictions(self, resolved_entities: Sequence[int],
                                    seed: int, attempt: int) -> None:
        violations = self.spawn_restriction_violations(resolved_entities)
        if not violations:
            return
        restriction, count = violations[0]
        raise SpawnRestrictionViolated(
            f"seed {seed} attempt {attempt}: "
            f"{self.entities[restriction.entity].name} appears {count} time(s) "
            f"in {restriction.stage} scenario {restriction.scenario}, "
            f"but the audit allows {restriction.max_instances} "
            f"({restriction.status}: {restriction.reason})",
            stage=restriction.stage,
            scenario=restriction.scenario,
            entity=restriction.entity,
            count=count,
            max_instances=restriction.max_instances,
        )

    def validate_memory_assignment(self, resolved_entities: Sequence[int],
                                   seed: int, attempt: int) -> None:
        violations = self.memory_budget_violations(resolved_entities)
        if not violations:
            return
        budget, usage = violations[0]
        raise MemoryBudgetExceeded(
            f"seed {seed} attempt {attempt}: memory budget exceeded for "
            f"{budget.stage} scenario {budget.scenario} "
            f"(resource +{usage.extra_resource_bytes}/"
            f"{budget.max_extra_resource_bytes}, scene +"
            f"{usage.extra_scene_bytes}/{budget.max_extra_scene_bytes})",
            stage=budget.stage,
            scenario=budget.scenario,
            extra_resource_bytes=usage.extra_resource_bytes,
            max_extra_resource_bytes=budget.max_extra_resource_bytes,
            extra_scene_bytes=usage.extra_scene_bytes,
            max_extra_scene_bytes=budget.max_extra_scene_bytes,
        )

    def placement_replacement(self, seed: int, attempt: int,
                              placement: SwapPlacement,
                              pool: list[int] | tuple[int, ...] | None = None) -> int:
        candidates = self.any_pool if pool is None else pool
        if not candidates:
            return -1
        base = swap_base(seed, attempt)
        pick = mix(base ^ fnv1a(placement.stage)
                   ^ ((fnv1a(placement.object_id) * TOKEN_MIX) & U32)
                   ^ ANY_SALT)
        return candidates[pick % len(candidates)]

    def build_stage_token_remap(self, seed: int,
                                attempt: int) -> dict[tuple[str, str], str]:
        # Edge-aware gates supersede global stage-token remapping. This remains
        # an identity mapping for older non-route call sites.
        del seed, attempt
        return {}

    def requirement_matches(self, requirement: CaptureObjectRequirement,
                            resolved_entities: Sequence[int],
                            scenario: int | None = None) -> bool:
        """Whether this object rule holds under an assignment.

        scenario is a 1-based ScenarioNo; None or a negative value checks the
        members regardless of which scenarios load them (used for bonus
        alternatives, which are decided once for the whole seed).
        """
        if requirement.match_mode == MATCH_NONE or not requirement.members:
            return False
        active = 0
        matching = 0
        scenario_index = (
            scenario - 1 if scenario is not None and scenario > 0 else -1
        )
        for placement_index in requirement.members:
            if placement_index < 0 or placement_index >= len(self.placements):
                return False
            placement = self.placements[placement_index]
            is_active = scenario_index < 0 or scenario_index >= 32 \
                or bool(placement.scenario_mask & (1 << scenario_index))
            if not is_active:
                if requirement.match_mode == MATCH_ALL:
                    return False
                continue
            active += 1
            entity_index = resolved_entities[placement_index]
            if 0 <= entity_index < len(self.entities) \
                    and self.entities[entity_index].capture_token \
                    == requirement.capture_token:
                matching += 1
        if requirement.match_mode == MATCH_ALL:
            return active == len(requirement.members) and matching == active
        if requirement.match_mode == MATCH_ANY:
            return matching >= 1
        if requirement.match_mode == MATCH_AT_MOST:
            return 1 <= matching <= requirement.minimum_count
        return matching >= requirement.minimum_count

    def build_assignment(self, seed: int, attempt: int, *,
                         enemy_enabled: bool = True,
                         npc_mode: int = SWAP_MODE_OFF,
                         prop_mode: int = SWAP_MODE_OFF,
                         prop_chance: int = 0,
                         two_d_enabled: bool = False,
                         talkatoo_enabled: bool = False,
                         alternative_chance: int = 0,
                         logic_difficulty: str | int = "casual",
                         keep_critical_captures: bool = False
                         ) -> ResolvedAssignment:
        """Construct a deterministic assignment satisfying the Capture Graph.

        Every (target, scenario) whose Logic Graph options name a reviewed
        capture must have one candidate witnessed: a Logic Graph option (its
        capture object rules) or an alternative capture. Targets without such
        a capture may then realize one alternative by alternative_chance.
        This is the shared reference used by the host logic and mirrored by
        EnemySwapRando.cpp.
        """
        if npc_mode not in NPC_SWAP_MODES or prop_mode not in PROP_SWAP_MODES:
            raise ValueError(
                f"unknown swap mode: npc={npc_mode} prop={prop_mode}")
        resolved_npc_mode = npc_mode
        resolved_prop_mode = prop_mode
        requirements = self.object_requirements

        def mode_domain(placement: SwapPlacement) -> list[int]:
            """Targets this source may become, per its mode.

            SameCategory keeps the swap inside the source's own pool; the
            combat pool is added on top of it for WithCombat rather than
            replacing it, so widening a mode never removes a target that the
            narrower mode allowed. WithDeletion keeps that same widened pool
            and separately allows deterministic prop suppression.
            """

            category = placement.category
            # A placement inside a 2D section becomes another 2D actor like
            # any enemy2d source. There is no wider mode: a 3D actor dropped
            # into a flat section has no 2D behaviour to fall back on, and
            # the section's camera and collision are built for the plane it
            # would ignore.
            if placement.two_d_area or category == "enemy2d":
                return list(self.two_d_pool) if two_d_enabled else []
            if category == "npc":
                mode, own = resolved_npc_mode, self.npc_pool
            elif category == "prop":
                mode, own = resolved_prop_mode, self.prop_pool
            else:
                return list(self.any_pool)
            if mode == SWAP_MODE_OFF:
                return []
            if mode == SWAP_MODE_SAME_CATEGORY:
                return list(own)
            return list(own) + list(self.any_pool)

        resolved = [placement.entity for placement in self.placements]
        forced_tokens: list[str | None] = [None] * len(self.placements)
        witnesses: list[int] = []
        witness_scenarios: list[int] = []
        rule_by_placement = {rule.placement: rule for rule in self.rules}
        producers_by_token: dict[str, list[int]] = {}
        # Captures the Logic Graph relies on in some map: with the
        # keep-critical difficulty setting they all stay vanilla.
        critical_tokens = {
            requirement.capture_token for requirement in requirements
            if not requirement.is_alternative
        }
        for entity in self.entities:
            if entity.combat_target and entity.capture_token:
                producers_by_token.setdefault(entity.capture_token, []).append(entity.index)

        # Talkatoo relocation state. Poetter is never an ordinary pool
        # member: with the checkbox off he is fully protected, with it on he
        # reaches a stage only through the forced relocation below, so every
        # kingdom keeps exactly one bird.
        poetter_entity = self.entity_by_name.get("Poetter", -1)
        talkatoo_handled: set[int] = set()

        def is_bowser_replacement(
            placement_index: int, entity_index: int
        ) -> bool:
            return (
                0 <= placement_index < len(self.placements)
                and 0 <= entity_index < len(self.entities)
                and entity_index != self.placements[placement_index].entity
                and self.entities[entity_index].name == "Koopa"
            )

        def stage_has_bowser_replacement(
            placement_index: int, *, ignore: int | None = None
        ) -> bool:
            placement = self.placements[placement_index]
            stage = placement.logic_stage or placement.stage
            return any(
                index != ignore
                and (candidate.logic_stage or candidate.stage) == stage
                and is_bowser_replacement(index, resolved[index])
                for index, candidate in enumerate(self.placements)
            )

        def category_enabled(placement: SwapPlacement) -> bool:
            if keep_critical_captures \
                    and placement.capture_token in critical_tokens:
                return False
            # A placement inside a 2D section answers to the 2D checkbox,
            # whatever its own category: it only works on the section's flat
            # plane, so the general and prop checkboxes must not move it.
            if placement.two_d_area:
                return two_d_enabled
            category = placement.category
            if category in {"capture", "enemy", "generator"}:
                return enemy_enabled
            if category == "npc":
                return resolved_npc_mode != SWAP_MODE_OFF
            if category == "enemy2d":
                return two_d_enabled
            if category == "prop":
                if resolved_prop_mode == SWAP_MODE_OFF:
                    return False
                if prop_chance >= 100:
                    return True
                if prop_chance <= 0:
                    return False
                roll = mix(
                    swap_base(seed, attempt)
                    ^ fnv1a(placement.stage)
                    ^ ((fnv1a(placement.object_id) * TOKEN_MIX) & U32)
                    ^ PROP_SALT
                )
                return roll % 100 < prop_chance
            return False

        def should_delete_prop(placement: SwapPlacement) -> bool:
            if resolved_prop_mode != SWAP_MODE_WITH_DELETION:
                return False
            roll = mix(
                swap_base(seed, attempt)
                ^ fnv1a(placement.stage)
                ^ ((fnv1a(placement.object_id) * TOKEN_MIX) & U32)
                ^ PROP_DELETE_SALT
            )
            return roll % 100 < PROP_DELETE_CHANCE_PERCENT

        def can_force(placement_index: int, capture_token: str) -> bool:
            existing_token = forced_tokens[placement_index]
            if existing_token and existing_token != capture_token:
                return False
            placement = self.placements[placement_index]
            if placement.entity >= 0 \
                    and self.entities[placement.entity].capture_token == capture_token:
                return True
            if not producers_by_token.get(capture_token):
                return False
            # An object a Capture Graph rule names by id is opted in by that
            # rule: its config policy, swap_out and the prop/NPC/2D toggles
            # no longer hold it back. Locks, logic pins and keep-critical
            # captures still do (forceable_members already excludes them).
            if placement_index in self.forceable_members:
                if keep_critical_captures \
                        and placement.capture_token in critical_tokens:
                    return False
                return enemy_enabled
            rule = rule_by_placement.get(placement_index)
            return bool(
                rule
                and rule.policy == POLICY_RANDOMIZE
                and category_enabled(placement)
            )

        def producer_for(placement_index: int, capture_token: str,
                         requirement_id: str) -> int:
            producers = producers_by_token.get(capture_token, [])
            if not producers:
                return -1
            placement = self.placements[placement_index]
            pick = mix(
                swap_base(seed, attempt)
                ^ fnv1a(requirement_id)
                ^ fnv1a(placement.stage)
                ^ ((fnv1a(placement.object_id) * TOKEN_MIX) & U32)
            )
            return producers[pick % len(producers)]

        if isinstance(logic_difficulty, str):
            logic_rank = DIFFICULTY_RANK.get(
                logic_difficulty.strip().lower(), 0
            )
        else:
            logic_rank = max(0, min(MAX_DIFFICULTY_RANK, int(logic_difficulty)))

        def member_active(member: int, scenario: int) -> bool:
            scenario_index = scenario - 1
            return (
                scenario_index < 0
                or scenario_index >= 32
                or bool(self.placements[member].scenario_mask
                        & (1 << scenario_index))
            )

        def forcing_options(
            requirement: CaptureObjectRequirement, scenario: int
        ) -> list[tuple[int, ...]]:
            active_members = [
                member for member in requirement.members
                if member_active(member, scenario)
            ]
            eligible = [
                member for member in active_members
                if can_force(member, requirement.capture_token)
            ]
            required = requirement.required_count()
            if requirement.match_mode == MATCH_ALL:
                return (
                    [requirement.members]
                    if len(active_members) == len(requirement.members)
                    and len(eligible) == len(requirement.members)
                    else []
                )
            if required < 1 or len(eligible) < required:
                return []
            rotation = mix(
                swap_base(seed, attempt)
                ^ fnv1a(requirement.requirement_id)
                ^ ((scenario * TOKEN_MIX) & U32)
            ) % len(eligible)
            ordered = eligible[rotation:] + eligible[:rotation]
            return list(itertools.combinations(ordered, required))

        def matching_members(
            requirement: CaptureObjectRequirement, scenario: int
        ) -> list[int]:
            """Members already forced (by an earlier scenario pass or another
            rule sharing them) to this rule's capture. Deliberately reads
            forced_tokens rather than each member's resolved entity, so a
            member still at its vanilla value is never mistaken for an
            earlier deliberate choice -- that would bias a Logic Graph rule to
            always win over its alternatives instead of being chosen through
            the same fair rotation."""
            return [
                member for member in requirement.members
                if member_active(member, scenario)
                and forced_tokens[member] == requirement.capture_token
            ]

        def option_units(option: RouteCaptureOption) -> tuple[int, ...]:
            return tuple(
                index for index in option.requirements
                if not (
                    keep_critical_captures
                    and requirements[index].capture_token in critical_tokens
                )
            )

        def option_infeasible(option: RouteCaptureOption) -> bool:
            return any(
                requirements[index].match_mode == MATCH_NONE
                for index in option_units(option)
            )

        def scenario_allowed(mask: int, scenario: int) -> bool:
            # Masks are honoured at every scenario: the highest authored
            # scenario is sticky (see _extend_top_scenario), so a mask that
            # does stop above a scenario stopped on purpose.
            return mask == 0 or bool(mask & (1 << scenario))

        def alternative_eligible(index: int, scenario: int) -> bool:
            requirement = requirements[index]
            # An alternative that also needs a place reached can only be
            # opportunistic: the solver cannot prove the place is reachable.
            return (
                requirement.difficulty <= logic_rank
                and not requirement.extra_nodes
                and scenario_allowed(requirement.scenario_mask, scenario)
            )

        def logic_option_counts(option: RouteCaptureOption, scenario: int) -> bool:
            # One predicate for instance creation and the sort key, shared
            # with EnemySwapRando::constraintOptionAllowed: a capture-only
            # option counts even above the selected difficulty.
            return (
                (option.difficulty <= logic_rank or option.is_capture_only)
                and scenario_allowed(option.scenario_mask, scenario)
            )

        constraint_instances: list[
            tuple[RouteCaptureConstraint, int]
        ] = []
        for constraint in self.route_constraints:
            for scenario in range(1, MAX_PLACEMENT_SCENARIO + 1):
                if any(
                    logic_option_counts(option, scenario)
                    for option in constraint.options
                ):
                    constraint_instances.append((constraint, scenario))

        member_frequency: dict[int, int] = {}

        def count_members(index: int) -> None:
            for member in requirements[index].members:
                member_frequency[member] = min(
                    0xFFFF, member_frequency.get(member, 0) + 1)

        for constraint, _ in constraint_instances:
            for option in constraint.options:
                for index in option_units(option):
                    if requirements[index].match_mode != MATCH_NONE:
                        count_members(index)
            for index in constraint.alternatives:
                if requirements[index].difficulty <= logic_rank \
                        and not requirements[index].extra_nodes:
                    count_members(index)

        def overlap_of(index: int) -> int:
            return sum(
                member_frequency.get(member, 0)
                for member in requirements[index].members
            )

        def choice_weight(indices: tuple[int, ...]) -> int:
            # How many ways a candidate could be witnessed: each rule can pick
            # among its members (an 'all' rule has exactly one way). Solving
            # the most constrained instances first keeps the backtracking
            # from revisiting every earlier free choice when a tightly
            # constrained instance comes last.
            weight = 1
            for index in indices:
                requirement = requirements[index]
                if requirement.match_mode != MATCH_ALL:
                    weight = min(0xFFFF, weight * max(1, len(requirement.members)))
            return weight

        def constraint_key(
            item: tuple[RouteCaptureConstraint, int]
        ) -> tuple[int, int, str, int]:
            constraint, scenario = item
            candidate_count = 0
            overlap = 0
            for option in constraint.options:
                if not logic_option_counts(option, scenario) \
                        or option_infeasible(option):
                    continue
                units = option_units(option)
                candidate_count = min(
                    0xFFFF, candidate_count + choice_weight(units))
                for index in units:
                    overlap = (overlap + overlap_of(index)) & U32
            for index in constraint.alternatives:
                if not alternative_eligible(index, scenario):
                    continue
                candidate_count = min(
                    0xFFFF, candidate_count + choice_weight((index,)))
                overlap = (overlap + overlap_of(index)) & U32
            return (
                min(0xFFFF, candidate_count),
                -overlap,
                constraint.target_id,
                scenario,
            )

        constraint_instances.sort(key=constraint_key)

        def apply_members(
            requirement: CaptureObjectRequirement, members: tuple[int, ...]
        ) -> tuple[bool, list[tuple[int, int, str | None]]]:
            changes: list[tuple[int, int, str | None]] = []
            token = requirement.capture_token
            for placement_index in members:
                existing_token = forced_tokens[placement_index]
                if existing_token and existing_token != token:
                    return False, changes
                current_entity = resolved[placement_index]
                current_token = (
                    self.entities[current_entity].capture_token
                    if 0 <= current_entity < len(self.entities) else ""
                )
                if current_token == token:
                    if not existing_token:
                        changes.append(
                            (placement_index, current_entity, existing_token)
                        )
                        forced_tokens[placement_index] = token
                    continue
                producer = producer_for(
                    placement_index, token, requirement.requirement_id
                )
                if producer < 0:
                    return False, changes
                if is_bowser_replacement(placement_index, producer) \
                        and stage_has_bowser_replacement(
                            placement_index, ignore=placement_index
                        ):
                    return False, changes
                changes.append(
                    (placement_index, current_entity,
                     forced_tokens[placement_index])
                )
                resolved[placement_index] = producer
                forced_tokens[placement_index] = token
            return True, changes

        def rollback(
            changes: list[tuple[int, int, str | None]]
        ) -> None:
            for placement_index, entity_index, forced_token \
                    in reversed(changes):
                resolved[placement_index] = entity_index
                forced_tokens[placement_index] = forced_token

        witness_descriptions: list[str] = []

        def solve_units(
            constraint_index: int,
            constraint: RouteCaptureConstraint,
            scenario: int,
            units: tuple[int, ...],
            unit_index: int,
        ) -> bool:
            if unit_index >= len(units):
                return solve(constraint_index + 1)
            requirement = requirements[units[unit_index]]
            required = requirement.required_count()

            def try_members(members: tuple[int, ...]) -> bool:
                compatible, changes = apply_members(requirement, members)
                if compatible:
                    witnesses.append(requirement.index)
                    witness_scenarios.append(scenario)
                    witness_descriptions.append(
                        f"{constraint.target_id}@{scenario}:"
                        f"{requirement.requirement_id}"
                    )
                    if solve_units(
                        constraint_index, constraint, scenario,
                        units, unit_index + 1,
                    ):
                        return True
                    witness_descriptions.pop()
                    witness_scenarios.pop()
                    witnesses.pop()
                rollback(changes)
                return False

            # Each rule is solved once per scenario. Reusing members an
            # earlier pass already forced is always solvable, but always
            # reusing collapses many requirements onto whatever was decided
            # first, so reuse and a fresh choice run in a seed-random order,
            # the loser as a fallback.
            def reuse_first() -> bool:
                matched = matching_members(requirement, scenario)
                if required < 1 or len(matched) < required:
                    return False
                return try_members(tuple(matched[:required]))

            def fresh_first() -> bool:
                for members in forcing_options(requirement, scenario):
                    if try_members(members):
                        return True
                return False

            skip_reuse = mix(
                swap_base(seed, attempt)
                ^ fnv1a(requirement.requirement_id)
                ^ ((scenario * TOKEN_MIX) & U32)
                ^ SKIP_SALT
            ) % 100 < 50
            if skip_reuse:
                return fresh_first() or reuse_first()
            return reuse_first() or fresh_first()

        def try_candidates(
            constraint_index: int,
            constraint: RouteCaptureConstraint,
            scenario: int,
            candidates: list[tuple[int, ...]],
            salt: int,
        ) -> bool:
            rotation = mix(
                swap_base(seed, attempt)
                ^ fnv1a(constraint.target_id)
                ^ salt
                ^ ((scenario * TOKEN_MIX) & U32)
            ) % len(candidates)
            for units in candidates[rotation:] + candidates[:rotation]:
                if solve_units(
                    constraint_index, constraint, scenario, units, 0
                ):
                    return True
            return False

        capture_only_salt = fnv1a("capture_only")

        def solve(constraint_index: int) -> bool:
            if constraint_index >= len(constraint_instances):
                return True
            constraint, scenario = (
                constraint_instances[constraint_index]
            )
            alternatives = [
                index for index in constraint.alternatives
                if alternative_eligible(index, scenario)
            ]

            # A capture-only option (nothing but capture token(s), e.g. "Frog"
            # alone) existed as a solution before randomization, so one
            # capture-only candidate must stay satisfiable whatever its tagged
            # difficulty: Enemy/Capture Chaos never takes that away. A
            # capture-only alternative stands in for it equally well. If every
            # such candidate is impossible (its Logic Graph capture is marked
            # "no object works" and nothing replaces it), fall through to the
            # ordinary options below.
            capture_only = [
                option for option in constraint.options
                if option.is_capture_only
                and scenario_allowed(option.scenario_mask, scenario)
            ]
            if capture_only:
                mandatory = [
                    option_units(option) for option in capture_only
                    if not option_infeasible(option)
                ] + [
                    (index,) for index in alternatives
                    if requirements[index].capture_only
                ]
                if mandatory:
                    return try_candidates(
                        constraint_index, constraint, scenario,
                        mandatory, capture_only_salt,
                    )

            general = [
                option_units(option) for option in constraint.options
                if option.difficulty <= logic_rank
                and scenario_allowed(option.scenario_mask, scenario)
                and not option_infeasible(option)
            ] + [(index,) for index in alternatives]
            if not general:
                return solve(constraint_index + 1)
            return try_candidates(
                constraint_index, constraint, scenario, general, 0
            )

        # Route capture remapping is active only with Enemy/Capture Chaos.
        # NPC/prop-only configurations still build their deterministic
        # placement assignments, but preserve vanilla route-token behavior,
        # matching EnemySwapRando::buildRemapTable.
        if enemy_enabled and not solve(0):
            raise UnsatisfiedCaptureGates(
                f"seed {seed} attempt {attempt}: capture requirements are unsatisfiable",
                FAILURE_UNSATISFIED_CONSTRAINTS,
            )

        # Bonus alternatives: targets the Logic Graph can already do without
        # a capture may still get one of their alternative captures placed,
        # by alternative_chance. Each target rolls once for the whole seed;
        # on success its alternatives are tried in a seed-rotated order and
        # the first whose objects can all be forced wins. Mirrored by
        # EnemySwapRando::realizeBonusAlternatives.
        if enemy_enabled and alternative_chance > 0:
            base = swap_base(seed, attempt)
            for logic_stage, target_id, alternative_indices in self.bonus_targets:
                eligible = [
                    index for index in alternative_indices
                    if requirements[index].difficulty <= logic_rank
                    and not requirements[index].extra_nodes
                ]
                if not eligible:
                    continue
                target_hash = fnv1a(f"{logic_stage}\0{target_id}")
                if mix(base ^ target_hash ^ ALTERNATIVE_SALT) % 100 \
                        >= alternative_chance:
                    continue
                rotation = mix(base ^ target_hash) % len(eligible)
                for index in eligible[rotation:] + eligible[:rotation]:
                    requirement = requirements[index]
                    placed = False
                    for members in forcing_options(requirement, BONUS_SCENARIO):
                        compatible, changes = apply_members(requirement, members)
                        if compatible:
                            witnesses.append(requirement.index)
                            witness_scenarios.append(BONUS_SCENARIO)
                            witness_descriptions.append(
                                f"{target_id}@any:{requirement.requirement_id}"
                            )
                            placed = True
                            break
                        rollback(changes)
                    if placed:
                        break

        # The constructive solver above needs rollback-aware scans, but the
        # remaining fill is monotonic.  Track occupied Bowser stages directly
        # here so broad prop participation does not make the fill O(N^2).
        bowser_stages = {
            (placement.logic_stage or placement.stage)
            for placement in self.placements
            if is_bowser_replacement(
                placement.index, resolved[placement.index]
            )
        }

        # MATCH_AT_MOST rules cap how many of their own members may resolve
        # to the capture. Once a rule's cap is already met by forced (witness)
        # members, exclude its capture from the random-fill domain of the
        # rule's remaining, still-unforced members so pure chance can't push
        # the count past the declared cap.
        capped_exclusions: dict[int, set[str]] = {}
        for requirement in requirements:
            if requirement.match_mode != MATCH_AT_MOST:
                continue
            cap = requirement.maximum_count()
            if cap is None:
                continue
            forced_count = sum(
                1 for member in requirement.members
                if forced_tokens[member] == requirement.capture_token
            )
            if forced_count < cap:
                continue
            for member in requirement.members:
                if forced_tokens[member] == requirement.capture_token:
                    continue
                capped_exclusions.setdefault(member, set()).add(
                    requirement.capture_token
                )

        # Audited spawn restrictions. A count is kept per restriction rather
        # than per scenario: one placement is live in several scenarios at
        # once, and each restriction names exactly one stage+scenario, so the
        # restriction itself is the right granularity. Counts start from the
        # vanilla/forced assignment, so an entity the stage already contains
        # consumes its own allowance. Mirrored by
        # EnemySwapRando::spawnRestricted / countResolvedInScenario.
        restrictions_by_entity: dict[int, list[tuple[int, SpawnRestriction]]] = {}
        for index, restriction in enumerate(self.spawn_restrictions):
            restrictions_by_entity.setdefault(restriction.entity, []).append(
                (index, restriction))
        spawn_counts: dict[int, int] = {}

        def adjust_spawn_count(placement: SwapPlacement, entity_index: int,
                               delta: int) -> None:
            for index, restriction in restrictions_by_entity.get(entity_index, ()):
                if restriction.applies_to(placement):
                    spawn_counts[index] = spawn_counts.get(index, 0) + delta

        if self.spawn_restrictions:
            for placement in self.placements:
                adjust_spawn_count(placement, resolved[placement.index], 1)

        def spawn_restricted(placement: SwapPlacement, entity_index: int) -> bool:
            for index, restriction in restrictions_by_entity.get(entity_index, ()):
                if not restriction.applies_to(placement):
                    continue
                held = spawn_counts.get(index, 0)
                # This placement's own current entity is about to be replaced,
                # so it must not count against the candidate taking its slot.
                if resolved[placement.index] == entity_index:
                    held -= 1
                if held >= restriction.max_instances:
                    return True
            return False

        def note_spawn(placement: SwapPlacement, old_entity: int,
                       new_entity: int) -> None:
            adjust_spawn_count(placement, old_entity, -1)
            adjust_spawn_count(placement, new_entity, 1)

        def placement_can_randomize(placement: SwapPlacement) -> bool:
            rule = rule_by_placement.get(placement.index)
            return (
                placement.entity >= 0
                and rule is not None
                and rule.policy == POLICY_RANDOMIZE
                and category_enabled(placement)
            )

        def assign_talkatoo_placements() -> None:
            """Force one relocated Talkatoo per kingdom (checkbox on).

            Each kingdom's vanilla Poetter perch takes a normal-domain
            replacement and one other randomizable placement in the same
            kingdom (sub-areas and Ex stages included) is forced to Poetter,
            preferring capture-category hosts over plain enemies. Runs after
            the gate solver and before the random fill; both placements are
            skipped by the fill, and the memory/spawn checks after it still
            judge the result. Hosts and orderings hash off the seed exactly
            like EnemySwapRando::assignTalkatooPlacements.
            """
            if not (enemy_enabled and talkatoo_enabled) or poetter_entity < 0:
                return
            sources: dict[str, int] = {}
            for placement in self.placements:
                if placement.entity != poetter_entity or not placement.kingdom:
                    continue
                sources.setdefault(placement.kingdom, placement.index)
            for kingdom in sorted(sources):
                source = self.placements[sources[kingdom]]
                pick = mix(
                    swap_base(seed, attempt)
                    ^ fnv1a(source.stage)
                    ^ ((fnv1a(source.object_id) * TOKEN_MIX) & U32)
                    ^ TALKATOO_SALT
                )
                host = -1
                for host_category in ("capture", "enemy"):
                    hosts = [
                        candidate.index for candidate in self.placements
                        if candidate.kingdom == kingdom
                        and candidate.category == host_category
                        and candidate.index != source.index
                        and candidate.entity != poetter_entity
                        and not candidate.two_d_area
                        and not forced_tokens[candidate.index]
                        and placement_can_randomize(candidate)
                        and not (
                            self.spawn_restrictions
                            and spawn_restricted(candidate, poetter_entity)
                        )
                    ]
                    if hosts:
                        host = hosts[pick % len(hosts)]
                        break
                if host < 0:
                    # No valid host: keep the vanilla perch rather than let
                    # the kingdom lose its only Talkatoo.
                    talkatoo_handled.add(source.index)
                    continue
                # The perch itself draws from its normal domain, minus
                # Poetter -- the same random replacement the fill would
                # give it.
                rule = rule_by_placement.get(source.index)
                if rule is not None and rule.pool:
                    domain = list(rule.pool)
                else:
                    domain = mode_domain(source)
                if source.category not in {"npc", "prop", "enemy2d"}:
                    domain = [
                        entity_index for entity_index in domain
                        if self.entities[entity_index].category
                        not in {"npc", "prop", "enemy2d"}
                    ]
                domain = [
                    entity_index for entity_index in domain
                    if entity_index != poetter_entity
                ]
                stage_key = source.logic_stage or source.stage
                if stage_key in bowser_stages:
                    domain = [
                        entity_index for entity_index in domain
                        if self.entities[entity_index].name != "Koopa"
                    ]
                if self.spawn_restrictions:
                    domain = [
                        entity_index for entity_index in domain
                        if not spawn_restricted(source, entity_index)
                    ]
                replacement = self.placement_replacement(
                    seed, attempt, source, domain
                )
                if replacement < 0:
                    talkatoo_handled.add(source.index)
                    continue
                if self.spawn_restrictions:
                    note_spawn(source, resolved[source.index], replacement)
                resolved[source.index] = replacement
                if is_bowser_replacement(source.index, replacement):
                    bowser_stages.add(stage_key)
                if self.spawn_restrictions:
                    note_spawn(
                        self.placements[host], resolved[host], poetter_entity
                    )
                resolved[host] = poetter_entity
                talkatoo_handled.add(host)
                talkatoo_handled.add(source.index)

        assign_talkatoo_placements()

        for rule in self.rules:
            if rule.policy != POLICY_RANDOMIZE or forced_tokens[rule.placement]:
                continue
            if rule.placement in talkatoo_handled:
                continue
            placement = self.placements[rule.placement]
            if placement.entity < 0 or not category_enabled(placement):
                continue
            # Talkatoo relocation off: the fill never moves a Poetter perch
            # and never places a Poetter anywhere (the domain filter below).
            # Capture Graph witnesses above may still force one when authored
            # logic demands it -- removing that eligibility starves the solver.
            if not talkatoo_enabled and poetter_entity >= 0 \
                    and placement.entity == poetter_entity:
                continue
            if placement.category == "prop" and should_delete_prop(placement):
                if self.spawn_restrictions:
                    note_spawn(
                        placement, resolved[placement.index],
                        DELETED_PLACEMENT_ENTITY,
                    )
                resolved[placement.index] = DELETED_PLACEMENT_ENTITY
                continue
            if rule.pool:
                domain = list(rule.pool)
            else:
                domain = mode_domain(placement)
            # An NPC or prop may only appear as a target for a source of its
            # own category, and only because that category's mode asked for it.
            # Combat placements never gain them, and an authored rule pool
            # cannot reintroduce them -- rule pools predate the modes, so a
            # pool naming an NPC was written when NPCs could not be targets.
            # A 2D-area placement skips this: its domain is already the 2D
            # pool, whose enemy2d targets are the whole point.
            if placement.category not in {"npc", "prop", "enemy2d"} \
                    and not placement.two_d_area:
                domain = [
                    entity_index for entity_index in domain
                    if self.entities[entity_index].category
                    not in {"npc", "prop", "enemy2d"}
                ]
            # Poetter reaches a stage only through the Talkatoo relocation,
            # or not at all when that is off.
            if poetter_entity >= 0:
                domain = [
                    entity_index for entity_index in domain
                    if entity_index != poetter_entity
                ]
            if placement.category == "prop":
                domain = [
                    entity_index for entity_index in domain
                    if self.entities[entity_index].category != "prop"
                    or self.prop_spatial_compatible(
                        placement.entity, entity_index
                    )
                ]
            excluded_tokens = capped_exclusions.get(rule.placement)
            if excluded_tokens:
                domain = [
                    entity_index for entity_index in domain
                    if self.entities[entity_index].capture_token
                    not in excluded_tokens
                ]
            stage_key = placement.logic_stage or placement.stage
            if stage_key in bowser_stages:
                domain = [
                    entity_index for entity_index in domain
                    if self.entities[entity_index].name != "Koopa"
                ]
            if self.spawn_restrictions:
                domain = [
                    entity_index for entity_index in domain
                    if not spawn_restricted(placement, entity_index)
                ]
            replacement = self.placement_replacement(
                seed, attempt, placement, domain
            )
            if replacement >= 0:
                if self.spawn_restrictions:
                    note_spawn(placement, resolved[placement.index], replacement)
                resolved[placement.index] = replacement
                if is_bowser_replacement(placement.index, replacement):
                    bowser_stages.add(stage_key)

        for requirement_index, scenario in zip(
                witnesses, witness_scenarios):
            if not self.requirement_matches(
                    requirements[requirement_index], resolved, scenario):
                raise UnsatisfiedCaptureGates(
                    f"seed {seed} attempt {attempt}: witness "
                    f"{requirements[requirement_index].requirement_id} "
                    "failed verification",
                    FAILURE_WITNESS_VERIFICATION,
                )
        self.validate_spawn_restrictions(resolved, seed, attempt)
        self.validate_memory_assignment(resolved, seed, attempt)
        return ResolvedAssignment(
            entities=tuple(resolved),
            witness_ids=tuple(witness_descriptions),
        )


def _parse_pool(spec: str, entities: list[SwapEntity],
                entity_by_name: dict[str, int],
                any_pool: list[int],
                warn: Callable[[str], None],
                strict: bool = False) -> tuple[int, ...]:
    spec = (spec or "").strip()
    if not spec:
        return ()
    capture_pool = [entity.index for entity in entities
                    if entity.combat_target and entity.capture_token]
    first_for_token: dict[str, int] = {}
    for entity in entities:
        if entity.combat_target and entity.capture_token:
            first_for_token.setdefault(entity.capture_token, entity.index)
    result: list[int] = []
    for item in spec.split("|"):
        item = item.strip()
        if not item:
            continue
        if item.lower() == "any":
            result.extend(capture_pool)
        elif item.lower() == "all":
            result.extend(any_pool)
        elif item in entity_by_name:
            entity_index = entity_by_name[item]
            entity = entities[entity_index]
            if not entity.any_pool or entity.category not in {
                "capture", "enemy", "generator", "npc",
            }:
                message = f"unsafe pool target '{item}'"
                if strict:
                    raise ValueError(message)
                warn(message)
                continue
            result.append(entity_index)
        elif item in first_for_token:
            result.append(first_for_token[item])
        else:
            warn(f"unknown pool entry '{item}'")
    return tuple(dict.fromkeys(result))


def _parse_memory_int(row: dict[str, str], field_name: str,
                      default: int) -> int:
    raw = (row.get(field_name) or "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw, 0))
    except ValueError:
        return default


def _load_memory_data(
    config_dir: Path, entities: list[SwapEntity],
    warn: Callable[[str], None], strict: bool,
) -> tuple[dict[int, EntityMemoryCost], tuple[StageMemoryBudget, ...], bool]:
    """Read the versioned cost/budget tables.

    The checked-in cost table predates live-actor measurement. Its archive
    columns remain accepted, but missing live fields receive conservative
    values and are marked estimated. This makes an incomplete measurement
    explicit without reintroducing a zero-cost target.
    """
    rows = _read_csv(config_dir / "enemy_swap_costs.csv")
    if not rows:
        warn("enemy_swap_costs.csv is absent; memory admission is unavailable")
        return {}, (), False

    by_name: dict[str, dict[str, str]] = {}
    for row in rows:
        name = (row.get("unit_config_name") or "").strip()
        if not name:
            warn("memory cost row has no unit_config_name")
            continue
        if name in by_name:
            message = f"duplicate memory cost row '{name}'"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        by_name[name] = row

    entity_names = {entity.name for entity in entities}
    unknown_rows = sorted(set(by_name) - entity_names)
    if unknown_rows:
        message = "memory costs contain unknown entities: " + ", ".join(
            unknown_rows
        )
        if strict:
            raise ValueError(message)
        warn(message)

    # Source-only scenery entries are never constructed as replacements, so
    # runtime admission never prices them.  Requiring cost rows for thousands
    # of broad prop sources would add data without affecting a single
    # admission decision; only full-actor targets need a complete cost model.
    required_cost_entities = [
        entity for entity in entities if entity.full_actor_target
    ]
    missing = [
        entity.name for entity in required_cost_entities
        if entity.name not in by_name
    ]
    if missing:
        message = "memory costs missing entities: " + ", ".join(missing)
        if strict:
            raise ValueError(message)
        warn(message)

    costs: dict[int, EntityMemoryCost] = {}
    for entity in entities:
        row = by_name.get(entity.name)
        if row is None:
            continue
        defaults = DEFAULT_INSTANCE_BYTES.get(
            entity.category, DEFAULT_INSTANCE_BYTES["enemy"]
        )
        gpu_defaults = DEFAULT_GPU_BYTES.get(
            entity.category, DEFAULT_GPU_BYTES["enemy"]
        )
        resource_bytes = _parse_memory_int(
            row, "first_resource_bytes",
            _parse_memory_int(row, "resident_bytes", UNKNOWN_RESOURCE_BYTES),
        )
        if resource_bytes <= 0:
            resource_bytes = UNKNOWN_RESOURCE_BYTES
        raw_keys = (row.get("resource_keys") or "").strip()
        if not raw_keys:
            raw_keys = (row.get("archive") or "").strip()
        if not raw_keys or raw_keys in {"(estimated)", "(none)"}:
            keys = (f"unknown:{entity.name}",)
            key_bytes = (resource_bytes,)
        else:
            parsed_keys = tuple(
                item.strip() for item in raw_keys.replace("|", ";").split(";")
                if item.strip()
            )
            raw_sizes = (row.get("resource_key_bytes") or "").strip()
            parsed_sizes: tuple[int, ...] = ()
            if raw_sizes:
                try:
                    parsed_sizes = tuple(
                        max(0, int(item.strip(), 0))
                        for item in raw_sizes.replace("|", ";").split(";")
                        if item.strip()
                    )
                except ValueError:
                    warn(
                        f"invalid resource_key_bytes for '{entity.name}'; "
                        "using the combined resource key"
                    )
            if parsed_sizes and len(parsed_sizes) == len(parsed_keys):
                keys = parsed_keys
                key_bytes = parsed_sizes
                resource_bytes = sum(key_bytes)
            else:
                # Legacy archive values such as "Koopa+KoopaHack" are a
                # single deduplication identity until the runtime audit emits
                # per-archive sizes.
                keys = ("+".join(parsed_keys),)
                key_bytes = (resource_bytes,)

        first_instance = _parse_memory_int(
            row, "first_instance_bytes", defaults[0]
        ) or defaults[0]
        additional_instance = _parse_memory_int(
            row, "additional_instance_bytes", defaults[1]
        ) or defaults[1]
        generator_peak = _parse_memory_int(
            row, "generator_peak_bytes",
            DEFAULT_GENERATOR_PEAK_BYTES
            if entity.category == "generator"
            else first_instance + additional_instance,
        )
        if generator_peak <= 0:
            generator_peak = (
                DEFAULT_GENERATOR_PEAK_BYTES
                if entity.category == "generator"
                else first_instance + additional_instance
            )
        model_ubo_bytes = _parse_memory_int(
            row, "model_ubo_bytes", gpu_defaults[0]
        ) or gpu_defaults[0]
        shader_option_ubo_bytes = _parse_memory_int(
            row, "shader_option_ubo_bytes", gpu_defaults[1]
        ) or gpu_defaults[1]
        explicit_live_fields = any(
            (row.get(field) or "").strip()
            for field in (
                "first_resource_bytes", "first_instance_bytes",
                "additional_instance_bytes", "generator_peak_bytes",
                "model_ubo_bytes", "shader_option_ubo_bytes",
                "resource_keys", "measurement_status", "confidence",
                "measured",
            )
        )
        status = (
            (row.get("measurement_status") or "").strip().lower()
            or ("estimated" if not explicit_live_fields else "estimated")
        )
        confidence = (
            (row.get("confidence") or "").strip().lower()
            or "conservative"
        )
        measured = _parse_bool(row.get("measured") or "false")
        if not measured and status == "measured":
            status = "estimated"
        costs[entity.index] = EntityMemoryCost(
            first_resource_bytes=resource_bytes,
            first_instance_bytes=first_instance,
            additional_instance_bytes=additional_instance,
            generator_peak_bytes=generator_peak,
            resource_keys=keys,
            resource_key_bytes=key_bytes,
            heap_domain=(row.get("heap_domain") or "scene_resource+scene").strip(),
            measurement_status=status,
            confidence=confidence,
            measured=measured,
            model_ubo_bytes=model_ubo_bytes,
            shader_option_ubo_bytes=shader_option_ubo_bytes,
        )
        if not costs[entity.index].bounded:
            warn(f"memory cost for '{entity.name}' is not bounded")

    budget_rows = _read_csv(config_dir / "enemy_swap_stage_budgets.csv")
    budgets: list[StageMemoryBudget] = []
    seen_budgets: set[tuple[str, int]] = set()
    for row in budget_rows:
        stage = (row.get("stage") or "").strip()
        if not stage:
            warn("stage memory budget has no stage")
            continue
        try:
            scenario = int((row.get("scenario") or "0").strip(), 0)
        except ValueError:
            scenario = -1
        if not 0 <= scenario < MAX_PLACEMENT_SCENARIO:
            message = f"invalid memory budget scenario for '{stage}'"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        key = stage, scenario
        if key in seen_budgets:
            message = f"duplicate stage memory budget {stage}/{scenario}"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        seen_budgets.add(key)
        budgets.append(StageMemoryBudget(
            stage=stage,
            scenario=scenario,
            max_extra_resource_bytes=_parse_memory_int(
                row, "max_extra_resource_bytes", 0
            ),
            max_extra_scene_bytes=_parse_memory_int(
                row, "max_extra_scene_bytes", 0
            ),
            reserve_resource_bytes=_parse_memory_int(
                row, "reserve_resource_bytes", 0
            ),
            reserve_scene_bytes=_parse_memory_int(
                row, "reserve_scene_bytes", 0
            ),
        ))
    return costs, tuple(sorted(budgets, key=lambda item: (item.stage, item.scenario))), \
        all(entity.index in costs for entity in required_cost_entities)


SPAWN_RESTRICTION_STATUSES = frozenset({"suspected", "confirmed"})

# Zero means "no reviewed compatibility restrictions are present", which is a
# different statement from "every placement is allowed". Bump it whenever the
# emitted restriction table changes so a save can tell which data it was built
# against.
COMPATIBILITY_DATA_VERSION_NONE = 0
COMPATIBILITY_DATA_VERSION_REVIEWED = 1


def compatibility_data_version(
    restrictions: Sequence[SpawnRestriction],
) -> int:
    return (COMPATIBILITY_DATA_VERSION_REVIEWED if restrictions
            else COMPATIBILITY_DATA_VERSION_NONE)


def _spatial_axes(
    row: dict[str, str],
    prefix: str,
    name: str,
    warn: Callable[[str], None],
    strict: bool,
) -> tuple[int, int, int]:
    """Read a ``<prefix>_x/y/z`` extent triple, treating absent columns as 0."""

    axes: list[int] = []
    for axis in ("x", "y", "z"):
        raw = (row.get(f"{prefix}_{axis}") or "0").strip() or "0"
        try:
            axes.append(max(0, min(U32, int(float(raw)))))
        except ValueError:
            message = (
                f"prop spatial row '{name}' has invalid {prefix}_{axis}"
            )
            if strict:
                raise ValueError(message)
            warn(message)
            return (0, 0, 0)
    return (axes[0], axes[1], axes[2])


def _load_prop_spatial_data(
    config_dir: Path,
    entities: Sequence[SwapEntity],
    warn: Callable[[str], None],
    strict: bool,
) -> list[SwapEntity]:
    """Attach generated physical dimensions to prop entity records."""

    path = config_dir / "enemy_swap_spatial.csv"
    rows = _read_csv(path)
    if not rows:
        message = "enemy_swap_spatial.csv is absent; prop size matching is unavailable"
        if strict and any(
            entity.category == "prop" and entity.any_pool
            for entity in entities
        ):
            raise ValueError(message)
        warn(message)
        return list(entities)

    by_name: dict[str, dict[str, str]] = {}
    for row in rows:
        name = (row.get("unit_config_name") or "").strip()
        if not name:
            warn("prop spatial row has no unit_config_name")
            continue
        if name in by_name:
            message = f"duplicate prop spatial row '{name}'"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        by_name[name] = row

    known_names = {entity.name for entity in entities}
    for name in sorted(set(by_name) - known_names):
        warn(f"prop spatial row names unknown entity '{name}'")

    result: list[SwapEntity] = []
    missing_targets: list[str] = []
    for entity in entities:
        row = by_name.get(entity.name)
        if entity.category != "prop":
            result.append(entity)
            continue
        footprint = height = 0
        solid = False
        collision_axes = (0, 0, 0)
        model_axes = (0, 0, 0)
        if row is not None:
            try:
                footprint = max(
                    0, min(U32, int(float((row.get("footprint") or "0").strip())))
                )
                height = max(
                    0, min(U32, int(float((row.get("height") or "0").strip())))
                )
            except ValueError:
                message = f"prop spatial row '{entity.name}' has invalid dimensions"
                if strict:
                    raise ValueError(message)
                warn(message)
                footprint = height = 0
            raw_solid = (row.get("solid") or "false").strip().lower()
            if raw_solid not in {"0", "1", "false", "true", "no", "yes", "n", "y"}:
                message = f"prop spatial row '{entity.name}' has invalid solid flag"
                if strict:
                    raise ValueError(message)
                warn(message)
            solid = _parse_bool(raw_solid)
            # Absent on rows written before the axis columns existed, and on
            # hand-maintained ones. Zero means "unmeasured", which every shape
            # rule already reads as "no opinion".
            collision_axes = _spatial_axes(row, "collision", entity.name, warn, strict)
            model_axes = _spatial_axes(row, "model", entity.name, warn, strict)
        if entity.any_pool and (footprint <= 0 or height <= 0):
            missing_targets.append(entity.name)
        result.append(replace(
            entity,
            prop_footprint=footprint,
            prop_height=height,
            prop_solid=solid,
            prop_collision_axes=collision_axes,
            prop_model_axes=model_axes,
        ))

    if missing_targets:
        message = (
            "prop targets lack bounded spatial metadata: "
            + ", ".join(missing_targets)
        )
        if strict:
            raise ValueError(message)
        warn(message)
    return result


def _load_spawn_restrictions(
    config_dir: Path,
    entities: Sequence[SwapEntity],
    warn: Callable[[str], None],
    strict: bool,
    *,
    enforce_suspected: bool = False,
) -> tuple[SpawnRestriction, ...]:
    """Read config/enemy_spawn_restrictions.csv.

    Only ``confirmed`` rows are enforced unless ``enforce_suspected`` is set.
    ``suspected`` rows come from a single inferred reboot, which the audit
    cannot distinguish from an unrelated crash, so promoting them by default
    would remove entities from the pool on one-off evidence.
    """

    path = config_dir / "enemy_spawn_restrictions.csv"
    if not path.exists():
        return ()
    restrictions: list[SpawnRestriction] = []
    seen: set[tuple[str, int, int, int]] = set()
    for row in _read_csv(path):
        stage = (row.get("stage") or "").strip()
        if not stage:
            warn("spawn restriction has no stage")
            continue

        def fail(message: str) -> None:
            if strict:
                raise ValueError(message)
            warn(message)

        try:
            scenario = int((row.get("scenario") or "").strip(), 0)
            entity = int((row.get("target_entity") or "").strip(), 0)
            source_mask = int((row.get("source_mask") or "").strip(), 0)
            max_instances = int((row.get("max_instances") or "").strip(), 0)
        except ValueError:
            fail(f"spawn restriction for '{stage}' has a non-numeric field")
            continue
        if not 0 <= scenario < MAX_PLACEMENT_SCENARIO:
            fail(f"invalid spawn restriction scenario for '{stage}'")
            continue
        if not 0 <= entity < len(entities):
            fail(f"spawn restriction for '{stage}' names unknown entity {entity}")
            continue
        # target_name is redundant with the index but catches the dangerous
        # case: the entity table shifting under a hand-edited table.
        expected = (row.get("target_name") or "").strip()
        if expected and expected != entities[entity].name:
            fail(
                f"spawn restriction for '{stage}' has target_entity {entity} "
                f"('{entities[entity].name}') but target_name '{expected}'"
            )
            continue
        if not 1 <= source_mask <= 3:
            fail(f"invalid spawn restriction source_mask for '{stage}'")
            continue
        if not 0 <= max_instances <= 2:
            fail(f"invalid spawn restriction max_instances for '{stage}'")
            continue
        status = (row.get("status") or "").strip().lower()
        if status not in SPAWN_RESTRICTION_STATUSES:
            fail(f"invalid spawn restriction status '{status}' for '{stage}'")
            continue
        key = stage, scenario, entity, source_mask
        if key in seen:
            fail(f"duplicate spawn restriction {stage}/{scenario}/{entity}")
            continue
        seen.add(key)
        if status != "confirmed" and not enforce_suspected:
            continue
        restrictions.append(SpawnRestriction(
            stage=stage,
            scenario=scenario,
            entity=entity,
            source_mask=source_mask,
            max_instances=max_instances,
            reason=(row.get("reason") or "").strip(),
            status=status,
        ))
    return tuple(sorted(
        restrictions,
        key=lambda item: (item.stage, item.scenario, item.entity, item.source_mask),
    ))


def load_swap_config(config_dir: Path | None = None,
                     templates_dir: Path | None = None,
                     warn: Callable[[str], None] = lambda message: None,
                     strict: bool = False,
                     enforce_suspected: bool = False) -> SwapConfig:
    config_dir = config_dir or CONFIG_DIR
    templates_dir = templates_dir or (
        TEMPLATES_DIR if config_dir == CONFIG_DIR else config_dir
    )

    entities: list[SwapEntity] = []
    entity_by_name: dict[str, int] = {}
    for row in _read_csv(config_dir / "enemy_swap_entities.csv"):
        name = (row.get("unit_config_name") or "").strip()
        if not name:
            continue
        if name in entity_by_name:
            message = f"duplicate entity '{name}'"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        friendly_name = (row.get("friendly_name") or "").strip()
        if not friendly_name:
            friendly_name = (row.get("capture_token") or "").strip() or name
            message = (
                f"entity '{name}' has no friendly_name; "
                f"using '{friendly_name}'"
            )
            if strict:
                raise ValueError(message)
            warn(message)
        entity = SwapEntity(
            index=len(entities),
            name=name,
            friendly_name=friendly_name,
            class_name=(row.get("class_name") or "").strip() or name,
            category=(row.get("category") or "enemy").strip().lower(),
            capture_token=(row.get("capture_token") or "").strip(),
            swap_out=_parse_bool(row.get("swap_out") or "false"),
            any_pool=_parse_bool(row.get("any_pool") or "false"),
        )
        entity_by_name[name] = entity.index
        entities.append(entity)

    entities = _load_prop_spatial_data(config_dir, entities, warn, strict)
    any_pool = [entity.index for entity in entities if entity.combat_target]
    menu_pool = [entity.index for entity in entities if entity.menu_target]
    npc_pool = [entity.index for entity in entities
                if entity.any_pool and entity.category == "npc"]
    prop_pool = [entity.index for entity in entities
                 if entity.full_actor_target and entity.category == "prop"]
    two_d_pool = [entity.index for entity in entities
                  if entity.any_pool and entity.category == "enemy2d"]
    memory_costs, stage_memory_budgets, memory_data_available = (
        _load_memory_data(config_dir, entities, warn, strict)
    )
    spawn_restrictions = _load_spawn_restrictions(
        config_dir, entities, warn, strict, enforce_suspected=enforce_suspected
    )

    # Kingdom of each stage, from the graph editor's node table. The
    # placement inventory does not carry one, and the runtime cannot consult
    # GameDataFile at seed-generation time, so this map is what the generated
    # placement table bakes in. logic_stage is the better key -- placements
    # inside an embedded zone live in the parent's kingdom -- with the
    # physical stage as fallback.
    stage_kingdoms: dict[str, str] = {}
    for node_row in _read_csv(templates_dir / "logic_nodes.csv"):
        node_kingdom = (node_row.get("kingdom") or "").strip()
        node_stage = (node_row.get("stage") or "").strip()
        if not node_kingdom or not node_stage or node_stage in stage_kingdoms:
            continue
        stage_kingdoms[node_stage] = node_kingdom

    placements: list[SwapPlacement] = []
    seen_placements: set[tuple[str, str]] = set()
    for row in _read_csv(config_dir / "enemy_capture_map.csv"):
        stage = (row.get("stage") or "").strip()
        object_id = (row.get("object_id") or "").strip()
        if not stage or not object_id:
            continue
        key = stage, object_id
        if key in seen_placements:
            message = f"duplicate placement {stage}/{object_id}"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        seen_placements.add(key)
        unit_name = (row.get("unit_config_name") or "").strip()
        entity_index = entity_by_name.get(unit_name, -1)
        entity = entities[entity_index] if entity_index >= 0 else None
        placement_logic_stage = (
            (row.get("logic_stage") or "").strip() or stage
        )
        placements.append(SwapPlacement(
            index=-1,
            stage=stage,
            logic_stage=placement_logic_stage,
            object_id=object_id,
            unit_config_name=unit_name,
            entity=entity_index,
            category=entity.category if entity else (
                (row.get("category") or "other").strip().lower() or "other"
            ),
            capture_token=entity.capture_token if entity else "",
            scenario_mask=_parse_scenario_mask(row.get("scenarios") or ""),
            list_name=(row.get("list_name") or "").strip(),
            layer=(row.get("layer") or "").strip(),
            x=(row.get("x") or "").strip(),
            y=(row.get("y") or "").strip(),
            z=(row.get("z") or "").strip(),
            event_name=(row.get("event_name") or "").strip(),
            two_d_area=_parse_bool(row.get("in_2d_area") or "false"),
            kingdom=stage_kingdoms.get(placement_logic_stage)
                or stage_kingdoms.get(stage)
                or "",
        ))
    placements.sort(key=lambda placement: (placement.stage, placement.object_id))
    placements = [
        SwapPlacement(index=index, **{
            field_name: getattr(placement, field_name)
            for field_name in SwapPlacement.__dataclass_fields__
            if field_name != "index"
        })
        for index, placement in enumerate(placements)
    ]
    placement_by_key = {placement.key: placement.index
                        for placement in placements}

    rules: list[SwapRule] = []
    rule_by_placement: dict[int, int] = {}
    for row in _read_csv(config_dir / "enemy_swap_rules.csv"):
        stage = (row.get("stage") or "").strip()
        object_id = (row.get("object_id") or "").strip()
        placement_index = placement_by_key.get((stage, object_id), -1)
        raw_policy = (row.get("policy") or POLICY_KEEP).strip().lower()
        if raw_policy in LEGACY_RANDOMIZE_POLICIES:
            policy = POLICY_RANDOMIZE
            if raw_policy != POLICY_RANDOMIZE:
                warn(f"{stage}/{object_id}: legacy policy '{raw_policy}' "
                     f"treated as '{POLICY_RANDOMIZE}'")
        elif raw_policy == POLICY_KEEP:
            policy = POLICY_KEEP
        else:
            warn(f"{stage}/{object_id}: unknown policy '{raw_policy}', keeping")
            policy = POLICY_KEEP
        if placement_index < 0:
            if policy != POLICY_KEEP:
                warn(f"{stage}/{object_id}: rule has no extracted placement")
            continue
        if placement_index in rule_by_placement:
            message = f"{stage}/{object_id}: duplicate rule; keeping first"
            if strict:
                raise ValueError(message)
            warn(message)
            continue
        placement = placements[placement_index]
        if placement.entity < 0 and policy != POLICY_KEEP:
            warn(f"{stage}/{object_id}: unknown source entity; keeping")
            policy = POLICY_KEEP
        if (
            placement.entity >= 0
            and policy == POLICY_RANDOMIZE
            and not entities[placement.entity].swap_out
        ):
            message = (
                f"{stage}/{object_id}: source entity "
                f"'{entities[placement.entity].name}' is not swap-out safe"
            )
            if strict:
                raise ValueError(message)
            warn(f"{message}; keeping")
            policy = POLICY_KEEP
        if policy == POLICY_RANDOMIZE and not placement.runtime_source_safe:
            warn(
                f"{stage}/{object_id}: event-driven NPC is not runtime-safe; "
                "keeping"
            )
            policy = POLICY_KEEP
        pool = _parse_pool(
            row.get("pool") or "",
            entities,
            entity_by_name,
            any_pool,
            warn,
            strict,
        )
        invalid_domain = [
            entity_index for entity_index in pool
            if not entities[entity_index].combat_target
        ]
        if invalid_domain:
            names = ", ".join(
                entities[index].name for index in invalid_domain
            )
            message = (
                f"{stage}/{object_id}: pool violates the "
                f"{placement.category} compatibility domain: {names}"
            )
            if strict:
                raise ValueError(message)
            warn(message)
            pool = tuple(
                index for index in pool
                if index not in invalid_domain
            )
        rule_index = len(rules)
        rule_by_placement[placement_index] = rule_index
        rules.append(SwapRule(
            index=rule_index,
            placement=placement_index,
            policy=policy,
            pool=pool,
        ))

    def fail(message: str) -> None:
        if strict:
            raise ValueError(message)
        warn(message)

    legacy_gate_rows = _read_csv(templates_dir / "capture_gates.csv")
    if legacy_gate_rows:
        fail(
            "logic/templates/capture_gates.csv is no longer read: open the "
            "graph editor (it migrates capture gates into the Capture Graph), "
            "save the kingdom and re-export"
        )

    requirement_rows = _read_csv(templates_dir / "capture_requirements.csv")
    object_rows = _read_csv(templates_dir / "capture_requirement_objects.csv")
    lock_rows = _read_csv(templates_dir / "capture_locks.csv")

    member_keys: dict[str, list[tuple[str, str]]] = {}
    for row in object_rows:
        requirement_id = (row.get("requirement_id") or "").strip()
        stage = (row.get("placement_stage") or "").strip()
        object_id = (row.get("object_id") or "").strip()
        if not requirement_id or not stage or not object_id:
            fail("capture requirement object row is missing requirement_id "
                 "or placement key")
            continue
        key = stage, object_id
        values = member_keys.setdefault(requirement_id, [])
        if key in values:
            fail(f"capture requirement '{requirement_id}' repeats member "
                 f"{stage}/{object_id}")
            continue
        values.append(key)

    # Route ownership and completeness are validated here, rather than being
    # inferred into replacement rules. This keeps graph logic authoritative.
    route_rows = _read_csv(templates_dir / "route_edges.csv")
    token_rows = _read_csv(templates_dir / "logic_tokens.csv")
    node_rows = _read_csv(templates_dir / "logic_nodes.csv")
    token_names = {
        (row.get("token") or "").strip() for row in token_rows
    }
    capture_tokens = {
        (row.get("token") or "").strip()
        for row in token_rows
        if (row.get("token_type") or "").strip() == "capture"
    }
    alternative_target_keys = {
        (
            (row.get("logic_stage") or "").strip(),
            (row.get("target_id") or "").strip(),
        )
        for row in requirement_rows
        if (row.get("kind") or "").strip() == REQUIREMENT_ALTERNATIVE
    }

    # Moon requirements are capture targets through internal self-edge IDs.
    # They go through the same solver as route targets while remaining
    # invisible to normal graph traversal; generate_runtime_logic.py emits the
    # identical rows (same rule, same order) into LogicData.
    def moon_requirement_has_capture(expression: str) -> bool:
        try:
            alternatives = _requirement_dnf(expression)
        except ValueError:
            return False
        return any(
            token in capture_tokens
            for alternative in alternatives
            for token in alternative
        )

    for moon in _read_csv(templates_dir / "moon_access.csv"):
        uid = (moon.get("uid") or "").strip()
        stage = (moon.get("stage") or "").strip()
        if not uid or not stage:
            continue
        from_node = (moon.get("from_node_id") or "").strip()
        if not from_node:
            from_node = f"{stage}::start"
        for kind, field, option_scenarios, difficulty in (
            ("state", "state_requirement_expr", "", ""),
            (
                "local", "requirement_expr",
                moon.get("option_scenarios") or "",
                moon.get("difficulty") or "",
            ),
        ):
            requirement = moon.get(field) or ""
            target_id = f"moon_{kind}_{uid}"
            if not moon_requirement_has_capture(requirement) and not (
                kind == "local"
                and (stage, target_id) in alternative_target_keys
            ):
                continue
            route_rows.append({
                "edge_id": target_id,
                "kingdom": (moon.get("kingdom") or "").strip(),
                "from_node_id": from_node,
                "to_node_id": from_node,
                "requirement_expr": requirement,
                "difficulty": difficulty,
                "option_scenarios": option_scenarios,
                # The moon only exists in the scenarios its shine is placed
                # in, so its capture requirement only has to survive there.
                # Without this the rule is enforced in scenarios the moon is
                # absent from, where the objects it would force are usually
                # absent too -- an unsatisfiable constraint that fails every
                # attempt of every seed.
                "_scenario_restrict": (
                    moon.get("shine_info_available_scenarios") or ""),
                "_logic_stage": stage,
                "bidirectional": "true",
                "_moon_gate": "true",
            })
    # edge_id is only unique within a kingdom (the graph editor numbers each
    # kingdom's routes independently), so routes are keyed by (kingdom, edge_id).
    route_by_id: dict[tuple[str, str], dict[str, str]] = {}
    for row in route_rows:
        edge_id = (row.get("edge_id") or "").strip()
        if not edge_id:
            continue
        kingdom = (row.get("kingdom") or "").strip()
        key = (kingdom, edge_id)
        if key in route_by_id:
            fail(f"duplicate route edge '{edge_id}' in '{kingdom}'")
            continue
        route_by_id[key] = row
    node_by_id: dict[str, dict[str, str]] = {}
    for row in node_rows:
        node_id = (row.get("node_id") or "").strip()
        if not node_id:
            continue
        if node_id in node_by_id:
            fail(f"duplicate logic node '{node_id}'")
            continue
        node_by_id[node_id] = row

    def edge_logic_stage(edge: dict[str, str]) -> str:
        if edge.get("_logic_stage"):
            return edge["_logic_stage"]
        from_node = node_by_id.get((edge.get("from_node_id") or "").strip())
        return (
            (from_node.get("stage") or "").strip()
            if from_node else
            (edge.get("from_node_id") or "").split("::", 1)[0]
        )

    # Every capture target keyed by (logic_stage, target_id), in table order:
    # routes first, then moon rows. Stage names belong to one kingdom, so
    # this key is unique even though edge ids repeat across kingdoms.
    targets: dict[tuple[str, str], dict[str, str]] = {}
    target_options: dict[tuple[str, str], list[tuple[tuple[str, ...], tuple[str, ...]]] | None] = {}
    for (kingdom, edge_id), edge in route_by_id.items():
        key = (edge_logic_stage(edge), edge_id)
        if key in targets:
            fail(f"duplicate capture target '{edge_id}' in '{key[0]}'")
            continue
        targets[key] = edge
        try:
            target_options[key] = _requirement_dnf_split(
                edge.get("requirement_expr") or ""
            )
        except ValueError as exc:
            target_options[key] = None
            if strict and not edge.get("_moon_gate"):
                raise ValueError(
                    f"edge '{edge_id}' has malformed requirement: {exc}"
                ) from exc

    swappable_tokens = {
        entity.capture_token for entity in entities
        if entity.capture_token and entity.swap_out
    }
    safe_capture_tokens = {
        entity.capture_token for entity in entities
        if entity.combat_target and entity.capture_token
    }
    # Entity capture tokens the Logic Graph knows as something other than a
    # capture: the rideables, whose tokens are lockable movement abilities.
    rideable_tokens = {
        entity.capture_token for entity in entities
        if entity.capture_token and entity.capture_token not in capture_tokens
    }

    def randomizable(stage: str, token: str) -> bool:
        return token in swappable_tokens \
            and not is_stage_locked_capture(stage, token)

    def target_mask_context(edge: dict[str, str], option_count: int
                            ) -> tuple[list[int], int, int]:
        raw = _option_scenario_masks(
            edge.get("option_scenarios") or "", option_count)
        restrict = _scenario_list_mask(edge.get("_scenario_restrict") or "")
        # Mask 0 is unrestricted, so one open option leaves the union open.
        union = 0
        if raw and all(mask != 0 for mask in raw):
            for mask in raw:
                union |= mask
        masks = [
            _restrict_option_mask(mask, restrict) if restrict else mask
            for mask in raw
        ]
        return masks, union, restrict

    # ---- Capture requirement rows ----------------------------------------
    loaded: list[dict] = []
    seen_requirement_ids: set[str] = set()
    logic_row_keys: set[tuple[str, str, str]] = set()
    for row in requirement_rows:
        requirement_id = (row.get("requirement_id") or "").strip()
        kind = (row.get("kind") or "").strip()
        kingdom = (row.get("kingdom") or "").strip()
        logic_stage = (row.get("logic_stage") or "").strip()
        target_id = (row.get("target_id") or "").strip()
        token = (row.get("capture_token") or "").strip()
        mode = (row.get("match_mode") or MATCH_ANY).strip().lower()
        if not requirement_id:
            fail("capture requirement row has an empty requirement_id")
            continue
        if requirement_id in seen_requirement_ids:
            fail(f"duplicate capture requirement '{requirement_id}'")
            continue
        seen_requirement_ids.add(requirement_id)
        if kind not in (REQUIREMENT_LOGIC, REQUIREMENT_ALTERNATIVE):
            fail(f"capture requirement '{requirement_id}' has unknown kind '{kind}'")
            continue
        if mode not in MATCH_MODES:
            fail(f"capture requirement '{requirement_id}' has invalid "
                 f"match_mode '{mode}'")
            continue
        if mode == MATCH_NONE and kind != REQUIREMENT_LOGIC:
            fail(f"alternative '{requirement_id}' cannot use match_mode none")
            continue
        try:
            minimum = int((row.get("minimum_count") or "0").strip() or "0")
        except ValueError:
            fail(f"capture requirement '{requirement_id}' has invalid minimum_count")
            continue
        target_key = (logic_stage, target_id)
        edge = targets.get(target_key)
        if edge is None:
            fail(f"capture requirement '{requirement_id}' references missing "
                 f"target '{target_id}' in '{logic_stage}'")
            continue
        if kingdom != (edge.get("kingdom") or "").strip():
            fail(f"capture requirement '{requirement_id}' kingdom does not own "
                 f"target '{target_id}'")
        options = target_options.get(target_key)

        difficulty = 0
        scenario_mask = 0
        extra_tokens: tuple[str, ...] = ()
        extra_nodes: tuple[str, ...] = ()
        if kind == REQUIREMENT_LOGIC:
            named = {
                atom for tokens, _ in (options or []) for atom in tokens
            }
            if token not in named:
                fail(f"capture requirement '{requirement_id}': the Logic Graph "
                     f"no longer names '{token}' on '{target_id}'")
                continue
            if not randomizable(logic_stage, token):
                warn(f"capture requirement '{requirement_id}': '{token}' is "
                     "never randomized; ignoring it")
                continue
            logic_key = (logic_stage, target_id, token)
            if logic_key in logic_row_keys:
                fail(f"capture requirement '{requirement_id}' repeats the "
                     f"'{token}' rule on '{target_id}'")
                continue
            logic_row_keys.add(logic_key)
        else:
            raw_expression = (edge.get("requirement_expr") or "").strip().lower()
            if target_id.startswith("moon_state_") or not options \
                    or raw_expression in ("", "free", "impossible"):
                fail(f"alternative '{requirement_id}': target '{target_id}' "
                     "has no Logic Graph options to stand beside")
                continue
            # A capture, or a rideable whose logic token is a movement ability
            # (Jaxi, Bike, RocketFlower): the objects become the rideable
            # and the player still needs the ability to use it.
            if token not in capture_tokens and not (
                token in token_names and token in rideable_tokens
            ):
                fail(f"alternative '{requirement_id}': '{token}' is not a "
                     "capture or rideable")
                continue
            if token not in safe_capture_tokens:
                # Dropped, not fatal: the target pool legitimately shrinks
                # when an audit proves an entity never constructs.
                warn(f"alternative '{requirement_id}' capture '{token}' has "
                     "no vetted producer; ignoring it")
                continue
            difficulty_name = (row.get("difficulty") or "casual").strip().lower()
            if difficulty_name not in DIFFICULTY_RANK:
                fail(f"alternative '{requirement_id}' has invalid difficulty "
                     f"'{difficulty_name}'")
                continue
            difficulty = DIFFICULTY_RANK[difficulty_name]
            try:
                extra = _requirement_dnf_split(
                    row.get("extra_requirement_expr") or "")
            except ValueError as exc:
                fail(f"alternative '{requirement_id}' has a malformed "
                     f"extra requirement: {exc}")
                continue
            if len(extra) > 1:
                fail(f"alternative '{requirement_id}' extra requirement must "
                     "be a single '&' list")
                continue
            if extra:
                extra_tokens, extra_nodes = extra[0]
            bad_tokens = [
                atom for atom in extra_tokens
                if atom not in token_names or atom in capture_tokens
            ]
            if bad_tokens:
                fail(f"alternative '{requirement_id}' extra requirement names "
                     f"unknown or capture tokens: {', '.join(bad_tokens)}")
                continue
            _, union, restrict = target_mask_context(edge, len(options))
            scenario_mask = _option_scenario_masks(
                row.get("option_scenarios") or "", 1)[0]
            if union:
                scenario_mask = _restrict_option_mask(scenario_mask, union)
            if restrict:
                scenario_mask = _restrict_option_mask(scenario_mask, restrict)

        members: list[int] = []
        missing_member = False
        for key in member_keys.get(requirement_id, []):
            placement_index = placement_by_key.get(key, -1)
            if placement_index < 0:
                warn(f"capture requirement '{requirement_id}' references "
                     f"missing placement {key[0]}/{key[1]}")
                missing_member = True
                continue
            members.append(placement_index)
        if missing_member and strict:
            raise ValueError(f"missing capture requirement member: {requirement_id}")
        if mode == MATCH_NONE:
            if members:
                fail(f"capture requirement '{requirement_id}' says no object "
                     "works but lists objects")
                continue
        else:
            if not members:
                fail(f"capture requirement '{requirement_id}' has no valid members")
                continue
            if any(placements[member].logic_stage != logic_stage
                   for member in members):
                fail(f"capture requirement '{requirement_id}' contains an "
                     f"object outside {logic_stage}")
                continue
            if mode in (MATCH_AT_LEAST, MATCH_AT_MOST) \
                    and not (1 <= minimum <= len(members)):
                fail(f"capture requirement '{requirement_id}' minimum_count "
                     "threshold must be within its members")
                continue
            required = len(members) if mode == MATCH_ALL else (
                minimum if mode == MATCH_AT_LEAST else 1)
            scenario_possible = False
            for scenario_index in range(32):
                active = sum(
                    1 for member in members
                    if placements[member].scenario_mask & (1 << scenario_index)
                )
                possible = (
                    active == len(members) if mode == MATCH_ALL
                    else active >= required
                )
                if possible:
                    scenario_possible = True
                    break
            if not scenario_possible:
                fail(f"capture requirement '{requirement_id}' has no scenario "
                     f"in which its {mode} threshold can be met")
        loaded.append({
            "requirement_id": requirement_id,
            "kind": kind,
            "kingdom": kingdom,
            "logic_stage": logic_stage,
            "target_id": target_id,
            "capture_token": token,
            "match_mode": mode,
            "minimum_count": minimum if mode in (MATCH_AT_LEAST, MATCH_AT_MOST) else 0,
            "members": tuple(members),
            "difficulty": difficulty,
            "scenario_mask": scenario_mask,
            "extra_tokens": tuple(extra_tokens),
            "extra_nodes": tuple(extra_nodes),
            "notes": (row.get("notes") or "").strip(),
        })

    # ---- Review state ("vanilla until reviewed") ---------------------------
    # One slot per randomizable capture a target's Logic Graph requirement
    # names. A (map, capture) pair opens up to randomization only once every
    # slot for it in that map has a logic row -- specific objects or "no
    # object works". Until then every placement of that capture there stays
    # vanilla and the pair's logic rows are ignored: a half-reviewed set would
    # randomize the whole population while some target still relies on it.
    slots: dict[tuple[str, str], list[tuple[str, str]]] = {}
    logic_referenced_all: set[tuple[str, str]] = set()
    for (logic_stage, target_id), options in target_options.items():
        if not options:
            continue
        seen_tokens: set[str] = set()
        kingdom = (targets[(logic_stage, target_id)].get("kingdom") or "").strip()
        for tokens, _ in options:
            for token in tokens:
                if token not in capture_tokens or token in seen_tokens:
                    continue
                seen_tokens.add(token)
                logic_referenced_all.add((logic_stage, token))
                if randomizable(logic_stage, token):
                    slots.setdefault((logic_stage, token), []).append(
                        (kingdom, target_id))
    logic_rows_present = {
        (entry["logic_stage"], entry["target_id"], entry["capture_token"])
        for entry in loaded if entry["kind"] == REQUIREMENT_LOGIC
    }
    gated_stage_tokens: set[tuple[str, str]] = set()
    ungated_logic_captures: list[tuple[str, str, str, str]] = []
    unreviewed_logic_captures: list[tuple[str, str, str, str]] = []
    for (logic_stage, token), slot_targets in slots.items():
        missing = [
            (kingdom, target_id) for kingdom, target_id in slot_targets
            if (logic_stage, target_id, token) not in logic_rows_present
        ]
        if not missing:
            gated_stage_tokens.add((logic_stage, token))
            continue
        for kingdom, target_id in missing:
            unreviewed_logic_captures.append(
                (kingdom, target_id, logic_stage, token))
        if len(missing) < len(slot_targets):
            for kingdom, target_id in missing:
                ungated_logic_captures.append(
                    (kingdom, target_id, logic_stage, token))
                warn(f"target '{target_id}' capture '{token}' is not reviewed; "
                     f"'{token}' stays vanilla in {logic_stage} until it is")
    loaded = [
        entry for entry in loaded
        if entry["kind"] != REQUIREMENT_LOGIC
        or (entry["logic_stage"], entry["capture_token"]) in gated_stage_tokens
    ]

    reliable_captures = reliable_capture_tokens(entities)

    def stage_capture_reliable(stage: str, token: str) -> bool:
        return (stage, token) not in gated_stage_tokens

    logic_referenced_stage_tokens = set(slots)
    # Companion actors follow every capture the map's logic can use: the
    # Logic Graph's own and any alternative's (a Lava Bubble placed as an
    # alternative still needs its Magmato).
    companion_referenced = logic_referenced_all | {
        (entry["logic_stage"], entry["capture_token"])
        for entry in loaded if entry["kind"] == REQUIREMENT_ALTERNATIVE
    }

    def logic_pins_rule(rule: SwapRule) -> bool:
        placement = placements[rule.placement]
        key = placement.logic_stage, placement.capture_token
        return (
            rule.policy == POLICY_RANDOMIZE
            and key in logic_referenced_stage_tokens
            and stage_capture_reliable(*key)
        )

    def companion_pins_rule(rule: SwapRule) -> bool:
        # A route that names a capture token often needs a second actor on
        # the same stage to be usable at all -- a Lava Bubble is only a
        # route if the Magmato it bounces off is still there. Pin the
        # companions of every token the stage's logic references.
        if rule.policy != POLICY_RANDOMIZE:
            return False
        placement = placements[rule.placement]
        if placement.entity < 0:
            return False
        entity_name = entities[placement.entity].name
        return any(
            entity_name in companions
            and (placement.logic_stage, token) in companion_referenced
            for token, companions in COMPANION_TOKEN_ENTITIES.items()
        )

    # Record what the pin actually covered so the operator can see which
    # (stage, token) pairs are waiting on review. Reviewing is the only way to
    # opt a logic-referenced capture into randomization, so this doubles as
    # the to-do list for widening the pool.
    pinned_captures: dict[tuple[str, str], int] = {}
    companion_pins: dict[tuple[str, str], int] = {}
    pinned_placements: set[int] = set()
    for rule in rules:
        placement = placements[rule.placement]
        if logic_pins_rule(rule):
            key = placement.logic_stage, placement.capture_token
            pinned_captures[key] = pinned_captures.get(key, 0) + 1
            pinned_placements.add(rule.placement)
        elif companion_pins_rule(rule):
            key = placement.logic_stage, entities[placement.entity].name
            companion_pins[key] = companion_pins.get(key, 0) + 1
            pinned_placements.add(rule.placement)
    # Placements the same logic depends on can also carry a keep rule from
    # config: their capture pair is still pinned for authored rules.
    for placement in placements:
        key = placement.logic_stage, placement.capture_token
        if placement.capture_token and key in logic_referenced_stage_tokens \
                and stage_capture_reliable(*key):
            pinned_placements.add(placement.index)

    # ---- Locks -------------------------------------------------------------
    locked_placements: set[int] = set()
    seen_locks: set[tuple[str, str, str, str]] = set()
    for row in lock_rows:
        logic_stage = (row.get("logic_stage") or "").strip()
        target_id = (row.get("target_id") or "").strip()
        stage = (row.get("placement_stage") or "").strip()
        object_id = (row.get("object_id") or "").strip()
        lock_key = (logic_stage, target_id, stage, object_id)
        if lock_key in seen_locks:
            continue
        seen_locks.add(lock_key)
        if (logic_stage, target_id) not in targets:
            fail(f"lock on {stage}/{object_id} references missing target "
                 f"'{target_id}' in '{logic_stage}'")
            continue
        placement_index = placement_by_key.get((stage, object_id), -1)
        if placement_index < 0:
            fail(f"lock on '{target_id}' references missing placement "
                 f"{stage}/{object_id}")
            continue
        if placements[placement_index].logic_stage != logic_stage:
            fail(f"lock on '{target_id}': {stage}/{object_id} is not in "
                 f"{logic_stage}")
            continue
        locked_placements.add(placement_index)

    # Randomize rules the two logic pins above turn into keeps (not the locks,
    # and not config keeps). Recorded so a run mode that does not ask logic
    # to find captures in place (Capture Wheel) can undo exactly these.
    logic_pinned_placements = frozenset(
        rule.placement for rule in rules
        if logic_pins_rule(rule) or companion_pins_rule(rule))

    rules = [
        replace(rule, policy=POLICY_KEEP)
        if logic_pins_rule(rule) or companion_pins_rule(rule)
        or rule.placement in locked_placements else rule
        for rule in rules
    ]

    # A locked actor keeps its vanilla capture; rules relying on it becoming
    # something else lose that object.
    for entry in loaded:
        if entry["match_mode"] == MATCH_NONE:
            continue
        blocked = [
            member for member in entry["members"]
            if member in locked_placements
            and placements[member].capture_token != entry["capture_token"]
        ]
        if not blocked:
            continue
        members = entry["members"]
        required = len(members) if entry["match_mode"] == MATCH_ALL else (
            entry["minimum_count"] if entry["match_mode"] == MATCH_AT_LEAST else 1)
        names = ", ".join(
            f"{placements[member].stage}/{placements[member].object_id}"
            for member in blocked)
        message = (f"capture requirement '{entry['requirement_id']}': locked "
                   f"actor(s) {names} always stay vanilla")
        if entry["match_mode"] == MATCH_ALL \
                or len(members) - len(blocked) < required:
            fail(message + " and the rule can no longer be met")
        else:
            warn(message)

    # ---- Object requirements -----------------------------------------------
    object_requirements = [
        CaptureObjectRequirement(index=index, **entry)
        for index, entry in enumerate(loaded)
    ]
    logic_requirement_by_key: dict[tuple[str, str, str], int] = {}
    alternative_lists: dict[tuple[str, str], list[int]] = {}
    for requirement in object_requirements:
        if requirement.is_alternative:
            alternative_lists.setdefault(
                (requirement.logic_stage, requirement.target_id), []
            ).append(requirement.index)
        else:
            logic_requirement_by_key[(
                requirement.logic_stage, requirement.target_id,
                requirement.capture_token)] = requirement.index
    alternatives_by_target = {
        key: tuple(sorted(
            indices,
            key=lambda index: object_requirements[index].requirement_id))
        for key, indices in alternative_lists.items()
    }

    # Every object a rule names by id is opted in (see build_assignment's
    # can_force), except locked actors, placements the unreviewed Logic Graph
    # or a companion still pins, and event-driven NPCs the spawn hook would
    # refuse anyway -- the seed must never rely on a swap that cannot spawn.
    authored = {
        member for requirement in object_requirements
        for member in requirement.members
    }
    refused = {
        member for member in authored
        if not placements[member].runtime_source_safe
    }
    for member in sorted(refused):
        warn(f"{placements[member].stage}/{placements[member].object_id}: "
             "event-driven NPC is refused at spawn; it can only count while "
             "vanilla")
    forceable_members = frozenset(
        authored - locked_placements - pinned_placements - refused)

    # ---- Solver targets ------------------------------------------------------
    route_constraints: list[RouteCaptureConstraint] = []
    bonus_targets: list[tuple[str, str, tuple[int, ...]]] = []
    for (logic_stage, target_id), edge in targets.items():
        options = target_options.get((logic_stage, target_id))
        alternatives = alternatives_by_target.get((logic_stage, target_id), ())
        if not options:
            continue
        masks, _, _ = target_mask_context(edge, len(options))
        difficulties = _option_difficulties(
            edge.get("difficulty") or "",
            len(options),
        )
        route_options = tuple(
            RouteCaptureOption(
                requirements=tuple(
                    logic_requirement_by_key[(logic_stage, target_id, token)]
                    for token in tokens
                    if token in capture_tokens
                    and (logic_stage, token) in gated_stage_tokens
                    and (logic_stage, target_id, token)
                    in logic_requirement_by_key
                ),
                scenario_mask=masks[index],
                difficulty=difficulties[index],
                is_capture_only=bool(tokens) and not nodes and all(
                    token in capture_tokens for token in tokens
                ),
            )
            for index, (tokens, nodes) in enumerate(options)
        )
        solved = any(option.requirements for option in route_options)
        # Only targets the solver walks go through the runtime's fixed-size
        # candidate scratch; plain traversal evaluation has no such limit.
        if (solved or alternatives) \
                and len(options) + len(alternatives) > MAX_TARGET_CANDIDATES:
            fail(f"target '{target_id}' in {logic_stage} has "
                 f"{len(options)} options and {len(alternatives)} "
                 f"alternatives; at most {MAX_TARGET_CANDIDATES} together")
        if solved:
            route_constraints.append(RouteCaptureConstraint(
                target_id=target_id,
                kingdom=(edge.get("kingdom") or "").strip(),
                logic_stage=logic_stage,
                options=route_options,
                alternatives=alternatives,
            ))
        elif alternatives:
            bonus_targets.append((logic_stage, target_id, alternatives))

    result = SwapConfig(
        entities=entities,
        placements=placements,
        rules=rules,
        object_requirements=object_requirements,
        any_pool=any_pool,
        menu_pool=menu_pool,
        npc_pool=npc_pool,
        prop_pool=prop_pool,
        two_d_pool=two_d_pool,
        entity_by_name=entity_by_name,
        placement_by_key=placement_by_key,
        logic_requirement_by_key=logic_requirement_by_key,
        alternatives_by_target=alternatives_by_target,
        route_constraints=route_constraints,
        bonus_targets=tuple(bonus_targets),
        ungated_logic_captures=tuple(ungated_logic_captures),
        unreviewed_logic_captures=tuple(unreviewed_logic_captures),
        gated_stage_tokens=gated_stage_tokens,
        locked_placements=frozenset(locked_placements),
        forceable_members=forceable_members,
        reliable_captures=reliable_captures,
        pinned_captures=pinned_captures,
        companion_pins=companion_pins,
        logic_pinned_placements=logic_pinned_placements,
        memory_costs=memory_costs,
        stage_memory_budgets=stage_memory_budgets,
        spawn_restrictions=spawn_restrictions,
        memory_data_available=memory_data_available,
    )
    if strict and object_requirements:
        # Every mode combination a player can select, not just on/off: the
        # narrow modes change which targets a rule can be satisfied by, so a
        # solver that only holds for the widest pool is not good enough.
        settings_combinations = (
            ("enemy", SWAP_MODE_OFF, SWAP_MODE_OFF, 0),
            ("enemy+npc", SWAP_MODE_SAME_CATEGORY, SWAP_MODE_OFF, 0),
            ("enemy+npc-combat", SWAP_MODE_WITH_COMBAT, SWAP_MODE_OFF, 0),
            ("enemy+prop", SWAP_MODE_OFF, SWAP_MODE_SAME_CATEGORY, 30),
            ("enemy+prop-combat", SWAP_MODE_OFF, SWAP_MODE_WITH_COMBAT, 30),
            ("enemy+prop-delete", SWAP_MODE_OFF,
             SWAP_MODE_WITH_DELETION, 30),
            ("enemy+npc+prop",
             SWAP_MODE_WITH_COMBAT, SWAP_MODE_WITH_COMBAT, 30),
        )
        for logic_difficulty in DIFFICULTY_RANK:
            for label, npc_mode, prop_mode, prop_chance \
                    in settings_combinations:
                try:
                    result.build_assignment(
                        0, 0,
                        enemy_enabled=True,
                        npc_mode=npc_mode,
                        prop_mode=prop_mode,
                        prop_chance=prop_chance,
                        alternative_chance=100,
                        logic_difficulty=logic_difficulty,
                    )
                except UnsatisfiedCaptureGates as exc:
                    raise ValueError(
                        "global capture requirement solver validation failed "
                        f"for {logic_difficulty}/{label}, "
                        f"code {exc.code}: {exc}"
                    ) from exc
    return result
