import { describe, expect, it } from 'vitest';
import {
  addAlternative,
  describeRequirement,
  parseRequirementExpression,
  removeAlternative,
  setDeathInAlternative,
  setMinHpInAlternative,
  stringifyRequirement,
  toggleNodeInAlternative,
  toggleTokenInAlternative
} from '../lib/requirements';
import type { LogicToken } from '../lib/types';
import { normalizeRouteDifficulties, routeDifficultyForOption } from '../lib/routeDifficulty';

const tokenSet = new Set([
  'Frog',
  'TripleJump',
  'Vault',
  'WallJump',
  'Dive',
  'LongJump',
  'WorldPeace_Cap',
  'MoonRockActive_Cap',
  'free',
  'impossible'
]);

const nodeSet = new Set([
  'CapWorldHomeStage::start',
  'CapWorldHomeStage::checkpoint::obj12'
]);

describe('requirement expressions', () => {
  it('parses OR alternatives with AND groups', () => {
    const model = parseRequirementExpression(
      'Frog | (TripleJump & Vault & WallJump & Dive)',
      tokenSet
    );

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([
      ['Frog'],
      ['TripleJump', 'Vault', 'WallJump', 'Dive']
    ]);
  });

  it('normalizes nested OR expressions into DNF', () => {
    const model = parseRequirementExpression('LongJump & (Frog | Dive)', tokenSet);

    expect(model.alternatives).toEqual([
      ['LongJump', 'Frog'],
      ['LongJump', 'Dive']
    ]);
    expect(stringifyRequirement(model)).toBe('(LongJump & Frog) | (LongJump & Dive)');
  });

  it('keeps unknown tokens in raw mode with errors', () => {
    const model = parseRequirementExpression('Frog | MissingCapture', tokenSet);

    expect(model.mode).toBe('raw');
    expect(model.errors).toEqual(['Unknown token: MissingCapture']);
  });

  it('builds expressions by toggling tokens inside alternatives', () => {
    let expression = '';
    expression = toggleTokenInAlternative(expression, 0, 'Frog', tokenSet);
    expression = addAlternative(expression, tokenSet);
    expression = toggleTokenInAlternative(expression, 1, 'TripleJump', tokenSet);
    expression = toggleTokenInAlternative(expression, 1, 'Vault', tokenSet);

    expect(expression).toBe('Frog | (TripleJump & Vault)');
  });

  it('defaults missing route option difficulties to casual', () => {
    expect(normalizeRouteDifficulties(undefined, 2)).toEqual(['casual', 'casual']);
    expect(routeDifficultyForOption(undefined, 0)).toBe('casual');
  });
});

describe('node access requirements', () => {
  it('splits @node atoms out of the token alternatives', () => {
    const model = parseRequirementExpression(
      'Frog & @CapWorldHomeStage::checkpoint::obj12 | Dive',
      tokenSet,
      nodeSet
    );

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([['Frog'], ['Dive']]);
    expect(model.nodeAlternatives).toEqual([
      ['CapWorldHomeStage::checkpoint::obj12'],
      []
    ]);
  });

  it('accepts an option that needs only node access', () => {
    const model = parseRequirementExpression('@CapWorldHomeStage::start', tokenSet, nodeSet);

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([[]]);
    expect(model.nodeAlternatives).toEqual([['CapWorldHomeStage::start']]);
  });

  it('reports an unknown node when a node table is supplied', () => {
    const model = parseRequirementExpression('Frog & @Nope::start', tokenSet, nodeSet);

    expect(model.mode).toBe('raw');
    expect(model.errors).toEqual(['Unknown node: Nope::start']);
  });

  it('leaves node atoms unchecked when no node table is supplied', () => {
    const model = parseRequirementExpression('Frog & @Nope::start', tokenSet);

    expect(model.mode).toBe('custom');
    expect(model.nodeAlternatives).toEqual([['Nope::start']]);
  });

  it('round-trips node access through stringify', () => {
    const model = parseRequirementExpression(
      'Frog & @CapWorldHomeStage::start', tokenSet, nodeSet
    );

    // Multi-atom options are always parenthesised, node atoms included.
    expect(stringifyRequirement(model)).toBe('(Frog & @CapWorldHomeStage::start)');
  });

  it('toggles node access per OR option', () => {
    let expression = '';
    expression = toggleTokenInAlternative(expression, 0, 'Frog', tokenSet);
    expression = toggleNodeInAlternative(
      expression, 0, 'CapWorldHomeStage::start', tokenSet
    );
    expression = addAlternative(expression, tokenSet);
    expression = toggleTokenInAlternative(expression, 1, 'Dive', tokenSet);

    expect(expression).toBe('(Frog & @CapWorldHomeStage::start) | Dive');

    expression = toggleNodeInAlternative(
      expression, 0, 'CapWorldHomeStage::start', tokenSet
    );
    expect(expression).toBe('Frog | Dive');
  });

  it('keeps node lists aligned when an option is removed', () => {
    const expression = 'Frog | (Dive & @CapWorldHomeStage::start)';

    expect(removeAlternative(expression, 0, tokenSet)).toBe(
      '(Dive & @CapWorldHomeStage::start)'
    );
  });
});

describe('minimum health requirements', () => {
  it('splits MinHp atoms out of the token alternatives', () => {
    const model = parseRequirementExpression('Frog | (Dive & MinHp4)', tokenSet);

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([['Frog'], ['Dive']]);
    expect(model.minHpAlternatives).toEqual([0, 4]);
  });

  it('accepts an option that is free with enough health', () => {
    const model = parseRequirementExpression('MinHp5', tokenSet);

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([[]]);
    expect(model.minHpAlternatives).toEqual([5]);
    expect(stringifyRequirement(model)).toBe('MinHp5');
  });

  it('keeps the strictest of several MinHp atoms on one option', () => {
    const model = parseRequirementExpression('(MinHp2 & Frog & MinHp4)', tokenSet);

    expect(model.minHpAlternatives).toEqual([4]);
    expect(stringifyRequirement(model)).toBe('(Frog & MinHp4)');
  });

  it('distributes a shared MinHp over every DNF option', () => {
    const model = parseRequirementExpression('MinHp4 & (Frog | Dive)', tokenSet);

    expect(model.minHpAlternatives).toEqual([4, 4]);
  });

  it('rejects a minimum outside the gauge', () => {
    const model = parseRequirementExpression('Frog & MinHp7', tokenSet);

    expect(model.mode).toBe('raw');
    expect(model.errors).toEqual(['Minimum HP must be 1-6: MinHp7']);
  });

  it('sets and clears the minimum per OR option', () => {
    let expression = 'Frog | Dive';
    expression = setMinHpInAlternative(expression, 1, 4, tokenSet);
    expect(expression).toBe('Frog | (Dive & MinHp4)');

    expression = setMinHpInAlternative(expression, 1, 0, tokenSet);
    expect(expression).toBe('Frog | Dive');
  });

  it('keeps the minimum aligned when an option is removed', () => {
    let expression = '(Frog & MinHp3) | (Dive & MinHp5)';
    expression = removeAlternative(expression, 0, tokenSet);
    expect(expression).toBe('(Dive & MinHp5)');
  });

  it('describes the minimum in captions', () => {
    expect(
      describeRequirement('Frog | MinHp4', [
        { token: 'Frog', display_name: 'Frog' } as LogicToken
      ])
    ).toBe('Frog OR 4+ HP');
  });
});

describe('death requirements', () => {
  it('splits RequiresDeath out of the token alternatives', () => {
    const model = parseRequirementExpression('Frog | (Dive & RequiresDeath)', tokenSet);

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([['Frog'], ['Dive']]);
    expect(model.deathAlternatives).toEqual([false, true]);
  });

  it('accepts an option that is free by dying', () => {
    const model = parseRequirementExpression('RequiresDeath', tokenSet);

    expect(model.mode).toBe('custom');
    expect(model.alternatives).toEqual([[]]);
    expect(model.deathAlternatives).toEqual([true]);
    expect(stringifyRequirement(model)).toBe('RequiresDeath');
  });

  it('combines with a minimum health on the same option', () => {
    const model = parseRequirementExpression('(Frog & MinHp4 & RequiresDeath)', tokenSet);

    expect(model.minHpAlternatives).toEqual([4]);
    expect(model.deathAlternatives).toEqual([true]);
    expect(stringifyRequirement(model)).toBe('(Frog & MinHp4 & RequiresDeath)');
  });

  it('sets and clears the flag per OR option', () => {
    let expression = 'Frog | Dive';
    expression = setDeathInAlternative(expression, 1, true, tokenSet);
    expect(expression).toBe('Frog | (Dive & RequiresDeath)');

    expression = setDeathInAlternative(expression, 1, false, tokenSet);
    expect(expression).toBe('Frog | Dive');
  });

  it('keeps the flag aligned when an option is removed', () => {
    let expression = 'Frog | (Dive & RequiresDeath)';
    expression = removeAlternative(expression, 0, tokenSet);
    expect(expression).toBe('(Dive & RequiresDeath)');
  });

  it('describes the flag in captions', () => {
    expect(
      describeRequirement('Frog | RequiresDeath', [
        { token: 'Frog', display_name: 'Frog' } as LogicToken
      ])
    ).toBe('Frog OR death');
  });
});
