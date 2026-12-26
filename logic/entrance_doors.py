"""Which doors an entrance link actually has, read from the generated data.

The Python entrance model used to infer a door from "the endpoint id column is
non-empty and differs from the other side", which is not what the runtime does.
``EntranceRando`` asks ``EntranceDB``/``EntranceDB2`` about the *generated* door
behavior, and the two answers disagree on ~60 of the 160 curated links - most of
them ``ReturnSpawn`` home-out surfaces, which the id heuristic sees as a second
poolable overworld door and the runtime sees as a landing spot the player can
never walk into.

Rather than re-derive any of it, this parses ``include/EntranceDB2.h`` - the same
generated header ``logic/subarea_keys.py`` already reads - and mirrors the four
runtime predicates verbatim:

``home_in_enterable``   ``EntranceDB::isHomeInEnterable``
``home_out_enterable``  ``EntranceDB::isHomeOutEnterable``
``home_out_surface``    ``EntranceRando::linkHasHomeOutSurface``
``far_door``            ``EntranceRando::linkHasFarDoor`` (``hasSubOutDoor``)

The distinction between the last two matters: a ReturnSpawn home side is a real
*surface* (the sub-area far door lands there, so vanilla routing must point at
it) while not being *enterable* (the pools must never hand it out as a source).
Collapsing them into one predicate is what the id heuristic did.

``sLegacyLinks[i]`` is index-aligned with row ``i`` of
``logic/templates/entrance_links.csv`` - both are built from the same curated
CSV - and ``load_door_flags`` asserts that alignment the way subarea_keys does,
so a stale header is a loud failure rather than a silently wrong door model.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRANCE_DB2 = ROOT / "include" / "EntranceDB2.h"
ENTRANCE_LINKS = ROOT / "logic" / "templates" / "entrance_links.csv"

# EntranceDB2::EndpointFlags
FLAG_OUTGOING = 1 << 0
FLAG_EXIT_ONLY = 1 << 2


@dataclass(frozen=True)
class DoorFlags:
    """The four door questions the runtime asks about one link."""

    link_index: int
    home_in_enterable: bool
    home_out_enterable: bool
    home_out_surface: bool
    far_door: bool


_ENDPOINT_RE = re.compile(
    r'\{\s*"[^"]*",\s*"[^"]*",\s*"[^"]*",\s*"[^"]*",\s*(\d+),'
)

_LINK_RE = re.compile(
    r'\{\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",'
    r"\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),"
    r"\s*DoorSideBehavior_(\w+),\s*DoorSideBehavior_(\w+),"
    r"\s*RandoStatus_(\w+),\s*(?:true|false),\s*SubareaType_\w+"
)


def _table_body(text: str, name: str, path: Path) -> str:
    match = re.search(rf"{name}\[\]\s*=\s*\{{(.*?)\n\s*\}};", text, re.S)
    if not match:
        raise SystemExit(f"{name} table not found in {path}")
    return match.group(1)


def _read_endpoint_flags(text: str, path: Path) -> list[int]:
    flags = []
    for line in _table_body(text, "sEndpoints", path).splitlines():
        found = _ENDPOINT_RE.search(line)
        if found:
            flags.append(int(found.group(1)))
    return flags


def _read_links(text: str, path: Path) -> list[tuple[str, ...]]:
    rows = []
    for line in _table_body(text, "sLegacyLinks", path).splitlines():
        found = _LINK_RE.search(line)
        if found:
            rows.append(found.groups())
    return rows


@lru_cache(maxsize=None)
def load_door_flags(
    db_path: Path = ENTRANCE_DB2, links_path: Path = ENTRANCE_LINKS
) -> tuple[DoorFlags, ...]:
    """Per-link door flags, index-aligned with the logic entrance template."""
    text = db_path.read_text(encoding="utf-8", errors="replace")
    endpoint_flags = _read_endpoint_flags(text, db_path)
    links = _read_links(text, db_path)

    with links_path.open(newline="", encoding="utf-8-sig") as handle:
        template = list(csv.DictReader(handle))
    if len(links) != len(template):
        raise SystemExit(
            f"link count mismatch: {len(links)} in {db_path.name} vs "
            f"{len(template)} in {links_path.name} - regenerate EntranceDB2.h"
        )

    def outgoing(index: int) -> bool:
        return 0 <= index < len(endpoint_flags) and bool(
            endpoint_flags[index] & FLAG_OUTGOING
        )

    def exit_only(index: int) -> bool:
        return 0 <= index < len(endpoint_flags) and bool(
            endpoint_flags[index] & FLAG_EXIT_ONLY
        )

    flags = []
    for index, (row, template_row) in enumerate(zip(links, template)):
        (
            home_stage,
            home_in,
            home_out,
            sub_stage,
            sub_in,
            sub_out,
            home_in_endpoint,
            home_out_endpoint,
            _sub_in_endpoint,
            _sub_out_endpoint,
            home_out_behavior,
            sub_out_behavior,
            status,
        ) = row
        expected = tuple(
            (template_row.get(field, "") or "").strip()
            for field in (
                "home_stage",
                "home_entrance_in",
                "home_entrance_out",
                "sub_stage",
                "sub_entrance_in",
                "sub_entrance_out",
            )
        ) + ((template_row.get("status", "") or "unknown").strip().lower(),)
        actual = (
            home_stage,
            home_in,
            home_out,
            sub_stage,
            sub_in,
            sub_out,
            status.lower(),
        )
        if actual != expected:
            raise SystemExit(
                f"entrance row {index} mismatch between {db_path.name} and "
                f"{links_path.name}: generated={actual!r}, logic={expected!r} "
                "- regenerate EntranceDB2.h"
            )

        home_in_endpoint = int(home_in_endpoint)
        home_out_endpoint = int(home_out_endpoint)
        active = status == "Active"
        # isRuntimeUsableLink: Active or Vanilla, never Excluded.
        usable = active or status == "Vanilla"

        flags.append(
            DoorFlags(
                link_index=index,
                # isHomeInEnterable. The ExitOnly escape hatch is deliberate: a
                # few genuinely walkable overworld entrances (the Mushroom
                # Kingdom well) carry that unreliable actor flag, and an active
                # curated row is the assertion that the door belongs in the pool.
                home_in_enterable=(
                    usable
                    and outgoing(home_in_endpoint)
                    and (not exit_only(home_in_endpoint) or active)
                ),
                # isHomeOutEnterable: a real walk-in Door AND a spawn the player
                # can actually come out of.
                home_out_enterable=(
                    usable
                    and home_out_behavior == "Door"
                    and outgoing(home_out_endpoint)
                    and not exit_only(home_out_endpoint)
                ),
                # linkHasHomeOutSurface: ANY distinct out surface, ReturnSpawn
                # included. Route-target decisions use this broader question.
                home_out_surface=home_out_behavior != "SameSide",
                # linkHasFarDoor / hasSubOutDoor.
                far_door=sub_out_behavior == "Door",
            )
        )
    return tuple(flags)


def door_flags_for(link_index: int) -> DoorFlags:
    flags = load_door_flags()
    if 0 <= link_index < len(flags):
        return flags[link_index]
    # A link the generated header does not know about has no doors to offer.
    return DoorFlags(link_index, False, False, False, False)


def _main() -> None:
    flags = load_door_flags()
    print(f"{len(flags)} links")
    for name in (
        "home_in_enterable",
        "home_out_enterable",
        "home_out_surface",
        "far_door",
    ):
        count = sum(1 for entry in flags if getattr(entry, name))
        print(f"  {name}: {count}")


if __name__ == "__main__":
    _main()
