import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { createDefaultWorkspace } from '../data/defaultData';
import { parseProject } from '../lib/persistence';
import { cloneWorkspace } from '../lib/workspace';

describe('logic editor project persistence', () => {
  it('migrates a version-1 project without changing existing graph rows or headers', () => {
    const current = cloneWorkspace(createDefaultWorkspace());
    const legacyWorkspace = {
      ...current,
      schemaVersion: 1,
      csvHeaders: { ...current.csvHeaders }
    } as Record<string, unknown>;
    const legacyHeaders = legacyWorkspace.csvHeaders as Record<string, unknown>;
    for (const table of ['captureRequirements', 'captureRequirementObjects', 'captureLocks']) {
      delete legacyWorkspace[table];
      delete legacyHeaders[table];
    }
    const project = parseProject(JSON.stringify({
      app: 'smo-randomizer-logic-editor',
      schemaVersion: 1,
      savedAt: '2025-01-01T00:00:00.000Z',
      workspace: legacyWorkspace
    }));

    expect(project.schemaVersion).toBe(3);
    expect(project.workspace.schemaVersion).toBe(3);
    expect(project.workspace.logicNodes).toEqual(current.logicNodes);
    expect(project.workspace.routeEdges).toEqual(current.routeEdges);
    expect(project.workspace.moonAccess).toEqual(current.moonAccess);
    expect(project.workspace.captureRequirements).toEqual([]);
    expect(project.workspace.captureRequirementObjects).toEqual([]);
    expect(project.workspace.captureLocks).toEqual([]);
    expect(project.workspace.csvHeaders.captureRequirements).toContain('requirement_id');
    expect(project.workspace.csvHeaders.captureRequirementObjects).toEqual([
      'requirement_id', 'placement_stage', 'object_id'
    ]);
  });

  it('turns Cap Kingdom capture gates into Logic Graph object lists and alternatives', () => {
    // A fixed copy of the Cap Kingdom save as it stood before the Capture Graph.
    const legacy = JSON.parse(readFileSync(new URL('./fixtures/cap_kingdom_capture_gates.json', import.meta.url), 'utf8'));
    const project = parseProject(JSON.stringify(legacy));
    const rows = project.workspace.captureRequirements;
    const logic = rows.filter((row) => row.kind === 'logic');
    const alternatives = rows.filter((row) => row.kind === 'alternative');
    const serialized = project.workspace as unknown as Record<string, unknown>;

    expect(serialized.captureGates).toBeUndefined();
    expect(logic).toHaveLength(12);
    expect(alternatives).toHaveLength(10);
    expect(new Set(rows.map((row) => row.requirement_id)).size).toBe(rows.length);

    // moon_local_1019 never listed a Frog that works, only replacements.
    const moon1019 = logic.find((row) => row.target_id === 'moon_local_1019')!;
    expect(moon1019.match_mode).toBe('none');
    expect(project.workspace.captureRequirementObjects.some((row) => row.requirement_id === moon1019.requirement_id))
      .toBe(false);
    expect(alternatives.filter((row) => row.target_id === 'moon_local_1019').map((row) => row.capture_token).sort())
      .toEqual(['Hosui', 'Kakku']);
    const kakku = alternatives.find((row) => row.target_id === 'moon_local_1019' && row.capture_token === 'Kakku')!;
    expect(kakku.difficulty).toBe('advanced');

    // Identity gates keep their objects on the logic row.
    const edge0116 = logic.find((row) => row.target_id === 'edge_user_0116')!;
    expect(edge0116.capture_token).toBe('Frog');
    expect(project.workspace.captureRequirementObjects.filter((row) => row.requirement_id === edge0116.requirement_id).length)
      .toBeGreaterThan(0);

    const legacyObjects = (legacy.workspace.captureGateObjects as unknown[]).length;
    expect(project.workspace.captureRequirementObjects.length).toBeLessThanOrEqual(legacyObjects);
  });
});
