import { describe, expect, it } from 'vitest';
import { createDefaultWorkspace } from '../data/defaultData';
import { tokenOptionsByType } from '../lib/requirements';

// The requirement pickers' type list (InspectorPanel requirementTypes).
const requirementTypes = ['ability', 'derived', 'capture', 'kingdom'];

describe('Any Throw token', () => {
  const tokens = createDefaultWorkspace().logicTokens;

  it('is a derived token in the CapThrow group, held with any cap throw', () => {
    const anyThrow = tokens.find((token) => token.token === 'AnyThrow');
    expect(anyThrow).toMatchObject({
      token_type: 'derived',
      display_name: 'Any Throw',
      category: 'CapThrow',
      always_unlocked: 'true',
      requires_any_cap_throw: 'true',
      can_start_with_seed: 'false'
    });
  });

  it('is offered next to the four cap throws', () => {
    const capThrows = tokenOptionsByType(tokens, requirementTypes)
      .filter((token) => token.category === 'CapThrow')
      .map((token) => token.token);
    expect(capThrows).toEqual(['AnyThrow', 'DownThrow', 'NeutralThrow', 'SpinThrow', 'UpThrow']);
  });
});
