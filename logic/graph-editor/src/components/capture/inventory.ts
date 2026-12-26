import type { CaptureTarget, PlacementAvailability, Point3 } from '../../lib/captureGraph';
import { categoryForPlacement, placementIsTwoD } from '../../data/enemySwapData';
import type { EnemySwapPlacement } from '../../lib/types';

// What the Capture Requirements dialog is editing.
export type CaptureEditRequest =
  | { mode: 'logic'; target: CaptureTarget; token: string }
  | { mode: 'alternative'; target: CaptureTarget; requirementId?: string; token?: string }
  | { mode: 'lock'; target: CaptureTarget };

export interface InventoryRow {
  key: string;
  placement: EnemySwapPlacement;
  name: string;
  category: string;
  vanillaToken: string;
  scenarios: string;
  position?: Point3;
  distance?: number;
  availability: PlacementAvailability;
  // A lock or rule that is worth showing even on a usable row.
  note?: string;
}

export interface InventoryFilters {
  search: string;
  groups: string[];
  selectedOnly: boolean;
  usableOnly: boolean;
  scenario: number;
  sort: 'distance' | 'name' | 'object';
}

export const CATEGORY_GROUPS: Array<{ id: string; label: string; categories: string[] }> = [
  { id: 'capture', label: 'Captures', categories: ['capture'] },
  { id: 'enemy', label: 'Enemies', categories: ['enemy', 'generator'] },
  // Every 2D actor, plus anything placed inside a 2D section.
  { id: 'twoD', label: '2D', categories: ['enemy2d'] },
  { id: 'npc', label: 'NPCs', categories: ['npc'] },
  { id: 'prop', label: 'Props', categories: ['prop'] },
  { id: 'other', label: 'Other', categories: ['boss', 'special', 'other'] }
];

export function groupForCategory(category: string): string {
  return CATEGORY_GROUPS.find((group) => group.categories.includes(category))?.id ?? 'other';
}

export function groupForPlacement(placement: EnemySwapPlacement): string {
  return placementIsTwoD(placement) ? 'twoD' : groupForCategory(categoryForPlacement(placement));
}

export function formatDistance(distance: number | undefined): string {
  if (distance === undefined) {
    return '–';
  }
  return distance >= 1000 ? `${(distance / 1000).toFixed(1)}k` : `${Math.round(distance)}`;
}
