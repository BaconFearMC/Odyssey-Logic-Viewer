// Capture Graph validation. Mirrors the checks logic/enemy_swap.py makes when
// it loads the exported tables, plus a feasibility search over every map's
// capture requirements at once.

import { enemyRuleByPlacement } from '../data/enemySwapData';
import {
  alternativesBlockedReason,
  applicableScenarios,
  buildCaptureIndex,
  buildPlacementContext,
  captureHasSafeProducer,
  captureIsRandomizable,
  captureReviewProgress,
  captureTargetKey,
  alternativeTokenSet,
  captureTokenSet,
  distanceToAnchors,
  FAR_OBJECT_DISTANCE,
  findPlacement,
  listCaptureTargets,
  logicCaptureSlots,
  MAX_CAPTURE_TARGET_OPTIONS,
  placementAvailabilityFor,
  placementKey,
  placementWorldPosition,
  requiredObjectCount,
  requirementObjects,
  scenarioCoverage,
  stageTokenProgressKey,
  targetAlternatives,
  targetAnchors,
  targetRequirementModel,
  tokenDisplayName,
  usesCount,
  type CaptureIndex,
  type CaptureTarget,
  type PlacementContext
} from './captureGraph';
import { availableScenariosForKingdom, logicNodeIndex } from './workspace';
import { parseRequirementExpression } from './requirements';
import {
  normalizeRouteDifficulty,
  routeDifficultyForOption,
  routeDifficultyLabel,
  ROUTE_DIFFICULTY_LEVELS,
  ROUTE_DIFFICULTY_VALUES
} from './routeDifficulty';
import type {
  CaptureRequirement,
  EnemySwapPlacement,
  LogicWorkspace,
  RequirementModel,
  ValidationIssue
} from './types';

type CaptureTable = 'captureRequirements' | 'captureRequirementObjects' | 'captureLocks';

const MATCH_MODES = new Set(['all', 'any', 'at_least', 'at_most', 'none']);
const SEARCH_LIMIT = 50_000;
const DIFFICULTIES = ROUTE_DIFFICULTY_LEVELS.map((level) => level.value);
const SCENARIO_BIT_LIMIT = 16;
const MAX_PLACEMENT_SCENARIO = 15;

export function addCaptureGraphIssues(issues: ValidationIssue[], workspace: LogicWorkspace): void {
  const first = issues.length;
  const nodeById = logicNodeIndex(workspace);
  const index = buildCaptureIndex(workspace);
  const targets = listCaptureTargets(workspace, nodeById);
  const targetByKey = new Map<string, CaptureTarget>();
  for (const target of targets) {
    const key = captureTargetKey(target.logicStage, target.targetId);
    if (!targetByKey.has(key)) {
      targetByKey.set(key, target);
    }
  }
  const progress = captureReviewProgress(workspace, targets, index);
  const context = buildPlacementContext(index, progress);
  const tokenNames = workspace.logicTokens.map((token) => token.token);
  const tokenSet = new Set(tokenNames);
  const captureTokens = captureTokenSet(workspace.logicTokens);
  const alternativeTokens = alternativeTokenSet(workspace.logicTokens);
  const nodeIds = new Set(workspace.logicNodes.map((node) => node.node_id));
  const modelCache = new Map<string, RequirementModel>();
  const modelFor = (target: CaptureTarget) => {
    const key = captureTargetKey(target.logicStage, target.targetId);
    let model = modelCache.get(key);
    if (!model) {
      model = targetRequirementModel(workspace, target);
      modelCache.set(key, model);
    }
    return model;
  };

  const push = (
    severity: ValidationIssue['severity'],
    table: CaptureTable,
    rowId: string,
    field: string,
    message: string,
    where: { kingdom?: string; logic_stage?: string; target_id?: string } = {}
  ) => {
    issues.push({
      severity,
      table,
      rowId,
      field,
      message,
      kingdom: where.kingdom,
      stage: where.logic_stage,
      targetId: where.target_id
    });
  };

  const seenIds = new Set<string>();
  const seenLogicKeys = new Set<string>();
  const requirementIds = new Set(workspace.captureRequirements.map((row) => row.requirement_id));
  for (const object of workspace.captureRequirementObjects) {
    if (!requirementIds.has(object.requirement_id)) {
      push('error', 'captureRequirementObjects', object.requirement_id, 'requirement_id',
        `Selected object ${object.placement_stage}/${object.object_id} belongs to a capture requirement that no longer exists.`);
    }
  }

  for (const row of workspace.captureRequirements) {
    const where = row;
    const captureName = tokenDisplayName(workspace.logicTokens, row.capture_token);
    if (!row.requirement_id.trim()) {
      push('error', 'captureRequirements', '(empty id)', 'requirement_id', 'Capture requirement has no id.', where);
    } else if (seenIds.has(row.requirement_id)) {
      push('error', 'captureRequirements', row.requirement_id, 'requirement_id',
        `Duplicate capture requirement id "${row.requirement_id}".`, where);
    }
    seenIds.add(row.requirement_id);

    const target = targetByKey.get(captureTargetKey(row.logic_stage, row.target_id));
    if (!target) {
      push('error', 'captureRequirements', row.requirement_id, 'target_id',
        `${captureName} points at "${row.target_id}" in ${row.logic_stage}, which is no longer a connection or moon there.`, where);
      continue;
    }
    if (target.kingdom !== row.kingdom) {
      push('error', 'captureRequirements', row.requirement_id, 'kingdom',
        `Capture requirement is filed under ${row.kingdom}, but its target belongs to ${target.kingdom}.`, where);
    }
    if (!MATCH_MODES.has(row.match_mode)) {
      push('error', 'captureRequirements', row.requirement_id, 'match_mode',
        `Unknown count rule "${row.match_mode}".`, where);
      continue;
    }
    const model = modelFor(target);
    const objects = requirementObjects(index, row.requirement_id);

    let optionIndices: number[] | undefined;
    let scenarioField: string | undefined;
    if (row.kind === 'logic') {
      const key = `${row.logic_stage}\0${row.target_id}\0${row.capture_token}`;
      if (seenLogicKeys.has(key)) {
        push('error', 'captureRequirements', row.requirement_id, 'capture_token',
          `${captureName} has more than one object list on this target.`, where);
      }
      seenLogicKeys.add(key);
      const slot = logicCaptureSlots(workspace, target, index, model, captureTokens)
        .find((candidate) => candidate.token === row.capture_token);
      if (!slot) {
        push('error', 'captureRequirements', row.requirement_id, 'capture_token',
          `The Logic Graph no longer uses ${captureName} here. Remove this object list.`, where);
        continue;
      }
      if (!captureIsRandomizable(row.logic_stage, row.capture_token)) {
        push('warning', 'captureRequirements', row.requirement_id, 'capture_token',
          `${captureName} is never randomized, so this object list is ignored.`, where);
        continue;
      }
      optionIndices = slot.optionIndices;
      if (row.match_mode === 'none') {
        if (objects.length > 0) {
          push('error', 'captureRequirements', row.requirement_id, 'match_mode',
            `${captureName} is marked "No object works" but still lists objects.`, where);
        }
        if (targetAlternatives(index, target).length === 0) {
          push('warning', 'captureRequirements', row.requirement_id, 'match_mode',
            `No object works for ${captureName} and nothing else stands in, so the Logic Graph options using it are unavailable with the enemy randomizer on.`, where);
        }
        continue;
      }
    } else if (row.kind === 'alternative') {
      const blocked = alternativesBlockedReason(target, model);
      if (blocked) {
        push('error', 'captureRequirements', row.requirement_id, 'target_id', blocked, where);
      }
      if (!alternativeTokens.has(row.capture_token)) {
        push('error', 'captureRequirements', row.requirement_id, 'capture_token',
          `"${row.capture_token}" is not a capture or rideable.`, where);
        continue;
      }
      if (row.match_mode === 'none') {
        push('error', 'captureRequirements', row.requirement_id, 'match_mode',
          'An alternative capture needs objects; "No object works" only applies to Logic Graph captures.', where);
        continue;
      }
      if (!ROUTE_DIFFICULTY_VALUES.has(normalizeRouteDifficulty(row.difficulty || 'casual'))) {
        push('error', 'captureRequirements', row.requirement_id, 'difficulty',
          `Unknown difficulty "${row.difficulty}".`, where);
      }
      if (!captureHasSafeProducer(row.capture_token)) {
        // The loader drops it the same way, so its objects are never checked.
        push('warning', 'captureRequirements', row.requirement_id, 'capture_token',
          `Nothing the randomizer places can be ${captureName}, so this alternative is ignored.`, where);
        continue;
      }
      const extra = row.extra_requirement_expr.trim();
      if (extra) {
        const parsed = parseRequirementExpression(extra, tokenNames, nodeIds);
        if (parsed.mode !== 'custom' || parsed.alternatives.length !== 1) {
          push('error', 'captureRequirements', row.requirement_id, 'extra_requirement_expr',
            'Also-requires must be a single list of abilities and places joined with "&".', where);
        } else {
          const captures = parsed.alternatives[0].filter((token) => captureTokens.has(token));
          if (captures.length > 0) {
            push('error', 'captureRequirements', row.requirement_id, 'extra_requirement_expr',
              `Also-requires cannot name another capture (${captures.join(', ')}).`, where);
          }
          if ((parsed.minHpAlternatives?.[0] ?? 0) > 0) {
            // The runtime's capture alternatives carry no health floor, so a
            // MinHp here would be silently ignored rather than enforced.
            push('error', 'captureRequirements', row.requirement_id, 'extra_requirement_expr',
              'Also-requires cannot set a minimum health; put MinHp on the Logic Graph option instead.', where);
          }
          if (parsed.deathAlternatives?.[0]) {
            // Same as MinHp: the runtime's capture alternatives carry no death
            // flag, so it would be silently ignored under Nuzlocke.
            push('error', 'captureRequirements', row.requirement_id, 'extra_requirement_expr',
              'Also-requires cannot be marked Requires Death; set it on the Logic Graph option instead.', where);
          }
          const unknown = parsed.alternatives[0].filter((token) => !tokenSet.has(token));
          if (unknown.length > 0) {
            push('error', 'captureRequirements', row.requirement_id, 'extra_requirement_expr',
              `Also-requires names unknown tokens: ${unknown.join(', ')}.`, where);
          }
        }
      }
      const logicSlot = logicCaptureSlots(workspace, target, index, model, captureTokens)
        .find((slot) => slot.token === row.capture_token);
      if (logicSlot && !extra) {
        push('warning', 'captureRequirements', row.requirement_id, 'capture_token',
          `${captureName} already comes from the Logic Graph here; choose its objects there instead of adding it again.`, where);
      }
      scenarioField = row.option_scenarios;
    } else {
      push('error', 'captureRequirements', row.requirement_id, 'kind', `Unknown requirement kind "${row.kind}".`, where);
      continue;
    }

    if (objects.length === 0) {
      push('error', 'captureRequirements', row.requirement_id, 'requirement_id',
        row.kind === 'logic'
          ? `Choose the objects that work for ${captureName}, or mark it "No object works".`
          : `Choose the objects that can become ${captureName}.`,
        where);
      continue;
    }
    const minimum = Number.parseInt(row.minimum_count || '0', 10);
    if (usesCount(row.match_mode) && (!Number.isInteger(minimum) || minimum < 1 || minimum > objects.length)) {
      push('error', 'captureRequirements', row.requirement_id, 'minimum_count',
        `The count must be between 1 and the ${objects.length} selected object${objects.length === 1 ? '' : 's'}.`, where);
    }

    const anchors = targetAnchors(target, nodeById);
    const members: EnemySwapPlacement[] = [];
    const seenMembers = new Set<string>();
    for (const object of objects) {
      const key = placementKey(object.placement_stage, object.object_id);
      if (seenMembers.has(key)) {
        push('error', 'captureRequirementObjects', row.requirement_id, 'object_id',
          `Object ${key} is selected twice.`, where);
        continue;
      }
      seenMembers.add(key);
      const placement = findPlacement(object.placement_stage, object.object_id);
      if (!placement) {
        push('error', 'captureRequirementObjects', row.requirement_id, 'object_id',
          `Object ${key} is no longer in the extracted map data.`, where);
        continue;
      }
      if (placement.logic_stage !== row.logic_stage) {
        push('error', 'captureRequirementObjects', row.requirement_id, 'placement_stage',
          `Object ${key} is in ${placement.logic_stage}, not ${row.logic_stage}.`, where);
        continue;
      }
      members.push(placement);
      const availability = placementAvailabilityFor(placement, row.capture_token, context);
      if (!availability.usable) {
        const locked = context.lockedPlacements.has(key);
        const pinned = Boolean(availability.pending);
        if (!locked) {
          push(pinned ? 'warning' : 'error', 'captureRequirementObjects', row.requirement_id, 'object_id',
            `Object ${key} cannot be ${captureName}: ${availability.reason}`, where);
        }
      } else if (availability.note) {
        push('warning', 'captureRequirementObjects', row.requirement_id, 'object_id',
          `Object ${key} as ${captureName}: ${availability.note}`, where);
      }
      const distance = distanceToAnchors(placementWorldPosition(placement), anchors);
      if (distance !== undefined && distance > FAR_OBJECT_DISTANCE) {
        push('info', 'captureRequirementObjects', row.requirement_id, 'object_id',
          `Object ${key} is ${Math.round(distance)} units from this target; make sure it is the one the target relies on.`, where);
      }
    }

    const scenarios = applicableScenarios(
      target,
      optionIndices,
      scenarioField,
      availableScenariosForKingdom(workspace, target.kingdom)
    );
    const canUse = (placement: EnemySwapPlacement) =>
      placementAvailabilityFor(placement, row.capture_token, context).usable;
    if (members.length > 0 && scenarios.length > 0
        && !scenarioCoverage(members, row.match_mode, row.minimum_count, scenarios, canUse).some((entry) => entry.ok)) {
      push('error', 'captureRequirements', row.requirement_id, 'requirement_id',
        `There is no scenario in which the selected objects can satisfy this ${captureName} rule.`, where);
    }
  }

  // Review progress: a map's capture only opens up once every use is reviewed.
  for (const entry of progress.values()) {
    if (entry.reviewed === 0 || entry.reviewed === entry.total) {
      continue;
    }
    const target = entry.unreviewedTargets[0];
    const name = tokenDisplayName(workspace.logicTokens, entry.token);
    push('warning', 'captureRequirements', `${entry.logicStage}:${entry.token}`, 'capture_token',
      `${name} in ${entry.logicStage}: ${entry.reviewed} of ${entry.total} Logic Graph uses reviewed. ${name} stays vanilla there, and the reviewed ones are ignored, until the rest are reviewed.`,
      { kingdom: target?.kingdom, logic_stage: entry.logicStage, target_id: target?.targetId });
  }

  // Option budget per target (EnemySwapRando.cpp scratch arrays).
  for (const target of targets) {
    const alternatives = targetAlternatives(index, target);
    if (alternatives.length === 0) {
      continue;
    }
    const model = modelFor(target);
    const optionCount = model.mode === 'custom' ? model.alternatives.length : 0;
    if (optionCount + alternatives.length > MAX_CAPTURE_TARGET_OPTIONS) {
      push('error', 'captureRequirements', target.targetId, 'target_id',
        `This target has ${optionCount} Logic Graph options and ${alternatives.length} alternatives; the runtime handles at most ${MAX_CAPTURE_TARGET_OPTIONS} together.`,
        { kingdom: target.kingdom, logic_stage: target.logicStage, target_id: target.targetId });
    }
  }

  addLockIssues(workspace, index, targetByKey, context, push);

  const hasError = issues.slice(first).some((issue) => issue.severity === 'error');
  if (!hasError && workspace.captureRequirements.length > 0) {
    for (const difficulty of DIFFICULTIES) {
      const result = captureRequirementsSatisfiable(workspace, targets, index, progress, context, difficulty);
      if (result === 'unsatisfiable') {
        push('error', 'captureRequirements', 'capture-solver', 'difficulty',
          `The capture requirements cannot all be met at once at ${routeDifficultyLabel(difficulty)} logic.`);
      } else if (result === 'indeterminate') {
        push('warning', 'captureRequirements', 'capture-solver', 'difficulty',
          `The capture requirement search hit its limit at ${routeDifficultyLabel(difficulty)} logic; run strict repository validation.`);
      }
    }
  }
}

type Push = (
  severity: ValidationIssue['severity'],
  table: CaptureTable,
  rowId: string,
  field: string,
  message: string,
  where?: { kingdom?: string; logic_stage?: string; target_id?: string }
) => void;

function addLockIssues(
  workspace: LogicWorkspace,
  index: CaptureIndex,
  targetByKey: Map<string, CaptureTarget>,
  context: PlacementContext,
  push: Push
): void {
  const seen = new Set<string>();
  for (const lock of workspace.captureLocks) {
    const key = `${lock.logic_stage}\0${lock.target_id}\0${lock.placement_stage}\0${lock.object_id}`;
    const placementName = `${lock.placement_stage}/${lock.object_id}`;
    if (seen.has(key)) {
      push('error', 'captureLocks', lock.target_id, 'object_id', `${placementName} is locked twice on this target.`, lock);
      continue;
    }
    seen.add(key);
    if (!targetByKey.has(captureTargetKey(lock.logic_stage, lock.target_id))) {
      push('error', 'captureLocks', lock.target_id, 'target_id',
        `Lock on ${placementName} points at "${lock.target_id}", which is no longer a connection or moon in ${lock.logic_stage}.`, lock);
      continue;
    }
    const placement = findPlacement(lock.placement_stage, lock.object_id);
    if (!placement) {
      push('error', 'captureLocks', lock.target_id, 'object_id',
        `Locked object ${placementName} is no longer in the extracted map data.`, lock);
      continue;
    }
    if (placement.logic_stage !== lock.logic_stage) {
      push('error', 'captureLocks', lock.target_id, 'placement_stage',
        `Locked object ${placementName} is in ${placement.logic_stage}, not ${lock.logic_stage}.`, lock);
    }
    const rule = enemyRuleByPlacement.get(placementKey(lock.placement_stage, lock.object_id));
    if (!rule || rule.policy === 'keep') {
      push('info', 'captureLocks', lock.target_id, 'object_id',
        `${placementName} is never randomized anyway; the lock only documents the dependency.`, lock);
    }
  }

  // A locked actor keeps its vanilla capture. Any requirement relying on it
  // becoming something else loses that object.
  for (const row of workspace.captureRequirements) {
    if (row.match_mode === 'none') {
      continue;
    }
    const objects = requirementObjects(index, row.requirement_id);
    const lockedMembers = objects.filter((object) => {
      const locks = context.lockedPlacements.get(placementKey(object.placement_stage, object.object_id));
      if (!locks || locks.length === 0) {
        return false;
      }
      const placement = findPlacement(object.placement_stage, object.object_id);
      return placement && placementAvailabilityFor(placement, row.capture_token, context).usable === false;
    });
    if (lockedMembers.length === 0) {
      continue;
    }
    const remaining = objects.length - lockedMembers.length;
    const required = requiredObjectCount(row.match_mode, row.minimum_count, objects.length);
    const names = lockedMembers.map((object) => `${object.placement_stage}/${object.object_id}`).join(', ');
    const breaks = row.match_mode === 'all' || remaining < required;
    push(breaks ? 'error' : 'warning', 'captureRequirements', row.requirement_id, 'object_id',
      breaks
        ? `Locked actor ${names} must stay vanilla, so this ${row.capture_token} rule can no longer be met.`
        : `Locked actor ${names} stays vanilla and will never be ${row.capture_token} for this rule.`,
      row);
  }
}

// ---------------------------------------------------------------------------
// Feasibility search
// ---------------------------------------------------------------------------

type Satisfiability = 'satisfiable' | 'unsatisfiable' | 'indeterminate';

function extendTopScenario(mask: number): number {
  if (mask <= 0) {
    return 0;
  }
  let result = mask;
  for (let bit = 31 - Math.clz32(mask); bit < SCENARIO_BIT_LIMIT; bit += 1) {
    result |= 1 << bit;
  }
  return result;
}

function scenarioGroupMask(group: string): number {
  let mask = 0;
  for (const item of group.split(',')) {
    const scenario = Number.parseInt(item.trim(), 10);
    if (Number.isInteger(scenario) && scenario >= 0 && scenario < 31) {
      mask |= 1 << scenario;
    }
  }
  return extendTopScenario(mask);
}

function optionScenarioMasks(value: string, optionCount: number): number[] {
  const raw = (value || '').trim();
  const count = Math.max(1, optionCount);
  if (!raw) {
    return Array.from({ length: count }, () => 0);
  }
  const parsed = raw.split(';').map(scenarioGroupMask);
  if (parsed.length === 1) {
    return Array.from({ length: count }, () => parsed[0]);
  }
  return Array.from({ length: count }, (_, index) => parsed[index] ?? 0);
}

function restrictMask(mask: number, restrict: number): number {
  if (restrict <= 0) {
    return mask;
  }
  return ((mask || restrict) & restrict) || 1;
}

function listMask(value: string): number {
  let mask = 0;
  for (const item of (value || '').split(/[;,]/)) {
    const scenario = Number.parseInt(item.trim(), 10);
    if (Number.isInteger(scenario) && scenario >= 0 && scenario < 31) {
      mask |= 1 << scenario;
    }
  }
  return mask;
}

function maskAllows(mask: number, scenario: number): boolean {
  return mask === 0 || (mask & (1 << scenario)) !== 0;
}

interface SolverUnit {
  requirement: CaptureRequirement;
  memberKeys: string[];
  usableKeys: Set<string>;
}

interface SolverCandidate {
  units: SolverUnit[];
  infeasible: boolean;
}

interface SolverConstraint {
  targetId: string;
  scenario: number;
  mandatory: SolverCandidate[];
  general: SolverCandidate[];
}

// Whether one assignment of objects can satisfy every capture requirement in
// every scenario at once, with the same candidate pools the runtime solver
// uses. Only the base setting (enemy randomizer alone) is searched; props and
// NPCs never count as producible here.
export function captureRequirementsSatisfiable(
  workspace: LogicWorkspace,
  targets: CaptureTarget[],
  index: CaptureIndex,
  progress: ReturnType<typeof captureReviewProgress>,
  context: PlacementContext,
  logicDifficulty: string
): Satisfiability {
  const rank = DIFFICULTIES.indexOf(logicDifficulty);
  const captureTokens = captureTokenSet(workspace.logicTokens);
  const gated = (stage: string, token: string) => {
    const entry = progress.get(stageTokenProgressKey(stage, token));
    return Boolean(entry && entry.total > 0 && entry.reviewed === entry.total)
      && captureIsRandomizable(stage, token);
  };
  const unitFor = (requirement: CaptureRequirement): SolverUnit => {
    const objects = requirementObjects(index, requirement.requirement_id);
    const memberKeys = objects.map((object) => placementKey(object.placement_stage, object.object_id));
    const usableKeys = new Set<string>();
    for (const object of objects) {
      const placement = findPlacement(object.placement_stage, object.object_id);
      if (!placement) {
        continue;
      }
      const availability = placementAvailabilityFor(placement, requirement.capture_token, context);
      if (availability.usable) {
        usableKeys.add(placementKey(object.placement_stage, object.object_id));
      }
    }
    return { requirement, memberKeys, usableKeys };
  };

  const constraints: SolverConstraint[] = [];
  for (const target of targets) {
    const model = targetRequirementModel(workspace, target);
    if (model.mode !== 'custom') {
      continue;
    }
    const logicRows = new Map(
      logicCaptureSlots(workspace, target, index, model, captureTokens)
        .filter((slot) => slot.requirement && gated(target.logicStage, slot.token))
        .map((slot) => [slot.token, slot.requirement!])
    );
    if (logicRows.size === 0) {
      continue;
    }
    const shine = target.moon ? listMask(target.moon.shine_info_available_scenarios) : 0;
    const rawMasks = optionScenarioMasks(target.optionScenarios, model.alternatives.length);
    const masks = rawMasks.map((mask) => restrictMask(mask, shine));
    const union = rawMasks.some((mask) => mask === 0) ? 0 : rawMasks.reduce((all, mask) => all | mask, 0);
    const options = model.alternatives.map((alternative, optionIndex) => {
      const gatedTokens = alternative.filter((token) => logicRows.has(token)).sort();
      const requirements = gatedTokens.map((token) => logicRows.get(token)!);
      return {
        mask: masks[optionIndex],
        difficulty: DIFFICULTIES.indexOf(normalizeRouteDifficulty(routeDifficultyForOption(target.difficulty, optionIndex))),
        captureOnly: alternative.length > 0
          && alternative.every((token) => captureTokens.has(token))
          && (model.nodeAlternatives[optionIndex] ?? []).length === 0,
        candidate: {
          units: requirements.map(unitFor),
          infeasible: requirements.some((row) => row.match_mode === 'none')
        } satisfies SolverCandidate
      };
    });
    const alternatives = targetAlternatives(index, target)
      .filter((row) => captureHasSafeProducer(row.capture_token))
      .map((row) => {
        const extra = parseRequirementExpression(row.extra_requirement_expr || '', workspace.logicTokens.map((token) => token.token));
        const hasNodes = (extra.nodeAlternatives[0] ?? []).length > 0;
        let mask = row.option_scenarios.trim() ? scenarioGroupMask(row.option_scenarios) : 0;
        mask = restrictMask(mask, union);
        mask = restrictMask(mask, shine);
        return {
          mask,
          difficulty: DIFFICULTIES.indexOf(normalizeRouteDifficulty(row.difficulty || 'casual')),
          captureOnly: !row.extra_requirement_expr.trim(),
          hasNodes,
          candidate: { units: [unitFor(row)], infeasible: false } satisfies SolverCandidate
        };
      });
    if (!options.some((option) => option.candidate.units.length > 0 || option.candidate.infeasible)) {
      continue;
    }
    for (let scenario = 1; scenario <= MAX_PLACEMENT_SCENARIO; scenario += 1) {
      const applicable = options.some((option) =>
        (option.difficulty <= rank || option.captureOnly) && maskAllows(option.mask, scenario)
      );
      if (!applicable) {
        continue;
      }
      const eligibleAlternatives = alternatives.filter((alternative) =>
        !alternative.hasNodes && alternative.difficulty <= rank && maskAllows(alternative.mask, scenario)
      );
      const mandatoryOptions = options.filter((option) => option.captureOnly && maskAllows(option.mask, scenario));
      const mandatory = mandatoryOptions.length > 0
        ? [
          ...mandatoryOptions.map((option) => option.candidate),
          ...eligibleAlternatives.filter((alternative) => alternative.captureOnly).map((alternative) => alternative.candidate)
        ]
        : [];
      const general = [
        ...options
          .filter((option) => option.difficulty <= rank && maskAllows(option.mask, scenario))
          .map((option) => option.candidate),
        ...eligibleAlternatives.map((alternative) => alternative.candidate)
      ];
      constraints.push({ targetId: target.targetId, scenario, mandatory, general });
    }
  }

  const candidateCount = (constraint: SolverConstraint) => {
    const pool = constraint.mandatory.some((candidate) => !candidate.infeasible)
      ? constraint.mandatory
      : constraint.general;
    return pool.filter((candidate) => !candidate.infeasible).length;
  };
  constraints.sort((left, right) =>
    candidateCount(left) - candidateCount(right)
    || left.targetId.localeCompare(right.targetId)
    || left.scenario - right.scenario
  );

  const forced = new Map<string, string>();
  let steps = 0;
  let truncated = false;

  const placementCache = new Map<string, EnemySwapPlacement | undefined>();
  const activeIn = (key: string, scenario: number) => {
    if (!placementCache.has(key)) {
      const [stage, objectId] = key.split('::');
      placementCache.set(key, findPlacement(stage, objectId));
    }
    const placement = placementCache.get(key);
    if (!placement) {
      return false;
    }
    const values = (placement.scenarios || '').split(';').map((value) => Number.parseInt(value, 10)).filter(Number.isInteger);
    return values.length === 0 || values.includes(scenario - 1);
  };

  const forcingOptions = (unit: SolverUnit, scenario: number): Iterable<string[]> => {
    const active = unit.memberKeys.filter((key) => activeIn(key, scenario));
    const eligible = active.filter((key) => unit.usableKeys.has(key));
    const mode = unit.requirement.match_mode;
    if (mode === 'all') {
      return active.length === unit.memberKeys.length && eligible.length === unit.memberKeys.length
        ? [unit.memberKeys]
        : [];
    }
    const required = requiredObjectCount(mode, unit.requirement.minimum_count, unit.memberKeys.length);
    if (required < 1 || eligible.length < required) {
      return [];
    }
    return combinations(eligible, required);
  };

  const apply = (token: string, keys: string[]): string[] | undefined => {
    const changed: string[] = [];
    for (const key of keys) {
      const existing = forced.get(key);
      if (existing && existing !== token) {
        for (const undo of changed) {
          forced.delete(undo);
        }
        return undefined;
      }
      if (!existing) {
        forced.set(key, token);
        changed.push(key);
      }
    }
    return changed;
  };

  const solveUnits = (constraintIndex: number, candidate: SolverCandidate, unitIndex: number): boolean => {
    if (steps >= SEARCH_LIMIT) {
      truncated = true;
      return false;
    }
    if (unitIndex >= candidate.units.length) {
      return solve(constraintIndex + 1);
    }
    const unit = candidate.units[unitIndex];
    for (const option of forcingOptions(unit, constraints[constraintIndex].scenario)) {
      steps += 1;
      const changed = apply(unit.requirement.capture_token, option);
      if (changed && solveUnits(constraintIndex, candidate, unitIndex + 1)) {
        return true;
      }
      if (changed) {
        for (const key of changed) {
          forced.delete(key);
        }
      }
      if (steps >= SEARCH_LIMIT) {
        truncated = true;
        return false;
      }
    }
    return false;
  };

  const solve = (constraintIndex: number): boolean => {
    if (constraintIndex >= constraints.length) {
      return true;
    }
    const constraint = constraints[constraintIndex];
    const mandatory = constraint.mandatory.filter((candidate) => !candidate.infeasible);
    const pool = mandatory.length > 0
      ? mandatory
      : constraint.general.filter((candidate) => !candidate.infeasible);
    if (pool.length === 0) {
      return solve(constraintIndex + 1);
    }
    for (const candidate of pool) {
      if (solveUnits(constraintIndex, candidate, 0)) {
        return true;
      }
    }
    return false;
  };

  return solve(0) ? 'satisfiable' : truncated ? 'indeterminate' : 'unsatisfiable';
}

function* combinations(values: string[], count: number): Generator<string[]> {
  const current: string[] = [];
  function* visit(start: number): Generator<string[]> {
    if (current.length === count) {
      yield [...current];
      return;
    }
    const remaining = count - current.length;
    for (let position = start; position <= values.length - remaining; position += 1) {
      current.push(values[position]);
      yield* visit(position + 1);
      current.pop();
    }
  }
  yield* visit(0);
}
