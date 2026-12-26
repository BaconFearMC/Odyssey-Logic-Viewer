import { isExcludedEntranceNode } from '../data/entranceExclusions';
import {
  DEATH_ATOM,
  DEATH_LABEL,
  isDeathAtom,
  isMinHpAtom,
  minHpAtom,
  minHpFromAtom,
  minHpLabel,
  nodeRequirementAtom,
  parseRequirementExpression
} from './requirements';
import { parseOptionScenarios } from './optionScenarios';
import { normalizeRouteDifficulty, routeDifficultyForOption } from './routeDifficulty';
import type { LogicToken, LogicWorkspace, MoonAccess, RouteEdge } from './types';
import { listEntranceDoorPairs } from './validation';
import {
  canonicalRouteEndpoints,
  findMoon,
  findNode,
  moonNodeId,
  moonRowKey,
  routeConnectionId
} from './workspace';

// Finds every distinct way to get from one node to another, as the set of
// things each way needs. Two ways that need the same things are one
// alternative; a way that needs everything another needs and more is dropped
// as redundant. What is left is the minimal list: each alternative needs
// something none of the others can do without.
//
// Routes follow randomizer_logic.py's reading of the tables: a route with no
// row in the opposite direction runs both ways, excluded rows and unset or
// impossible requirements are closed, and vanilla entrance doors join maps for
// free. With a scenario chosen, OR options whose option_scenarios leave that
// scenario out are closed too; with none, every option counts. Capture Graph
// alternatives are not considered.

export const DIFFICULTY_ORDER = ['casual', 'advanced', 'expert', 'glitched'];

export interface PathStep {
  from: string;
  to: string;
  // The id the canvas draws this step's line under, for highlighting.
  canvasEdgeId: string;
  kind: 'route' | 'door' | 'moon';
  edgeId: string;
  // The OR option of the row this step used, as written.
  optionAtoms: string[];
  difficulty: string;
}

export interface PathAlternative {
  // Ability, capture and derived (Any Throw) tokens: what the player has to own.
  equipment: string[];
  // Everything else the way needs: events, kingdom access, reaching another
  // node, a minimum health, a death.
  conditions: string[];
  // The hardest option along the way.
  difficulty: string;
  steps: PathStep[];
}

export interface PathSearchOptions {
  // When true an easier way is kept even if it needs more: a free Expert jump
  // and a Casual route with a capture are both listed. When false only the
  // equipment counts and the easiest way for each set is the one shown.
  considerDifficulty?: boolean;
  // Only count OR options open in this scenario ('1', '2', ...). Empty or
  // undefined: every option counts, whatever its scenarios.
  scenario?: string;
  maxLabelsPerNode?: number;
  maxExpansions?: number;
}

export interface PathSearchResult {
  alternatives: PathAlternative[];
  // The search hit its size limits, so some alternatives may be missing.
  truncated: boolean;
  startLabel: string;
  endLabel: string;
}

interface Transition {
  to: string;
  canvasEdgeId: string;
  kind: PathStep['kind'];
  edgeId: string;
  options: Array<{ atoms: string[]; rawAtoms: string[]; difficulty: number }>;
}

interface Label {
  atoms: string[];
  atomSet: Set<string>;
  difficulty: number;
  steps: PathStep[];
  dead: boolean;
}

export function findPathAlternatives(
  workspace: LogicWorkspace,
  startId: string,
  endId: string,
  options: PathSearchOptions = {}
): PathSearchResult {
  const considerDifficulty = options.considerDifficulty ?? true;
  const maxLabelsPerNode = options.maxLabelsPerNode ?? 256;
  const maxExpansions = options.maxExpansions ?? 2_000_000;
  const scenario = options.scenario ?? '';

  const tokenByName = new Map(workspace.logicTokens.map((token) => [token.token, token]));
  const freeTokens = new Set(
    workspace.logicTokens
      .filter((token) => isTrue(token.always_unlocked) && !isTrue(token.requires_any_cap_throw))
      .map((token) => token.token)
  );
  freeTokens.add('free');

  const adjacency = buildAdjacency(workspace, freeTokens, scenario);

  // A moon is not a graph node: it is reached from its from_node with its
  // state and local requirements on top.
  const target = endId;
  const endMoon = endId.startsWith('moon:') ? findMoon(workspace, endId.slice('moon:'.length)) : undefined;
  if (endMoon) {
    const transition = moonTransition(workspace, endMoon, freeTokens, scenario);
    if (transition) {
      pushTransition(adjacency, transition.from, transition.transition);
    }
  }

  const labels = new Map<string, Label[]>();
  const queue: Array<{ node: string; label: Label }> = [];
  const startLabel: Label = { atoms: [], atomSet: new Set(), difficulty: 0, steps: [], dead: false };
  labels.set(startId, [startLabel]);
  queue.push({ node: startId, label: startLabel });

  let truncated = false;
  let expansions = 0;

  for (let cursor = 0; cursor < queue.length; cursor += 1) {
    const { node, label } = queue[cursor];
    if (label.dead || node === target) {
      continue;
    }
    for (const transition of adjacency.get(node) ?? []) {
      for (const option of transition.options) {
        expansions += 1;
        if (expansions > maxExpansions) {
          truncated = true;
          break;
        }
        const atomSet = new Set(label.atomSet);
        for (const atom of option.atoms) {
          atomSet.add(atom);
        }
        const next: Label = {
          atoms: [...atomSet].sort(),
          atomSet,
          difficulty: Math.max(label.difficulty, option.difficulty),
          steps: [
            ...label.steps,
            {
              from: node,
              to: transition.to,
              canvasEdgeId: transition.canvasEdgeId,
              kind: transition.kind,
              edgeId: transition.edgeId,
              optionAtoms: option.rawAtoms,
              difficulty: DIFFICULTY_ORDER[option.difficulty] ?? 'casual'
            }
          ],
          dead: false
        };
        const existing = labels.get(transition.to) ?? [];
        if (existing.some((other) => dominates(other, next, considerDifficulty))) {
          continue;
        }
        const kept = existing.filter((other) => {
          if (dominates(next, other, considerDifficulty)) {
            other.dead = true;
            return false;
          }
          return true;
        });
        if (kept.length >= maxLabelsPerNode) {
          truncated = true;
          continue;
        }
        kept.push(next);
        labels.set(transition.to, kept);
        queue.push({ node: transition.to, label: next });
      }
      if (truncated && expansions > maxExpansions) {
        break;
      }
    }
    if (expansions > maxExpansions) {
      break;
    }
  }

  const found = (labels.get(target) ?? []).filter((label) => !label.dead);
  const alternatives = found
    .map((label) => toAlternative(label, tokenByName))
    .sort(compareAlternatives);

  return {
    alternatives,
    truncated,
    startLabel: describeEndpoint(workspace, startId),
    endLabel: describeEndpoint(workspace, endId)
  };
}

/** Display text for one atom of an alternative. */
export function atomLabel(atom: string, tokens: LogicToken[], contextStage?: string): string {
  if (atom.startsWith('@')) {
    const nodeId = atom.slice(1);
    const local = contextStage && nodeId.startsWith(`${contextStage}::`)
      ? nodeId.slice(contextStage.length + 2)
      : nodeId;
    return `reach ${local}`;
  }
  if (isMinHpAtom(atom)) {
    return minHpLabel(minHpFromAtom(atom));
  }
  if (isDeathAtom(atom)) {
    return DEATH_LABEL;
  }
  if (atom === UNSET_MOON_ATOM) {
    return 'moon requirement not set';
  }
  const token = tokens.find((candidate) => candidate.token === atom);
  return token?.display_name || atom;
}

const UNSET_MOON_ATOM = '__unset_moon_requirement';
const EQUIPMENT_TYPES = new Set(['ability', 'capture', 'derived']);

function dominates(a: Label, b: Label, considerDifficulty: boolean): boolean {
  if (a.atoms.length > b.atoms.length) {
    return false;
  }
  if (considerDifficulty && a.difficulty > b.difficulty) {
    return false;
  }
  for (const atom of a.atoms) {
    if (!b.atomSet.has(atom)) {
      return false;
    }
  }
  // Same needs: keep the easier, then the shorter, then the one found first.
  if (a.atoms.length === b.atoms.length) {
    if (a.difficulty !== b.difficulty) {
      return a.difficulty < b.difficulty;
    }
    return a.steps.length <= b.steps.length;
  }
  return true;
}

function toAlternative(label: Label, tokenByName: Map<string, LogicToken>): PathAlternative {
  const equipment: string[] = [];
  const conditions: string[] = [];
  for (const atom of label.atoms) {
    const type = tokenByName.get(atom)?.token_type;
    if (type && EQUIPMENT_TYPES.has(type)) {
      equipment.push(atom);
    } else {
      conditions.push(atom);
    }
  }
  return {
    equipment,
    conditions,
    difficulty: DIFFICULTY_ORDER[label.difficulty] ?? 'casual',
    steps: label.steps
  };
}

function compareAlternatives(a: PathAlternative, b: PathAlternative): number {
  return (
    a.equipment.length - b.equipment.length
    || a.conditions.length - b.conditions.length
    || DIFFICULTY_ORDER.indexOf(a.difficulty) - DIFFICULTY_ORDER.indexOf(b.difficulty)
    || a.steps.length - b.steps.length
    || a.equipment.join(',').localeCompare(b.equipment.join(','))
  );
}

function buildAdjacency(
  workspace: LogicWorkspace,
  freeTokens: Set<string>,
  scenario: string
): Map<string, Transition[]> {
  const adjacency = new Map<string, Transition[]>();
  const usable = workspace.routeEdges.filter(
    (edge) =>
      edge.status !== 'excluded'
      && !isExcludedEntranceNode(edge.from_node_id)
      && !isExcludedEntranceNode(edge.to_node_id)
      && edge.from_node_id
      && edge.to_node_id
  );

  // Reverse detection runs on the stored ids, like apply_default_bidirectionality:
  // a row is two-way unless some other row runs the opposite direction.
  const directions = new Map<string, number>();
  for (const edge of workspace.routeEdges) {
    const key = `${edge.from_node_id}\0${edge.to_node_id}`;
    directions.set(key, (directions.get(key) ?? 0) + 1);
  }

  for (const edge of usable) {
    const parsed = routeOptions(edge.requirement_expr, edge.difficulty, freeTokens, scenario, edge.option_scenarios);
    if (!parsed) {
      continue;
    }
    const [from, to] = canonicalRouteEndpoints(workspace, edge);
    if (from === to) {
      continue;
    }
    const canvasEdgeId = routeConnectionId(from, to);
    pushTransition(adjacency, from, { to, canvasEdgeId, kind: 'route', edgeId: edge.edge_id, options: parsed });
    const reverseKey = `${edge.to_node_id}\0${edge.from_node_id}`;
    const hasReverse = (directions.get(reverseKey) ?? 0) > 0;
    if (!hasReverse) {
      pushTransition(adjacency, to, { to: from, canvasEdgeId, kind: 'route', edgeId: edge.edge_id, options: parsed });
    }
  }

  const free = [{ atoms: [], rawAtoms: [], difficulty: 0 }];
  for (const [home, sub] of listEntranceDoorPairs(workspace)) {
    const [from, to] = canonicalRouteEndpoints(workspace, { from_node_id: home, to_node_id: sub } as RouteEdge);
    if (from === to) {
      continue;
    }
    const canvasEdgeId = routeConnectionId(from, to);
    pushTransition(adjacency, from, { to, canvasEdgeId, kind: 'door', edgeId: '', options: free });
    pushTransition(adjacency, to, { to: from, canvasEdgeId, kind: 'door', edgeId: '', options: free });
  }

  return adjacency;
}

function moonTransition(
  workspace: LogicWorkspace,
  moon: MoonAccess,
  freeTokens: Set<string>,
  scenario: string
): { from: string; transition: Transition } | undefined {
  const fromRaw = moon.from_node_id || `${moon.stage}::start`;
  const [from] = canonicalRouteEndpoints(workspace, { from_node_id: fromRaw, to_node_id: fromRaw } as RouteEdge);
  const state = moon.state_requirement_expr.trim()
    ? routeOptions(moon.state_requirement_expr, 'casual', freeTokens)
    : [{ atoms: [], rawAtoms: [], difficulty: 0 }];
  const local = moon.requirement_expr.trim()
    ? routeOptions(moon.requirement_expr, moon.difficulty || 'casual', freeTokens, scenario, moon.option_scenarios)
    : [{ atoms: [UNSET_MOON_ATOM], rawAtoms: [UNSET_MOON_ATOM], difficulty: 0 }];
  if (!state || !local || state.length === 0 || local.length === 0) {
    return undefined;
  }
  const options = state.flatMap((stateOption) =>
    local.map((localOption) => ({
      atoms: unique([...stateOption.atoms, ...localOption.atoms]),
      rawAtoms: unique([...stateOption.rawAtoms, ...localOption.rawAtoms]),
      difficulty: Math.max(stateOption.difficulty, localOption.difficulty)
    }))
  );
  const key = moonRowKey(moon);
  return {
    from,
    transition: {
      to: moonNodeId(key),
      canvasEdgeId: `moon_edge:${key}`,
      kind: 'moon',
      edgeId: moon.moon_id,
      options
    }
  };
}

// The OR options of one requirement, each as the atoms it needs. Undefined
// when the requirement closes the way (unset, impossible, unparseable).
function routeOptions(
  expression: string,
  difficulty: string,
  freeTokens: Set<string>,
  scenario = '',
  optionScenarios = ''
): Transition['options'] | undefined {
  const openIn = (index: number) => !scenario || optionOpenInScenario(optionScenarios, index, scenario);
  const raw = expression.trim().toLowerCase();
  if (raw === '' || raw === 'impossible') {
    return undefined;
  }
  if (raw === 'free') {
    if (!openIn(0)) {
      return undefined;
    }
    return [{ atoms: [], rawAtoms: [], difficulty: difficultyRank(routeDifficultyForOption(difficulty, 0)) }];
  }
  const identifiers = expression.match(/[A-Za-z0-9_]+/g) ?? [];
  const model = parseRequirementExpression(expression, identifiers);
  if (model.mode !== 'custom' || model.alternatives.length === 0) {
    return undefined;
  }
  const options = model.alternatives
    .map((tokens, index) => {
      if (!openIn(index)) {
        return undefined;
      }
      const atoms = [
        ...tokens,
        ...(model.nodeAlternatives[index] ?? []).map(nodeRequirementAtom),
        ...((model.minHpAlternatives?.[index] ?? 0) > 0 ? [minHpAtom(model.minHpAlternatives![index])] : []),
        ...(model.deathAlternatives?.[index] ? [DEATH_ATOM] : [])
      ];
      return {
        atoms: unique(atoms.filter((atom) => !freeTokens.has(atom))),
        rawAtoms: atoms,
        difficulty: difficultyRank(routeDifficultyForOption(difficulty, index))
      };
    })
    .filter((option): option is NonNullable<typeof option> => Boolean(option))
    .filter((option) => !option.rawAtoms.includes('impossible'));
  return options.length > 0 ? options : undefined;
}

// Whether one OR option is open in a scenario. An option with no scenario list
// (or an empty entry) is open in all of them, as scenariosForOption reads it.
function optionOpenInScenario(optionScenarios: string, index: number, scenario: string): boolean {
  const parts = parseOptionScenarios(optionScenarios);
  const entry = parts.length === 1 ? parts[0] : parts[index];
  return !entry || entry.length === 0 || entry.includes(scenario);
}

function pushTransition(adjacency: Map<string, Transition[]>, from: string, transition: Transition) {
  const list = adjacency.get(from);
  if (list) {
    list.push(transition);
  } else {
    adjacency.set(from, [transition]);
  }
}

function describeEndpoint(workspace: LogicWorkspace, id: string): string {
  if (id.startsWith('moon:')) {
    const moon = findMoon(workspace, id.slice('moon:'.length));
    return moon?.moon_name || id;
  }
  const node = findNode(workspace, id);
  return node?.display_name || id;
}

function difficultyRank(value: string): number {
  const index = DIFFICULTY_ORDER.indexOf(normalizeRouteDifficulty(value));
  return index < 0 ? 0 : index;
}

function isTrue(value: string | undefined): boolean {
  return String(value ?? '').trim().toLowerCase() === 'true';
}

function unique<T>(values: T[]): T[] {
  return [...new Set(values)];
}
