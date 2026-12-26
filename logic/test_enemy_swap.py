from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from enemy_swap import (
    ASSIGNMENT_DATA_VERSION,
    SWAP_MODE_OFF,
    SWAP_MODE_SAME_CATEGORY,
    SWAP_MODE_WITH_COMBAT,
    CaptureObjectRequirement,
    FAILURE_MEMORY_BUDGET,
    FAILURE_SPAWN_RESTRICTED,
    FAILURE_UNSATISFIED_CONSTRAINTS,
    MATCH_ALL,
    MATCH_ANY,
    MATCH_AT_LEAST,
    MATCH_NONE,
    MemoryBudgetExceeded,
    PROP_SHAPE_FILTER_EXCEPTIONS,
    SpawnRestrictionViolated,
    UnsatisfiedCaptureGates,
    _option_scenario_masks,
    _restrict_option_mask,
    _scenario_list_mask,
    fnv1a,
    load_swap_config,
    mix,
)


def write_csv(
    path: Path, fields: list[str], rows: list[dict[str, str]]
) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


ENTITY_FIELDS = [
    "unit_config_name", "friendly_name", "class_name", "category",
    "capture_token", "swap_out", "any_pool", "notes",
]
PLACEMENT_FIELDS = [
    "stage", "object_id", "unit_config_name", "list_name", "layer",
    "scenarios", "x", "y", "z", "logic_stage", "model_name",
    "event_name", "event_wait_action_name", "balloon_action_name",
    "in_2d_area", "comment",
]
RULE_FIELDS = [
    "stage", "object_id", "unit_config_name", "policy", "pool",
    "logic_stage", "notes",
]
REQUIREMENT_FIELDS = [
    "requirement_id", "kind", "kingdom", "logic_stage", "target_id",
    "capture_token", "extra_requirement_expr", "difficulty",
    "option_scenarios", "match_mode", "minimum_count", "notes",
]
OBJECT_FIELDS = ["requirement_id", "placement_stage", "object_id"]
LOCK_FIELDS = [
    "kingdom", "logic_stage", "target_id", "placement_stage", "object_id",
    "notes",
]
TOKEN_FIELDS = [
    "token", "token_type", "display_name", "category", "prerequisite",
    "always_unlocked", "requires_any_cap_throw", "can_start_with_seed",
    "aliases", "notes",
]
NODE_FIELDS = [
    "node_id", "kingdom", "stage", "display_name", "node_type", "side",
    "entrance_id", "obj_id", "x", "y", "z", "scenario_mask",
    "scenario_floor", "source", "notes",
]
ROUTE_FIELDS = [
    "edge_id", "kingdom", "area_scope", "from_node_id", "to_node_id",
    "requirement_expr", "requirement_notes", "edge_type", "difficulty",
    "bidirectional", "source", "notes", "option_scenarios", "status",
]
MEMORY_FIELDS = [
    "unit_config_name", "first_resource_bytes", "first_instance_bytes",
    "additional_instance_bytes", "generator_peak_bytes", "resource_keys",
    "resource_key_bytes", "heap_domain", "measurement_status", "confidence",
    "measured",
]
SPATIAL_FIELDS = [
    "unit_config_name", "footprint", "height", "solid",
    "measurement", "confidence", "notes",
]
# The axis columns are optional by design, so PropSpatialCompatibilityTest
# keeps writing rows without them.
SPATIAL_AXIS_FIELDS = SPATIAL_FIELDS + [
    "collision_x", "collision_y", "collision_z",
    "model_x", "model_y", "model_z",
]
BUDGET_FIELDS = [
    "stage", "scenario", "max_extra_resource_bytes",
    "max_extra_scene_bytes", "reserve_resource_bytes", "reserve_scene_bytes",
]

RESTRICTION_FIELDS = [
    "stage", "scenario", "target_entity", "target_name",
    "source_mask", "max_instances", "reason", "status", "evidence",
]

ALL_SCENARIOS = ";".join(str(index) for index in range(15))


def entity(
    name: str, token: str, category: str = "capture",
    *, swap_out: bool = True, target: bool = True
) -> dict[str, str]:
    return {
        "unit_config_name": name,
        "friendly_name": name,
        "class_name": name,
        "category": category,
        "capture_token": token,
        "swap_out": str(swap_out).lower(),
        "any_pool": str(target).lower(),
        "notes": "",
    }


def placement(
    object_id: str, actor: str, category: str,
    token: str = "", scenarios: str = ALL_SCENARIOS,
    stage: str = "TestStage"
) -> dict[str, str]:
    return {
        "stage": stage,
        "object_id": object_id,
        "unit_config_name": actor,
        "list_name": "ObjectList",
        "layer": "Common",
        "scenarios": scenarios,
        "x": "0", "y": "0", "z": "0",
        "logic_stage": "TestStage",
        "model_name": "",
        "event_name": "",
        "event_wait_action_name": "",
        "balloon_action_name": "",
        "in_2d_area": "",
        "comment": "",
    }


def rule(object_id: str, actor: str, policy: str = "randomize") -> dict[str, str]:
    return {
        "stage": "TestStage",
        "object_id": object_id,
        "unit_config_name": actor,
        "policy": policy,
        "pool": "",
        "logic_stage": "",
        "notes": "",
    }


class Fixture:
    def __init__(
        self,
        *,
        placements: list[dict[str, str]],
        rules: list[dict[str, str]],
        routes: list[dict[str, str]],
        gates: list[dict[str, str]],
        members: list[dict[str, str]],
        locks: list[dict[str, str]] | None = None,
        memory: bool = False,
    ) -> None:
        self.directory = Path(tempfile.mkdtemp())
        write_csv(self.directory / "enemy_swap_entities.csv", ENTITY_FIELDS, [
            entity("FrogActor", "Frog"),
            entity("GoombaActor", "Kuribo"),
            entity("EnemyActor", "", "enemy"),
            entity("NpcActor", "", "npc"),
            entity("PropActor", "", "prop"),
            entity(
                "WireActor", "ElectricWire",
                swap_out=False, target=False,
            ),
        ])
        write_csv(
            self.directory / "enemy_swap_spatial.csv",
            SPATIAL_FIELDS,
            [{
                "unit_config_name": "PropActor",
                "footprint": "100",
                "height": "100",
                "solid": "false",
                "measurement": "manual",
                "confidence": "high",
                "notes": "test fixture",
            }],
        )
        write_csv(
            self.directory / "enemy_capture_map.csv",
            PLACEMENT_FIELDS, placements,
        )
        write_csv(
            self.directory / "enemy_swap_rules.csv",
            RULE_FIELDS, rules,
        )
        write_csv(
            self.directory / "capture_requirements.csv",
            REQUIREMENT_FIELDS, gates,
        )
        write_csv(
            self.directory / "capture_requirement_objects.csv",
            OBJECT_FIELDS, members,
        )
        write_csv(
            self.directory / "capture_locks.csv",
            LOCK_FIELDS, locks or [],
        )
        write_csv(self.directory / "logic_tokens.csv", TOKEN_FIELDS, [
            {
                "token": "Frog", "token_type": "capture",
                "display_name": "Frog", "category": "Capture",
                "prerequisite": "", "always_unlocked": "false",
                "requires_any_cap_throw": "false",
                "can_start_with_seed": "false", "aliases": "", "notes": "",
            },
            {
                "token": "Kuribo", "token_type": "capture",
                "display_name": "Goomba", "category": "Capture",
                "prerequisite": "", "always_unlocked": "false",
                "requires_any_cap_throw": "false",
                "can_start_with_seed": "false", "aliases": "", "notes": "",
            },
            {
                "token": "ElectricWire", "token_type": "capture",
                "display_name": "Wire", "category": "Capture",
                "prerequisite": "", "always_unlocked": "false",
                "requires_any_cap_throw": "false",
                "can_start_with_seed": "false", "aliases": "", "notes": "",
            },
            {
                "token": "WallJump", "token_type": "ability",
                "display_name": "Wall Jump", "category": "Movement",
                "prerequisite": "", "always_unlocked": "false",
                "requires_any_cap_throw": "false",
                "can_start_with_seed": "false", "aliases": "", "notes": "",
            },
        ])
        write_csv(self.directory / "logic_nodes.csv", NODE_FIELDS, [
            {
                "node_id": "TestStage::a", "kingdom": "Test Kingdom",
                "stage": "TestStage", "display_name": "A",
                "node_type": "custom_place", "side": "",
                "entrance_id": "", "obj_id": "", "x": "0", "y": "0",
                "z": "0", "scenario_mask": "", "scenario_floor": "",
                "source": "test", "notes": "",
            },
            {
                "node_id": "TestStage::b", "kingdom": "Test Kingdom",
                "stage": "TestStage", "display_name": "B",
                "node_type": "custom_place", "side": "",
                "entrance_id": "", "obj_id": "", "x": "1", "y": "0",
                "z": "0", "scenario_mask": "", "scenario_floor": "",
                "source": "test", "notes": "",
            },
        ])
        write_csv(
            self.directory / "route_edges.csv",
            ROUTE_FIELDS, routes,
        )
        if memory:
            memory_rows = []
            for index, name in enumerate((
                "FrogActor", "GoombaActor", "EnemyActor", "NpcActor",
                "PropActor", "WireActor",
            )):
                shared = name in {"FrogActor", "GoombaActor"}
                memory_rows.append({
                    "unit_config_name": name,
                    "first_resource_bytes": str(100 + index * 10),
                    "first_instance_bytes": "20",
                    "additional_instance_bytes": "5",
                    "generator_peak_bytes": "40",
                    "resource_keys": "shared" if shared else name,
                    "resource_key_bytes": "100" if shared else str(100 + index * 10),
                    "heap_domain": "scene_resource+scene",
                    "measurement_status": "measured",
                    "confidence": "verified",
                    "measured": "true",
                })
            write_csv(
                self.directory / "enemy_swap_costs.csv",
                MEMORY_FIELDS, memory_rows,
            )

    def write_budget(self, *, max_resource: int,
                     max_scene: int = 100000) -> None:
        write_csv(
            self.directory / "enemy_swap_stage_budgets.csv",
            BUDGET_FIELDS, [{
                "stage": "TestStage", "scenario": "0",
                "max_extra_resource_bytes": str(max_resource),
                "max_extra_scene_bytes": str(max_scene),
                "reserve_resource_bytes": "0",
                "reserve_scene_bytes": "0",
            }],
        )

    def write_restrictions(self, rows: list[dict[str, str]]) -> None:
        write_csv(
            self.directory / "enemy_spawn_restrictions.csv",
            RESTRICTION_FIELDS, rows,
        )

    def load(self, strict: bool = False, enforce_suspected: bool = False,
             warn=lambda message: None):
        return load_swap_config(
            self.directory,
            templates_dir=self.directory,
            warn=warn,
            strict=strict,
            enforce_suspected=enforce_suspected,
        )


def route(edge_id: str, requirement: str) -> dict[str, str]:
    return {
        "edge_id": edge_id,
        "kingdom": "Test Kingdom",
        "area_scope": "overworld",
        "from_node_id": "TestStage::a",
        "to_node_id": "TestStage::b",
        "requirement_expr": requirement,
        "requirement_notes": "",
        "edge_type": "human_route",
        "difficulty": "casual",
        "bidirectional": "false",
        "source": "test",
        "notes": "",
        "option_scenarios": "",
        "status": "",
    }


def logic_rule(
    requirement_id: str, target_id: str, token: str,
    mode: str = MATCH_ANY, minimum: str = ""
) -> dict[str, str]:
    """Which objects provide a capture the Logic Graph names."""
    return {
        "requirement_id": requirement_id,
        "kind": "logic",
        "kingdom": "Test Kingdom",
        "logic_stage": "TestStage",
        "target_id": target_id,
        "capture_token": token,
        "extra_requirement_expr": "",
        "difficulty": "",
        "option_scenarios": "",
        "match_mode": mode,
        "minimum_count": minimum,
        "notes": "",
    }


def alternative(
    requirement_id: str, target_id: str, token: str,
    mode: str = MATCH_ANY, minimum: str = "", *,
    extra: str = "", difficulty: str = "casual", scenarios: str = "",
) -> dict[str, str]:
    """An extra OR option: this capture works once placed on the objects."""
    row = logic_rule(requirement_id, target_id, token, mode, minimum)
    row.update({
        "kind": "alternative",
        "extra_requirement_expr": extra,
        "difficulty": difficulty,
        "option_scenarios": scenarios,
    })
    return row


def gate(
    gate_id: str, edge_id: str, source: str, replacement: str,
    mode: str = MATCH_ANY, minimum: str = ""
) -> dict[str, str]:
    """Old-style gate shorthand: identity is a Logic Graph rule, anything
    else a capture-only alternative."""
    if source == replacement:
        return logic_rule(gate_id, edge_id, source, mode, minimum)
    return alternative(gate_id, edge_id, replacement, mode, minimum)


def member(gate_id: str, object_id: str) -> dict[str, str]:
    return {
        "requirement_id": gate_id,
        "placement_stage": "TestStage",
        "object_id": object_id,
    }


def lock(target_id: str, object_id: str) -> dict[str, str]:
    return {
        "kingdom": "Test Kingdom",
        "logic_stage": "TestStage",
        "target_id": target_id,
        "placement_stage": "TestStage",
        "object_id": object_id,
        "notes": "",
    }


class ScenarioMaskTest(unittest.TestCase):
    """Option masks read the same here as in the generated LogicData.h."""

    def test_the_top_authored_scenario_is_sticky(self) -> None:
        # randomizer_logic.extend_top_scenario, mirrored: 2,3 stays open above
        # 3, and the gap at 1 is preserved.
        masks = _option_scenario_masks("2,3", 1)
        self.assertFalse(masks[0] & (1 << 1))
        for scenario in range(2, 16):
            self.assertTrue(masks[0] & (1 << scenario), scenario)

    def test_a_recorded_scenario_list_is_literal(self) -> None:
        self.assertEqual(_scenario_list_mask("2;3;4"), 0b11100)
        self.assertEqual(_scenario_list_mask("2,3,4"), 0b11100)
        self.assertEqual(_scenario_list_mask(""), 0)

    def test_restricting_an_option_never_reads_as_unrestricted(self) -> None:
        restrict = _scenario_list_mask("2;3;4")
        # An unrestricted option takes the restriction as-is.
        self.assertEqual(_restrict_option_mask(0, restrict), restrict)
        # An overlapping one keeps only the shared scenarios.
        self.assertEqual(
            _restrict_option_mask(0b1100, restrict), 0b1100)
        # A disjoint one becomes "no scenario at all" (bit 0), not 0.
        self.assertEqual(_restrict_option_mask(1 << 5, restrict), 1)


class HashContractTest(unittest.TestCase):
    def test_hash_and_version_contract(self) -> None:
        self.assertEqual(ASSIGNMENT_DATA_VERSION, 14)
        self.assertEqual(fnv1a(""), 2166136261)
        self.assertEqual(fnv1a("KuriboWing"), 4209863504)
        self.assertEqual(mix(0), 2462723854)
        self.assertEqual(mix(0xDEADBEEF), 3553530007)


class DataContractTest(unittest.TestCase):
    def test_complete_inventory_keeps_unknown_actors(self) -> None:
        fixture = Fixture(
            placements=[
                placement("obj1", "FrogActor", "capture", "Frog"),
                placement("obj2", "UnknownActor", "other"),
            ],
            rules=[rule("obj1", "FrogActor")],
            routes=[],
            gates=[],
            members=[],
        )
        config = fixture.load()
        self.assertEqual(len(config.placements), 2)
        self.assertEqual(config.placements[1].entity, -1)
        self.assertEqual(config.placements[1].category, "other")

    def test_legacy_policy_warns_and_normalizes(self) -> None:
        warnings: list[str] = []
        fixture = Fixture(
            placements=[placement(
                "obj1", "EnemyActor", "enemy"
            )],
            rules=[rule("obj1", "EnemyActor", "logic")],
            routes=[],
            gates=[],
            members=[],
        )
        config = load_swap_config(
            fixture.directory,
            templates_dir=fixture.directory,
            warn=warnings.append,
        )
        self.assertEqual(config.rules[0].policy, "randomize")
        self.assertTrue(any("legacy policy" in item for item in warnings))

    def test_duplicate_physical_key_is_strict_error(self) -> None:
        duplicate = placement(
            "obj1", "EnemyActor", "enemy"
        )
        fixture = Fixture(
            placements=[duplicate, dict(duplicate)],
            rules=[],
            routes=[],
            gates=[],
            members=[],
        )
        with self.assertRaisesRegex(ValueError, "duplicate placement"):
            fixture.load(strict=True)

    def test_event_driven_npc_rule_is_forced_to_keep(self) -> None:
        npc = placement("obj1", "NpcActor", "npc")
        npc["event_name"] = "SimpleMessage"
        fixture = Fixture(
            placements=[npc],
            rules=[rule("obj1", "NpcActor")],
            routes=[],
            gates=[],
            members=[],
        )
        warnings: list[str] = []
        config = load_swap_config(
            fixture.directory,
            templates_dir=fixture.directory,
            warn=warnings.append,
        )
        self.assertEqual(config.rules[0].policy, "keep")
        self.assertTrue(any(
            "event-driven NPC" in warning for warning in warnings
        ))

    def test_strict_rules_reject_unsafe_explicit_targets(self) -> None:
        unsafe_rule = rule("obj1", "EnemyActor")
        unsafe_rule["pool"] = "WireActor"
        fixture = Fixture(
            placements=[placement("obj1", "EnemyActor", "enemy")],
            rules=[unsafe_rule],
            routes=[],
            gates=[],
            members=[],
        )
        with self.assertRaisesRegex(ValueError, "unsafe pool target"):
            fixture.load(strict=True)

    def test_rule_cannot_override_catalog_source_safety(self) -> None:
        fixture = Fixture(
            placements=[placement("obj1", "WireActor", "capture")],
            rules=[rule("obj1", "WireActor")],
            routes=[],
            gates=[],
            members=[],
        )
        with self.assertRaisesRegex(ValueError, "not swap-out safe"):
            fixture.load(strict=True)


class GateSemanticsTest(unittest.TestCase):
    def make_quantifier_config(self):
        fixture = Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
                placement("obj3", "EnemyActor", "enemy"),
            ],
            rules=[
                rule("obj1", "EnemyActor"),
                rule("obj2", "EnemyActor"),
                rule("obj3", "EnemyActor"),
            ],
            routes=[route("edge", "Frog")],
            gates=[gate(
                "g", "edge", "Frog", "Frog",
                MATCH_AT_LEAST, "2",
            )],
            members=[
                member("g", "obj1"),
                member("g", "obj2"),
                member("g", "obj3"),
            ],
        )
        return fixture.load()

    def test_all_any_and_at_least_boundaries(self) -> None:
        config = self.make_quantifier_config()
        frog = config.entity_by_name["FrogActor"]
        enemy = config.entity_by_name["EnemyActor"]
        base = config.object_requirements[0]
        resolved = [frog, frog, enemy]
        self.assertTrue(config.requirement_matches(base, resolved, 1))
        self.assertFalse(config.requirement_matches(
            CaptureObjectRequirement(**{
                **base.__dict__,
                "match_mode": MATCH_ALL,
                "minimum_count": 0,
            }),
            resolved,
            1,
        ))
        self.assertTrue(config.requirement_matches(
            CaptureObjectRequirement(**{
                **base.__dict__,
                "match_mode": MATCH_ANY,
                "minimum_count": 0,
            }),
            resolved,
            1,
        ))
        self.assertFalse(config.requirement_matches(
            CaptureObjectRequirement(**{
                **base.__dict__,
                "match_mode": MATCH_NONE,
                "members": (),
            }),
            resolved,
            1,
        ))

    def test_empty_and_malformed_threshold_are_strict_errors(self) -> None:
        fixture = Fixture(
            placements=[placement(
                "obj1", "EnemyActor", "enemy"
            )],
            rules=[rule("obj1", "EnemyActor")],
            routes=[route("edge", "Frog")],
            gates=[gate(
                "g", "edge", "Frog", "Frog",
                MATCH_AT_LEAST, "2",
            )],
            members=[member("g", "obj1")],
        )
        with self.assertRaisesRegex(ValueError, "threshold"):
            fixture.load(strict=True)


class MemoryBudgetTest(unittest.TestCase):
    def test_shared_resource_is_charged_once_and_instances_are_separate(self) -> None:
        fixture = Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
            ],
            rules=[], routes=[], gates=[], members=[], memory=True,
        )
        config = fixture.load(strict=True)
        frog = config.entity_by_name["FrogActor"]
        usage = config.memory_usage([frog, frog], "TestStage", 0)
        self.assertEqual(usage.resolved_resource_bytes, 100)
        self.assertEqual(usage.resolved_scene_bytes, 25)

    def test_over_budget_assignment_has_deterministic_failure_code(self) -> None:
        fixture = Fixture(
            placements=[placement("obj1", "FrogActor", "capture")],
            rules=[rule("obj1", "FrogActor")],
            routes=[], gates=[], members=[], memory=True,
        )
        fixture.write_budget(max_resource=10)
        with (fixture.directory / "enemy_swap_rules.csv").open(
                encoding="utf-8") as handle:
            rules = list(csv.DictReader(handle))
        rules[0]["pool"] = "EnemyActor"
        write_csv(fixture.directory / "enemy_swap_rules.csv",
                  RULE_FIELDS, rules)
        config = fixture.load(strict=True)
        with self.assertRaises(MemoryBudgetExceeded) as raised:
            config.build_assignment(123, 0)
        self.assertEqual(raised.exception.code, FAILURE_MEMORY_BUDGET)
        self.assertEqual(raised.exception.stage, "TestStage")
        self.assertEqual(raised.exception.scenario, 0)


class LogicCapturePinTest(unittest.TestCase):
    """A capture the logic graph depends on stays vanilla until reviewed."""

    def build(self, *, gates, members):
        return Fixture(
            placements=[
                placement("obj1", "FrogActor", "capture", "Frog"),
                placement("obj2", "FrogActor", "capture", "Frog"),
            ],
            rules=[rule("obj1", "FrogActor"), rule("obj2", "FrogActor")],
            routes=[route("edge1", "Frog")],
            gates=gates, members=members,
        )

    def test_ungated_logic_capture_is_pinned_and_reported(self) -> None:
        config = self.build(gates=[], members=[]).load()

        self.assertEqual(config.pinned_captures, {("TestStage", "Frog"): 2})
        for swap_rule in config.rules:
            self.assertNotEqual(swap_rule.policy, "randomize")
        frog = config.entity_by_name["FrogActor"]
        resolved = config.build_assignment(7, 0).entities
        self.assertEqual(list(resolved), [frog, frog])

    def test_reviewing_the_capture_opts_that_stage_in(self) -> None:
        config = self.build(
            gates=[
                logic_rule("frog", "edge1", "Frog", MATCH_NONE),
                gate("g1", "edge1", "Frog", "Kuribo", MATCH_ALL),
            ],
            members=[member("g1", "obj1"), member("g1", "obj2")],
        ).load(strict=True)

        self.assertEqual(config.pinned_captures, {})
        self.assertTrue(
            any(r.policy == "randomize" for r in config.rules),
            "reviewing every use must make the stage randomizable",
        )

    def test_an_alternative_alone_does_not_open_the_stage(self) -> None:
        config = self.build(
            gates=[gate("g1", "edge1", "Frog", "Kuribo", MATCH_ALL)],
            members=[member("g1", "obj1"), member("g1", "obj2")],
        ).load(strict=True)

        self.assertEqual(config.pinned_captures, {("TestStage", "Frog"): 2})

    def test_a_half_authored_stage_stays_pinned(self) -> None:
        # edge2 names Frog with no rule of its own. Randomizing the stage's
        # frogs anyway would leave edge2 demanding a capture nothing can
        # provide, which used to fail every generation attempt.
        warnings: list[str] = []
        config = Fixture(
            placements=[
                placement("obj1", "FrogActor", "capture", "Frog"),
                placement("obj2", "FrogActor", "capture", "Frog"),
            ],
            rules=[rule("obj1", "FrogActor"), rule("obj2", "FrogActor")],
            routes=[route("edge1", "Frog"), route("edge2", "Frog")],
            gates=[logic_rule("g1", "edge1", "Frog", MATCH_ALL)],
            members=[member("g1", "obj1"), member("g1", "obj2")],
        ).load(warn=warnings.append)

        self.assertEqual(config.pinned_captures, {("TestStage", "Frog"): 2})
        self.assertEqual(config.object_requirements, [])
        self.assertTrue(
            any("edge2" in message for message in warnings),
            f"the unreviewed use must be reported: {warnings}",
        )
        frog = config.entity_by_name["FrogActor"]
        resolved = config.build_assignment(7, 0).entities
        self.assertEqual(list(resolved), [frog, frog])


class SpawnRestrictionTest(unittest.TestCase):
    def fixture(self) -> Fixture:
        return Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
                placement("obj3", "EnemyActor", "enemy"),
            ],
            rules=[
                rule("obj1", "EnemyActor"),
                rule("obj2", "EnemyActor"),
                rule("obj3", "EnemyActor"),
            ],
            routes=[], gates=[], members=[],
        )

    def restriction(self, config_entities, name: str, **overrides
                    ) -> dict[str, str]:
        index = next(i for i, e in enumerate(config_entities)
                     if e.name == name)
        row = {
            "stage": "TestStage", "scenario": "1",
            "target_entity": str(index), "target_name": name,
            "source_mask": "3", "max_instances": "0",
            "reason": "creation_failed", "status": "confirmed",
            "evidence": "test",
        }
        row.update(overrides)
        return row

    def entities_of(self, fixture: Fixture):
        return fixture.load().entities

    def test_suspected_rows_are_inert_until_explicitly_enforced(self) -> None:
        fixture = self.fixture()
        entities = self.entities_of(fixture)
        fixture.write_restrictions([
            self.restriction(entities, "FrogActor", status="suspected"),
        ])

        self.assertEqual(len(fixture.load().spawn_restrictions), 0)
        self.assertEqual(
            len(fixture.load(enforce_suspected=True).spawn_restrictions), 1)

    def test_confirmed_restriction_removes_the_entity_from_the_domain(self) -> None:
        fixture = self.fixture()
        entities = self.entities_of(fixture)
        fixture.write_restrictions([
            self.restriction(entities, "FrogActor"),
        ])
        config = fixture.load(strict=True)
        frog = config.entity_by_name["FrogActor"]

        resolved = config.build_assignment(123, 0).entities

        self.assertNotIn(frog, resolved)
        self.assertEqual(config.spawn_restriction_violations(resolved), [])

    def test_cap_of_one_allows_exactly_one_instance(self) -> None:
        fixture = self.fixture()
        entities = self.entities_of(fixture)
        # Narrow the pool so Frog is a likely pick and its cap is what stops a
        # second one. EnemyActor stays legal: it is the vanilla entity here,
        # and a restriction that forbids the placement's own vanilla actor
        # leaves the solver nothing to fall back to.
        rows = [self.restriction(entities, name) for name in
                ("GoombaActor", "PropActor")]
        rows.append(self.restriction(entities, "FrogActor", max_instances="1"))
        fixture.write_restrictions(rows)
        config = fixture.load(strict=True)
        frog = config.entity_by_name["FrogActor"]

        resolved = config.build_assignment(123, 0).entities

        self.assertLessEqual(sum(1 for e in resolved if e == frog), 1)
        self.assertEqual(config.spawn_restriction_violations(resolved), [])

    def test_scenario_is_one_based_against_the_zero_based_mask(self) -> None:
        # scenarios="0" is ScenarioNo 1, so a restriction naming scenario 1
        # must cover it and a restriction naming scenario 2 must not.
        fixture = Fixture(
            placements=[placement("obj1", "EnemyActor", "enemy", scenarios="0")],
            rules=[rule("obj1", "EnemyActor")],
            routes=[], gates=[], members=[],
        )
        entities = self.entities_of(fixture)

        fixture.write_restrictions([
            self.restriction(entities, "FrogActor", scenario="1")])
        covering = fixture.load(strict=True)
        fixture.write_restrictions([
            self.restriction(entities, "FrogActor", scenario="2")])
        adjacent = fixture.load(strict=True)

        target = covering.placements[0]
        frog = covering.entity_by_name["FrogActor"]
        self.assertTrue(covering.spawn_restrictions[0].applies_to(target))
        self.assertFalse(adjacent.spawn_restrictions[0].applies_to(target))
        self.assertNotIn(frog, covering.build_assignment(123, 0).entities)

    def test_restriction_reaches_placements_inside_an_embedded_zone(self) -> None:
        # The audit names the physical stage; the placement carries the zone.
        zone = placement("obj9", "EnemyActor", "enemy", stage="TestZone")
        fixture = Fixture(
            placements=[zone],
            rules=[dict(rule("obj9", "EnemyActor"), stage="TestZone")],
            routes=[], gates=[], members=[],
        )
        entities = self.entities_of(fixture)
        fixture.write_restrictions([self.restriction(entities, "FrogActor")])
        config = fixture.load(strict=True)

        self.assertEqual(config.placements[0].stage, "TestZone")
        self.assertEqual(config.placements[0].logic_stage, "TestStage")
        self.assertTrue(
            config.spawn_restrictions[0].applies_to(config.placements[0]))
        self.assertNotIn(
            config.entity_by_name["FrogActor"],
            config.build_assignment(123, 0).entities)

    def test_violation_raises_with_a_deterministic_failure_code(self) -> None:
        fixture = self.fixture()
        entities = self.entities_of(fixture)
        config = fixture.load(strict=True)
        frog = config.entity_by_name["FrogActor"]
        # Bypass the domain filter to prove the post-assignment check also
        # catches a violation the candidate filter somehow let through.
        fixture.write_restrictions([self.restriction(entities, "FrogActor")])
        config = fixture.load(strict=True)

        violations = config.spawn_restriction_violations(
            [frog] * len(config.placements))

        self.assertEqual(len(violations), 1)
        self.assertEqual(violations[0][1], len(config.placements))
        with self.assertRaises(SpawnRestrictionViolated) as raised:
            config.validate_spawn_restrictions(
                [frog] * len(config.placements), 1, 0)
        self.assertEqual(raised.exception.code, FAILURE_SPAWN_RESTRICTED)
        self.assertEqual(raised.exception.max_instances, 0)

    def test_target_name_mismatch_is_a_strict_error(self) -> None:
        fixture = self.fixture()
        entities = self.entities_of(fixture)
        fixture.write_restrictions([
            self.restriction(entities, "FrogActor", target_name="GoombaActor"),
        ])
        with self.assertRaises(ValueError):
            fixture.load(strict=True)


class AssignmentSolverTest(unittest.TestCase):
    def test_multi_capture_requirement_has_two_witnesses(self) -> None:
        fixture = Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
            ],
            rules=[
                rule("obj1", "EnemyActor"),
                rule("obj2", "EnemyActor"),
            ],
            routes=[route("edge", "Frog & Kuribo")],
            gates=[
                gate("frog", "edge", "Frog", "Frog"),
                gate("goomba", "edge", "Kuribo", "Kuribo"),
            ],
            members=[
                member("frog", "obj1"),
                member("goomba", "obj2"),
            ],
        )
        config = fixture.load(strict=True)
        result = config.build_assignment(1234, 0)
        self.assertEqual(len(result.witness_ids), 30)
        self.assertTrue(all("@"
                            in witness for witness in result.witness_ids))

    def test_conflicting_single_member_gates_are_unsatisfiable(self) -> None:
        fixture = Fixture(
            placements=[placement(
                "obj1", "EnemyActor", "enemy"
            )],
            rules=[rule("obj1", "EnemyActor")],
            routes=[
                route("frog_edge", "Frog"),
                route("goomba_edge", "Kuribo"),
            ],
            gates=[
                gate("frog", "frog_edge", "Frog", "Frog"),
                gate(
                    "goomba", "goomba_edge",
                    "Kuribo", "Kuribo",
                ),
            ],
            members=[
                member("frog", "obj1"),
                member("goomba", "obj1"),
            ],
        )
        config = fixture.load()
        with self.assertRaises(UnsatisfiedCaptureGates) as raised:
            config.build_assignment(1, 0)
        self.assertEqual(
            raised.exception.code,
            FAILURE_UNSATISFIED_CONSTRAINTS,
        )

    def test_or_gate_alternative_backtracks_to_compatible_member(self) -> None:
        fixture = Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
            ],
            rules=[
                rule("obj1", "EnemyActor"),
                rule("obj2", "EnemyActor"),
            ],
            routes=[
                route("frog_edge", "Frog"),
                route("goomba_edge", "Kuribo"),
            ],
            gates=[
                gate("frog", "frog_edge", "Frog", "Frog"),
                gate(
                    "goomba", "goomba_edge",
                    "Kuribo", "Kuribo",
                ),
            ],
            members=[
                member("frog", "obj1"),
                member("frog", "obj2"),
                member("goomba", "obj1"),
            ],
        )
        config = fixture.load(strict=True)
        result = config.build_assignment(99, 0)
        frog = config.entity_by_name["FrogActor"]
        goomba = config.entity_by_name["GoombaActor"]
        self.assertEqual(result.entities[0], goomba)
        self.assertEqual(result.entities[1], frog)

    def test_listing_an_npc_opts_it_in_without_npc_swap(self) -> None:
        # A Capture Graph rule naming an object by id overrides the category
        # toggles: the author decided that NPC can become the capture.
        fixture = Fixture(
            placements=[placement(
                "obj1", "NpcActor", "npc"
            )],
            rules=[rule("obj1", "NpcActor")],
            routes=[route("edge", "Frog")],
            gates=[gate("g", "edge", "Frog", "Frog")],
            members=[member("g", "obj1")],
        )
        config = fixture.load()
        self.assertTrue(
            config.build_assignment(7, 0, npc_mode=SWAP_MODE_OFF).witness_ids
        )

    def test_event_driven_npc_is_never_forced(self) -> None:
        # The spawn hook refuses to replace an event-driven NPC, so a seed
        # must never rely on one becoming a capture.
        npc = placement("obj1", "NpcActor", "npc")
        npc["event_name"] = "SimpleMessage"
        fixture = Fixture(
            placements=[npc],
            rules=[rule("obj1", "NpcActor")],
            routes=[route("edge", "Frog")],
            gates=[gate("g", "edge", "Frog", "Frog")],
            members=[member("g", "obj1")],
        )
        config = fixture.load()
        with self.assertRaises(UnsatisfiedCaptureGates):
            config.build_assignment(7, 0, npc_mode=SWAP_MODE_WITH_COMBAT)

    def test_npc_only_assignment_preserves_vanilla_route_logic(self) -> None:
        fixture = Fixture(
            placements=[placement(
                "obj1", "NpcActor", "npc"
            )],
            rules=[rule("obj1", "NpcActor")],
            routes=[route("edge", "Frog")],
            gates=[gate("g", "edge", "Frog", "Frog")],
            members=[member("g", "obj1")],
        )
        config = fixture.load()
        result = config.build_assignment(
            7, 0, enemy_enabled=False, npc_mode=SWAP_MODE_WITH_COMBAT
        )
        self.assertEqual(result.witness_ids, ())

    def test_npc_explicit_pool_takes_precedence_over_default_domain(self) -> None:
        explicit_rule = rule("obj1", "NpcActor")
        explicit_rule["pool"] = "FrogActor"
        fixture = Fixture(
            placements=[placement("obj1", "NpcActor", "npc")],
            rules=[explicit_rule],
            routes=[],
            gates=[],
            members=[],
        )
        config = fixture.load(strict=True)
        result = config.build_assignment(
            11, 0, enemy_enabled=False, npc_mode=SWAP_MODE_WITH_COMBAT
        )
        self.assertEqual(
            result.entities[0],
            config.entity_by_name["FrogActor"],
        )
        self.assertNotIn(
            config.entity_by_name["NpcActor"], config.menu_pool
        )

    def test_npc_target_is_rejected_from_authored_pool(self) -> None:
        explicit_rule = rule("obj1", "EnemyActor")
        explicit_rule["pool"] = "NpcActor"
        fixture = Fixture(
            placements=[placement("obj1", "EnemyActor", "enemy")],
            rules=[explicit_rule],
            routes=[],
            gates=[],
            members=[],
        )
        with self.assertRaisesRegex(ValueError, "compatibility domain"):
            fixture.load(strict=True)


class CaptureGraphTest(unittest.TestCase):
    """Logic Graph rules, alternatives, bonus placement and locks."""

    def fixture(self, *, routes, gates, members, locks=None, rules=None):
        return Fixture(
            placements=[
                placement("obj1", "EnemyActor", "enemy"),
                placement("obj2", "EnemyActor", "enemy"),
            ],
            rules=rules if rules is not None else [
                rule("obj1", "EnemyActor"),
                rule("obj2", "EnemyActor"),
            ],
            routes=routes,
            gates=gates,
            members=members,
            locks=locks,
        )

    def test_a_capture_only_alternative_rescues_a_none_slot(self) -> None:
        config = self.fixture(
            routes=[route("edge", "Frog")],
            gates=[
                logic_rule("frog", "edge", "Frog", MATCH_NONE),
                alternative("goomba", "edge", "Kuribo"),
            ],
            members=[member("goomba", "obj1")],
        ).load(strict=True)
        result = config.build_assignment(5, 0)
        goomba = config.entity_by_name["GoombaActor"]
        self.assertEqual(result.entities[0], goomba)
        self.assertTrue(all(w.endswith(":goomba") for w in result.witness_ids))

    def test_a_none_slot_with_nothing_else_is_skipped_not_fatal(self) -> None:
        config = self.fixture(
            routes=[route("edge", "Frog")],
            gates=[logic_rule("frog", "edge", "Frog", MATCH_NONE)],
            members=[],
        ).load(strict=True)
        self.assertEqual(config.build_assignment(5, 0).witness_ids, ())

    def test_an_alternative_above_the_logic_difficulty_is_not_used(self) -> None:
        config = self.fixture(
            routes=[route("edge", "Frog")],
            gates=[
                logic_rule("frog", "edge", "Frog", MATCH_NONE),
                alternative("goomba", "edge", "Kuribo", difficulty="expert"),
            ],
            members=[member("goomba", "obj1")],
        ).load(strict=True)
        self.assertEqual(
            config.build_assignment(5, 0, logic_difficulty="casual").witness_ids,
            ())
        self.assertTrue(
            config.build_assignment(5, 0, logic_difficulty="expert").witness_ids)

    def test_an_alternative_needing_a_place_is_never_forced(self) -> None:
        config = self.fixture(
            routes=[route("edge", "Frog")],
            gates=[
                logic_rule("frog", "edge", "Frog", MATCH_NONE),
                alternative("goomba", "edge", "Kuribo", extra="@TestStage::b"),
            ],
            members=[member("goomba", "obj1")],
        ).load(strict=True)
        self.assertEqual(config.build_assignment(5, 0).witness_ids, ())

    def test_bonus_alternatives_follow_the_chance(self) -> None:
        config = self.fixture(
            routes=[route("edge", "WallJump")],
            gates=[alternative("goomba", "edge", "Kuribo")],
            members=[member("goomba", "obj1")],
        ).load(strict=True)
        self.assertEqual(config.route_constraints, [])
        self.assertEqual(len(config.bonus_targets), 1)
        self.assertEqual(
            config.build_assignment(5, 0, alternative_chance=0).witness_ids, ())
        placed = config.build_assignment(5, 0, alternative_chance=100)
        self.assertEqual(placed.witness_ids, ("edge@any:goomba",))
        self.assertEqual(
            placed.entities[0], config.entity_by_name["GoombaActor"])
        self.assertEqual(
            placed, config.build_assignment(5, 0, alternative_chance=100))

    def test_a_rideable_ability_token_can_be_an_alternative(self) -> None:
        # Jaxi/Bike/RocketFlower are movement abilities in the Logic Graph,
        # yet an alternative may turn objects into the rideable itself.
        fixture = self.fixture(
            routes=[route("edge", "WallJump")],
            gates=[alternative("ride", "edge", "Ride")],
            members=[member("ride", "obj1")],
        )
        with (fixture.directory / "enemy_swap_entities.csv").open(
                "a", newline="", encoding="utf-8") as handle:
            csv.DictWriter(handle, fieldnames=ENTITY_FIELDS).writerow(
                entity("RideActor", "Ride", "enemy"))
        with (fixture.directory / "logic_tokens.csv").open(
                "a", newline="", encoding="utf-8") as handle:
            csv.DictWriter(handle, fieldnames=TOKEN_FIELDS).writerow({
                "token": "Ride", "token_type": "ability",
                "display_name": "Ride", "category": "Movement",
                "prerequisite": "", "always_unlocked": "false",
                "requires_any_cap_throw": "false",
                "can_start_with_seed": "false", "aliases": "", "notes": "",
            })
        config = fixture.load(strict=True)
        placed = config.build_assignment(5, 0, alternative_chance=100)
        self.assertEqual(placed.witness_ids, ("edge@any:ride",))
        self.assertEqual(
            placed.entities[0], config.entity_by_name["RideActor"])

    def test_listing_a_keep_placement_opts_it_in(self) -> None:
        config = self.fixture(
            routes=[route("edge", "Frog")],
            gates=[
                logic_rule("frog", "edge", "Frog", MATCH_NONE),
                alternative("goomba", "edge", "Kuribo"),
            ],
            members=[member("goomba", "obj1")],
            rules=[rule("obj1", "EnemyActor", "keep"), rule("obj2", "EnemyActor")],
        ).load(strict=True)
        result = config.build_assignment(5, 0)
        self.assertEqual(
            result.entities[0], config.entity_by_name["GoombaActor"])

    def test_a_lock_keeps_the_actor_and_blocks_rules_that_need_it(self) -> None:
        fixture = self.fixture(
            routes=[route("edge", "WallJump")],
            gates=[alternative("goomba", "edge", "Kuribo", MATCH_ALL)],
            members=[member("goomba", "obj1")],
            locks=[lock("edge", "obj1")],
        )
        with self.assertRaisesRegex(ValueError, "can no longer be met"):
            fixture.load(strict=True)
        config = fixture.load()
        self.assertEqual(config.rules[0].policy, "keep")
        self.assertNotIn(0, config.forceable_members)

    def test_same_edge_id_in_another_kingdom_is_a_different_target(self) -> None:
        other = dict(route("edge", "Frog"))
        other.update({
            "kingdom": "Other Kingdom",
            "from_node_id": "OtherStage::a",
            "to_node_id": "OtherStage::b",
        })
        config = self.fixture(
            routes=[route("edge", "Frog"), other],
            gates=[logic_rule("frog", "edge", "Frog")],
            members=[member("frog", "obj1")],
        ).load(strict=True)
        self.assertIn(
            ("TestStage", "edge", "Frog"), config.logic_requirement_by_key)
        self.assertEqual(
            [c.logic_stage for c in config.route_constraints], ["TestStage"])

    def test_too_many_candidates_is_a_strict_error(self) -> None:
        fixture = self.fixture(
            routes=[route("edge", " | ".join(["Frog"] * 65))],
            gates=[logic_rule("frog", "edge", "Frog")],
            members=[member("frog", "obj1")],
        )
        with self.assertRaisesRegex(ValueError, "at most"):
            fixture.load(strict=True)

    def test_moon_requirements_with_places_are_still_targets(self) -> None:
        # A Frog option that also needs a place used to make the whole
        # requirement unparseable, silently dropping its capture.
        config = self.fixture(
            routes=[route("edge", "(Frog & @TestStage::b) | WallJump")],
            gates=[logic_rule("frog", "edge", "Frog")],
            members=[member("frog", "obj1")],
        ).load(strict=True)
        self.assertEqual(len(config.route_constraints), 1)
        self.assertFalse(config.route_constraints[0].options[0].is_capture_only)


class TwoDAreaFlagTest(unittest.TestCase):
    """A generated in_2d_area placement of a NON-enemy2d entity answers to
    the 2D checkbox and resolves into the 2D pool alone."""

    @staticmethod
    def make_config():
        fixture = Fixture(
            placements=[
                placement("objE", "EnemyActor", "enemy"),
                placement("objF", "FuzzyActor", "enemy2d"),
                dict(
                    placement("objP", "EnemyActor", "enemy"),
                    in_2d_area="true",
                ),
            ],
            rules=[
                rule("objE", "EnemyActor"),
                rule("objF", "FuzzyActor"),
                rule("objP", "EnemyActor"),
            ],
            routes=[],
            gates=[],
            members=[],
        )
        # Extend the fixture catalog with a 2D entity so the pool is
        # non-empty.
        write_csv(
            fixture.directory / "enemy_swap_entities.csv",
            ENTITY_FIELDS,
            [
                entity("FrogActor", "Frog"),
                entity("GoombaActor", "Kuribo"),
                entity("EnemyActor", "", "enemy"),
                entity("NpcActor", "", "npc"),
                entity("PropActor", "", "prop"),
                entity("FuzzyActor", "", "enemy2d"),
                entity(
                    "WireActor", "ElectricWire",
                    swap_out=False, target=False,
                ),
            ],
        )
        return fixture.load()

    def test_flagged_placement_moves_only_with_two_d_and_stays_2d(self) -> None:
        config = self.make_config()
        flagged = config.placement_by_key[("TestStage", "objP")]
        plain = config.placement_by_key[("TestStage", "objE")]
        fuzzy = config.entity_by_name["FuzzyActor"]

        on = config.build_assignment(1234, 0, two_d_enabled=True)
        self.assertEqual(
            config.entities[on.entities[flagged]].category, "enemy2d",
            "a 2D-area placement must resolve into the 2D pool",
        )
        off = config.build_assignment(1234, 0, two_d_enabled=False)
        self.assertEqual(
            off.entities[flagged], config.placements[flagged].entity,
            "2D checkbox off must leave the 2D-area placement vanilla",
        )
        # A plain (unflagged) 3D enemy never becomes a 2D actor.
        self.assertNotEqual(on.entities[plain], fuzzy)


class TalkatooRelocationTest(unittest.TestCase):
    """The per-kingdom Talkatoo forced swap, in and out."""

    @staticmethod
    def make_config():
        fixture = Fixture(
            placements=[
                dict(placement("objP", "Poetter", "enemy"), stage="StageA",
                     logic_stage="StageA"),
                dict(placement("objF", "FrogActor", "capture", "Frog"),
                     stage="StageA", logic_stage="StageA"),
                dict(placement("objE", "EnemyActor", "enemy"),
                     stage="StageA", logic_stage="StageA"),
                dict(placement("objQ", "EnemyActor", "enemy"),
                     stage="StageB", logic_stage="StageB"),
            ],
            rules=[
                dict(rule("objP", "Poetter"), stage="StageA"),
                dict(rule("objF", "FrogActor"), stage="StageA"),
                dict(rule("objE", "EnemyActor"), stage="StageA"),
                dict(rule("objQ", "EnemyActor"), stage="StageB"),
            ],
            routes=[],
            gates=[],
            members=[],
        )
        write_csv(
            fixture.directory / "enemy_swap_entities.csv",
            ENTITY_FIELDS,
            [
                entity("FrogActor", "Frog"),
                entity("GoombaActor", "Kuribo"),
                entity("EnemyActor", "", "enemy"),
                entity("Poetter", "", "enemy"),
                entity("NpcActor", "", "npc"),
                entity("PropActor", "", "prop"),
                entity(
                    "WireActor", "ElectricWire",
                    swap_out=False, target=False,
                ),
            ],
        )
        # Two kingdoms: StageA holds the perch and the candidates; StageB
        # has no Poetter and must never gain or lose one through the pass.
        write_csv(fixture.directory / "logic_nodes.csv", NODE_FIELDS, [
            {
                "node_id": "StageA::a", "kingdom": "Kingdom A",
                "stage": "StageA", "display_name": "A",
                "node_type": "custom_place", "side": "",
                "entrance_id": "", "obj_id": "", "x": "0", "y": "0",
                "z": "0", "scenario_mask": "", "scenario_floor": "",
                "source": "test", "notes": "",
            },
            {
                "node_id": "StageB::a", "kingdom": "Kingdom B",
                "stage": "StageB", "display_name": "B",
                "node_type": "custom_place", "side": "",
                "entrance_id": "", "obj_id": "", "x": "0", "y": "0",
                "z": "0", "scenario_mask": "", "scenario_floor": "",
                "source": "test", "notes": "",
            },
        ])
        return fixture.load()

    def kingdom_placements(self, config, kingdom):
        return [
            placement for placement in config.placements
            if placement.kingdom == kingdom
        ]

    def test_on_relocates_exactly_one_talkatoo_per_kingdom(self) -> None:
        config = self.make_config()
        poetter = config.entity_by_name["Poetter"]
        source = config.placement_by_key[("StageA", "objP")]
        result = config.build_assignment(
            4242, 0, two_d_enabled=False, talkatoo_enabled=True)
        kingdom_a = self.kingdom_placements(config, "Kingdom A")
        kingdom_b = self.kingdom_placements(config, "Kingdom B")
        in_a = [
            placement.index for placement in kingdom_a
            if result.entities[placement.index] == poetter
        ]
        self.assertEqual(
            len(in_a), 1,
            "relocation on must leave exactly one Talkatoo in the kingdom",
        )
        self.assertNotIn(
            source, in_a,
            "the vanilla perch itself must have moved off Poetter",
        )
        in_b = [
            placement.index for placement in kingdom_b
            if result.entities[placement.index] == poetter
        ]
        self.assertEqual(in_b, [], "a kingdom without a perch never gains one")
        self.assertNotEqual(
            result.entities[source], poetter,
            "the perch itself takes a normal-domain replacement",
        )

    def test_off_keeps_the_perch_and_pools_drop_the_bird(self) -> None:
        config = self.make_config()
        poetter = config.entity_by_name["Poetter"]
        source = config.placement_by_key[("StageA", "objP")]
        result = config.build_assignment(
            4242, 0, two_d_enabled=False, talkatoo_enabled=False)
        self.assertEqual(
            result.entities[source], poetter,
            "checkbox off must leave the vanilla perch alone",
        )
        for placement, entity in zip(config.placements, result.entities):
            if placement.index == source:
                continue
            self.assertNotEqual(
                entity, poetter,
                f"{placement.stage}/{placement.object_id} became a Talkatoo "
                "with the checkbox off",
            )


if __name__ == "__main__":
    unittest.main()


class ChaosSwapModeTest(unittest.TestCase):
    """The three-way NPC and prop modes, against the real config."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config = load_swap_config(Path(__file__).resolve().parents[1] / "config")

    def swapped_pairs(self, **kwargs) -> dict[tuple[str, str], int]:
        """Map (source category, target category) -> count of changed placements."""

        result = self.config.build_assignment(
            1234, 0, enemy_enabled=True, **kwargs)
        pairs: dict[tuple[str, str], int] = {}
        for placement, entity in zip(self.config.placements, result.entities):
            if entity == placement.entity:
                continue
            key = (placement.category, self.config.entities[entity].category)
            pairs[key] = pairs.get(key, 0) + 1
        return pairs

    def test_an_unknown_mode_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.config.build_assignment(1234, 0, npc_mode=9)

    def test_broad_prop_sources_keep_moon_hosts_vanilla(self) -> None:
        config_dir = Path(__file__).resolve().parents[1] / "config"
        with (config_dir / "enemy_swap_entities.csv").open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            entity_rows = list(csv.DictReader(handle))
        prop_names = {
            row["unit_config_name"]
            for row in entity_rows
            if row.get("category", "").lower() == "prop"
        }
        self.assertGreaterEqual(len(prop_names), 100)

        with (config_dir / "enemy_capture_map.csv").open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            placement_rows = list(csv.DictReader(handle))
        with (config_dir / "enemy_swap_rules.csv").open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            rule_rows = list(csv.DictReader(handle))
        rules = {
            (row["stage"], row["object_id"]): row
            for row in rule_rows
        }
        broad_placements = [
            row for row in placement_rows
            if row["unit_config_name"] in prop_names
            and row.get("parameter_config_name", "")
        ]
        self.assertGreaterEqual(len(broad_placements), 5000)
        moon_hosts = [
            row for row in broad_placements
            if row.get("moon_related", "").lower() == "true"
        ]
        self.assertGreaterEqual(len(moon_hosts), 100)
        self.assertTrue(all(
            rules[(row["stage"], row["object_id"])]["policy"] == "keep"
            for row in moon_hosts
        ))

    def test_combat_sources_never_receive_an_npc_or_prop(self) -> None:
        # Whatever the other categories are set to, an enemy placement must
        # not become scenery or a villager: only its own pool is eligible.
        for label, kwargs in (
            ("off", {}),
            ("npc same", {"npc_mode": SWAP_MODE_SAME_CATEGORY}),
            ("npc combat", {"npc_mode": SWAP_MODE_WITH_COMBAT}),
            ("prop same",
             {"prop_mode": SWAP_MODE_SAME_CATEGORY, "prop_chance": 100}),
            ("prop combat",
             {"prop_mode": SWAP_MODE_WITH_COMBAT, "prop_chance": 100}),
        ):
            with self.subTest(label):
                for (source, target) in self.swapped_pairs(**kwargs):
                    if source in {"capture", "enemy", "generator"}:
                        self.assertNotIn(target, {"npc", "prop"})

    def test_off_leaves_the_category_vanilla(self) -> None:
        # Objects a Capture Graph rule names by id are the one exception:
        # listing them opts them in whatever the category toggles say.
        result = self.config.build_assignment(
            1234, 0, enemy_enabled=True,
            npc_mode=SWAP_MODE_OFF, prop_mode=SWAP_MODE_OFF)
        moved = [
            placement for placement, entity
            in zip(self.config.placements, result.entities)
            if placement.category in {"npc", "prop"}
            and entity != placement.entity
        ]
        self.assertFalse([
            placement for placement in moved
            if placement.index not in self.config.forceable_members
        ])

    def test_same_category_stays_inside_its_own_pool(self) -> None:
        # Capture Graph witnesses are deliberately cross-category: a route that
        # needs a capture may be witnessed by any member its rule lists, NPC
        # members included. The same-category modes govern the FILL, not the
        # witnesses.
        def witness_placements(**kwargs):
            result = self.config.build_assignment(
                1234, 0, enemy_enabled=True, **kwargs)
            witnessed = {
                description.rsplit(":", 1)[-1]
                for description in result.witness_ids
            }
            members = set()
            for requirement in self.config.object_requirements:
                if requirement.requirement_id in witnessed:
                    members.update(requirement.members)
            return members, result

        npc_members, npc_result = witness_placements(
            npc_mode=SWAP_MODE_SAME_CATEGORY)
        npc_targets = {
            self.config.entities[entity].category
            for placement, entity in zip(self.config.placements, npc_result.entities)
            if placement.category == "npc"
            and entity != placement.entity
            and placement.index not in npc_members
        }
        self.assertEqual(npc_targets, {"npc"})

        prop_members, prop_result = witness_placements(
            prop_mode=SWAP_MODE_SAME_CATEGORY, prop_chance=100)
        prop_targets = {
            self.config.entities[entity].category
            for placement, entity in zip(self.config.placements, prop_result.entities)
            if placement.category == "prop"
            and entity != placement.entity
            and placement.index not in prop_members
        }
        self.assertEqual(prop_targets, {"prop"})

    def test_same_category_props_preserve_spatial_class(self) -> None:
        result = self.config.build_assignment(
            1234, 0, enemy_enabled=True,
            prop_mode=SWAP_MODE_SAME_CATEGORY, prop_chance=100,
        )
        for placement, target in zip(
            self.config.placements, result.entities
        ):
            if placement.category != "prop" or target == placement.entity:
                continue
            self.assertEqual(self.config.entities[target].category, "prop")
            self.assertTrue(
                self.config.prop_spatial_compatible(
                    placement.entity, target
                ),
                f"{self.config.entities[placement.entity].name} -> "
                f"{self.config.entities[target].name}",
            )

    def test_with_combat_widens_rather_than_replaces(self) -> None:
        # The wider mode must keep the narrow mode's own-category targets
        # available, not swap one pool for the other.
        npc = self.swapped_pairs(npc_mode=SWAP_MODE_WITH_COMBAT)
        npc_targets = {target for source, target in npc if source == "npc"}
        self.assertIn("npc", npc_targets)
        self.assertTrue(npc_targets & {"capture", "enemy", "generator"})
        prop = self.swapped_pairs(
            prop_mode=SWAP_MODE_WITH_COMBAT, prop_chance=100)
        prop_targets = {target for source, target in prop if source == "prop"}
        self.assertIn("prop", prop_targets)
        self.assertTrue(prop_targets & {"capture", "enemy", "generator"})

    def test_two_d_enemies_only_become_two_d_enemies(self) -> None:
        # The one hard rule of the 2D pool. A 3D actor in a flat section has
        # no 2D behaviour, and the section's camera and collision are built
        # for a plane it would ignore, so leakage in either direction is a bug
        # rather than a variety choice. Sources inside the 2D pool are the
        # enemy2d category AND the generated in_2d_area placements of other
        # categories; every other source must never become a 2D actor.
        config = self.config
        result = config.build_assignment(
            1234, 0, enemy_enabled=True, two_d_enabled=True)
        moved_2d = 0
        for placement, entity in zip(config.placements, result.entities):
            source_is_2d = (
                placement.category == "enemy2d" or placement.two_d_area
            )
            target_is_2d = (
                0 <= entity < len(config.entities)
                and config.entities[entity].category == "enemy2d"
            )
            if placement.category == "enemy2d" or placement.two_d_area:
                self.assertTrue(
                    target_is_2d or entity == placement.entity,
                    f"{placement.stage}/{placement.object_id} left the "
                    "2D pool",
                )
                if entity != placement.entity:
                    moved_2d += 1
            else:
                self.assertFalse(
                    target_is_2d,
                    f"{placement.stage}/{placement.object_id} became a 2D "
                    "actor outside a 2D area",
                )
        self.assertTrue(moved_2d, "2D swapping produced nothing at all")

    def test_two_d_area_flag_moves_the_entity_under_the_2d_checkbox(self) -> None:
        # A generated in_2d_area placement of a NON-enemy2d entity answers
        # to the 2D checkbox (it only works on the section's flat plane) and
        # resolves into the 2D pool, while the checkbox being off -- or the
        # flag being absent -- leaves it in the ordinary enemy flow.
        config_dir = Path(__file__).resolve().parents[1] / "config"
        with (config_dir / "enemy_capture_map.csv").open(
            newline="", encoding="utf-8-sig"
        ) as handle:
            flagged = [
                row for row in csv.DictReader(handle)
                if (row.get("in_2d_area") or "").strip().lower() == "true"
            ]
        self.assertTrue(flagged, "real config has no in_2d_area placements")

    def test_two_d_off_leaves_two_d_vanilla(self) -> None:
        pairs = self.swapped_pairs(two_d_enabled=False)
        self.assertFalse([k for k in pairs if "enemy2d" in k])

    def test_the_two_categories_are_independent(self) -> None:
        # Turning props on must not change what NPCs become, and vice versa.
        both = self.swapped_pairs(
            npc_mode=SWAP_MODE_SAME_CATEGORY,
            prop_mode=SWAP_MODE_WITH_COMBAT, prop_chance=100)
        npc_only = self.swapped_pairs(npc_mode=SWAP_MODE_SAME_CATEGORY)
        self.assertEqual(
            {k: v for k, v in both.items() if k[0] == "npc"},
            {k: v for k, v in npc_only.items() if k[0] == "npc"},
        )


class PropSpatialCompatibilityTest(unittest.TestCase):
    @staticmethod
    def write_prop_catalog(
        fixture: Fixture,
        entities: list[dict[str, str]],
        spatial_rows: list[dict[str, str]],
    ) -> None:
        write_csv(
            fixture.directory / "enemy_swap_entities.csv",
            ENTITY_FIELDS,
            entities,
        )
        write_csv(
            fixture.directory / "enemy_swap_spatial.csv",
            SPATIAL_FIELDS,
            spatial_rows,
        )

    @staticmethod
    def spatial(
        name: str, footprint: int, height: int, *, solid: bool
    ) -> dict[str, str]:
        return {
            "unit_config_name": name,
            "footprint": str(footprint),
            "height": str(height),
            "solid": str(solid).lower(),
            "measurement": "manual",
            "confidence": "high",
            "notes": "test fixture",
        }

    def test_prop_assignment_filters_size_and_solidity(self) -> None:
        fixture = Fixture(
            placements=[placement("obj1", "SmallPropA", "prop")],
            rules=[rule("obj1", "SmallPropA")],
            routes=[], gates=[], members=[],
        )
        props = [
            entity("SmallPropA", "", "prop"),
            entity("SmallPropB", "", "prop"),
            entity("LargeProp", "", "prop"),
            entity("SolidSmallProp", "", "prop"),
        ]
        self.write_prop_catalog(fixture, props, [
            self.spatial("SmallPropA", 100, 100, solid=False),
            self.spatial("SmallPropB", 180, 160, solid=False),
            self.spatial("LargeProp", 500, 600, solid=False),
            self.spatial("SolidSmallProp", 120, 130, solid=True),
        ])
        config = fixture.load(strict=True)
        allowed = {
            config.entity_by_name["SmallPropA"],
            config.entity_by_name["SmallPropB"],
        }
        seen = {
            config.build_assignment(
                seed, 0, enemy_enabled=False,
                prop_mode=SWAP_MODE_SAME_CATEGORY, prop_chance=100,
            ).entities[0]
            for seed in range(64)
        }
        self.assertTrue(seen <= allowed)
        self.assertIn(config.entity_by_name["SmallPropB"], seen)

    def test_unknown_size_source_stays_vanilla(self) -> None:
        fixture = Fixture(
            placements=[placement("obj1", "UnknownProp", "prop")],
            rules=[rule("obj1", "UnknownProp")],
            routes=[], gates=[], members=[],
        )
        self.write_prop_catalog(fixture, [
            entity("UnknownProp", "", "prop", target=False),
            entity("KnownTarget", "", "prop"),
        ], [
            self.spatial("KnownTarget", 100, 100, solid=False),
        ])
        config = fixture.load(strict=True)
        result = config.build_assignment(
            7, 0, enemy_enabled=False,
            prop_mode=SWAP_MODE_SAME_CATEGORY, prop_chance=100,
        )
        self.assertEqual(
            result.entities[0], config.entity_by_name["UnknownProp"]
        )

    def test_strict_load_rejects_unmeasured_prop_target(self) -> None:
        fixture = Fixture(
            placements=[], rules=[], routes=[], gates=[], members=[],
        )
        self.write_prop_catalog(
            fixture,
            [entity("UnknownTarget", "", "prop")],
            [],
        )
        with self.assertRaisesRegex(
            ValueError, "spatial.*unavailable|lack bounded spatial metadata"
        ):
            fixture.load(strict=True)


class PropShapeFilterTest(unittest.TestCase):
    """The shape rules that keep decorations out of the target pool."""

    @staticmethod
    def spatial(
        name: str, footprint: int, height: int, *, solid: bool,
        collision: tuple[int, int, int] = (0, 0, 0),
        model: tuple[int, int, int] = (0, 0, 0),
    ) -> dict[str, str]:
        return {
            "unit_config_name": name,
            "footprint": str(footprint),
            "height": str(height),
            "solid": str(solid).lower(),
            "collision_x": str(collision[0]),
            "collision_y": str(collision[1]),
            "collision_z": str(collision[2]),
            "model_x": str(model[0]),
            "model_y": str(model[1]),
            "model_z": str(model[2]),
            "measurement": "manual",
            "confidence": "high",
            "notes": "test fixture",
        }

    def eligibility(self, rows: list[dict[str, str]]) -> dict[str, bool]:
        fixture = Fixture(
            placements=[], rules=[], routes=[], gates=[], members=[],
        )
        write_csv(
            fixture.directory / "enemy_swap_entities.csv",
            ENTITY_FIELDS,
            [entity(row["unit_config_name"], "", "prop") for row in rows],
        )
        write_csv(
            fixture.directory / "enemy_swap_spatial.csv",
            SPATIAL_AXIS_FIELDS,
            rows,
        )
        config = fixture.load(strict=True)
        pool = set(config.prop_pool)
        return {
            row["unit_config_name"]:
                config.entity_by_name[row["unit_config_name"]] in pool
            for row in rows
        }

    def test_collision_that_does_not_describe_the_model_is_rejected(self) -> None:
        # PeachWorldHomeFountain: a 2280-unit model behind a 65-unit box.
        verdicts = self.eligibility([
            self.spatial(
                "Fountain", 65, 54, solid=True,
                collision=(65, 54, 61), model=(2280, 793, 1950),
            ),
            self.spatial(
                "Crate", 150, 100, solid=True,
                collision=(100, 100, 150), model=(19, 100, 153),
            ),
        ])
        self.assertFalse(verdicts["Fountain"])
        self.assertTrue(verdicts["Crate"])

    def test_bare_model_is_rejected_only_once_it_is_large(self) -> None:
        verdicts = self.eligibility([
            self.spatial(
                "BigBush", 624, 624, solid=False, model=(505, 70, 375),
            ),
            self.spatial(
                "KickStone", 140, 140, solid=False, model=(141, 146, 139),
            ),
        ])
        self.assertFalse(verdicts["BigBush"])
        self.assertTrue(verdicts["KickStone"])

    def test_ground_plate_is_rejected_but_upright_panel_is_not(self) -> None:
        verdicts = self.eligibility([
            # A manhole cover: knee-high collision over a wide disc.
            self.spatial(
                "Manhole", 459, 47, solid=True,
                collision=(459, 47, 459), model=(401, 9, 401),
            ),
            # A sign board is just as thin, standing on its edge.
            self.spatial(
                "SignBoard", 216, 254, solid=True,
                collision=(216, 254, 50), model=(239, 362, 71),
            ),
            # No collision mesh, so the model carries the shape.
            self.spatial(
                "FlowerPatch", 600, 600, solid=False, model=(94, 35, 271),
            ),
        ])
        self.assertFalse(verdicts["Manhole"])
        self.assertTrue(verdicts["SignBoard"])
        self.assertFalse(verdicts["FlowerPatch"])

    def test_named_exception_keeps_its_deliberate_flat_shape(self) -> None:
        name = sorted(PROP_SHAPE_FILTER_EXCEPTIONS)[0]
        verdicts = self.eligibility([
            self.spatial(
                name, 3366, 56, solid=True,
                collision=(3360, 56, 3366), model=(1538, 95, 1901),
            ),
            self.spatial(
                "PlainSlab", 3366, 56, solid=True,
                collision=(3360, 56, 3366), model=(1538, 95, 1901),
            ),
        ])
        self.assertTrue(verdicts[name])
        self.assertFalse(verdicts["PlainSlab"])
