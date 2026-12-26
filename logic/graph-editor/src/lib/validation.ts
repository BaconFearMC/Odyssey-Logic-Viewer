import { ENTRANCE_DOOR_NODE_PAIRS, isExcludedEntranceNode } from '../data/entranceExclusions';
import { addCaptureGraphIssues } from './captureValidation';
import { EFFORT_LEVEL_VALUES } from './effort';
import { collectNodeSet, collectTokenSet, parseRequirementExpression } from './requirements';
import {
  parseRouteDifficulties,
  ROUTE_DIFFICULTY_VALUES
} from './routeDifficulty';
import {
  isDuplicateRouteRow,
  isRawStageDataTransition,
  listRouteConnections,
  routeEdgeKey,
  shouldShowLogicNode
} from './workspace';
import type {
  EditorMode,
  IssueCountSummary,
  LogicNode,
  LogicWorkspace,
  MoonAccess,
  RouteEdge,
  ValidationIssue
} from './types';

type StageVerificationOptions = {
  includeRawAnchors?: boolean;
  // Optional precomputed kingdom reachability so callers verifying many maps in a
  // loop don't recompute the whole-workspace BFS per map.
  kingdomReachable?: Set<string>;
};

export function validateWorkspace(workspace: LogicWorkspace): ValidationIssue[] {
  const issues: ValidationIssue[] = [];
  const tokenSet = collectTokenSet(workspace.logicTokens);
  const nodeSet = collectNodeSet(workspace.logicNodes);
  const nodeIds = workspace.logicNodes.map((node) => node.node_id);
  const nodeIdSet = new Set(nodeIds);

  addDuplicates(issues, 'logicNodes', 'node_id', nodeIds);
  // Route edge_ids restart at edge_user_0001 in every kingdom, so the same id in
  // two kingdoms is expected, not a defect -- logic/enemy_swap.py and
  // logic/randomizer_logic.py were already fixed to key routes and gates on
  // (kingdom, edge_id). Only a collision *within* one kingdom is a real duplicate.
  addDuplicates(
    issues,
    'routeEdges',
    'edge_id',
    workspace.routeEdges.map(routeEdgeKey),
    (key) => key.split('\0')[1]
  );
  addDuplicates(
    issues,
    'moonAccess',
    '__editor_id',
    workspace.moonAccess.map((moon) => moon.__editor_id)
  );
  addDuplicateRouteConnections(issues, workspace);
  addCaptureGraphIssues(issues, workspace);
  addDuplicateRuntimeKeyWarnings(
    issues,
    workspace.moonAccess.map((moon) => moon.runtime_shine_key || moon.moon_id).filter(Boolean)
  );

  for (const node of workspace.logicNodes) {
    if (isRawStageDataTransition(node)) {
      continue;
    }
    if (!node.display_name.trim()) {
      issues.push({
        severity: 'warning',
        table: 'logicNodes',
        rowId: node.node_id,
        field: 'display_name',
        message: 'Node has no human-readable name.'
      });
    }
  }

  for (const edge of workspace.routeEdges) {
    if (!nodeIdSet.has(edge.from_node_id)) {
      issues.push({
        severity: 'error',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'from_node_id',
        message: `Missing source node "${edge.from_node_id}".`
      });
    }

    if (!nodeIdSet.has(edge.to_node_id)) {
      issues.push({
        severity: 'error',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'to_node_id',
        message: `Missing target node "${edge.to_node_id}".`
      });
    }

    if (edge.from_node_id && edge.from_node_id === edge.to_node_id) {
      issues.push({
        severity: 'warning',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'to_node_id',
        message: 'Route loops back to the same node.'
      });
    }

    addRequirementIssues(
      issues, edge.edge_id, 'routeEdges', 'requirement_expr', edge.requirement_expr, tokenSet, nodeSet
    );

    const unknownDifficulties = parseRouteDifficulties(edge.difficulty || '')
      .filter((difficulty) => !ROUTE_DIFFICULTY_VALUES.has(difficulty));
    if (unknownDifficulties.length > 0) {
      issues.push({
        severity: 'error',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'difficulty',
        message: `Unknown route difficulty "${unknownDifficulties[0]}".`
      });
    }

    if (!edge.requirement_expr.trim() && !isExcludedSource(edge)) {
      issues.push({
        severity: 'info',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'requirement_expr',
        message: 'Route requirement is still blank.'
      });
    }
  }

  // Whole-kingdom reachability: every non-excluded moon must be reachable from
  // the overworld through proper (non-raw, non-excluded) connections, not merely
  // valid inside its own map. This is the authoritative "is this placeable" check
  // and owns all moon connection/reachability/exclusion errors.
  addKingdomReachabilityIssues(issues, workspace, nodeIdSet);

  for (const moon of workspace.moonAccess) {
    if (moon.effort_level && !EFFORT_LEVEL_VALUES.has(moon.effort_level)) {
      issues.push({
        severity: 'error',
        table: 'moonAccess',
        rowId: moon.moon_id,
        field: 'effort_level',
        message: `Unknown effort level "${moon.effort_level}".`
      });
    }

    const unknownMoonDifficulties = parseRouteDifficulties(moon.difficulty || '')
      .filter((difficulty) => !ROUTE_DIFFICULTY_VALUES.has(difficulty));
    if (unknownMoonDifficulties.length > 0) {
      issues.push({
        severity: 'error',
        table: 'moonAccess',
        rowId: moon.moon_id,
        field: 'difficulty',
        message: `Unknown moon difficulty "${unknownMoonDifficulties[0]}".`
      });
    }

    addScenarioMoveIssue(issues, moon.moon_id, moon.scenario_move_to);

    addRequirementIssues(
      issues,
      moon.moon_id,
      'moonAccess',
      'requirement_expr',
      moon.requirement_expr,
      tokenSet,
      nodeSet
    );
    addRequirementIssues(
      issues,
      moon.moon_id,
      'moonAccess',
      'state_requirement_expr',
      moon.state_requirement_expr,
      tokenSet,
      nodeSet
    );
  }

  return issues;
}

function isGrandMoon(moon: MoonAccess): boolean {
  return (moon.flags || '').includes('ShineFlag_Multi');
}

function isProperNode(node: LogicNode | undefined): node is LogicNode {
  return Boolean(node) && !isExcludedSource(node!) && !isRawStageDataTransition(node!);
}

// Entrance doors as [home, sub] node pairs, the way kingdom reachability links
// stages. Shared with the path finder so both cross the same doors.
export function listEntranceDoorPairs(
  workspace: LogicWorkspace,
  nodeById: ReadonlyMap<string, LogicNode> = new Map(workspace.logicNodes.map((node) => [node.node_id, node]))
): Array<[string, string]> {
  const properNodeId = (id: string): boolean => isProperNode(nodeById.get(id));
  // Entrance doors: home_entrance <-> substage_entrance sharing an entrance_id
  // across stages (home_in/sub_near share one id, home_out/sub_far another).
  // Keyed by kingdom + entrance_id: a door always links stages within one
  // kingdom, and some entrance_ids (aaa, shop, town) are reused across kingdoms,
  // so an id-only key would forge phantom cross-kingdom pairs.
  const doorGroups = new Map<string, { home: string[]; sub: string[] }>();
  for (const node of workspace.logicNodes) {
    if (!isProperNode(node) || !node.entrance_id) {
      continue;
    }
    if (node.node_type !== 'home_entrance' && node.node_type !== 'substage_entrance') {
      continue;
    }
    const key = `${node.kingdom}${node.entrance_id}`;
    const group = doorGroups.get(key) ?? { home: [], sub: [] };
    (node.node_type === 'home_entrance' ? group.home : group.sub).push(node.node_id);
    doorGroups.set(key, group);
  }
  const doorPairs: Array<[string, string]> = [];
  for (const group of doorGroups.values()) {
    for (const home of group.home) {
      for (const sub of group.sub) {
        if (nodeById.get(home)?.stage !== nodeById.get(sub)?.stage) {
          doorPairs.push([home, sub]);
        }
      }
    }
  }
  // Add the authoritative home<->sub pairs straight from the entrance-link config.
  // The id-grouping above misses doors whose two sides use different entrance_ids
  // (Wooded Tower001/Tower002, Snow RaceEntrance/RaceTrackExit); the link knows the
  // exact mapping. Restricted to proper, present, cross-stage node pairs.
  for (const { home, sub } of ENTRANCE_DOOR_NODE_PAIRS) {
    const homeNode = nodeById.get(home);
    const subNode = nodeById.get(sub);
    if (!homeNode || !subNode || homeNode.stage === subNode.stage) {
      continue;
    }
    if (properNodeId(home) && properNodeId(sub)) {
      doorPairs.push([home, sub]);
    }
  }
  return doorPairs;
}

// Reachability across the whole loaded kingdom, mirroring the runtime model
// (randomizer_logic.py): seed only the overworld start(s), then reach a sub-area
// ONLY by crossing an entrance whose home side is reachable. Connectivity is
// structural (abilities/captures/scenarios assumed available) and counts only
// proper edges/nodes — never raw stage-data transitions or excluded rows. A
// sub-area that is only linked by a hidden/raw transition therefore reads as
// unreachable, which is the gap the editor must surface.
export function computeKingdomReachableNodes(workspace: LogicWorkspace): Set<string> {
  const nodeById = new Map(workspace.logicNodes.map((node) => [node.node_id, node]));
  const roomByStage = new Map(workspace.rooms.map((room) => [room.stage, room]));

  const properNodeId = (id: string): boolean => isProperNode(nodeById.get(id));

  const nodesByStage = new Map<string, LogicNode[]>();
  for (const node of workspace.logicNodes) {
    if (!isProperNode(node)) {
      continue;
    }
    const list = nodesByStage.get(node.stage) ?? [];
    list.push(node);
    nodesByStage.set(node.stage, list);
  }

  // Usable routes between proper nodes, treated bidirectionally unless an
  // explicit reverse route exists (same convention as buildUsableAdjacency).
  const usableRoutes = workspace.routeEdges.filter(
    (edge) => isUsableRoute(edge) && properNodeId(edge.from_node_id) && properNodeId(edge.to_node_id)
  );
  const adjacency = new Map<string, string[]>();
  const stageHasRoutes = new Set<string>();
  const usableRouteIndex = buildRouteDirectionIndex(usableRoutes);
  for (const edge of usableRoutes) {
    addAdjacentNode(adjacency, edge.from_node_id, edge.to_node_id);
    if (!hasExplicitReverseRoute(edge, usableRouteIndex)) {
      addAdjacentNode(adjacency, edge.to_node_id, edge.from_node_id);
    }
    const fromStage = nodeById.get(edge.from_node_id)?.stage;
    const toStage = nodeById.get(edge.to_node_id)?.stage;
    if (fromStage) stageHasRoutes.add(fromStage);
    if (toStage) stageHasRoutes.add(toStage);
  }

  const doorPairs = listEntranceDoorPairs(workspace, nodeById);

  const reachable = new Set<string>();
  // Overworld (non-subarea) stages are entered directly via the Odyssey.
  const accessibleStages = new Set<string>();
  for (const [stage] of nodesByStage) {
    if (roomByStage.get(stage)?.area_scope !== 'subarea') {
      accessibleStages.add(stage);
    }
  }

  // node -> the other side(s) of any door it's part of, so door propagation
  // can happen inline in the worklist below instead of a separate fixpoint pass.
  const doorPartners = new Map<string, string[]>();
  const addDoorPartner = (nodeId: string, partnerId: string): void => {
    const list = doorPartners.get(nodeId);
    if (list) {
      list.push(partnerId);
    } else {
      doorPartners.set(nodeId, [partnerId]);
    }
  };
  for (const [home, sub] of doorPairs) {
    addDoorPartner(home, sub);
    addDoorPartner(sub, home);
  }

  // Single work queue, drained with an index pointer instead of Array.shift()
  // (shift() is O(n) per call in JS, which turned every BFS step into an
  // O(n) operation). Every node is enqueued and processed exactly once.
  const queue: string[] = [];
  let cursor = 0;

  const markReachable = (nodeId: string): void => {
    if (reachable.has(nodeId)) {
      return;
    }
    reachable.add(nodeId);
    queue.push(nodeId);
  };

  const seedStage = (stage: string): void => {
    const stageNodes = nodesByStage.get(stage) ?? [];
    const free = !stageHasRoutes.has(stage);
    const startId = roomByStage.get(stage)?.stage_start_node_id;
    if (startId && properNodeId(startId)) {
      markReachable(startId);
    }
    for (const node of stageNodes) {
      if (free || node.node_type === 'stage_start') {
        markReachable(node.node_id);
      }
    }
  };

  for (const stage of accessibleStages) {
    seedStage(stage);
  }

  // The previous implementation re-seeded every accessible stage and re-walked
  // the whole reachable set from scratch on every "did anything change?" pass
  // until nothing changed — each pass redoing work already done in earlier
  // passes. This walks the frontier exactly once: when a node is dequeued we
  // fan out through its route adjacency *and* any door partner in the same
  // step, and if that partner opens up a stage we haven't seeded yet, we seed
  // it right there (which itself just enqueues more nodes onto this same
  // queue) instead of kicking off another full pass.
  while (cursor < queue.length) {
    const current = queue[cursor];
    cursor += 1;

    for (const next of adjacency.get(current) ?? []) {
      markReachable(next);
    }

    for (const partner of doorPartners.get(current) ?? []) {
      markReachable(partner);
      const partnerStage = nodeById.get(partner)?.stage;
      if (partnerStage && !accessibleStages.has(partnerStage)) {
        accessibleStages.add(partnerStage);
        seedStage(partnerStage);
      }
    }
  }

  return reachable;
}

// Reachability/exclusion rules for a single moon, shared by the global
// validation pass and per-map verification so both report identically. Every
// non-excluded moon must be reachable from the overworld through proper
// connections; Excluded is the only allowed way to mark a moon impossible, and a
// grand (triple) moon may never be excluded (the placement pool pairs grand
// items 1:1 with grand locations).
function moonReachabilityIssues(
  moon: MoonAccess,
  reachable: Set<string>,
  nodeIdSet: Set<string>,
  nodeById: Map<string, LogicNode>
): ValidationIssue[] {
  const at = (field: string, message: string): ValidationIssue => ({
    severity: 'error',
    table: 'moonAccess',
    rowId: moon.moon_id,
    field,
    message
  });

  if (isExcludedSource(moon)) {
    if (isGrandMoon(moon)) {
      return [at('status', 'Grand (triple) moons are exact-count and cannot be excluded; connect it to a reachable node.')];
    }
    return [];
  }

  if (!moon.from_node_id) {
    return [at('from_node_id', 'Moon is not connected to any node. Connect it to a reachable node, or mark it Excluded.')];
  }

  if (!nodeIdSet.has(moon.from_node_id)) {
    return [at('from_node_id', `Moon points at missing node "${moon.from_node_id}".`)];
  }

  const source = nodeById.get(moon.from_node_id);
  if (source && (isExcludedSource(source) || isRawStageDataTransition(source))) {
    return [at('from_node_id', 'Moon is connected through an excluded or raw stage-data node. Connect it to a proper logic node.')];
  }

  if (!reachable.has(moon.from_node_id)) {
    return [
      at(
        'from_node_id',
        'Moon is not reachable from the kingdom overworld through proper connections. Wire the entrance/route that leads here, or mark it Excluded.'
      )
    ];
  }

  return [];
}

function addKingdomReachabilityIssues(
  issues: ValidationIssue[],
  workspace: LogicWorkspace,
  nodeIdSet: Set<string>
): void {
  const reachable = computeKingdomReachableNodes(workspace);
  const nodeById = new Map(workspace.logicNodes.map((node) => [node.node_id, node]));
  for (const moon of workspace.moonAccess) {
    issues.push(...moonReachabilityIssues(moon, reachable, nodeIdSet, nodeById));
  }
}

export function issueCounts(issues: ValidationIssue[]): IssueCountSummary {
  return {
    error: issues.filter((issue) => issue.severity === 'error').length,
    warning: issues.filter((issue) => issue.severity === 'warning').length,
    info: issues.filter((issue) => issue.severity === 'info').length
  };
}

export function verifyStageMap(
  workspace: LogicWorkspace,
  stage: string,
  options: StageVerificationOptions = {}
): ValidationIssue[] {
  const issues: ValidationIssue[] = [];
  const tokenSet = collectTokenSet(workspace.logicTokens);
  const nodeSet = collectNodeSet(workspace.logicNodes);
  const nodeById = new Map(workspace.logicNodes.map((node) => [node.node_id, node]));
  const room = workspace.rooms.find((candidate) => candidate.stage === stage);
  const stageNodes = workspace.logicNodes.filter(
    (node) =>
      node.stage === stage &&
      !isExcludedSource(node) &&
      shouldShowLogicNode(workspace, node) &&
      (options.includeRawAnchors || !isRawStageDataTransition(node))
  );
  const stageNodeIds = new Set(stageNodes.map((node) => node.node_id));
  const hiddenStageNodeIds = new Set(
    workspace.logicNodes
      .filter((node) => node.stage === stage && !stageNodeIds.has(node.node_id))
      .map((node) => node.node_id)
  );
  const stageRoutes = workspace.routeEdges.filter(
    (edge) =>
      !isExcludedSource(edge) &&
      !hiddenStageNodeIds.has(edge.from_node_id) &&
      !hiddenStageNodeIds.has(edge.to_node_id) &&
      (stageNodeIds.has(edge.from_node_id) || stageNodeIds.has(edge.to_node_id))
  );
  const localRoutes = stageRoutes.filter(
    (edge) => stageNodeIds.has(edge.from_node_id) && stageNodeIds.has(edge.to_node_id)
  );
  const incomingTransitions = stageRoutes.filter(
    (edge) => !stageNodeIds.has(edge.from_node_id) && stageNodeIds.has(edge.to_node_id)
  );
  const outgoingTransitions = stageRoutes.filter(
    (edge) => stageNodeIds.has(edge.from_node_id) && !stageNodeIds.has(edge.to_node_id)
  );

  if (stageNodes.length === 0) {
    issues.push(stageIssue('error', stage, 'nodes', 'This map has no active logic nodes.'));
    return issues;
  }

  for (const edge of stageRoutes) {
    addRequirementIssues(
      issues, edge.edge_id, 'routeEdges', 'requirement_expr', edge.requirement_expr, tokenSet, nodeSet
    );
    if (!edge.requirement_expr.trim()) {
      issues.push({
        severity: 'error',
        table: 'routeEdges',
        rowId: edge.edge_id,
        field: 'requirement_expr',
        message: 'Route requirement must be filled before this map can be verified.'
      });
    }
  }

  const initialSources = collectInitialSources(room?.stage_start_node_id, stageNodes, incomingTransitions);
  if (initialSources.size === 0) {
    issues.push(stageIssue('error', stage, 'sources', 'This map has no active start or arrival nodes.'));
  }

  const adjacency = buildUsableAdjacency(stageNodeIds, localRoutes);
  const reachable = findReachable(initialSources, adjacency);

  for (const node of stageNodes) {
    if (!reachable.has(node.node_id)) {
      const isEntrance = node.node_type === 'home_entrance' || node.node_type === 'substage_entrance';
      const hasConnections = stageRoutes.some((edge) => edge.from_node_id === node.node_id || edge.to_node_id === node.node_id);
      issues.push({
        severity: isTransitionExit(node, outgoingTransitions) || (isEntrance && !hasConnections) ? 'error' : 'warning',
        table: 'graph',
        rowId: node.node_id,
        field: 'reachability',
        message: 'Node is not reachable from any start or arrival point in this map.'
      });
    }
  }

  for (const exitEdge of outgoingTransitions) {
    if (!reachable.has(exitEdge.from_node_id)) {
      issues.push({
        severity: 'error',
        table: 'graph',
        rowId: exitEdge.from_node_id,
        field: 'exit_reachability',
        message: 'Transition exit is not reachable from any start or arrival point.'
      });
    }
  }

  // Moon reachability is judged against the whole kingdom (overworld -> entrances
  // -> sub-areas), not just within this map, so the badge and Map Verification
  // panel match the global validation pass. Same shared rule set as
  // validateWorkspace.
  const kingdomReachable = options.kingdomReachable ?? computeKingdomReachableNodes(workspace);
  const allNodeIds = new Set(workspace.logicNodes.map((node) => node.node_id));
  for (const moon of workspace.moonAccess.filter((candidate) => candidate.stage === stage)) {
    issues.push(...moonReachabilityIssues(moon, kingdomReachable, allNodeIds, nodeById));

    if (isExcludedSource(moon)) {
      continue;
    }

    addRequirementIssues(
      issues,
      moon.moon_id,
      'moonAccess',
      'requirement_expr',
      moon.requirement_expr,
      tokenSet,
      nodeSet
    );
    addRequirementIssues(
      issues,
      moon.moon_id,
      'moonAccess',
      'state_requirement_expr',
      moon.state_requirement_expr,
      tokenSet,
      nodeSet
    );

    addScenarioMoveIssue(issues, moon.moon_id, moon.scenario_move_to);
  }

  return issues;
}

function addScenarioMoveIssue(issues: ValidationIssue[], rowId: string, value: string): void {
  const scenarioNo = value.trim();
  if (!scenarioNo) {
    return;
  }

  if (!/^\d+$/.test(scenarioNo)) {
    issues.push({
      severity: 'error',
      table: 'moonAccess',
      rowId,
      field: 'scenario_move_to',
      message: 'Scenario after collection must be a number.'
    });
  }
}

function addRequirementIssues(
  issues: ValidationIssue[],
  rowId: string,
  table: 'routeEdges' | 'moonAccess',
  field: string,
  expression: string,
  tokenSet: Set<string>,
  nodeSet?: Set<string>
): void {
  // nodeSet, when given, turns a stale @<node_id> into an error here rather than
  // letting the expression quietly degrade to a raw (ignored) requirement.
  const model = parseRequirementExpression(expression, tokenSet, nodeSet);
  for (const error of model.errors) {
    issues.push({
      severity: 'error',
      table,
      rowId,
      field,
      message: error
    });
  }
}

function collectInitialSources(
  stageStartNodeId: string | undefined,
  stageNodes: LogicNode[],
  incomingTransitions: RouteEdge[]
): Set<string> {
  const activeNodeIds = new Set(stageNodes.map((node) => node.node_id));
  const sources = new Set<string>();
  if (stageStartNodeId && activeNodeIds.has(stageStartNodeId)) {
    sources.add(stageStartNodeId);
  }

  for (const edge of incomingTransitions) {
    if (isUsableRoute(edge)) {
      sources.add(edge.to_node_id);
    }
  }

  for (const node of stageNodes) {
    if (isArrivalNode(node)) {
      sources.add(node.node_id);
    }
  }

  return sources;
}

function buildUsableAdjacency(stageNodeIds: Set<string>, routes: RouteEdge[]): Map<string, string[]> {
  const adjacency = new Map<string, string[]>();
  for (const nodeId of stageNodeIds) {
    adjacency.set(nodeId, []);
  }

  const routeIndex = buildRouteDirectionIndex(routes);
  for (const edge of routes) {
    if (!isUsableRoute(edge)) {
      continue;
    }
    if (!stageNodeIds.has(edge.from_node_id) || !stageNodeIds.has(edge.to_node_id)) {
      continue;
    }
    addAdjacentNode(adjacency, edge.from_node_id, edge.to_node_id);
    if (!hasExplicitReverseRoute(edge, routeIndex)) {
      addAdjacentNode(adjacency, edge.to_node_id, edge.from_node_id);
    }
  }

  return adjacency;
}

function addAdjacentNode(adjacency: Map<string, string[]>, fromNodeId: string, toNodeId: string): void {
  const nodes = adjacency.get(fromNodeId) ?? [];
  if (!nodes.includes(toNodeId)) {
    adjacency.set(fromNodeId, [...nodes, toNodeId]);
  }
}

// Index of (from -> to) direction pairs to edge_ids, built once per call site
// so hasExplicitReverseRoute is an O(1) map lookup instead of an O(edges)
// linear scan repeated for every edge (which made both callers below O(edges^2)
// on the full workspace route list — the dominant cost of kingdom-reachability
// validation on any workspace with a few thousand routes).
function buildRouteDirectionIndex(routes: RouteEdge[]): Map<string, string[]> {
  const index = new Map<string, string[]>();
  for (const route of routes) {
    const key = `${route.from_node_id}\u0000${route.to_node_id}`;
    const bucket = index.get(key);
    if (bucket) {
      bucket.push(route.edge_id);
    } else {
      index.set(key, [route.edge_id]);
    }
  }
  return index;
}

function hasExplicitReverseRoute(edge: RouteEdge, routeIndex: Map<string, string[]>): boolean {
  const bucket = routeIndex.get(`${edge.to_node_id}\u0000${edge.from_node_id}`);
  return bucket ? bucket.some((edgeId) => edgeId !== edge.edge_id) : false;
}

function findReachable(sources: Set<string>, adjacency: Map<string, string[]>): Set<string> {
  const reachable = new Set<string>();
  const queue = [...sources].filter((source) => adjacency.has(source));
  for (const source of queue) {
    reachable.add(source);
  }

  let cursor = 0;
  while (cursor < queue.length) {
    const current = queue[cursor];
    cursor += 1;
    for (const next of adjacency.get(current) ?? []) {
      if (reachable.has(next)) {
        continue;
      }
      reachable.add(next);
      queue.push(next);
    }
  }

  return reachable;
}

function isUsableRoute(edge: RouteEdge): boolean {
  const expression = edge.requirement_expr.trim().toLowerCase();
  return !isExcludedSource(edge) && expression !== '' && expression !== 'impossible';
}

function isExcludedSource(row: Record<string, string>): boolean {
  return isExcludedEntranceNode(row.node_id) || row.status === 'excluded';
}

function isArrivalNode(node: LogicNode): boolean {
  if (node.node_type === 'stage_start') {
    return true;
  }
  if (node.node_type === 'stage_change') {
    const entrance = node.entrance_id.toLowerCase();
    return entrance.includes('come') || entrance.includes('go');
  }
  if (node.side === 'home_out' || node.side === 'sub_near' || node.side === 'sub_far') {
    return true;
  }
  return false;
}

function isTransitionExit(node: LogicNode, outgoingTransitions: RouteEdge[]): boolean {
  return outgoingTransitions.some((edge) => edge.from_node_id === node.node_id);
}

function stageIssue(
  severity: ValidationIssue['severity'],
  stage: string,
  field: string,
  message: string
): ValidationIssue {
  return {
    severity,
    table: 'graph',
    rowId: stage,
    field,
    message
  };
}

// Which editor tab an issue belongs to. The capture-gate checks only ever report
// against the two capture tables, so the table alone decides it -- everything
// else (nodes, routes, moons, graph-level reachability) is a Logic Graph issue.
// Route rows beyond the forward/reverse pair for a node pair. The canvas draws
// every row for a pair as one line, so without this they are invisible outside
// the inspector -- which is no help when you do not already know which
// connection to open.
function addDuplicateRouteConnections(issues: ValidationIssue[], workspace: LogicWorkspace): void {
  for (const connection of listRouteConnections(workspace)) {
    for (const extra of connection.extras) {
      if (!isDuplicateRouteRow(connection, extra)) {
        // Shares the drawn connection but not the stored endpoints -- the other
        // side of a merged door, which is real data, not a duplicate.
        continue;
      }
      issues.push({
        severity: 'warning',
        table: 'routeEdges',
        rowId: extra.edge_id,
        kingdom: extra.kingdom,
        // Distinct from the edge_id uniqueness check above, which is about two
        // rows sharing a *name* rather than sharing endpoints.
        field: 'duplicate_route',
        message:
          `Duplicate route row: repeats the same direction between the same two nodes.`
          + ' Open the connection to compare the rows and delete the one you do not want.'
      });
    }
  }
}

export function issueEditorMode(issue: ValidationIssue): EditorMode {
  return issue.table === 'captureRequirements'
    || issue.table === 'captureRequirementObjects'
    || issue.table === 'captureLocks'
    ? 'capture'
    : 'logic';
}

function addDuplicates(
  issues: ValidationIssue[],
  table: 'logicNodes' | 'routeEdges' | 'moonAccess',
  field: string,
  values: string[],
  // Lets a caller key on a composite value but still report the bare id.
  describe: (value: string) => string = (value) => value
): void {
  const seen = new Set<string>();
  const duplicates = new Set<string>();

  for (const value of values) {
    if (!value) {
      continue;
    }
    if (seen.has(value)) {
      duplicates.add(value);
    }
    seen.add(value);
  }

  for (const duplicate of duplicates) {
    issues.push({
      severity: 'error',
      table,
      rowId: describe(duplicate),
      field,
      message: `Duplicate ${field}: ${describe(duplicate)}`
    });
  }
}

function addDuplicateRuntimeKeyWarnings(issues: ValidationIssue[], runtimeKeys: string[]): void {
  const seen = new Set<string>();
  const duplicates = new Set<string>();

  for (const runtimeKey of runtimeKeys) {
    if (seen.has(runtimeKey)) {
      duplicates.add(runtimeKey);
    }
    seen.add(runtimeKey);
  }

  for (const runtimeKey of duplicates) {
    issues.push({
      severity: 'warning',
      table: 'moonAccess',
      rowId: runtimeKey,
      field: 'runtime_shine_key',
      message: 'Runtime shine key is duplicated in the source data; keep moon_id unique for logic.'
    });
  }
}
