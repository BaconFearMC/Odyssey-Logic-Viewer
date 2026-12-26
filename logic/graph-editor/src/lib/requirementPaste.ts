import { parseOptionScenarios } from './optionScenarios';
import { parseRequirementExpression, stringifyRequirement } from './requirements';
import { normalizeRouteDifficulties, stringifyRouteDifficulties } from './routeDifficulty';
import type { RequirementModel } from './types';

// The three columns a requirement editor owns. A route direction, a moon and the
// clipboard all carry them, so pasting is just moving these between holders.
export interface RequirementFields {
  requirement_expr: string;
  difficulty: string;
  option_scenarios: string;
}

export type RequirementPasteMode = 'overwrite' | 'concatenate';

/**
 * The requirement a paste produces. 'overwrite' is the clipboard as-is.
 * 'concatenate' keeps every OR option the target already has and adds the
 * clipboard's options after them, each carrying its own difficulty and scenario
 * list, so `A | B` pasted onto `C` gives `C | A | B`. An option the target
 * already has is not added twice.
 *
 * Returns undefined when one side cannot be parsed into OR options (a syntax
 * error), since there is no safe way to splice it.
 */
export function pasteRequirementFields(
  target: RequirementFields,
  clipboard: RequirementFields,
  mode: RequirementPasteMode
): RequirementFields | undefined {
  if (mode === 'overwrite') {
    return { ...clipboard };
  }

  const left = parseLoose(target.requirement_expr);
  const right = parseLoose(clipboard.requirement_expr);
  if (!left || !right) {
    return undefined;
  }

  // Nothing authored, or a closed route, contributes no options: the result is
  // simply the other side.
  if (left.mode === 'unset' || left.mode === 'impossible') {
    return { ...clipboard };
  }
  if (right.mode === 'unset' || right.mode === 'impossible') {
    return { ...target };
  }
  // A free option makes every other option moot.
  if (left.mode === 'free') {
    return { ...target };
  }
  if (right.mode === 'free') {
    return { ...clipboard };
  }

  const leftCount = left.alternatives.length;
  const rightCount = right.alternatives.length;
  const leftDifficulties = normalizeRouteDifficulties(target.difficulty, leftCount);
  const rightDifficulties = normalizeRouteDifficulties(clipboard.difficulty, rightCount);
  const leftScenarios = scenarioEntries(target.option_scenarios, leftCount);
  const rightScenarios = scenarioEntries(clipboard.option_scenarios, rightCount);

  const merged: RequirementModel = {
    mode: 'custom',
    alternatives: [],
    nodeAlternatives: [],
    minHpAlternatives: [],
    deathAlternatives: [],
    raw: '',
    errors: []
  };
  const difficulties: string[] = [];
  const scenarios: string[] = [];
  const seen = new Set<string>();

  const add = (model: RequirementModel, index: number, difficulty: string, scenario: string) => {
    const tokens = model.alternatives[index] ?? [];
    const nodes = model.nodeAlternatives[index] ?? [];
    const minHp = model.minHpAlternatives?.[index] ?? 0;
    const death = model.deathAlternatives?.[index] ?? false;
    const key = [
      [...tokens].sort().join('&'),
      [...nodes].sort().join('&'),
      minHp,
      death ? 1 : 0,
      difficulty,
      scenario
    ].join('|');
    if (seen.has(key)) {
      return;
    }
    seen.add(key);
    merged.alternatives.push([...tokens]);
    merged.nodeAlternatives.push([...nodes]);
    merged.minHpAlternatives!.push(minHp);
    merged.deathAlternatives!.push(death);
    difficulties.push(difficulty);
    scenarios.push(scenario);
  };

  for (let index = 0; index < leftCount; index += 1) {
    add(left, index, leftDifficulties[index], leftScenarios[index]);
  }
  for (let index = 0; index < rightCount; index += 1) {
    add(right, index, rightDifficulties[index], rightScenarios[index]);
  }

  return {
    requirement_expr: stringifyRequirement(merged),
    difficulty: stringifyRouteDifficulties(difficulties),
    option_scenarios: joinScenarioEntries(scenarios)
  };
}

// Parses with every identifier in the expression treated as known, so a token
// this workspace does not list (yet) is carried over instead of blocking the
// paste. Only a genuine syntax error comes back undefined.
function parseLoose(expression: string): RequirementModel | undefined {
  const identifiers = expression.match(/[A-Za-z0-9_]+/g) ?? [];
  const model = parseRequirementExpression(expression, identifiers);
  if (model.mode === 'raw') {
    return undefined;
  }
  if (model.mode === 'custom' && model.alternatives.length === 0) {
    return undefined;
  }
  return model;
}

// One scenario entry per option, '' meaning "every scenario" (how an empty
// entry already reads in option_scenarios).
function scenarioEntries(value: string, optionCount: number): string[] {
  const parts = parseOptionScenarios(value).map((items) => items.join(','));
  if (parts.length === 0) {
    return Array.from({ length: optionCount }, () => '');
  }
  if (parts.length === 1) {
    return Array.from({ length: optionCount }, () => parts[0]);
  }
  return Array.from({ length: optionCount }, (_, index) => parts[index] ?? '');
}

function joinScenarioEntries(entries: string[]): string {
  if (entries.every((entry) => entry === entries[0])) {
    return entries[0] ?? '';
  }
  return entries.join(';');
}
