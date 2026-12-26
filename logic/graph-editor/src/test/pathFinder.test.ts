import { describe, expect, it } from 'vitest';
import { createDefaultWorkspace } from '../data/defaultData';
import { findPathAlternatives } from '../lib/pathFinder';
import type { LogicWorkspace } from '../lib/types';
import { connectMoonToNode, createCustomNode, createRouteEdge, getRoom, moonNodeId, moonRowKey } from '../lib/workspace';

function setup() {
  const workspace = createDefaultWorkspace();
  const room = getRoom(workspace, 'CapWorldHomeStage')!;
  const [a, b, c, d] = ['A', 'B', 'C', 'D'].map((name) => createCustomNode(workspace, room, `Path ${name}`).node_id);
  const route = (from: string, to: string, expr: string, difficulty = 'casual') => {
    const edge = createRouteEdge(workspace, from, to, room);
    edge.requirement_expr = expr;
    edge.difficulty = difficulty;
    return edge;
  };
  return { workspace, room, a, b, c, d, route };
}

const needs = (workspace: LogicWorkspace, from: string, to: string, considerDifficulty = true) =>
  findPathAlternatives(workspace, from, to, { considerDifficulty }).alternatives.map((alternative) => ({
    equipment: alternative.equipment,
    difficulty: alternative.difficulty
  }));

describe('path finder', () => {
  it('lists only the minimal distinct equipment sets', () => {
    const { workspace, a, b, c, d, route } = setup();
    route(a, b, 'Frog | (TripleJump & Dive)', 'casual;expert');
    route(b, c, 'free');
    route(a, c, 'Frog & Dive');
    route(c, d, 'LongJump | Frog');

    expect(needs(workspace, a, d)).toEqual([
      { equipment: ['Frog'], difficulty: 'casual' },
      { equipment: ['Dive', 'LongJump', 'TripleJump'], difficulty: 'expert' }
    ]);
  });

  it('keeps a harder way with less equipment only when difficulty is split out', () => {
    const { workspace, a, b, route } = setup();
    route(a, b, 'free | Frog', 'expert;casual');

    expect(needs(workspace, a, b, true)).toEqual([
      { equipment: [], difficulty: 'expert' },
      { equipment: ['Frog'], difficulty: 'casual' }
    ]);
    expect(needs(workspace, a, b, false)).toEqual([{ equipment: [], difficulty: 'expert' }]);
  });

  it('follows one-way routes only forward when a reverse row exists', () => {
    const { workspace, a, b, route } = setup();
    route(a, b, 'Frog');
    route(b, a, 'impossible');

    expect(needs(workspace, a, b)).toHaveLength(1);
    expect(needs(workspace, b, a)).toHaveLength(0);
  });

  it('treats a route without a reverse row as two-way', () => {
    const { workspace, a, b, route } = setup();
    route(a, b, 'Dive');

    expect(needs(workspace, b, a)).toEqual([{ equipment: ['Dive'], difficulty: 'casual' }]);
  });

  it('drops options closed in the chosen scenario', () => {
    const { workspace, a, b, route } = setup();
    const edge = route(a, b, 'free | Frog');
    edge.option_scenarios = '2,3;';

    expect(needs(workspace, a, b)).toEqual([{ equipment: [], difficulty: 'casual' }]);
    expect(findPathAlternatives(workspace, a, b, { scenario: '1' }).alternatives.map((alt) => alt.equipment)).toEqual([
      ['Frog']
    ]);
  });

  it('ends at a moon through its local requirement', () => {
    const { workspace, a, b, route } = setup();
    route(a, b, 'Frog');
    const moonRow = workspace.moonAccess.find((moon) => moon.stage === 'CapWorldHomeStage')!;
    const moon = connectMoonToNode(workspace, moonNodeId(moonRowKey(moonRow)), b)!;
    moon.state_requirement_expr = '';
    moon.requirement_expr = 'Dive';
    moon.difficulty = 'casual';

    const result = findPathAlternatives(workspace, a, moonNodeId(moonRowKey(moon)));
    const last = result.alternatives[0].steps.at(-1)!;
    expect(result.alternatives.map((alternative) => alternative.equipment)).toEqual([['Dive', 'Frog']]);
    expect(last.canvasEdgeId).toBe(`moon_edge:${moonRowKey(moon)}`);
  });
});
