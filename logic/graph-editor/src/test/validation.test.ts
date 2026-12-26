import { describe, expect, it } from 'vitest';
import { createDefaultWorkspace } from '../data/defaultData';
import {
  enemyEntityByName,
  enemySwapPlacements,
  placementIsSwapEligible
} from '../data/enemySwapData';
import { cloneWorkspace } from '../lib/workspace';
import { issueEditorMode, validateWorkspace, verifyStageMap } from '../lib/validation';
import type { LogicNode, MoonAccess, Room, RouteEdge } from '../lib/types';

describe('workspace validation', () => {
  it('reports extra route rows that share a node pair as Logic Graph warnings', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const base = workspace.routeEdges[0];

    const clean = validateWorkspace(workspace)
      .filter((issue) => issue.field === 'duplicate_route');
    workspace.routeEdges.push({ ...base, edge_id: 'edge_user_extra' });
    const flagged = validateWorkspace(workspace)
      .filter((issue) => issue.field === 'duplicate_route' && issue.rowId === 'edge_user_extra');

    expect(flagged).toHaveLength(1);
    expect(flagged[0].table).toBe('routeEdges');
    expect(flagged[0].kingdom).toBe(base.kingdom);
    expect(issueEditorMode(flagged[0])).toBe('logic');
    expect(flagged[0].message).toContain('Duplicate route row');
    expect(clean.some((issue) => issue.rowId === 'edge_user_extra')).toBe(false);
  });

  it('does not call the two sides of a merged door a duplicate', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const homeIn = workspace.logicNodes.find(
      (node) =>
        node.stage === 'PeachWorldHomeStage' &&
        node.node_type === 'home_entrance' &&
        node.side === 'home_in' &&
        node.entrance_id === 'Fukuwarai2'
    )!;
    const homeOut = workspace.logicNodes.find(
      (node) =>
        node.stage === 'PeachWorldHomeStage' &&
        node.node_type === 'home_entrance' &&
        node.side === 'home_out' &&
        node.entrance_id === 'Fukuwarai2'
    )!;
    const template = workspace.routeEdges.find((edge) => edge.kingdom === 'Mushroom Kingdom')!;
    const source = 'PeachWorldHomeStage::start';

    // Two rows to the two sides of one door. The canvas merges the sides and
    // draws a single line, but the rows point at different nodes and the exported
    // logic keeps them apart, so neither is a duplicate of the other.
    workspace.routeEdges.push({ ...template, edge_id: 'edge_side_in', from_node_id: source, to_node_id: homeIn.node_id });
    workspace.routeEdges.push({ ...template, edge_id: 'edge_side_out', from_node_id: source, to_node_id: homeOut.node_id });

    const flagged = validateWorkspace(workspace)
      .filter((issue) => issue.field === 'duplicate_route')
      .map((issue) => issue.rowId);

    expect(flagged).not.toContain('edge_side_in');
    expect(flagged).not.toContain('edge_side_out');

    // But an actual repeat of one of them still is.
    workspace.routeEdges.push({ ...template, edge_id: 'edge_side_in_copy', from_node_id: source, to_node_id: homeIn.node_id });
    const reflagged = validateWorkspace(workspace)
      .filter((issue) => issue.field === 'duplicate_route')
      .map((issue) => issue.rowId);
    expect(reflagged).toContain('edge_side_in_copy');
  });

  it('treats a route edge_id reused across kingdoms as normal, not a duplicate', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const [first] = workspace.routeEdges;
    const otherKingdom = workspace.routeEdges.find((edge) => edge.kingdom !== first.kingdom)!;

    // edge_user_NNNN numbering restarts per kingdom, so this is the normal state
    // of the merged workspace rather than a defect.
    workspace.routeEdges.push({ ...otherKingdom, edge_id: first.edge_id });
    const shared = validateWorkspace(workspace)
      .filter((issue) => issue.table === 'routeEdges' && issue.field === 'edge_id');
    expect(shared).toHaveLength(0);

    // The same id twice inside one kingdom is a genuine duplicate.
    workspace.routeEdges.push({ ...first });
    const withinKingdom = validateWorkspace(workspace)
      .filter((issue) => issue.table === 'routeEdges' && issue.field === 'edge_id');
    expect(withinKingdom).toHaveLength(1);
    expect(withinKingdom[0].message).toBe(`Duplicate edge_id: ${first.edge_id}`);
  });

  it('reports missing endpoints and unknown requirement tokens', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const badEdge = Object.fromEntries(workspace.csvHeaders.routeEdges.map((header) => [header, ''])) as RouteEdge;
    badEdge.edge_id = 'edge_test_bad';
    badEdge.kingdom = 'Cap Kingdom';
    badEdge.area_scope = 'overworld';
    badEdge.from_node_id = 'missing::source';
    badEdge.to_node_id = 'missing::target';
    badEdge.requirement_expr = 'Frog | MissingCapture';
    workspace.routeEdges.push(badEdge);

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === 'edge_test_bad');

    expect(issues.some((issue) => issue.message.includes('Missing source node'))).toBe(true);
    expect(issues.some((issue) => issue.message.includes('Missing target node'))).toBe(true);
    expect(issues.some((issue) => issue.message === 'Unknown token: MissingCapture')).toBe(true);
  });

  it('reports invalid effort levels', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const moon = workspace.moonAccess[0];
    moon.effort_level = 'basically_mars';

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === moon.moon_id);

    expect(issues.some((issue) => issue.field === 'effort_level')).toBe(true);
  });

  it('reports invalid route difficulties', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = workspace.rooms.find((candidate) => candidate.stage === 'CapWorldHomeStage')!;
    const source = makeNode(workspace, room, 'CapWorldHomeStage::place::difficulty_source', 'custom_place', 'Source');
    const target = makeNode(workspace, room, 'CapWorldHomeStage::place::difficulty_target', 'custom_place', 'Target');
    const edge = makeEdge(workspace, room, 'edge_bad_difficulty', source.node_id, target.node_id);
    edge.difficulty = 'basically_mars';

    workspace.logicNodes.push(source, target);
    workspace.routeEdges.push(edge);

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === edge.edge_id);

    expect(issues.some((issue) => issue.field === 'difficulty')).toBe(true);
  });

  it('reports capture requirements whose simultaneous object assignments conflict', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const placement = enemySwapPlacements.find((candidate) => {
      const entity = enemyEntityByName.get(candidate.unit_config_name);
      return placementIsSwapEligible(candidate)
        && Boolean(workspace.rooms.find((room) => room.stage === candidate.logic_stage))
        && Boolean(entity && ['capture', 'enemy', 'generator'].includes(entity.category))
        && !['Frog', 'Tank'].includes(entity?.capture_token ?? '');
    })!;
    const room = workspace.rooms.find((candidate) => candidate.stage === placement.logic_stage)!;
    const source = makeNode(workspace, room, `${room.stage}::place::gate_conflict_source`, 'custom_place', 'Source');
    const middle = makeNode(workspace, room, `${room.stage}::place::gate_conflict_middle`, 'custom_place', 'Middle');
    const target = makeNode(workspace, room, `${room.stage}::place::gate_conflict_target`, 'custom_place', 'Target');
    const frogEdge = makeEdge(workspace, room, 'edge_gate_conflict_frog', source.node_id, middle.node_id);
    const tankEdge = makeEdge(workspace, room, 'edge_gate_conflict_tank', middle.node_id, target.node_id);
    frogEdge.requirement_expr = 'Frog';
    tankEdge.requirement_expr = 'Tank';
    workspace.logicNodes.push(source, middle, target);
    workspace.routeEdges = [frogEdge, tankEdge];
    workspace.moonAccess = [];
    workspace.captureRequirements = [frogEdge, tankEdge].map((edge) => ({
      requirement_id: `cr_${edge.edge_id}`,
      kind: 'logic' as const,
      kingdom: room.kingdom,
      logic_stage: room.stage,
      target_id: edge.edge_id,
      capture_token: edge.requirement_expr,
      extra_requirement_expr: '',
      difficulty: '',
      option_scenarios: '',
      match_mode: 'any' as const,
      minimum_count: '',
      notes: ''
    }));
    // The one object cannot be a Frog and a Tank at the same time.
    workspace.captureRequirementObjects = workspace.captureRequirements.map((row) => ({
      requirement_id: row.requirement_id,
      placement_stage: placement.stage,
      object_id: placement.object_id
    }));

    const issues = validateWorkspace(workspace);

    expect(issues.some((issue) =>
      issue.rowId === 'capture-solver'
      && issue.message.includes('cannot all be met at once')
    )).toBe(true);
  });

  it('reports orphan capture requirement objects', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    workspace.captureRequirementObjects.push({
      requirement_id: 'missing_requirement',
      placement_stage: 'CapWorldHomeStage',
      object_id: 'obj1'
    });

    const issues = validateWorkspace(workspace);

    expect(issues.some((issue) =>
      issue.table === 'captureRequirementObjects'
      && issue.rowId === 'missing_requirement'
      && issueEditorMode(issue) === 'capture'
    )).toBe(true);
  });

  it('refuses alternative captures on a blocked direction', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = workspace.rooms.find((candidate) => candidate.stage === 'CapWorldHomeStage')!;
    const from = makeNode(workspace, room, 'CapWorldHomeStage::place::blocked_from', 'custom_place', 'From');
    const to = makeNode(workspace, room, 'CapWorldHomeStage::place::blocked_to', 'custom_place', 'To');
    const edge = makeEdge(workspace, room, 'edge_blocked_alt', from.node_id, to.node_id);
    edge.requirement_expr = 'impossible';
    workspace.logicNodes.push(from, to);
    workspace.routeEdges.push(edge);
    workspace.captureRequirements.push({
      requirement_id: 'ca_blocked',
      kind: 'alternative',
      kingdom: room.kingdom,
      logic_stage: room.stage,
      target_id: edge.edge_id,
      capture_token: 'Frog',
      extra_requirement_expr: '',
      difficulty: 'casual',
      option_scenarios: '',
      match_mode: 'any',
      minimum_count: '',
      notes: ''
    });

    const issues = validateWorkspace(workspace);

    expect(issues.some((issue) =>
      issue.rowId === 'ca_blocked' && issue.field === 'target_id' && issue.message.includes('Blocked')
    )).toBe(true);
  });

  it('flags a lock that makes a capture requirement impossible', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const placement = enemySwapPlacements.find((candidate) => {
      const entity = enemyEntityByName.get(candidate.unit_config_name);
      return placementIsSwapEligible(candidate)
        && candidate.logic_stage === 'CapWorldHomeStage'
        && Boolean(entity && ['capture', 'enemy'].includes(entity.category))
        && entity?.capture_token !== 'Tsukkun';
    })!;
    const room = workspace.rooms.find((candidate) => candidate.stage === 'CapWorldHomeStage')!;
    const from = makeNode(workspace, room, 'CapWorldHomeStage::place::lock_from', 'custom_place', 'From');
    const to = makeNode(workspace, room, 'CapWorldHomeStage::place::lock_to', 'custom_place', 'To');
    const edge = makeEdge(workspace, room, 'edge_lock_alt', from.node_id, to.node_id);
    edge.requirement_expr = 'LongJump';
    workspace.logicNodes.push(from, to);
    workspace.routeEdges.push(edge);
    workspace.captureRequirements.push({
      requirement_id: 'ca_locked',
      kind: 'alternative',
      kingdom: room.kingdom,
      logic_stage: room.stage,
      target_id: edge.edge_id,
      capture_token: 'Tsukkun',
      extra_requirement_expr: '',
      difficulty: 'casual',
      option_scenarios: '',
      match_mode: 'all',
      minimum_count: '',
      notes: ''
    });
    workspace.captureRequirementObjects.push({
      requirement_id: 'ca_locked',
      placement_stage: placement.stage,
      object_id: placement.object_id
    });
    workspace.captureLocks.push({
      kingdom: room.kingdom,
      logic_stage: room.stage,
      target_id: edge.edge_id,
      placement_stage: placement.stage,
      object_id: placement.object_id,
      notes: ''
    });

    const issues = validateWorkspace(workspace);

    expect(issues.some((issue) =>
      issue.rowId === 'ca_locked' && issue.severity === 'error' && issue.message.includes('Locked actor')
    )).toBe(true);
  });

  it('verifies a complete map without changing source templates', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = {
      ...workspace.rooms[0],
      stage: 'UnitTestStage',
      kingdom: 'Unit Kingdom',
      stage_display_name: 'Unit Test Stage',
      stage_start_node_id: 'UnitTestStage::start',
      area_scope: 'subarea'
    } as Room;
    const start = makeNode(workspace, room, 'UnitTestStage::start', 'stage_start', 'Default start');
    const checkpoint = makeNode(workspace, room, 'UnitTestStage::checkpoint', 'checkpoint', 'Checkpoint');
    const toCheckpoint = makeEdge(workspace, room, 'edge_unit_001', start.node_id, checkpoint.node_id);

    workspace.rooms.push(room);
    workspace.logicNodes.push(start, checkpoint);
    workspace.routeEdges.push(toCheckpoint);

    const issues = verifyStageMap(workspace, room.stage);

    expect(issues).toHaveLength(0);
  });

  it('treats a single route row as bidirectional by default', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = {
      ...workspace.rooms[0],
      stage: 'UnitArrivalStage',
      kingdom: 'Unit Kingdom',
      stage_display_name: 'Unit Arrival Stage',
      stage_start_node_id: 'UnitArrivalStage::start',
      area_scope: 'subarea'
    } as Room;
    const start = makeNode(workspace, room, 'UnitArrivalStage::start', 'stage_start', 'Default start');
    const farSide = makeNode(
      workspace,
      room,
      'UnitArrivalStage::entrance::goal::sub_far',
      'substage_entrance',
      'Far side'
    );
    farSide.side = 'sub_far';
    const toFarSide = makeEdge(workspace, room, 'edge_unit_arrival_001', start.node_id, farSide.node_id);

    workspace.rooms.push(room);
    workspace.logicNodes.push(start, farSide);
    workspace.routeEdges.push(toFarSide);

    const issues = verifyStageMap(workspace, room.stage);

    expect(
      issues.some((issue) => issue.rowId === farSide.node_id && issue.field === 'outgoing_routes')
    ).toBe(false);
    expect(
      issues.some((issue) => issue.rowId === farSide.node_id && issue.field === 'mutual_reachability')
    ).toBe(false);
  });

  it('accepts explicitly blocked reverse routes as intentional one-way paths', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = {
      ...workspace.rooms[0],
      stage: 'UnitBlockedStage',
      kingdom: 'Unit Kingdom',
      stage_display_name: 'Unit Blocked Stage',
      stage_start_node_id: 'UnitBlockedStage::start',
      area_scope: 'subarea'
    } as Room;
    const start = makeNode(workspace, room, 'UnitBlockedStage::start', 'stage_start', 'Default start');
    const farSide = makeNode(
      workspace,
      room,
      'UnitBlockedStage::entrance::goal::sub_far',
      'substage_entrance',
      'Far side'
    );
    farSide.side = 'sub_far';
    const toFarSide = makeEdge(workspace, room, 'edge_unit_blocked_001', start.node_id, farSide.node_id);
    const blockedReturn = makeEdge(workspace, room, 'edge_unit_blocked_002', farSide.node_id, start.node_id);
    blockedReturn.requirement_expr = 'impossible';

    workspace.rooms.push(room);
    workspace.logicNodes.push(start, farSide);
    workspace.routeEdges.push(toFarSide, blockedReturn);

    const issues = verifyStageMap(workspace, room.stage);

    expect(
      issues.some((issue) => issue.rowId === farSide.node_id && issue.field === 'mutual_reachability')
    ).toBe(false);
  });

  it('verifies connected moons reachable from the overworld', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    // An overworld map is entered directly via the Odyssey, so its connected moon
    // is reachable kingdom-wide.
    const room = {
      ...workspace.rooms[0],
      stage: 'UnitMoonStage',
      kingdom: 'Unit Kingdom',
      stage_display_name: 'Unit Moon Stage',
      stage_start_node_id: 'UnitMoonStage::start',
      area_scope: 'overworld'
    } as Room;
    const start = makeNode(workspace, room, 'UnitMoonStage::start', 'stage_start', 'Default start');
    const checkpoint = makeNode(workspace, room, 'UnitMoonStage::checkpoint', 'checkpoint', 'Checkpoint');
    const toCheckpoint = makeEdge(workspace, room, 'edge_unit_moon_001', start.node_id, checkpoint.node_id);
    const moon = makeMoon(workspace, room, 'UnitMoonStage:1:1', checkpoint.node_id);

    workspace.rooms.push(room);
    workspace.logicNodes.push(start, checkpoint);
    workspace.routeEdges.push(toCheckpoint);
    workspace.moonAccess.push(moon);

    const issues = verifyStageMap(workspace, room.stage).filter((issue) => issue.rowId === moon.moon_id);

    expect(issues).toHaveLength(0);
  });

  it('ignores raw StageData transition anchors during normal map verification', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const room = {
      ...workspace.rooms[0],
      stage: 'UnitRawStage',
      kingdom: 'Unit Kingdom',
      stage_display_name: 'Unit Raw Stage',
      stage_start_node_id: 'UnitRawStage::start',
      area_scope: 'subarea'
    } as Room;
    const start = makeNode(workspace, room, 'UnitRawStage::start', 'stage_start', 'Default start');
    const raw = makeNode(
      workspace,
      room,
      'UnitRawStage::stage_change::pipe::raw',
      'stage_change',
      'Stage Change pipe'
    );
    raw.source = 'StageData';
    raw.side = 'raw';

    workspace.rooms.push(room);
    workspace.logicNodes.push(start, raw);

    const normalIssues = verifyStageMap(workspace, room.stage);
    const rawIssues = verifyStageMap(workspace, room.stage, { includeRawAnchors: true });

    expect(normalIssues.some((issue) => issue.rowId === raw.node_id)).toBe(false);
    expect(rawIssues.some((issue) => issue.rowId === raw.node_id && issue.field === 'reachability')).toBe(true);
  });

  it('flags a sub-area moon that is unreachable from the kingdom overworld', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const overworld = makeRoom(workspace, 'KrHomeOverworld', 'overworld', true);
    const sub = makeRoom(workspace, 'KrBossSub', 'subarea', false);
    const owStart = makeNode(workspace, overworld, 'KrHomeOverworld::start', 'stage_start', 'OW start');
    const subStart = makeNode(workspace, sub, 'KrBossSub::start', 'stage_start', 'Sub start');
    const checkpoint = makeNode(workspace, sub, 'KrBossSub::checkpoint', 'checkpoint', 'Boss checkpoint');
    const internal = makeEdge(workspace, sub, 'kr_edge_internal', subStart.node_id, checkpoint.node_id);
    const moon = makeMoon(workspace, sub, 'KrBossSub:grand', checkpoint.node_id);
    moon.flags = 'ShineFlag_Multi';

    workspace.rooms.push(overworld, sub);
    workspace.logicNodes.push(owStart, subStart, checkpoint);
    workspace.routeEdges.push(internal);
    workspace.moonAccess.push(moon);

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === moon.moon_id);
    expect(issues.some((issue) => issue.message.includes('not reachable from the kingdom overworld'))).toBe(true);

    // Wire the entrance: a route to the overworld door + the home<->sub door pair.
    const homeDoor = makeNode(workspace, overworld, 'KrHomeOverworld::entrance::krdoor::home_in', 'home_entrance', 'Door');
    homeDoor.side = 'home_in';
    homeDoor.entrance_id = 'krdoor';
    const subDoor = makeNode(workspace, sub, 'KrBossSub::entrance::krdoor::sub_near', 'substage_entrance', 'Door');
    subDoor.side = 'sub_near';
    subDoor.entrance_id = 'krdoor';
    const toDoor = makeEdge(workspace, overworld, 'kr_edge_to_door', owStart.node_id, homeDoor.node_id);

    workspace.logicNodes.push(homeDoor, subDoor);
    workspace.routeEdges.push(toDoor);

    const fixed = validateWorkspace(workspace).filter((issue) => issue.rowId === moon.moon_id);
    expect(fixed.some((issue) => issue.message.includes('not reachable from the kingdom overworld'))).toBe(false);
  });

  it('forbids excluding a grand (triple) moon', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const sub = makeRoom(workspace, 'KrExcludeSub', 'subarea', false);
    const moon = makeMoon(workspace, sub, 'KrExcludeSub:grand', '');
    moon.flags = 'ShineFlag_Multi';
    moon.status = 'excluded';

    workspace.rooms.push(sub);
    workspace.moonAccess.push(moon);

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === moon.moon_id);
    expect(issues.some((issue) => issue.message.includes('cannot be excluded'))).toBe(true);
  });

  it('rejects a moon connected through a raw stage-data node', () => {
    const workspace = cloneWorkspace(createDefaultWorkspace());
    const overworld = makeRoom(workspace, 'KrRawOverworld', 'overworld', true);
    const owStart = makeNode(workspace, overworld, 'KrRawOverworld::start', 'stage_start', 'OW start');
    const raw = makeNode(workspace, overworld, 'KrRawOverworld::stage_change::pipe::raw', 'stage_change', 'Raw pipe');
    raw.source = 'StageData';
    raw.side = 'raw';
    const toRaw = makeEdge(workspace, overworld, 'kr_edge_to_raw', owStart.node_id, raw.node_id);
    const moon = makeMoon(workspace, overworld, 'KrRawOverworld:moon', raw.node_id);

    workspace.rooms.push(overworld);
    workspace.logicNodes.push(owStart, raw);
    workspace.routeEdges.push(toRaw);
    workspace.moonAccess.push(moon);

    const issues = validateWorkspace(workspace).filter((issue) => issue.rowId === moon.moon_id);
    expect(issues.some((issue) => issue.message.includes('excluded or raw stage-data node'))).toBe(true);
  });
});

function makeRoom(
  workspace: ReturnType<typeof createDefaultWorkspace>,
  stage: string,
  areaScope: string,
  listedInStageWarp: boolean
): Room {
  const room = Object.fromEntries(workspace.csvHeaders.rooms.map((header) => [header, ''])) as Room;
  room.stage = stage;
  room.kingdom = 'KR Test Kingdom';
  room.stage_display_name = stage;
  room.stage_start_node_id = `${stage}::start`;
  room.area_scope = areaScope;
  room.listed_in_stage_warp = listedInStageWarp ? 'true' : 'false';
  return room;
}

function makeNode(
  workspace: ReturnType<typeof createDefaultWorkspace>,
  room: Room,
  nodeId: string,
  nodeType: string,
  displayName: string
): LogicNode {
  const node = Object.fromEntries(workspace.csvHeaders.logicNodes.map((header) => [header, ''])) as LogicNode;
  node.node_id = nodeId;
  node.kingdom = room.kingdom;
  node.stage = room.stage;
  node.stage_display_name = room.stage_display_name;
  node.area_scope = room.area_scope;
  node.node_type = nodeType;
  node.source = 'test';
  node.display_name = displayName;
  return node;
}

function makeEdge(
  workspace: ReturnType<typeof createDefaultWorkspace>,
  room: Room,
  edgeId: string,
  fromNodeId: string,
  toNodeId: string
): RouteEdge {
  const edge = Object.fromEntries(workspace.csvHeaders.routeEdges.map((header) => [header, ''])) as RouteEdge;
  edge.edge_id = edgeId;
  edge.kingdom = room.kingdom;
  edge.area_scope = room.area_scope;
  edge.from_node_id = fromNodeId;
  edge.to_node_id = toNodeId;
  edge.requirement_expr = 'free';
  edge.edge_type = 'human_route';
  edge.difficulty = 'casual';
  edge.source = 'test';
  return edge;
}

function makeMoon(
  workspace: ReturnType<typeof createDefaultWorkspace>,
  room: Room,
  moonId: string,
  fromNodeId: string
): MoonAccess {
  const moon = Object.fromEntries(workspace.csvHeaders.moonAccess.map((header) => [header, ''])) as MoonAccess;
  moon.__editor_id = moonId;
  moon.moon_id = moonId;
  moon.kingdom = room.kingdom;
  moon.stage = room.stage;
  moon.stage_display_name = room.stage_display_name;
  moon.area_scope = room.area_scope;
  moon.moon_name = 'Unit Status Moon';
  moon.runtime_shine_key = moonId;
  moon.from_node_id = fromNodeId;
  moon.requirement_expr = 'free';
  moon.effort_level = 'unrated';
  return moon;
}
