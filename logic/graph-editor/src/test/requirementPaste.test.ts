import { describe, expect, it } from 'vitest';
import { pasteRequirementFields } from '../lib/requirementPaste';

const fields = (requirement_expr: string, difficulty = 'casual', option_scenarios = '') => ({
  requirement_expr,
  difficulty,
  option_scenarios
});

describe('requirement paste', () => {
  it('overwrite replaces the target with the clipboard', () => {
    expect(pasteRequirementFields(fields('Frog'), fields('Dive', 'expert', '2'), 'overwrite')).toEqual(
      fields('Dive', 'expert', '2')
    );
  });

  it('concatenate appends the clipboard options after the target options', () => {
    const result = pasteRequirementFields(
      fields('Frog | (TripleJump & Dive)', 'casual;expert'),
      fields('(LongJump & MinHp4) | WallJump', 'advanced'),
      'concatenate'
    );
    expect(result).toEqual(
      fields(
        'Frog | (TripleJump & Dive) | (LongJump & MinHp4) | WallJump',
        'casual;expert;advanced;advanced'
      )
    );
  });

  it('keeps each option on its own scenario list', () => {
    const result = pasteRequirementFields(fields('Frog', 'casual', '1,2'), fields('Dive', 'casual', ''), 'concatenate');
    expect(result).toEqual(fields('Frog | Dive', 'casual', '1,2;'));
  });

  it('does not add an option the target already has', () => {
    const result = pasteRequirementFields(fields('Frog | Dive'), fields('Dive | (Vault & @Stage::a)'), 'concatenate');
    expect(result?.requirement_expr).toBe('Frog | Dive | (Vault & @Stage::a)');
  });

  it('treats unset, impossible and free sensibly', () => {
    expect(pasteRequirementFields(fields(''), fields('Dive'), 'concatenate')).toEqual(fields('Dive'));
    expect(pasteRequirementFields(fields('impossible'), fields('Dive'), 'concatenate')).toEqual(fields('Dive'));
    expect(pasteRequirementFields(fields('Frog'), fields(''), 'concatenate')).toEqual(fields('Frog'));
    expect(pasteRequirementFields(fields('Frog'), fields('free', 'expert'), 'concatenate')).toEqual(
      fields('free', 'expert')
    );
  });

  it('refuses to concatenate a requirement with a syntax error', () => {
    expect(pasteRequirementFields(fields('Frog & ('), fields('Dive'), 'concatenate')).toBeUndefined();
  });
});
