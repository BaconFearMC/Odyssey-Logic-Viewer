// The Capture Graph: what the enemy randomizer is allowed to do to each Logic
// Graph connection and moon.
//
// The Logic Graph stays the vanilla truth. For every capture it names on a
// target, a 'logic' capture requirement records which objects in the map
// actually provide that capture. 'alternative' requirements add new OR options
// to a target: a capture that works there once the randomizer puts it on the
// listed objects. Locks name actors a target needs left exactly as placed.
//
// logic/enemy_swap.py and EnemySwapRando.cpp consume the exported tables; the
// rules below (which captures need review, when a map's capture is opened up,
// which targets accept alternatives) mirror theirs.

import { embeddedZoneByStage, type EmbeddedZoneRow } from '../data/embeddedZones';
import {
  captureIsStageLocked,
  captureTokenForPlacement,
  categoryForPlacement,
  enemyRuleByPlacement,
  enemySwapPlacements,
  placementIsSwapEligible,
  placementIsTwoD,
  placementRuntimeSourceSafe,
  safeCaptureTokens,
  swappableCaptureTokens
} from '../data/enemySwapData';
import { scenariosForOption } from './optionScenarios';
import { isNodeRequirementAtom, parseRequirementExpression } from './requirements';
import { normalizeRouteDifficulty, routeDifficultyForOption, ROUTE_DIFFICULTY_LEVELS } from './routeDifficulty';
import type {
  CaptureLock,
  CaptureMatchMode,
  CaptureRequirement,
  CaptureRequirementObject,
  CaptureTone,
  EnemySwapPlacement,
  GraphChip,
  GraphDecoration,
  LegacyCaptureGate,
  LegacyCaptureGateObject,
  LogicNode,
  LogicToken,
  LogicWorkspace,
  MoonAccess,
  RequirementModel,
  RouteEdge
} from './types';

export const CAPTURE_REQUIREMENT_HEADERS = [
  'requirement_id', 'kind', 'kingdom', 'logic_stage', 'target_id', 'capture_token',
  'extra_requirement_expr', 'difficulty', 'option_scenarios', 'match_mode',
  'minimum_count', 'notes'
];
export const CAPTURE_REQUIREMENT_OBJECT_HEADERS = ['requirement_id', 'placement_stage', 'object_id'];
export const CAPTURE_LOCK_HEADERS = [
  'kingdom', 'logic_stage', 'target_id', 'placement_stage', 'object_id', 'notes'
];

export const CAPTURE_MATCH_MODES: CaptureMatchMode[] = ['all', 'any', 'at_least', 'at_most', 'none'];

// EnemySwapRando.cpp walks a target's logic options and alternatives in fixed
// 32-entry scratch arrays.
export const MAX_CAPTURE_TARGET_OPTIONS = 32;

const DIFFICULTY_ORDER = ROUTE_DIFFICULTY_LEVELS.map((level) => level.value);

export type CaptureTargetKind = 'route' | 'moon_local' | 'moon_state';

export interface CaptureTarget {
  kind: CaptureTargetKind;
  targetId: string;
  kingdom: string;
  logicStage: string;
  requirementExpr: string;
  difficulty: string;
  optionScenarios: string;
  edge?: RouteEdge;
  moon?: MoonAccess;
}

export type LogicCaptureState = 'unreviewed' | 'objects' | 'none' | 'fixed';

export interface LogicCaptureSlot {
  token: string;
  state: LogicCaptureState;
  // The Logic Graph options on the target that name this capture.
  optionIndices: number[];
  requirement?: CaptureRequirement;
}

export interface CaptureIndex {
  logicByKey: Map<string, CaptureRequirement>;
  alternativesByTarget: Map<string, CaptureRequirement[]>;
  locksByTarget: Map<string, CaptureLock[]>;
  objectsByRequirement: Map<string, CaptureRequirementObject[]>;
  lockedPlacements: Map<string, CaptureLock[]>;
}

export function captureTargetKey(logicStage: string, targetId: string): string {
  return `${logicStage}\0${targetId}`;
}

function logicKey(logicStage: string, targetId: string, token: string): string {
  return `${logicStage}\0${targetId}\0${token}`;
}

export function placementKey(stage: string, objectId: string): string {
  return `${stage}::${objectId}`;
}

export function buildCaptureIndex(workspace: LogicWorkspace): CaptureIndex {
  const index: CaptureIndex = {
    logicByKey: new Map(),
    alternativesByTarget: new Map(),
    locksByTarget: new Map(),
    objectsByRequirement: new Map(),
    lockedPlacements: new Map()
  };
  for (const row of workspace.captureRequirements) {
    if (row.kind === 'logic') {
      const key = logicKey(row.logic_stage, row.target_id, row.capture_token);
      if (!index.logicByKey.has(key)) {
        index.logicByKey.set(key, row);
      }
      continue;
    }
    const key = captureTargetKey(row.logic_stage, row.target_id);
    const rows = index.alternativesByTarget.get(key) ?? [];
    rows.push(row);
    index.alternativesByTarget.set(key, rows);
  }
  for (const rows of index.alternativesByTarget.values()) {
    rows.sort((left, right) => left.requirement_id.localeCompare(right.requirement_id));
  }
  for (const row of workspace.captureRequirementObjects) {
    const rows = index.objectsByRequirement.get(row.requirement_id) ?? [];
    rows.push(row);
    index.objectsByRequirement.set(row.requirement_id, rows);
  }
  for (const lock of workspace.captureLocks) {
    const key = captureTargetKey(lock.logic_stage, lock.target_id);
    const rows = index.locksByTarget.get(key) ?? [];
    rows.push(lock);
    index.locksByTarget.set(key, rows);
    const placement = placementKey(lock.placement_stage, lock.object_id);
    const locks = index.lockedPlacements.get(placement) ?? [];
    locks.push(lock);
    index.lockedPlacements.set(placement, locks);
  }
  return index;
}

// ---------------------------------------------------------------------------
// Targets
// ---------------------------------------------------------------------------

export function routeEdgeLogicStage(
  edge: RouteEdge,
  nodeById: ReadonlyMap<string, LogicNode>
): string {
  return nodeById.get(edge.from_node_id)?.stage || edge.from_node_id.split('::', 1)[0] || '';
}

export function routeCaptureTarget(
  edge: RouteEdge,
  nodeById: ReadonlyMap<string, LogicNode>
): CaptureTarget {
  return {
    kind: 'route',
    targetId: edge.edge_id,
    kingdom: edge.kingdom,
    logicStage: routeEdgeLogicStage(edge, nodeById),
    requirementExpr: edge.requirement_expr,
    difficulty: edge.difficulty,
    optionScenarios: edge.option_scenarios,
    edge
  };
}

export function moonCaptureTarget(moon: MoonAccess, kind: 'local' | 'state'): CaptureTarget | undefined {
  if (!moon.uid?.trim()) {
    return undefined;
  }
  return {
    kind: kind === 'local' ? 'moon_local' : 'moon_state',
    targetId: `moon_${kind}_${moon.uid.trim()}`,
    kingdom: moon.kingdom,
    logicStage: moon.stage,
    requirementExpr: kind === 'local' ? moon.requirement_expr : moon.state_requirement_expr,
    difficulty: kind === 'local' ? moon.difficulty : '',
    optionScenarios: kind === 'local' ? moon.option_scenarios : '',
    moon
  };
}

export function captureTokenSet(tokens: LogicToken[]): Set<string> {
  return new Set(tokens.filter((token) => token.token_type === 'capture').map((token) => token.token));
}

// What an alternative may name: any capture, plus the rideables (Jaxi, Bike,
// Rocket Flower) whose logic tokens are lockable movement abilities. Objects
// become the rideable; the player still needs the ability to use it. Mirrors
// rideable_tokens in logic/enemy_swap.py.
export function alternativeTokenSet(tokens: LogicToken[]): Set<string> {
  const safe = new Set(safeCaptureTokens.map((entry) => entry.token));
  return new Set(tokens
    .filter((token) => token.token_type === 'capture' || safe.has(token.token))
    .map((token) => token.token));
}

export function targetRequirementModel(workspace: LogicWorkspace, target: CaptureTarget): RequirementModel {
  return parseRequirementExpression(
    target.requirementExpr || '',
    workspace.logicTokens.map((token) => token.token)
  );
}

// Every capture target in the workspace, in table order: routes first, then
// each moon's state and local requirement.
export function listCaptureTargets(
  workspace: LogicWorkspace,
  nodeById: ReadonlyMap<string, LogicNode>
): CaptureTarget[] {
  const targets: CaptureTarget[] = workspace.routeEdges.map((edge) => routeCaptureTarget(edge, nodeById));
  for (const moon of workspace.moonAccess) {
    const state = moonCaptureTarget(moon, 'state');
    if (state) {
      targets.push(state);
    }
    const local = moonCaptureTarget(moon, 'local');
    if (local) {
      targets.push(local);
    }
  }
  return targets;
}

export function findCaptureTarget(
  workspace: LogicWorkspace,
  nodeById: ReadonlyMap<string, LogicNode>,
  kingdom: string,
  logicStage: string,
  targetId: string
): CaptureTarget | undefined {
  const moonMatch = /^moon_(local|state)_(.+)$/.exec(targetId);
  if (moonMatch) {
    const moon = workspace.moonAccess.find((row) => row.uid.trim() === moonMatch[2]);
    return moon ? moonCaptureTarget(moon, moonMatch[1] as 'local' | 'state') : undefined;
  }
  const edge = workspace.routeEdges.find((row) =>
    row.edge_id === targetId
    && (row.kingdom === kingdom || !kingdom)
    && routeEdgeLogicStage(row, nodeById) === logicStage
  ) ?? workspace.routeEdges.find((row) => row.edge_id === targetId && row.kingdom === kingdom);
  return edge ? routeCaptureTarget(edge, nodeById) : undefined;
}

export function captureTargetLabel(
  target: CaptureTarget,
  nodeById: ReadonlyMap<string, LogicNode>
): string {
  if (target.moon) {
    const name = target.moon.moon_name || target.moon.moon_id;
    return target.kind === 'moon_state' ? `${name} (moon state)` : name;
  }
  const edge = target.edge!;
  const from = nodeById.get(edge.from_node_id)?.display_name || edge.from_node_id;
  const to = nodeById.get(edge.to_node_id)?.display_name || edge.to_node_id;
  return `${from} → ${to}`;
}

// ---------------------------------------------------------------------------
// Captures on a target
// ---------------------------------------------------------------------------

// Whether the enemy randomizer can take this capture away in this map. Tokens
// no swap-out entity produces (Mini Rocket, Car, bosses...) and stage-locked
// captures always keep their vanilla meaning and need no review.
export function captureIsRandomizable(logicStage: string, token: string): boolean {
  return swappableCaptureTokens.has(token) && !captureIsStageLocked(logicStage, token);
}

export function logicCaptureSlots(
  workspace: LogicWorkspace,
  target: CaptureTarget,
  index: CaptureIndex,
  model: RequirementModel = targetRequirementModel(workspace, target),
  captureTokens: Set<string> = captureTokenSet(workspace.logicTokens)
): LogicCaptureSlot[] {
  if (model.mode !== 'custom') {
    return [];
  }
  const slots = new Map<string, LogicCaptureSlot>();
  model.alternatives.forEach((alternative, optionIndex) => {
    for (const token of alternative) {
      if (!captureTokens.has(token)) {
        continue;
      }
      let slot = slots.get(token);
      if (!slot) {
        const requirement = index.logicByKey.get(logicKey(target.logicStage, target.targetId, token));
        slot = {
          token,
          state: !captureIsRandomizable(target.logicStage, token)
            ? 'fixed'
            : !requirement
              ? 'unreviewed'
              : requirement.match_mode === 'none'
                ? 'none'
                : 'objects',
          optionIndices: [],
          requirement
        };
        slots.set(token, slot);
      }
      slot.optionIndices.push(optionIndex);
    }
  });
  return [...slots.values()];
}

export function targetAlternatives(index: CaptureIndex, target: CaptureTarget): CaptureRequirement[] {
  return index.alternativesByTarget.get(captureTargetKey(target.logicStage, target.targetId)) ?? [];
}

export function targetLocks(index: CaptureIndex, target: CaptureTarget): CaptureLock[] {
  return index.locksByTarget.get(captureTargetKey(target.logicStage, target.targetId)) ?? [];
}

export function requirementObjects(index: CaptureIndex, requirementId: string): CaptureRequirementObject[] {
  return index.objectsByRequirement.get(requirementId) ?? [];
}

// Why a target cannot take alternative captures, or '' when it can. Only a
// target whose Logic Graph requirement is a real set of options can gain one:
// Blocked edges feed the entrance/exit analyses as structural facts, and a Todo
// or Free requirement has nothing an alternative could stand beside.
export function alternativesBlockedReason(target: CaptureTarget, model: RequirementModel): string {
  if (target.kind === 'moon_state') {
    return 'Moon state requirements only take the objects that work for their captures.';
  }
  switch (model.mode) {
    case 'custom':
      return '';
    case 'impossible':
      return 'This direction is Blocked in the Logic Graph. Alternative captures cannot open a blocked route yet.';
    case 'free':
      return 'This direction is Free in the Logic Graph, so an alternative capture would never be needed.';
    case 'unset':
      return 'This direction is still Todo in the Logic Graph. Author its movement requirement first.';
    default:
      return 'This requirement does not parse in the Logic Graph. Fix it there first.';
  }
}

// ---------------------------------------------------------------------------
// Review progress ("vanilla until reviewed")
// ---------------------------------------------------------------------------

export interface StageTokenProgress {
  logicStage: string;
  token: string;
  reviewed: number;
  total: number;
  unreviewedTargets: CaptureTarget[];
}

// For each randomizable (map, capture) pair, how many of the Logic Graph
// targets naming it have been reviewed. A pair only opens up to randomization
// once every one of them has, mirroring load_swap_config's gated_stage_tokens.
export function captureReviewProgress(
  workspace: LogicWorkspace,
  targets: CaptureTarget[],
  index: CaptureIndex
): Map<string, StageTokenProgress> {
  const captureTokens = captureTokenSet(workspace.logicTokens);
  const tokenNames = workspace.logicTokens.map((token) => token.token);
  const progress = new Map<string, StageTokenProgress>();
  for (const target of targets) {
    const model = parseRequirementExpression(target.requirementExpr || '', tokenNames);
    for (const slot of logicCaptureSlots(workspace, target, index, model, captureTokens)) {
      if (slot.state === 'fixed') {
        continue;
      }
      const key = `${target.logicStage}\0${slot.token}`;
      let entry = progress.get(key);
      if (!entry) {
        entry = { logicStage: target.logicStage, token: slot.token, reviewed: 0, total: 0, unreviewedTargets: [] };
        progress.set(key, entry);
      }
      entry.total += 1;
      if (slot.state === 'unreviewed') {
        entry.unreviewedTargets.push(target);
      } else {
        entry.reviewed += 1;
      }
    }
  }
  return progress;
}

export function stageTokenProgressKey(logicStage: string, token: string): string {
  return `${logicStage}\0${token}`;
}

// ---------------------------------------------------------------------------
// Status and canvas decoration
// ---------------------------------------------------------------------------

const TONE_RANK: Record<CaptureTone, number> = { empty: 0, extra: 1, ready: 2, todo: 3, error: 4 };

export function worstTone(left: CaptureTone, right: CaptureTone): CaptureTone {
  return TONE_RANK[right] > TONE_RANK[left] ? right : left;
}

export interface TargetStatus {
  tone: CaptureTone;
  slots: LogicCaptureSlot[];
  alternatives: CaptureRequirement[];
  locks: CaptureLock[];
}

export function captureTargetStatus(
  workspace: LogicWorkspace,
  target: CaptureTarget,
  index: CaptureIndex,
  hasError: boolean
): TargetStatus {
  const slots = logicCaptureSlots(workspace, target, index);
  const alternatives = targetAlternatives(index, target);
  const locks = targetLocks(index, target);
  let tone: CaptureTone = 'empty';
  const randomizable = slots.filter((slot) => slot.state !== 'fixed');
  if (randomizable.length > 0) {
    tone = randomizable.some((slot) => slot.state === 'unreviewed') ? 'todo' : 'ready';
  } else if (alternatives.length > 0 || locks.length > 0) {
    tone = 'extra';
  }
  if (alternatives.some((row) => requirementObjects(index, row.requirement_id).length === 0)) {
    tone = worstTone(tone, 'todo');
  }
  if (hasError) {
    tone = 'error';
  }
  return { tone, slots, alternatives, locks };
}

export function tokenDisplayName(tokens: LogicToken[], token: string): string {
  return tokens.find((row) => row.token === token)?.display_name || token;
}

export function decorationForStatuses(
  statuses: TargetStatus[],
  tokens: LogicToken[]
): GraphDecoration {
  let tone: CaptureTone = 'empty';
  const chipByText = new Map<string, GraphChip>();
  let alternativeCount = 0;
  let lockCount = 0;
  const titleLines: string[] = [];
  for (const status of statuses) {
    tone = worstTone(tone, status.tone);
    for (const slot of status.slots) {
      const name = tokenDisplayName(tokens, slot.token);
      const text = slot.state === 'objects'
        ? `${name} ✓`
        : slot.state === 'none'
          ? `${name} ✕`
          : slot.state === 'unreviewed'
            ? `${name} ?`
            : name;
      const chipTone: GraphChip['tone'] = slot.state === 'fixed'
        ? 'fixed'
        : slot.state === 'unreviewed'
          ? 'todo'
          : 'ready';
      const existing = chipByText.get(name);
      // Two directions can disagree; the chip shows the one that still needs work.
      if (!existing || (existing.tone !== 'todo' && chipTone === 'todo')) {
        chipByText.set(name, { text, tone: chipTone });
      }
      titleLines.push(`${name}: ${captureStateLabel(slot.state)}`);
    }
    alternativeCount += status.alternatives.length;
    lockCount += status.locks.length;
    for (const alternative of status.alternatives) {
      titleLines.push(`+ ${tokenDisplayName(tokens, alternative.capture_token)} (alternative)`);
    }
  }
  const chips = [...chipByText.values()];
  if (alternativeCount > 0) {
    chips.push({ text: `+${alternativeCount}`, tone: 'extra' });
  }
  if (lockCount > 0) {
    chips.push({ text: `🔒${lockCount}`, tone: 'lock' });
    titleLines.push(`${lockCount} locked actor${lockCount === 1 ? '' : 's'}`);
  }
  return { tone, chips, title: [...new Set(titleLines)].join('\n') };
}

export function captureStateLabel(state: LogicCaptureState): string {
  switch (state) {
    case 'objects':
      return 'specific objects';
    case 'none':
      return 'no object works';
    case 'unreviewed':
      return 'not reviewed';
    default:
      return 'never randomized';
  }
}

// ---------------------------------------------------------------------------
// Ids and mutations
// ---------------------------------------------------------------------------

function sanitizeIdPart(value: string): string {
  return value.replace(/[^A-Za-z0-9_]+/g, '_');
}

export function logicRequirementId(logicStage: string, targetId: string, token: string): string {
  return `cr_${sanitizeIdPart(logicStage)}_${sanitizeIdPart(targetId)}_${sanitizeIdPart(token)}`;
}

export function nextAlternativeId(
  existingIds: Set<string>,
  logicStage: string,
  targetId: string,
  token: string
): string {
  const base = `ca_${sanitizeIdPart(logicStage)}_${sanitizeIdPart(targetId)}_${sanitizeIdPart(token)}`;
  let counter = 1;
  while (existingIds.has(`${base}_${counter}`)) {
    counter += 1;
  }
  return `${base}_${counter}`;
}

export interface PlacementRef {
  placement_stage: string;
  object_id: string;
}

function replaceObjects(workspace: LogicWorkspace, requirementId: string, objects: PlacementRef[]): void {
  const seen = new Set<string>();
  workspace.captureRequirementObjects = [
    ...workspace.captureRequirementObjects.filter((row) => row.requirement_id !== requirementId),
    ...objects
      .filter((object) => {
        const key = placementKey(object.placement_stage, object.object_id);
        if (seen.has(key)) {
          return false;
        }
        seen.add(key);
        return true;
      })
      .map((object) => ({
        requirement_id: requirementId,
        placement_stage: object.placement_stage,
        object_id: object.object_id
      }))
  ];
}

export interface CaptureRule {
  match_mode: CaptureMatchMode;
  minimum_count: string;
  notes: string;
}

export function saveLogicCapture(
  workspace: LogicWorkspace,
  target: CaptureTarget,
  token: string,
  rule: CaptureRule,
  objects: PlacementRef[]
): CaptureRequirement {
  const requirementId = logicRequirementId(target.logicStage, target.targetId, token);
  const row: CaptureRequirement = {
    requirement_id: requirementId,
    kind: 'logic',
    kingdom: target.kingdom,
    logic_stage: target.logicStage,
    target_id: target.targetId,
    capture_token: token,
    extra_requirement_expr: '',
    difficulty: '',
    option_scenarios: '',
    match_mode: rule.match_mode,
    minimum_count: usesCount(rule.match_mode) ? rule.minimum_count : '',
    notes: rule.notes
  };
  const existing = workspace.captureRequirements.findIndex((candidate) =>
    candidate.kind === 'logic'
    && candidate.logic_stage === target.logicStage
    && candidate.target_id === target.targetId
    && candidate.capture_token === token
  );
  if (existing >= 0) {
    row.requirement_id = workspace.captureRequirements[existing].requirement_id;
    workspace.captureRequirements[existing] = row;
  } else {
    workspace.captureRequirements.push(row);
  }
  replaceObjects(workspace, row.requirement_id, rule.match_mode === 'none' ? [] : objects);
  return row;
}

export function saveAlternativeCapture(
  workspace: LogicWorkspace,
  row: CaptureRequirement,
  objects: PlacementRef[]
): CaptureRequirement {
  const saved: CaptureRequirement = {
    ...row,
    kind: 'alternative',
    minimum_count: usesCount(row.match_mode) ? row.minimum_count : ''
  };
  if (!saved.requirement_id) {
    saved.requirement_id = nextAlternativeId(
      new Set(workspace.captureRequirements.map((candidate) => candidate.requirement_id)),
      saved.logic_stage,
      saved.target_id,
      saved.capture_token
    );
  }
  const existing = workspace.captureRequirements.findIndex(
    (candidate) => candidate.requirement_id === saved.requirement_id
  );
  if (existing >= 0) {
    workspace.captureRequirements[existing] = saved;
  } else {
    workspace.captureRequirements.push(saved);
  }
  replaceObjects(workspace, saved.requirement_id, objects);
  return saved;
}

export function deleteCaptureRequirement(workspace: LogicWorkspace, requirementId: string): void {
  workspace.captureRequirements = workspace.captureRequirements.filter(
    (row) => row.requirement_id !== requirementId
  );
  workspace.captureRequirementObjects = workspace.captureRequirementObjects.filter(
    (row) => row.requirement_id !== requirementId
  );
}

export function setTargetLocks(
  workspace: LogicWorkspace,
  target: CaptureTarget,
  locks: Array<PlacementRef & { notes?: string }>
): void {
  const seen = new Set<string>();
  workspace.captureLocks = [
    ...workspace.captureLocks.filter((lock) =>
      !(lock.logic_stage === target.logicStage && lock.target_id === target.targetId)
    ),
    ...locks
      .filter((lock) => {
        const key = placementKey(lock.placement_stage, lock.object_id);
        if (seen.has(key)) {
          return false;
        }
        seen.add(key);
        return true;
      })
      .map((lock) => ({
        kingdom: target.kingdom,
        logic_stage: target.logicStage,
        target_id: target.targetId,
        placement_stage: lock.placement_stage,
        object_id: lock.object_id,
        notes: lock.notes ?? ''
      }))
  ];
}

// Drops every capture requirement and lock for route edges that no longer
// exist. Keys are routeEdgeKey (kingdom + edge_id): edge ids repeat across
// kingdoms, so a bare id would take other kingdoms' rows with it.
export function deleteCaptureDataForRouteKeys(workspace: LogicWorkspace, edgeKeys: Set<string>): void {
  const matches = (row: { kingdom: string; target_id: string }) =>
    !row.target_id.startsWith('moon_') && edgeKeys.has(`${row.kingdom}\0${row.target_id}`);
  const removedIds = new Set(
    workspace.captureRequirements.filter(matches).map((row) => row.requirement_id)
  );
  workspace.captureRequirements = workspace.captureRequirements.filter((row) => !removedIds.has(row.requirement_id));
  workspace.captureRequirementObjects = workspace.captureRequirementObjects.filter(
    (row) => !removedIds.has(row.requirement_id)
  );
  workspace.captureLocks = workspace.captureLocks.filter((row) => !matches(row));
}

export function usesCount(mode: string): boolean {
  return mode === 'at_least' || mode === 'at_most';
}

export function requiredObjectCount(mode: string, minimumCount: string, memberCount: number): number {
  if (mode === 'all') {
    return memberCount;
  }
  if (mode === 'any' || mode === 'at_most') {
    return 1;
  }
  if (mode === 'none') {
    return 0;
  }
  return Number.parseInt(minimumCount || '0', 10);
}

export function describeCountRule(
  mode: string,
  minimumCount: string,
  memberCount: number,
  captureName: string,
  verb = 'be'
): string {
  const objects = (count: number) => `${count} object${count === 1 ? '' : 's'}`;
  switch (mode) {
    case 'all':
      return `All ${objects(memberCount)} must ${verb} ${captureName}.`;
    case 'any':
      return `Any 1 of ${objects(memberCount)} must ${verb} ${captureName}.`;
    case 'at_least':
      return `At least ${minimumCount || '?'} of ${objects(memberCount)} must ${verb} ${captureName}.`;
    case 'at_most':
      return `1 to ${minimumCount || '?'} of ${objects(memberCount)} must ${verb} ${captureName}.`;
    case 'none':
      return `No object in this map works for ${captureName}.`;
    default:
      return `Unknown count rule "${mode}".`;
  }
}

export function difficultyRank(value: string): number {
  return DIFFICULTY_ORDER.indexOf(normalizeRouteDifficulty(value || 'casual'));
}

// ---------------------------------------------------------------------------
// Placements
// ---------------------------------------------------------------------------

const placementsByLogicStage = new Map<string, EnemySwapPlacement[]>();
const placementByKey = new Map<string, EnemySwapPlacement>();
for (const placement of enemySwapPlacements) {
  const rows = placementsByLogicStage.get(placement.logic_stage) ?? [];
  rows.push(placement);
  placementsByLogicStage.set(placement.logic_stage, rows);
  placementByKey.set(placementKey(placement.stage, placement.object_id), placement);
}

export function placementsInLogicStage(logicStage: string): EnemySwapPlacement[] {
  return placementsByLogicStage.get(logicStage) ?? [];
}

export function findPlacement(stage: string, objectId: string): EnemySwapPlacement | undefined {
  return placementByKey.get(placementKey(stage, objectId));
}

// ScenarioNo values (1-based) a placement is loaded in, or undefined for all.
export function placementScenarios(placement: EnemySwapPlacement): Set<number> | undefined {
  const values = (placement.scenarios || '')
    .split(';')
    .map((value) => Number.parseInt(value.trim(), 10))
    .filter(Number.isInteger);
  return values.length === 0 ? undefined : new Set(values.map((value) => value + 1));
}

export function placementActiveInScenario(placement: EnemySwapPlacement, scenario: number): boolean {
  const scenarios = placementScenarios(placement);
  return !scenarios || scenarios.has(scenario);
}

export function describeScenarioSet(scenarios: Set<number> | undefined): string {
  if (!scenarios) {
    return 'all';
  }
  const sorted = [...scenarios].sort((a, b) => a - b);
  if (sorted.length >= 15) {
    return 'all';
  }
  const ranges: string[] = [];
  let start = sorted[0];
  let previous = sorted[0];
  for (const value of [...sorted.slice(1), Number.NaN]) {
    if (value === previous + 1) {
      previous = value;
      continue;
    }
    ranges.push(start === previous ? `${start}` : `${start}–${previous}`);
    start = value;
    previous = value;
  }
  return ranges.join(', ');
}

function zoneMatrix(row: EmbeddedZoneRow): number[] {
  const values: number[] = [];
  for (let matrixRow = 0; matrixRow < 3; matrixRow += 1) {
    for (let column = 0; column < 4; column += 1) {
      const parsed = Number(row[`matrix_${matrixRow}${column}` as keyof EmbeddedZoneRow]);
      values.push(Number.isFinite(parsed) ? parsed : (column === matrixRow ? 1 : 0));
    }
  }
  return values;
}

export interface Point3 {
  x: number;
  y: number;
  z: number;
}

// Placement position in its logic stage's space. Objects inside an embedded
// zone are authored in the zone's local space, so they go through the zone's
// placement matrix, the same one the Logic Graph applies to zone nodes.
export function placementWorldPosition(placement: EnemySwapPlacement): Point3 | undefined {
  const x = Number(placement.x);
  const y = Number(placement.y);
  const z = Number(placement.z);
  if (!placement.x?.trim() || ![x, y, z].every(Number.isFinite)) {
    return undefined;
  }
  const zone = placement.stage !== placement.logic_stage ? embeddedZoneByStage.get(placement.stage) : undefined;
  if (!zone) {
    return { x, y, z };
  }
  const m = zoneMatrix(zone);
  return {
    x: m[0] * x + m[1] * y + m[2] * z + m[3],
    y: m[4] * x + m[5] * y + m[6] * z + m[7],
    z: m[8] * x + m[9] * y + m[10] * z + m[11]
  };
}

export interface TargetAnchor extends Point3 {
  label: string;
  kind: 'from' | 'to' | 'moon';
}

function nodePoint(node: LogicNode | undefined): Point3 | undefined {
  if (!node || !node.x?.trim() || !node.z?.trim()) {
    return undefined;
  }
  const point = { x: Number(node.x), y: Number(node.y || 0), z: Number(node.z) };
  return [point.x, point.y, point.z].every(Number.isFinite) ? point : undefined;
}

export function targetAnchors(target: CaptureTarget, nodeById: ReadonlyMap<string, LogicNode>): TargetAnchor[] {
  const anchors: TargetAnchor[] = [];
  if (target.edge) {
    const from = nodeById.get(target.edge.from_node_id);
    const to = nodeById.get(target.edge.to_node_id);
    const fromPoint = nodePoint(from);
    const toPoint = nodePoint(to);
    if (fromPoint) {
      anchors.push({ ...fromPoint, label: from?.display_name || target.edge.from_node_id, kind: 'from' });
    }
    if (toPoint) {
      anchors.push({ ...toPoint, label: to?.display_name || target.edge.to_node_id, kind: 'to' });
    }
  }
  if (target.moon) {
    const moon = target.moon;
    const point = { x: Number(moon.placement_x), y: Number(moon.placement_y || 0), z: Number(moon.placement_z) };
    if (moon.placement_x?.trim() && [point.x, point.y, point.z].every(Number.isFinite)) {
      anchors.push({ ...point, label: moon.moon_name || moon.moon_id, kind: 'moon' });
    }
    const from = nodeById.get(moon.from_node_id);
    const fromPoint = nodePoint(from);
    if (fromPoint) {
      anchors.push({ ...fromPoint, label: from?.display_name || moon.from_node_id, kind: 'from' });
    }
  }
  return anchors;
}

export function distanceToAnchors(point: Point3 | undefined, anchors: TargetAnchor[]): number | undefined {
  if (!point || anchors.length === 0) {
    return undefined;
  }
  return Math.min(...anchors.map((anchor) =>
    Math.hypot(anchor.x - point.x, anchor.y - point.y, anchor.z - point.z)
  ));
}

// Beyond this, an object is unlikely to be the one a connection relies on.
export const FAR_OBJECT_DISTANCE = 12000;

// ---------------------------------------------------------------------------
// Placement eligibility
// ---------------------------------------------------------------------------

const safeCaptureTokenSet = new Set(safeCaptureTokens.map((entry) => entry.token));

export function captureHasSafeProducer(token: string): boolean {
  return safeCaptureTokenSet.has(token);
}

export interface PlacementContext {
  lockedPlacements: Map<string, CaptureLock[]>;
  // (logic_stage, token) pairs the Logic Graph names but has not fully
  // reviewed: every placement of that capture there stays vanilla.
  pinnedStageTokens: Set<string>;
}

export function buildPlacementContext(
  index: CaptureIndex,
  progress: Map<string, StageTokenProgress>
): PlacementContext {
  const pinnedStageTokens = new Set<string>();
  for (const entry of progress.values()) {
    if (entry.reviewed < entry.total) {
      pinnedStageTokens.add(stageTokenProgressKey(entry.logicStage, entry.token));
    }
  }
  return { lockedPlacements: index.lockedPlacements, pinnedStageTokens };
}

export type PlacementAvailability =
  | { usable: true; vanilla: boolean; note?: string }
  // pending: only held back until the map's Logic Graph captures are reviewed,
  // so keeping it selected is fine.
  | { usable: false; reason: string; pending?: boolean };

// Whether this placement can end up being `captureToken`. A placement that
// already is that capture always can. Listing an object in a Capture Graph
// rule opts it in whatever its rule, catalog entry or category toggle says
// (enemy_swap forceable_members), so only a lock, an unfinished review, a
// spawn-refused NPC or a capture nothing can produce holds it back; anything
// unusual about the object becomes a warning note instead.
export function placementAvailabilityFor(
  placement: EnemySwapPlacement,
  captureToken: string,
  context: PlacementContext
): PlacementAvailability {
  const vanillaToken = captureTokenForPlacement(placement);
  if (vanillaToken === captureToken) {
    return { usable: true, vanilla: true };
  }
  const locks = context.lockedPlacements.get(placementKey(placement.stage, placement.object_id));
  if (locks && locks.length > 0) {
    return { usable: false, reason: `Locked by ${locks[0].target_id}; it always stays vanilla.` };
  }
  const category = categoryForPlacement(placement);
  if (!placementRuntimeSourceSafe(placement)) {
    return {
      usable: false,
      reason: 'An event-driven NPC is refused at spawn, so it can never be swapped.'
    };
  }
  if (vanillaToken && context.pinnedStageTokens.has(stageTokenProgressKey(placement.logic_stage, vanillaToken))) {
    return {
      usable: false,
      pending: true,
      reason: `${vanillaToken} in this map stays vanilla until every Logic Graph use of it is reviewed.`
    };
  }
  if (!captureHasSafeProducer(captureToken)) {
    return { usable: false, reason: `Nothing the randomizer places can be ${captureToken}.` };
  }
  const notes: string[] = [];
  if (!placementIsSwapEligible(placement)) {
    const rule = enemyRuleByPlacement.get(placementKey(placement.stage, placement.object_id));
    notes.push(rule?.policy === 'keep'
      ? `Normally never randomized${rule.notes ? ` (${rule.notes})` : ''}; listing it here opts it in.`
      : `Normally never randomized (${category === 'other' ? 'source-only' : category} actor); listing it here opts it in.`);
  } else if (category === 'prop' || category === 'npc') {
    notes.push(`${category === 'prop' ? 'A prop' : 'An NPC'}; listing it here swaps it even with that randomizer off.`);
  }
  if (placementIsTwoD(placement)) {
    notes.push('2D section: a 3D capture here may be unreachable or behave oddly.');
  }
  if (enabledFlag(placement.moon_related)) {
    notes.push('Carries or links a moon; swapping it may move or lose the moon.');
  }
  return notes.length > 0
    ? { usable: true, vanilla: false, note: notes.join(' ') }
    : { usable: true, vanilla: false };
}

function enabledFlag(value: string | undefined): boolean {
  return ['true', '1', 'yes'].includes((value ?? '').trim().toLowerCase());
}

export interface ScenarioCoverage {
  scenario: number;
  present: number;
  usable: number;
  needed: number;
  ok: boolean;
}

export function scenarioCoverage(
  members: EnemySwapPlacement[],
  mode: string,
  minimumCount: string,
  scenarios: number[],
  canUse: (placement: EnemySwapPlacement) => boolean
): ScenarioCoverage[] {
  return scenarios.map((scenario) => {
    const present = members.filter((member) => placementActiveInScenario(member, scenario));
    const usable = present.filter(canUse).length;
    const needed = requiredObjectCount(mode, minimumCount, members.length);
    const ok = mode === 'none'
      ? true
      : mode === 'all'
        ? members.length > 0 && present.length === members.length && usable === members.length
        : needed >= 1 && usable >= needed;
    return { scenario, present: present.length, usable, needed, ok };
  });
}

// ScenarioNo values a target's capture requirement has to hold in.
export function applicableScenarios(
  target: CaptureTarget,
  optionIndices: number[] | undefined,
  alternativeScenarios: string | undefined,
  availableScenarios: string[]
): number[] {
  const available = availableScenarios.map(Number).filter(Number.isInteger);
  let allowed = new Set<number>();
  if (alternativeScenarios !== undefined) {
    for (const value of scenariosForOption(alternativeScenarios, 0, availableScenarios)) {
      allowed.add(Number(value));
    }
  } else if (optionIndices && optionIndices.length > 0) {
    for (const optionIndex of optionIndices) {
      for (const value of scenariosForOption(target.optionScenarios, optionIndex, availableScenarios)) {
        allowed.add(Number(value));
      }
    }
  } else {
    allowed = new Set(available);
  }
  const shine = target.moon?.shine_info_available_scenarios
    ?.split(/[;,]/)
    .map((value) => Number.parseInt(value.trim(), 10))
    .filter(Number.isInteger);
  if (shine && shine.length > 0) {
    allowed = new Set([...allowed].filter((value) => shine.includes(value)));
  }
  return [...allowed].filter((value) => available.includes(value)).sort((a, b) => a - b);
}

// ---------------------------------------------------------------------------
// Migration from Capture Gates
// ---------------------------------------------------------------------------

interface MigrationSource {
  routeEdges: RouteEdge[];
  moonAccess: MoonAccess[];
  logicTokens: LogicToken[];
  captureGates?: LegacyCaptureGate[];
  captureGateObjects?: LegacyCaptureGateObject[];
}

export interface MigratedCaptureData {
  captureRequirements: CaptureRequirement[];
  captureRequirementObjects: CaptureRequirementObject[];
}

// Converts pre-Capture-Graph gates ("source capture X may be replaced by Y on
// these objects") into the new tables:
//  - an identity gate (X -> X) is the logic row for X, members and count intact;
//  - a (target, X) group with no identity gate becomes a logic row marked
//    'none', since the author never listed a vanilla object that works;
//  - every other gate becomes one alternative per Logic Graph option naming X,
//    carrying that option's other tokens, scenarios and the harder difficulty.
export function migrateCaptureGates(source: MigrationSource): MigratedCaptureData {
  const gates = source.captureGates ?? [];
  const gateObjects = source.captureGateObjects ?? [];
  const tokenNames = source.logicTokens.map((token) => token.token);
  const captureTokens = captureTokenSet(source.logicTokens);
  const objectsByGate = new Map<string, LegacyCaptureGateObject[]>();
  for (const object of gateObjects) {
    const rows = objectsByGate.get(object.gate_id) ?? [];
    rows.push(object);
    objectsByGate.set(object.gate_id, rows);
  }

  const groups = new Map<string, LegacyCaptureGate[]>();
  for (const gate of gates) {
    const key = `${gate.kingdom}\0${gate.edge_id}\0${gate.source_capture_token}`;
    const rows = groups.get(key) ?? [];
    rows.push(gate);
    groups.set(key, rows);
  }

  const requirements: CaptureRequirement[] = [];
  const objects: CaptureRequirementObject[] = [];
  const usedIds = new Set<string>();
  const copyObjects = (gate: LegacyCaptureGate, requirementId: string) => {
    // Old saves repeat member rows within a gate; one row per object is enough.
    const seen = new Set<string>();
    for (const object of objectsByGate.get(gate.gate_id) ?? []) {
      const key = placementKey(object.placement_stage, object.object_id);
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      objects.push({
        requirement_id: requirementId,
        placement_stage: object.placement_stage,
        object_id: object.object_id
      });
    }
  };
  const normalizeMode = (mode: string): CaptureMatchMode =>
    (['all', 'any', 'at_least', 'at_most'].includes(mode) ? mode : 'any') as CaptureMatchMode;

  for (const group of groups.values()) {
    const first = group[0];
    const token = first.source_capture_token;
    const logicStage = first.logic_stage;
    const targetId = first.edge_id;
    const moonMatch = /^moon_(local|state)_(.+)$/.exec(targetId);
    let requirementExpr = '';
    let difficulty = '';
    let optionScenarios = '';
    if (moonMatch) {
      const moon = source.moonAccess.find((row) => row.uid.trim() === moonMatch[2]);
      if (moon) {
        requirementExpr = moonMatch[1] === 'local' ? moon.requirement_expr : moon.state_requirement_expr;
        difficulty = moonMatch[1] === 'local' ? moon.difficulty : '';
        optionScenarios = moonMatch[1] === 'local' ? moon.option_scenarios : '';
      }
    } else {
      const edge = source.routeEdges.find((row) => row.edge_id === targetId && row.kingdom === first.kingdom);
      if (edge) {
        requirementExpr = edge.requirement_expr;
        difficulty = edge.difficulty;
        optionScenarios = edge.option_scenarios;
      }
    }
    const model = parseRequirementExpression(requirementExpr || '', tokenNames);

    const identity = group.filter((gate) => gate.replacement_capture_token === token);
    const logicId = logicRequirementId(logicStage, targetId, token);
    usedIds.add(logicId);
    if (identity.length > 0) {
      const gate = identity[0];
      requirements.push({
        requirement_id: logicId,
        kind: 'logic',
        kingdom: gate.kingdom,
        logic_stage: logicStage,
        target_id: targetId,
        capture_token: token,
        extra_requirement_expr: '',
        difficulty: '',
        option_scenarios: '',
        match_mode: normalizeMode(gate.match_mode),
        minimum_count: usesCount(gate.match_mode) ? gate.minimum_count : '',
        notes: gate.notes
      });
      copyObjects(gate, logicId);
    } else {
      requirements.push({
        requirement_id: logicId,
        kind: 'logic',
        kingdom: first.kingdom,
        logic_stage: logicStage,
        target_id: targetId,
        capture_token: token,
        extra_requirement_expr: '',
        difficulty: '',
        option_scenarios: '',
        match_mode: 'none',
        minimum_count: '',
        notes: 'Migrated from capture gates: no vanilla object was listed for this capture.'
      });
    }

    const replacements = [...group.filter((gate) => gate.replacement_capture_token !== token), ...identity.slice(1)];
    for (const gate of replacements) {
      const optionIndices = model.mode === 'custom'
        ? model.alternatives
          .map((alternative, index) => (alternative.includes(token) ? index : -1))
          .filter((index) => index >= 0)
        : [];
      const variants = optionIndices.length > 0 ? optionIndices : [-1];
      for (const optionIndex of variants) {
        const extraTokens = optionIndex >= 0
          ? model.alternatives[optionIndex].filter((atom) => atom !== token && !isNodeRequirementAtom(atom))
          : [];
        const extraNodes = optionIndex >= 0 ? model.nodeAlternatives[optionIndex] ?? [] : [];
        const scenarios = optionIndex >= 0 && optionScenarios.trim()
          ? (optionScenarios.split(';').length > 1
            ? optionScenarios.split(';')[optionIndex] ?? ''
            : optionScenarios)
          : '';
        const optionDifficulty = optionIndex >= 0 ? routeDifficultyForOption(difficulty, optionIndex) : 'casual';
        const gateDifficulty = normalizeRouteDifficulty(gate.difficulty || 'casual');
        const resolvedDifficulty = difficultyRank(optionDifficulty) > difficultyRank(gateDifficulty)
          ? optionDifficulty
          : gateDifficulty;
        const requirementId = nextAlternativeId(usedIds, logicStage, targetId, gate.replacement_capture_token);
        usedIds.add(requirementId);
        const extraCaptures = extraTokens.filter((atom) => captureTokens.has(atom));
        requirements.push({
          requirement_id: requirementId,
          kind: 'alternative',
          kingdom: gate.kingdom,
          logic_stage: logicStage,
          target_id: targetId,
          capture_token: gate.replacement_capture_token,
          extra_requirement_expr: [...extraTokens, ...extraNodes.map((node) => `@${node}`)].join(' & '),
          difficulty: resolvedDifficulty,
          option_scenarios: scenarios,
          match_mode: normalizeMode(gate.match_mode),
          minimum_count: usesCount(gate.match_mode) ? gate.minimum_count : '',
          notes: [
            gate.notes,
            extraCaptures.length > 0 ? `Migrated option also named ${extraCaptures.join(', ')}; review.` : ''
          ].filter(Boolean).join(' ')
        });
        copyObjects(gate, requirementId);
      }
    }
  }

  return { captureRequirements: requirements, captureRequirementObjects: objects };
}
