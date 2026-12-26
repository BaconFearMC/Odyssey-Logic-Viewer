"""Door-level entrance pairing, mirroring src/Randomizer/EntranceRando.cpp.

The runtime does NOT shuffle a list of loading zones. It pairs *doors*: every
entrance link owns up to four of them - the overworld entry side, a distinct
overworld exit side, the sub-area near side, and a distinct far side - and a
pairing writes both directions, so walking back out of a door always returns you
to the exact side you arrived from. Chains are emergent: a pipe leads into a
sub-area whose other door leads into the next sub, or surfaces at some other
kingdom's overworld.

Two things make this more than a shuffle:

* Reachability is by construction. A pairing is only ever drawn between a door
  from a provably reachable pool and an unpaired sub-area, so nothing can be
  wired into a component nothing points at.
* It is INCREMENTAL. The placement engine takes one pairing at a time, looks at
  what it opened, and comes back for the next one - which is what lets Seed
  Openness and Seed Difficulty steer the shape of the world rather than just
  the shape of the item list.

This module is the host-side mirror of that. It exists so the offline solver,
the spoiler and the audits model the same door graph the console builds; the
C++ side remains the thing that actually generates a seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Callable, Iterable, Sequence

# ---------------------------------------------------------------------------
# Door handles
# ---------------------------------------------------------------------------


class DoorSlot(IntEnum):
    """Which of a link's four physical doorways a handle refers to."""

    HOME_IN = 0
    HOME_OUT = 1
    SUB_NEAR = 2
    SUB_FAR = 3


DOOR_SLOT_COUNT = 4


def make_door(link_index: int, slot: DoorSlot) -> int:
    return link_index * DOOR_SLOT_COUNT + int(slot)


def door_link(door: int) -> int:
    return door // DOOR_SLOT_COUNT


def door_slot(door: int) -> DoorSlot:
    return DoorSlot(door % DOOR_SLOT_COUNT)


def door_is_home_side(door: int) -> bool:
    return door_slot(door) in (DoorSlot.HOME_IN, DoorSlot.HOME_OUT)


class ConnKind(IntEnum):
    """Where a door leads: which side of which link you come out at."""

    NONE = 0
    SUB_NEAR = 1
    SUB_FAR = 2
    HOME_OUT = 3
    HOME_IN = 4


_SLOT_TO_CONN = {
    DoorSlot.HOME_IN: ConnKind.HOME_IN,
    DoorSlot.HOME_OUT: ConnKind.HOME_OUT,
    DoorSlot.SUB_NEAR: ConnKind.SUB_NEAR,
    DoorSlot.SUB_FAR: ConnKind.SUB_FAR,
}

_CONN_TO_SLOT = {
    ConnKind.HOME_IN: DoorSlot.HOME_IN,
    ConnKind.HOME_OUT: DoorSlot.HOME_OUT,
    ConnKind.SUB_NEAR: DoorSlot.SUB_NEAR,
    ConnKind.SUB_FAR: DoorSlot.SUB_FAR,
}


@dataclass(frozen=True)
class Conn:
    """A door's outward connection."""

    link: int = -1
    kind: ConnKind = ConnKind.NONE

    def is_set(self) -> bool:
        return self.kind is not ConnKind.NONE and self.link >= 0


def conn_to_door(door: int) -> Conn:
    return Conn(door_link(door), _SLOT_TO_CONN[door_slot(door)])


def conn_target_door(conn: Conn) -> int:
    if not conn.is_set():
        return -1
    return make_door(conn.link, _CONN_TO_SLOT[conn.kind])


# ---------------------------------------------------------------------------
# Seed Openness door policy
# ---------------------------------------------------------------------------


class DoorClass(IntEnum):
    """What wiring a target hands the player.

    Derived from static door data, so classifying is free: only an Expand move
    ever has to actually prove anything.
    """

    DEAD_END = 0  # no onward door, and nothing to do inside
    POCKET = 1  # holds locations, but hands back no new door
    PASS_THROUGH = 2  # a usable far door continues the chain
    CROSS_KINGDOM = 3  # a home surface: you come out in some overworld


# Rows are door classes, columns Seed Openness levels 0..4. A claustrophobic
# seed buries the player in dead ends and pockets; a wide-open one keeps handing
# out doors to other kingdoms. Pass-through is deliberately flat - it is the
# neutral "the chain continues" outcome, and CHAIN_BIAS already decides how
# often chains keep going. Mirrors EntranceRando::doorClassWeight.
DOOR_CLASS_WEIGHTS: dict[DoorClass, tuple[int, ...]] = {
    DoorClass.DEAD_END: (8, 5, 3, 2, 1),
    DoorClass.POCKET: (6, 4, 3, 2, 1),
    DoorClass.PASS_THROUGH: (3, 3, 3, 3, 3),
    DoorClass.CROSS_KINGDOM: (1, 2, 3, 5, 8),
}

# Weight on drawing the next source from the chain-exit pool rather than a fresh
# kingdom entrance, as (chain_exit, kingdom_entrance) per openness level.
#
# Long chains are the LESS open shape: with a fixed door count, short chains
# mean MORE chains, so more independent overworld entry points and more direct
# kingdom-to-kingdom doors. Compact therefore reproduces the retired Long Chains
# mode and Open the retired Small Chains mode.
CHAIN_BIAS: tuple[tuple[int, int], ...] = ((4, 1), (3, 1), (1, 1), (1, 3), (1, 4))

# How many reachable unwired sources a discretionary wiring must leave standing,
# so the player always has that many unexplored loading zones.
OPEN_DOOR_RESERVE: tuple[int, ...] = (0, 1, 2, 4, 6)


def door_class_weight(door_class: DoorClass, openness_level: int) -> int:
    return DOOR_CLASS_WEIGHTS[door_class][openness_level]


def chain_bias(openness_level: int) -> tuple[int, int]:
    return CHAIN_BIAS[openness_level]


def open_door_reserve(openness_level: int) -> int:
    return OPEN_DOOR_RESERVE[openness_level]


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


@dataclass
class SubareaItem:
    """A sub-area waiting for a partner.

    ``entry_door`` is the side a chain arrives at; ``other_door`` is the side
    that becomes available once it is used, or -1 for a dead end (no far door,
    or a far door the entry side cannot reach).
    """

    entry_door: int
    other_door: int = -1


@dataclass
class WireStep:
    """One pairing the placement engine chose, for the spoiler."""

    source_door: int
    target_door: int
    sphere: int
    door_class: DoorClass
    intent: str


# Non-root kingdoms: the Odyssey route never unlocks these, so the ONLY way in
# is a door chain. Their home doors are held back rather than seeding chains,
# and one is reserved as a gateway that something reachable must pair into.
NON_ROOT_HOME_STAGES = ("PeachWorldHomeStage", "Special1WorldHomeStage")


class EntranceBuild:
    """Incremental door pairing for one generation attempt.

    Phases, mirroring the C++ builder:

    ``begin()``          classify the pools, reserve the gateways, wire nothing
    ``commit_wiring()``  the placement engine takes one pairing
    ``finalize()``       pair everything the fill did not get to

    Between ``begin`` and ``finalize`` the table is PARTIAL: an unwired door has
    no connection at all, and the reachability model reads that as "leads
    nowhere". That is exactly what lets the fill reason about a door before
    deciding where it goes.
    """

    def __init__(
        self,
        links: Sequence,
        rng,
        *,
        openness_level: int = 2,
        mode: str = "coupled",
        is_randomizable: Callable[[object], bool],
        has_far_door: Callable[[object], bool],
        has_home_out_door: Callable[[object], bool],
        has_home_in_door: Callable[[object], bool] = lambda link: True,
        has_home_out_surface: Callable[[object], bool] | None = None,
        home_side_reachable: Callable[[object, bool], bool],
        sub_traversable: Callable[[object, bool], bool],
        sub_has_locations: Callable[[object], bool] = lambda link: True,
        is_directed_sub: Callable[[object], bool] = lambda link: False,
    ) -> None:
        self.links = list(links)
        self.rng = rng
        self.openness_level = openness_level
        self.mode = mode
        self._is_randomizable = is_randomizable
        # POOL questions - "can the player walk in through this door" - which is
        # EntranceDB::isHomeInEnterable / isHomeOutEnterable in the runtime.
        self._has_far_door = has_far_door
        self._has_home_out_door = has_home_out_door
        self._has_home_in_door = has_home_in_door
        # ROUTING question - "is there a distinct out surface at all", which
        # EntranceRando::linkHasHomeOutSurface answers YES for a landing-only
        # ReturnSpawn. Only vanilla_conn may use it. Callers that do not separate
        # the two (the unit tests) fall back to the pool predicate.
        self._has_home_out_surface = (
            has_home_out_surface if has_home_out_surface is not None else has_home_out_door
        )
        self._home_side_reachable = home_side_reachable
        self._sub_traversable = sub_traversable
        self._sub_has_locations = sub_has_locations
        # Mirrors EntranceRando::isDirectedSubLink. On these links the sub side
        # is one interface: the near side is an arrival spawn the player cannot
        # walk into, and the far door is the only loading zone. Nothing is ever
        # wired to the near side, and every arrival through the far door lands
        # on it (_normalize_arrival).
        self._is_directed_sub = is_directed_sub

        self.conns: dict[int, Conn] = {}
        self.subareas: list[SubareaItem] = []
        self.kingdom_entrances: list[int] = []
        self.chain_exits: list[int] = []
        self.pending_home_doors: dict[str, list[int]] = {}
        self.gateway_door: dict[str, int] = {}
        self.wire_steps: list[WireStep] = []
        self._leftover_pairs: list[tuple[int, int]] = []
        self.active = False
        # While set, a door the fill has not wired yet answers with its VANILLA
        # connection instead of "leads nowhere". Exists for the Randomized
        # Starting Position walk-back proof, which runs before the fill has
        # chosen any doors and would otherwise see a world with no loading zones
        # in it at all. Nothing else may use it: the fill itself MUST see an
        # unwired door as leading nowhere, or it would reason about connectivity
        # that does not exist.
        self.assume_vanilla_for_unwired = False

    # -- helpers ---------------------------------------------------------

    def _link(self, link_index: int):
        return self.links[link_index]

    def _randomizable_indexes(self) -> list[int]:
        return [
            index
            for index, link in enumerate(self.links)
            if self._is_randomizable(link)
        ]

    def _take_random(self, pool: list[int]) -> int:
        if not pool:
            return -1
        index = self.rng.next_modulo(len(pool))
        door = pool[index]
        pool[index] = pool[-1]
        pool.pop()
        return door

    def _take_random_home_in(self, pool: list[int]) -> int:
        candidates = [i for i, door in enumerate(pool) if door_slot(door) is DoorSlot.HOME_IN]
        if not candidates:
            return -1
        index = candidates[self.rng.next_modulo(len(candidates))]
        door = pool[index]
        pool[index] = pool[-1]
        pool.pop()
        return door

    def _non_root_key(self, link_index: int) -> str | None:
        home = getattr(self._link(link_index), "home_stage", None)
        return home if home in NON_ROOT_HOME_STAGES else None

    def _normalize_arrival(self, conn: Conn) -> Conn:
        """Rewrites an arrival to the only side that can actually receive it.

        Mirrors EntranceRando::normalizeArrival - specifically its directed-sub
        half; Deep Woods' collapse is not modelled on this side. A directed sub
        link is entered through its far door but the player lands on the near
        spawn, and entered through its home-side drop but returned to the
        home-side pipe - the matching returns the two-door split cannot express.
        """
        if conn.link < 0:
            return conn
        link = self._link(conn.link)
        if not self._is_directed_sub(link):
            return conn
        if conn.kind is ConnKind.SUB_FAR and self._has_far_door(link):
            return Conn(conn.link, ConnKind.SUB_NEAR)
        # Home side, same rule: the walk-in drop has no spawn of its own, so an
        # arrival lands on the paired return pipe instead.
        if conn.kind is ConnKind.HOME_IN and self._has_home_out_surface(link):
            return Conn(conn.link, ConnKind.HOME_OUT)
        return conn

    def pair_doors(self, a: int, b: int) -> None:
        """Wire two doors to each other. Both directions, always."""
        self.conns[a] = self._normalize_arrival(conn_to_door(b))
        self.conns[b] = self._normalize_arrival(conn_to_door(a))

    def conn_for(self, door: int) -> Conn:
        conn = self.conns.get(door, Conn())
        if not conn.is_set() and self.assume_vanilla_for_unwired:
            return self.vanilla_conn(door)
        return conn

    def conn_for_door_target(self, target_door: int) -> Conn:
        """The Conn a source would receive if paired with ``target_door``.

        Lets a caller simulate a pairing before committing to it.
        """
        return self._normalize_arrival(conn_to_door(target_door))

    def is_door_independently_poolable(self, door: int) -> bool:
        """Whether this door is ever fed into a pool on its own.

        Mirror of EntranceRando::isDoorIndependentlyPoolable. This is a
        STRUCTURAL property of the door - it does not change as the build
        progresses - which is exactly why is_safe_vanilla_seal can rely on it.
        """
        slot = door_slot(door)
        link = self._link(door_link(door))
        if slot is DoorSlot.SUB_NEAR:
            return True
        if slot is DoorSlot.SUB_FAR:
            return bool(self._has_far_door(link))
        if slot is DoorSlot.HOME_IN:
            return bool(self._has_home_in_door(link))
        if slot is DoorSlot.HOME_OUT:
            return bool(self._has_home_out_door(link))
        return False

    def is_safe_vanilla_seal(self, door: int) -> bool:
        """Whether door can keep its vanilla connection with no partner.

        Mirror of EntranceRando::isSafeVanillaSeal. The test is whether the
        vanilla partner is POOLABLE AT ALL, not whether it happens to be unwired
        right now: a poolable partner still sitting in the leftover list is
        unwired at this instant and will be paired moments later, and sealing
        against it produces exactly the many-to-one warp the rule exists to
        prevent - two doors leading into the partner, the partner leading back
        to only one of them. Only a door nothing could ever claim is safe.
        """
        target = self._normalize_arrival(self.vanilla_conn(door))
        if target.link < 0:
            return False
        # A directed sub link's arrival spawns are in no pool, so the poolable
        # test would call them free for the taking. Every arrival into the link
        # normalises onto one of them, so something can already be leading there.
        if self._is_directed_sub(self._link(target.link)) and target.kind in (
            ConnKind.SUB_NEAR,
            ConnKind.HOME_OUT,
        ):
            return False
        return not self.is_door_independently_poolable(conn_target_door(target))

    def vanilla_conn(self, door: int) -> Conn:
        """Where this door leads with nothing shuffled: its own link, other side."""
        link_index = door_link(door)
        slot = door_slot(door)
        link = self._link(link_index)
        if slot in (DoorSlot.HOME_IN, DoorSlot.HOME_OUT):
            far = slot is DoorSlot.HOME_OUT and self._has_far_door(link)
            return Conn(link_index, ConnKind.SUB_FAR if far else ConnKind.SUB_NEAR)
        # Mirrors EntranceRando::vanillaConnForDoor, which asks the SURFACE
        # question here, not the enterable one: a sub-area exit surfaces at a
        # landing-only ReturnSpawn just as happily as at a walk-in door. The
        # near side only takes it when there is no far door to take it instead.
        surface = bool(self._has_home_out_surface(link))
        out_side = surface and (
            slot is DoorSlot.SUB_FAR or not self._has_far_door(link)
        )
        return Conn(link_index, ConnKind.HOME_OUT if out_side else ConnKind.HOME_IN)

    def vanilla_conn_normalized(self, door: int) -> Conn:
        """``vanilla_conn`` with the arrival rewrite applied, as the runtime stores it."""
        return self._normalize_arrival(self.vanilla_conn(door))

    # -- phase 1 ---------------------------------------------------------

    def begin(self) -> int:
        """Classify every door into the pools. Returns the randomizable count."""
        self.conns.clear()
        self.subareas.clear()
        self.kingdom_entrances.clear()
        self.chain_exits.clear()
        self.wire_steps.clear()
        self._leftover_pairs.clear()
        self.pending_home_doors = {key: [] for key in NON_ROOT_HOME_STAGES}
        self.gateway_door = {key: -1 for key in NON_ROOT_HOME_STAGES}

        pool = self._randomizable_indexes()
        if not pool:
            return 0

        # Home sides. A door that cannot unconditionally seed a chain is folded
        # into the sub-area pool as its own dead end instead: something else can
        # target it as an arrival, but it can never seed a chain itself.
        for link_index in pool:
            link = self._link(link_index)
            non_root = self._non_root_key(link_index)
            for slot in (DoorSlot.HOME_IN, DoorSlot.HOME_OUT):
                out_side = slot is DoorSlot.HOME_OUT
                # A side the player cannot walk in through is not a door at all
                # here - not a chain seed, and not a dead end either. Mirrors the
                # isHomeInEnterable / isHomeOutEnterable skip in buildPools.
                enterable = (
                    self._has_home_out_door(link)
                    if out_side
                    else self._has_home_in_door(link)
                )
                if not enterable:
                    continue
                door = make_door(link_index, slot)
                if not self._home_side_reachable(link, out_side):
                    self.subareas.append(SubareaItem(door, -1))
                    continue
                if non_root is not None:
                    self.pending_home_doors[non_root].append(door)
                    continue
                self.kingdom_entrances.append(door)

        # One gateway per non-root kingdom, pushed into the sub-area pool as a
        # dead end. The main loop pairs every sub-area item with a door from a
        # provably reachable pool and writes both directions, so that partner
        # necessarily becomes the way in.
        for key in NON_ROOT_HOME_STAGES:
            gateway = self._take_random_home_in(self.pending_home_doors[key])
            if gateway < 0:
                gateway = self._take_random(self.pending_home_doors[key])
            self.gateway_door[key] = gateway
            if gateway >= 0:
                self.subareas.append(SubareaItem(gateway, -1))

        # Sub sides. Which side is the entry matters only for a one-way room:
        # traversability pins it to whichever side can actually reach the other,
        # so a chain never has to cross an untraversable sub-area.
        for link_index in pool:
            link = self._link(link_index)
            near = make_door(link_index, DoorSlot.SUB_NEAR)
            if not self._has_far_door(link):
                self.subareas.append(SubareaItem(near, -1))
                continue
            far = make_door(link_index, DoorSlot.SUB_FAR)
            if self._is_directed_sub(link):
                # One interface, no onward chain: the far door is the only way
                # in and the only way out, and arriving through it puts the
                # player on the near spawn.
                self.subareas.append(SubareaItem(far, -1))
                continue
            near_to_far = self._sub_traversable(link, False)
            far_to_near = self._sub_traversable(link, True)
            if near_to_far and far_to_near:
                if self.rng.next_modulo(2) == 0:
                    self.subareas.append(SubareaItem(near, far))
                else:
                    self.subareas.append(SubareaItem(far, near))
            elif near_to_far:
                self.subareas.append(SubareaItem(near, far))
            elif far_to_near:
                self.subareas.append(SubareaItem(far, near))
            else:
                # Neither side reaches the other: two independent dead ends.
                self.subareas.append(SubareaItem(near, -1))
                self.subareas.append(SubareaItem(far, -1))

        self.active = True
        return len(pool)

    # -- phase 2 ---------------------------------------------------------

    def unwired_sources(self) -> list[tuple[int, bool]]:
        """Doors that may seed a pairing, as (door, is_chain_exit)."""
        if not self.active:
            return []
        return [(door, False) for door in self.kingdom_entrances] + [
            (door, True) for door in self.chain_exits
        ]

    def unwired_targets(self, source_door: int) -> list[int]:
        """Doors ``source_door`` may be paired with, honouring the mode."""
        if not self.active:
            return []
        source_home = getattr(self._link(door_link(source_door)), "home_stage", None)
        out: list[int] = []
        for item in self.subareas:
            if item.entry_door == source_door:
                continue
            if self.mode == "limited":
                # Limited keeps a door and its destination inside one kingdom.
                target_home = getattr(
                    self._link(door_link(item.entry_door)), "home_stage", None
                )
                if target_home != source_home:
                    continue
            out.append(item.entry_door)
        return out

    def classify_target(self, target_door: int) -> DoorClass:
        if door_is_home_side(target_door):
            return DoorClass.CROSS_KINGDOM
        for item in self.subareas:
            if item.entry_door != target_door:
                continue
            if item.other_door >= 0:
                return DoorClass.PASS_THROUGH
            # No onward door. A sub holding nothing at all is a plain dead end;
            # one the player can actually spend time in is a pocket, which is a
            # different kind of closed.
            link = self._link(door_link(target_door))
            return DoorClass.POCKET if self._sub_has_locations(link) else DoorClass.DEAD_END
        link = self._link(door_link(target_door))
        return DoorClass.PASS_THROUGH if self._has_far_door(link) else DoorClass.DEAD_END

    def commit_wiring(self, source_door: int, target_door: int) -> bool:
        """Pair the two doors. False if either is not currently pairable."""
        if not self.active or source_door < 0 or source_door == target_door:
            return False

        item_index = next(
            (i for i, item in enumerate(self.subareas) if item.entry_door == target_door),
            -1,
        )
        if item_index < 0:
            return False

        if source_door in self.kingdom_entrances:
            self.kingdom_entrances.remove(source_door)
        elif source_door in self.chain_exits:
            self.chain_exits.remove(source_door)
        else:
            # Not from a provably reachable pool - refuse, or the by-construction
            # reachability guarantee would be broken.
            return False

        item = self.subareas.pop(item_index)
        self.pair_doors(source_door, item.entry_door)
        if item.other_door >= 0:
            self.chain_exits.append(item.other_door)
        self._promote_non_root(item.entry_door)
        return True

    def _promote_non_root(self, wired_entry_door: int) -> None:
        """Wiring a gateway is the moment that kingdom becomes enterable."""
        for key in NON_ROOT_HOME_STAGES:
            if self.gateway_door[key] < 0 or wired_entry_door != self.gateway_door[key]:
                continue
            self.kingdom_entrances.extend(self.pending_home_doors[key])
            self.pending_home_doors[key] = []
            self.gateway_door[key] = -1

    def drain_one(self) -> bool:
        """Take one pairing the way the one-shot builder always did."""
        if not self.active or not self.subareas:
            return False

        chain_weight, kingdom_weight = chain_bias(self.openness_level)
        weighted_chain = len(self.chain_exits) * chain_weight
        weighted_kingdom = len(self.kingdom_entrances) * kingdom_weight
        total = weighted_chain + weighted_kingdom
        if total == 0:
            return False

        use_chain_exit = self.rng.next_modulo(total) < weighted_chain
        pool = self.chain_exits if use_chain_exit else self.kingdom_entrances
        source = self._take_random(pool)
        if source < 0:
            return False

        index = self.rng.next_modulo(len(self.subareas))
        item = self.subareas[index]
        self.subareas[index] = self.subareas[-1]
        self.subareas.pop()

        self.pair_doors(source, item.entry_door)
        if item.other_door >= 0:
            self.chain_exits.append(item.other_door)
        self._promote_non_root(item.entry_door)
        return True

    def record_wire_step(
        self, source_door: int, target_door: int, sphere: int, door_class: DoorClass, intent: str
    ) -> None:
        self.wire_steps.append(
            WireStep(source_door, target_door, sphere, door_class, intent)
        )

    # -- phase 3 ---------------------------------------------------------

    def finalize(self) -> None:
        """Pair everything the fill did not get to."""
        if not self.active:
            return

        while self.drain_one():
            pass

        # Whatever is left in either pool is, by construction, already provably
        # reachable, so pairing it randomly - including direct kingdom-to-kingdom
        # doors - cannot strand anything.
        leftovers = list(self.kingdom_entrances) + list(self.chain_exits)
        for item in self.subareas:
            leftovers.append(item.entry_door)
            if item.other_door >= 0:
                leftovers.append(item.other_door)
        for key in NON_ROOT_HOME_STAGES:
            leftovers.extend(self.pending_home_doors[key])
            self.pending_home_doors[key] = []

        self.kingdom_entrances.clear()
        self.chain_exits.clear()
        self.subareas.clear()

        self.rng.shuffle(leftovers)
        if len(leftovers) % 2 == 1:
            # Odd door out: an odd pool means one door can never get a distinct
            # partner (pigeonhole), so one has to keep its vanilla connection.
            #
            # WHICH one matters. Sealing a door whose vanilla partner can be
            # claimed by something else creates a many-to-one warp: two doors
            # both lead into that partner, but the partner only leads back to
            # one of them. Prefer a door whose vanilla partner is not poolable
            # at all, mirroring isSafeVanillaSeal in the C++ builder.
            index = next(
                (i for i, door in enumerate(leftovers) if self.is_safe_vanilla_seal(door)),
                len(leftovers) - 1,
            )
            sealed = leftovers.pop(index)
            self.conns[sealed] = self.vanilla_conn(sealed)

        self._leftover_pairs.clear()
        for i in range(0, len(leftovers) - 1, 2):
            self.pair_doors(leftovers[i], leftovers[i + 1])
            self._leftover_pairs.append((leftovers[i], leftovers[i + 1]))

        self.active = False

    def repair_unreachable(self, link_indexes: Iterable[int]) -> int:
        """Break a leftover pairing and hand one half to an unreachable sub.

        Only pairings the leftover pass made are eligible: they joined two doors
        that were ALREADY reachable, so re-pointing one half cannot strand the
        other. Anything the fill chose is load-bearing and is never touched.
        """
        repaired = 0
        for link_index in link_indexes:
            orphan = make_door(link_index, DoorSlot.SUB_NEAR)
            pair_index = next(
                (
                    i
                    for i, (a, b) in enumerate(self._leftover_pairs)
                    if orphan not in (a, b) and (door_is_home_side(a) or door_is_home_side(b))
                ),
                -1,
            )
            if pair_index < 0:
                break

            keep, displaced = self._leftover_pairs[pair_index]
            if not door_is_home_side(keep):
                keep, displaced = displaced, keep

            orphan_partner = conn_target_door(self.conn_for(orphan))
            # The swap only works if the four doors are distinct. If the orphan
            # was already pointing at one half of this pair, re-pairing would
            # leave a one-way connection behind - skip and try another pair.
            if orphan_partner in (keep, displaced, orphan) or orphan_partner < 0:
                continue

            # keep <-> orphan, and the two doors that were displaced take each
            # other. Both calls write both directions, so the graph stays a
            # perfect matching.
            self.pair_doors(keep, orphan)
            self.pair_doors(displaced, orphan_partner)

            # Any remaining entry naming one of these four is now stale: it
            # records a pairing that no longer exists, and breaking it later
            # would re-point a door whose partner has already moved. Drop them
            # rather than let a later repair act on the old picture.
            touched = {keep, displaced, orphan, orphan_partner}
            self._leftover_pairs = [
                pair for pair in self._leftover_pairs if not touched & set(pair)
            ]
            repaired += 1
        return repaired

    def is_fully_wired(self) -> bool:
        if self.active:
            return False
        for index, link in enumerate(self.links):
            if not self._is_randomizable(link):
                continue
            if not self.conn_for(make_door(index, DoorSlot.SUB_NEAR)).is_set():
                return False
        return True
