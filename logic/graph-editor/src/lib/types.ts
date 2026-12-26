export type CsvRow = Record<string, string>;

export type LogicTable =
  | 'logicNodes'
  | 'routeEdges'
  | 'moonAccess'
  | 'logicTokens'
  | 'rooms'
  | 'progressionEvents'
  | 'scenarioMetadata'
  | 'captureRequirements'
  | 'captureRequirementObjects'
  | 'captureLocks';

export interface CsvDocument<T extends CsvRow = CsvRow> {
  headers: string[];
  rows: T[];
}

export interface LogicNode extends CsvRow {
  node_id: string;
  kingdom: string;
  stage: string;
  stage_display_name: string;
  area_scope: string;
  node_type: string;
  source: string;
  entrance_id: string;
  side: string;
  obj_id: string;
  display_name: string;
  x: string;
  y: string;
  z: string;
  scenario_indices: string;
  notes: string;
  status: string;
}

export interface RouteEdge extends CsvRow {
  edge_id: string;
  kingdom: string;
  area_scope: string;
  from_node_id: string;
  to_node_id: string;
  requirement_expr: string;
  requirement_notes: string;
  edge_type: string;
  difficulty: string;
  option_scenarios: string;
  bidirectional: string;
  source: string;
  notes: string;
}

export interface MoonAccess extends CsvRow {
  __editor_id: string;
  moon_id: string;
  kingdom: string;
  stage: string;
  stage_display_name: string;
  area_scope: string;
  moon_name: string;
  runtime_shine_key: string;
  obj_id: string;
  uid: string;
  flags: string;
  from_node_id: string;
  state_requirement_expr: string;
  requirement_expr: string;
  difficulty: string;
  option_scenarios: string;
  world_peace_token: string;
  moon_rock_token: string;
  access_type: string;
  effort_level: string;
  effort_notes: string;
  legacy_requirement_notes: string;
  placement_found: string;
  placement_unit_config_names: string;
  placement_layer_config_names: string;
  placement_scenario_no_values: string;
  scenario_move_to: string;
  placement_stage_map_indices: string;
  placement_quest_no_values: string;
  placement_shine_optional_ids: string;
  placement_change_stage_ids: string;
  placement_x: string;
  placement_y: string;
  placement_z: string;
  placement_source_archives: string;
  placement_source_files: string;
  placement_count: string;
  shine_info_hint_idx: string;
  shine_info_main_scenario_no: string;
  shine_info_progress_bit_flag: string;
  shine_info_is_grand: string;
  shine_info_is_moon_rock: string;
  shine_info_available_scenarios: string;
  shine_info_object_name: string;
  shine_info_scenario_name: string;
  notes: string;
}

export interface LogicToken extends CsvRow {
  token: string;
  token_type: string;
  display_name: string;
  category: string;
  prerequisite: string;
  always_unlocked: string;
  requires_any_cap_throw: string;
  can_start_with_seed: string;
  aliases: string;
  notes: string;
}

export interface Room extends CsvRow {
  stage: string;
  kingdom: string;
  stage_display_name: string;
  stage_start_node_id: string;
  area_scope: string;
  listed_in_stage_warp: string;
  has_shine_db_moons: string;
  active_entrance_link_count: string;
  excluded_entrance_link_count: string;
  has_raw_stage_data_points: string;
  notes: string;
}

export interface ProgressionEvent extends CsvRow {
  event_token: string;
  event_type: string;
  kingdom: string;
  world_id: string;
  develop_name: string;
  main_stage: string;
  event_node_id: string;
  event_location_node_id: string;
  requirement_expr: string;
  notes: string;
}

export interface ScenarioMetadata extends CsvRow {
  stage: string;
  kingdom: string;
  stage_display_name: string;
  area_scope: string;
  scenario_no: string;
  active_layers: string;
  stage_map_indices: string;
  source_archive: string;
  source_file: string;
  notes: string;
}

// How many of a requirement's objects have to be the capture. 'none' is only
// valid on a logic row: it records that no object in the map works for that
// Logic Graph capture, which is a reviewed answer rather than a missing one.
export type CaptureMatchMode = 'all' | 'any' | 'at_least' | 'at_most' | 'none';

// 'logic' rows say which objects work for a capture the Logic Graph already
// names on the target. 'alternative' rows add a new OR option to the target:
// a capture that stands in once the enemy randomizer puts it on those objects.
export type CaptureRequirementKind = 'logic' | 'alternative';

export interface CaptureRequirement extends CsvRow {
  requirement_id: string;
  kind: CaptureRequirementKind;
  kingdom: string;
  logic_stage: string;
  // A route edge_id, or moon_local_<uid> / moon_state_<uid> for a moon.
  target_id: string;
  capture_token: string;
  // Alternatives only: abilities and @node atoms joined with '&'.
  extra_requirement_expr: string;
  difficulty: string;
  option_scenarios: string;
  match_mode: CaptureMatchMode;
  minimum_count: string;
  notes: string;
}

export interface CaptureRequirementObject extends CsvRow {
  requirement_id: string;
  placement_stage: string;
  object_id: string;
}

// An actor a target needs to stay exactly as the game placed it.
export interface CaptureLock extends CsvRow {
  kingdom: string;
  logic_stage: string;
  target_id: string;
  placement_stage: string;
  object_id: string;
  notes: string;
}

// The pre-Capture-Graph tables, only read while migrating old saves.
export interface LegacyCaptureGate extends CsvRow {
  gate_id: string;
  kingdom: string;
  logic_stage: string;
  edge_id: string;
  source_capture_token: string;
  replacement_capture_token: string;
  difficulty: string;
  match_mode: string;
  minimum_count: string;
  notes: string;
}

export interface LegacyCaptureGateObject extends CsvRow {
  gate_id: string;
  placement_stage: string;
  object_id: string;
}

export interface EnemySwapEntity extends CsvRow {
  unit_config_name: string;
  friendly_name: string;
  class_name: string;
  category: string;
  capture_token: string;
  swap_out: string;
  any_pool: string;
  notes: string;
}

export interface EnemySwapPlacement extends CsvRow {
  stage: string;
  object_id: string;
  unit_config_name: string;
  list_name: string;
  layer: string;
  scenarios: string;
  x: string;
  y: string;
  z: string;
  logic_stage: string;
  event_name: string;
  moon_related: string;
  in_2d_area: string;
}

export interface EnemySwapRule extends CsvRow {
  stage: string;
  object_id: string;
  unit_config_name: string;
  policy: string;
  pool: string;
  logic_stage: string;
  notes: string;
}

export interface Position {
  x: number;
  y: number;
}

export interface LogicWorkspace {
  schemaVersion: 3;
  loadedAt: string;
  csvHeaders: Record<LogicTable, string[]>;
  logicNodes: LogicNode[];
  routeEdges: RouteEdge[];
  moonAccess: MoonAccess[];
  logicTokens: LogicToken[];
  rooms: Room[];
  progressionEvents: ProgressionEvent[];
  scenarioMetadata: ScenarioMetadata[];
  captureRequirements: CaptureRequirement[];
  captureRequirementObjects: CaptureRequirementObject[];
  captureLocks: CaptureLock[];
  nodePositions: Record<string, Position>;
}

export interface EditorProject {
  app: 'smo-randomizer-logic-editor';
  schemaVersion: 3;
  kingdom?: string;
  savedAt: string;
  workspace: LogicWorkspace;
}

export interface RequirementModel {
  mode: 'unset' | 'free' | 'impossible' | 'custom' | 'raw';
  alternatives: string[][];
  // Index-parallel with alternatives: node ids this OR option additionally needs
  // the player to be able to reach, written `@<node_id>` in the expression.
  nodeAlternatives: string[][];
  // Index-parallel with alternatives: the maximum health this OR option needs,
  // written `MinHp<N>` in the expression; 0 means no health requirement.
  // Optional so the many hand-built models elsewhere need not spell it out.
  minHpAlternatives?: number[];
  // Index-parallel with alternatives: true when this OR option costs Mario a
  // life (a death warp, a throw that reaches a checkpoint by dying), written
  // `RequiresDeath` in the expression. Logic drops such options under Nuzlocke
  // and Limited Lives. Optional for the same reason as minHpAlternatives.
  deathAlternatives?: boolean[];
  raw: string;
  errors: string[];
}

export interface GraphFilters {
  showExcluded: boolean;
  showMoons: boolean;
  showEvents: boolean;
  showRawAnchors: boolean;
  search: string;
}

export interface GraphNode {
  id: string;
  kind: 'logic' | 'moon';
  label: string;
  subtitle: string;
  type: string;
  stage: string;
  kingdom: string;
  areaScope: string;
  x: number;
  y: number;
  sourceRow: LogicNode | MoonAccess;
  decoration?: GraphDecoration;
}

export interface GraphEdge {
  id: string;
  kind: 'route' | 'moon_access';
  from: string;
  to: string;
  label: string;
  bidirectional: boolean;
  sourceRow: RouteEdge | MoonAccess;
  reverseRow?: RouteEdge;
  decoration?: GraphDecoration;
}

// How far along a Capture Graph target is. 'todo' needs review, 'ready' is
// fully authored, 'extra' only carries alternatives or locks, 'empty' has
// nothing to do with captures yet.
export type CaptureTone = 'empty' | 'todo' | 'ready' | 'extra' | 'error';

export interface GraphChip {
  text: string;
  tone: CaptureTone | 'lock' | 'fixed';
}

// Canvas styling the Capture Graph lays over the shared Logic Graph layout.
export interface GraphDecoration {
  tone: CaptureTone;
  chips: GraphChip[];
  title: string;
}

export interface RouteConnection {
  id: string;
  from: string;
  to: string;
  forward: RouteEdge;
  reverse?: RouteEdge;
  routeEdges: RouteEdge[];
  // Rows beyond the forward/reverse pair that share these endpoints. They draw
  // as the same single line on the canvas, so the inspector has to list them
  // individually for them to be removable at all.
  extras: RouteEdge[];
  duplicateCount: number;
}

export type Selection =
  | { kind: 'none' }
  | { kind: 'node'; id: string }
  | { kind: 'edge'; id: string }
  | { kind: 'moon'; id: string };

export interface ValidationIssue {
  severity: 'error' | 'warning' | 'info';
  table: LogicTable | 'graph';
  rowId: string;
  field: string;
  message: string;
  // Route edge_ids are only unique within a kingdom, so an issue naming one has
  // to say which kingdom for the "jump to this row" click to land correctly.
  kingdom?: string;
  // Capture Graph issues name the map and target so a click can select it.
  stage?: string;
  targetId?: string;
}

export type EditorMode = 'logic' | 'capture';

// The movement requirement of one direction, lifted off the row so it can be
// pasted onto another. Deliberately just the three fields the Movement
// Requirement editor owns -- not notes, edge_type or any identity column.
export interface RequirementClipboard {
  requirementExpr: string;
  difficulty: string;
  optionScenarios: string;
  // What was copied, for the paste button's label.
  sourceLabel: string;
}

export type IssueCountSummary = Record<ValidationIssue['severity'], number>;
