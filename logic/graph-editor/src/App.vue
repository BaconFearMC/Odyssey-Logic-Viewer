<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, shallowRef, toRaw, watch } from 'vue';
import { AlertTriangle, Cable, CheckCircle2, Eye, EyeOff, LayoutGrid, Map, RotateCcw, Route, Search, ShieldCheck, X, Moon, Sun } from '@lucide/vue';
import GraphCanvas from './components/GraphCanvas.vue';
import CaptureInspector from './components/capture/CaptureInspector.vue';
import InspectorPanel from './components/InspectorPanel.vue';
import PathFinderPanel from './components/PathFinderPanel.vue';
import Sidebar from './components/Sidebar.vue';
import ValidationDrawer from './components/ValidationDrawer.vue';
import { createDefaultWorkspace } from './data/defaultData';
import {
  availableScenariosForKingdom,
  connectMoonToNode,
  createCustomNode,
  createReverseEdge,
  createRouteEdge,
  arrangeLayoutForStage,
  arrangeMapLayoutForStage,
  deleteCustomNode,
  describeMoonRequirement,
  describeRouteEdge,
  deleteRouteConnection,
  deleteRouteEdgeRow,
  findEdge,
  findRouteEdgeBetween,
  findMoon,
  findNode,
  findRouteConnection,
  getGraphForStage,
  getRoom,
  listKingdoms,
  listRoomsForKingdom,
  moonNodeId,
  moonRowKey,
  resetStageFromTemplate,
  routeConnectionIdForEdge,
  mergeKingdomWorkspace,
  syncWorkspaceWithTemplate
} from './lib/workspace';
import {
  downloadEditableCsvs,
  downloadProject,
  loadAllKingdomSnapshots,
  loadKingdomSnapshot,
  loadAutosave,
  parseProject,
  saveAutosave,
  saveKingdomSnapshot
} from './lib/persistence';
import { computeKingdomReachableNodes, issueCounts, issueEditorMode, validateWorkspace, verifyStageMap } from './lib/validation';
import {
  buildCaptureIndex,
  captureReviewProgress,
  captureTargetStatus,
  decorationForStatuses,
  findCaptureTarget,
  listCaptureTargets,
  moonCaptureTarget,
  routeCaptureTarget
} from './lib/captureGraph';
import { logicNodeIndex } from './lib/workspace';
import { pasteRequirementFields, type RequirementPasteMode } from './lib/requirementPaste';
import { findPathAlternatives, type PathSearchResult } from './lib/pathFinder';
import type {
  EditorMode,
  GraphEdge,
  GraphFilters,
  GraphNode,
  MoonAccess,
  IssueCountSummary,
  Position,
  RequirementClipboard,
  RouteEdge,
  Selection,
  ValidationIssue
} from './lib/types';

const workspace = ref(createDefaultWorkspace());
const selectedKingdom = ref('');
const selectedStage = ref('');
const selection = ref<Selection>({ kind: 'none' });
const graphCanvas = ref<InstanceType<typeof GraphCanvas> | null>(null);
const editorMode = ref<EditorMode>('logic');
// Transient "flash this node" target for the canvas; nonce retriggers the pulse
// even when the same node is clicked again.
const focusTarget = ref<{ id: string; nonce: number } | null>(null);
let focusNonce = 0;
const connectSource = ref('');
const sidebarWidth = ref(284);
const showValidation = ref(false);
const stageVerificationIssues = ref<ValidationIssue[] | null>(null);
const toast = ref('');
const filters = reactive<GraphFilters>({
  showExcluded: false,
  showMoons: true,
  showEvents: true,
  showRawAnchors: false,
  search: ''
});

const isDark = ref(localStorage.getItem('theme') === 'dark');

watch(isDark, (dark) => {
  if (dark) {
    document.documentElement.classList.add('dark');
    localStorage.setItem('theme', 'dark');
  } else {
    document.documentElement.classList.remove('dark');
    localStorage.setItem('theme', 'light');
  }
}, { immediate: true });

// Copying a requirement (a route direction's movement requirement or a moon's
// local requirement) so it can replace another one. The clipboard lives here
// rather than in the inspector so it survives selecting a different connection
// or moon -- copying from one and pasting into another is the whole point. Both
// kinds share the same expression/difficulty/scenario columns, so one clipboard
// serves both and a route requirement can be pasted onto a moon and vice versa.
// requirementRevision re-keys the requirement editors after a paste, because
// they hold an internal draft that would otherwise mask the new values.
const requirementClipboard = ref<RequirementClipboard | null>(null);
const requirementRevision = ref(0);

type RequirementHolder = Pick<RouteEdge, 'requirement_expr' | 'difficulty' | 'option_scenarios'>;

function storeRequirement(source: RequirementHolder, label: string, message: string) {
  // A many-option requirement describes to a long line; the label only has to be
  // enough to recognise what is on the clipboard from a tooltip.
  requirementClipboard.value = {
    requirementExpr: source.requirement_expr,
    difficulty: source.difficulty,
    optionScenarios: source.option_scenarios,
    sourceLabel: label.length > 80 ? `${label.slice(0, 79)}...` : label
  };
  notify(message);
}

function applyRequirement(target: RequirementHolder, mode: RequirementPasteMode, message: string) {
  const clipboard = requirementClipboard.value;
  if (!clipboard) {
    return;
  }

  const next = pasteRequirementFields(
    target,
    {
      requirement_expr: clipboard.requirementExpr,
      difficulty: clipboard.difficulty,
      option_scenarios: clipboard.optionScenarios
    },
    mode
  );
  if (!next) {
    notify('Could not combine: one of the requirements has a syntax error. Use overwrite instead.');
    return;
  }

  target.requirement_expr = next.requirement_expr;
  target.difficulty = next.difficulty;
  target.option_scenarios = next.option_scenarios;
  requirementRevision.value += 1;
  notify(message);
  onWorkspaceMutated();
}

function copyRequirement(edge: RouteEdge) {
  storeRequirement(edge, describeRouteEdge(edge, workspace.value.logicTokens), 'Movement requirement copied.');
}

function pasteRequirement(edge: RouteEdge, mode: RequirementPasteMode) {
  applyRequirement(
    edge,
    mode,
    mode === 'overwrite' ? 'Movement requirement replaced.' : 'Movement options added to the requirement.'
  );
}

function copyMoonRequirement(moon: MoonAccess) {
  storeRequirement(moon, describeMoonRequirement(moon, workspace.value.logicTokens), 'Moon requirement copied.');
}

function pasteMoonRequirement(moon: MoonAccess, mode: RequirementPasteMode) {
  applyRequirement(
    moon,
    mode,
    mode === 'overwrite' ? 'Moon requirement replaced.' : 'Options added to the moon requirement.'
  );
}

function toggleEditorMode() {
  setEditorMode(editorMode.value === 'logic' ? 'capture' : 'logic');
}

function setEditorMode(mode: EditorMode) {
  editorMode.value = mode;
  // Connecting nodes is a Logic Graph edit; the Capture Graph keeps the
  // structure read-only.
  if (mode === 'capture') {
    connectSource.value = '';
  }
}

function toggleDarkTheme() {
  isDark.value = !isDark.value;
}

// Path finder: press Path, click a start node, click an end node (a moon works
// as the end). The panel lists every distinct set of equipment that gets there,
// with redundant routes (ones that need everything another needs and more)
// dropped. The search runs on demand rather than as a computed so it does not
// make every node and edge of the workspace a reactive dependency.
type PathPick = { phase: 'start' | 'end' | 'done'; start: string; end: string };
const pathPick = ref<PathPick | null>(null);
const pathResult = shallowRef<PathSearchResult | null>(null);
const pathSelected = ref(0);
const pathExpanded = ref(-1);
const pathConsiderDifficulty = ref(true);
const pathScenario = ref('');
const pathScenarios = computed(() => {
  const start = pathPick.value?.start;
  const kingdom = (start && findNode(workspace.value, start)?.kingdom) || selectedKingdom.value;
  return availableScenariosForKingdom(workspace.value, kingdom);
});

function togglePathFinder() {
  if (pathPick.value) {
    closePathFinder();
    return;
  }
  connectSource.value = '';
  pathPick.value = { phase: 'start', start: '', end: '' };
  pathResult.value = null;
  notify('Click the start node.');
}

function closePathFinder() {
  pathPick.value = null;
  pathResult.value = null;
}

function repickPath() {
  pathPick.value = { phase: 'start', start: '', end: '' };
  pathResult.value = null;
}

function pickPathNode(id: string) {
  const pick = pathPick.value;
  if (!pick) {
    return;
  }
  if (pick.phase === 'start') {
    if (id.startsWith('moon:')) {
      notify('A moon can only be the end of a path. Pick a place to start from.');
      return;
    }
    pathPick.value = { phase: 'end', start: id, end: '' };
    notify('Now click the end node or moon.');
    return;
  }
  if (id === pick.start) {
    notify('Pick a different end node.');
    return;
  }
  pathPick.value = { phase: 'done', start: pick.start, end: id };
  pathSelected.value = 0;
  pathExpanded.value = -1;
  runPathSearch();
}

function runPathSearch() {
  const pick = pathPick.value;
  if (!pick || pick.phase !== 'done') {
    return;
  }
  pathResult.value = findPathAlternatives(toRaw(workspace.value), pick.start, pick.end, {
    considerDifficulty: pathConsiderDifficulty.value,
    scenario: pathScenario.value
  });
  if (pathSelected.value >= pathResult.value.alternatives.length) {
    pathSelected.value = 0;
  }
}

function togglePathDifficulty() {
  pathConsiderDifficulty.value = !pathConsiderDifficulty.value;
  pathSelected.value = 0;
  pathExpanded.value = -1;
  runPathSearch();
}

function setPathScenario(scenario: string) {
  pathScenario.value = scenario;
  pathSelected.value = 0;
  pathExpanded.value = -1;
  runPathSearch();
}

function selectPathAlternative(index: number) {
  pathSelected.value = index;
}

function expandPathAlternative(index: number) {
  pathSelected.value = index;
  pathExpanded.value = pathExpanded.value === index ? -1 : index;
}

const pathHighlight = computed(() => {
  const alternative = pathResult.value?.alternatives[pathSelected.value];
  if (!alternative || !pathPick.value) {
    return null;
  }
  const nodes = new Set<string>([pathPick.value.start]);
  const edges = new Set<string>();
  for (const step of alternative.steps) {
    nodes.add(step.from);
    nodes.add(step.to);
    edges.add(step.canvasEdgeId);
  }
  return { nodes, edges };
});

const pathEndpoints = computed(() =>
  pathPick.value ? { start: pathPick.value.start, end: pathPick.value.end } : null
);

const pathBannerText = computed(() => {
  const pick = pathPick.value;
  if (!pick) {
    return '';
  }
  if (pick.phase === 'start') {
    return 'Path: click the start node';
  }
  if (pick.phase === 'end') {
    return `Path from ${pathNodeLabel(pick.start)}: click the end node or moon`;
  }
  return '';
});

function pathNodeLabel(id: string): string {
  const shown = graph.value.nodes.find((node) => node.id === id);
  if (shown) {
    return shown.label;
  }
  if (id.startsWith('moon:')) {
    return findMoon(workspace.value, id)?.moon_name || id;
  }
  const node = findNode(workspace.value, id);
  return node ? `${node.display_name || node.node_id} (${node.stage})` : id;
}

const graph = computed(() => getGraphForStage(workspace.value, selectedStage.value, filters));

// The Capture Graph draws the Logic Graph's layout, with every connection and
// moon coloured by how far its capture rules are authored.
const captureErrorTargets = computed(() => new Set(
  issues.value
    .filter((issue) => issueEditorMode(issue) === 'capture' && issue.severity === 'error' && issue.stage && issue.targetId)
    .map((issue) => `${issue.stage}\0${issue.targetId}`)
));

const displayGraph = computed<{ nodes: GraphNode[]; edges: GraphEdge[] }>(() => {
  if (editorMode.value !== 'capture') {
    return graph.value;
  }
  const index = buildCaptureIndex(workspace.value);
  const nodeById = logicNodeIndex(workspace.value);
  const tokens = workspace.value.logicTokens;
  const statusFor = (target: ReturnType<typeof routeCaptureTarget>) => captureTargetStatus(
    workspace.value,
    target,
    index,
    captureErrorTargets.value.has(`${target.logicStage}\0${target.targetId}`)
  );
  const moonDecoration = (moon: MoonAccess) => {
    const statuses = (['local', 'state'] as const)
      .map((kind) => moonCaptureTarget(moon, kind))
      .filter((target): target is NonNullable<typeof target> => Boolean(target))
      .map(statusFor)
      .filter((status, position) => position === 0 || status.slots.length > 0);
    return decorationForStatuses(statuses, tokens);
  };
  const edges = graph.value.edges.map((edge) => {
    if (edge.kind === 'moon_access') {
      return { ...edge, decoration: moonDecoration(edge.sourceRow as MoonAccess) };
    }
    const rows = [edge.sourceRow, edge.reverseRow].filter(Boolean) as Array<typeof edge.reverseRow & object>;
    const statuses = rows.map((row) => statusFor(routeCaptureTarget(row, nodeById)));
    return { ...edge, decoration: decorationForStatuses(statuses, tokens) };
  });
  const nodes = graph.value.nodes.map((node) =>
    node.kind === 'moon'
      ? { ...node, decoration: moonDecoration(node.sourceRow as MoonAccess) }
      : node
  );
  return { nodes, edges };
});

// Sidebar badges in capture mode: errors, plus the captures still waiting for
// review in each map.
const captureStageCounts = computed<Record<string, IssueCountSummary>>(() => {
  if (editorMode.value !== 'capture') {
    return {};
  }
  const counts: Record<string, IssueCountSummary> = {};
  const bump = (stage: string, severity: keyof IssueCountSummary) => {
    counts[stage] = counts[stage] ?? { error: 0, warning: 0, info: 0 };
    counts[stage][severity] += 1;
  };
  for (const room of workspace.value.rooms) {
    counts[room.stage] = { error: 0, warning: 0, info: 0 };
  }
  for (const issue of issues.value) {
    if (issueEditorMode(issue) === 'capture' && issue.stage && issue.severity === 'error') {
      bump(issue.stage, 'error');
    }
  }
  const nodeById = logicNodeIndex(workspace.value);
  const index = buildCaptureIndex(workspace.value);
  for (const entry of captureReviewProgress(
    workspace.value,
    listCaptureTargets(workspace.value, nodeById),
    index
  ).values()) {
    for (let count = entry.reviewed; count < entry.total; count += 1) {
      bump(entry.logicStage, 'warning');
    }
  }
  return counts;
});

const sidebarCounts = computed(() =>
  editorMode.value === 'capture' ? captureStageCounts.value : stageVerificationCounts.value
);

// When the inspector jumps to a capture target, it asks for that direction.
const preferredCaptureTargetId = ref('');

function selectFromCaptureInspector(next: Selection, targetId?: string) {
  preferredCaptureTargetId.value = targetId ?? '';
  const moon = next.kind === 'moon' ? findMoon(workspace.value, next.id) : undefined;
  const edgeStage = next.kind === 'edge'
    ? findRouteConnection(workspace.value, next.id)?.forward.from_node_id
    : undefined;
  const stage = moon?.stage
    ?? (edgeStage ? findNode(workspace.value, edgeStage)?.stage : undefined);
  if (stage && stage !== selectedStage.value) {
    selectedStage.value = stage;
    nextTick(() => {
      selection.value = next;
    });
    return;
  }
  selection.value = next;
}

function onCaptureMutated(message: string) {
  notify(message);
  onWorkspaceMutated();
}

// validateWorkspace() and the per-room verifyStageMap() loop below both walk the
// *entire* game's worth of nodes/edges/moons (every kingdom, every room), not just
// what's on screen. As plain computed()s they used to re-run synchronously on every
// single keystroke/click anywhere in the app (any nested workspace mutation is a
// tracked dependency), which is what made small edits like toggling a token chip
// feel like a multi-second freeze. They're now plain refs that only get recomputed
// by a debounced scheduler (see scheduleValidation below), so rapid edits coalesce
// into one recompute shortly after you stop interacting instead of one per click.
const issues = ref<ValidationIssue[]>([]);
const stageVerificationCounts = ref<Record<string, IssueCountSummary>>({});

function recomputeValidation() {
  issues.value = validateWorkspace(workspace.value);

  const result: Record<string, IssueCountSummary> = {};
  // Compute kingdom reachability once and share it across every map so the badge
  // counts match the Map Verification panel (both run verifyStageMap).
  const kingdomReachable = computeKingdomReachableNodes(workspace.value);
  for (const room of workspace.value.rooms) {
    result[room.stage] = issueCounts(
      verifyStageMap(workspace.value, room.stage, { ...verificationOptions(), kingdomReachable })
    );
  }
  stageVerificationCounts.value = result;
}

let validationTimer: number | undefined;
function scheduleValidation() {
  window.clearTimeout(validationTimer);
  validationTimer = window.setTimeout(recomputeValidation, 400);
}

// The Logic Graph and Capture Gates tabs are separate workflows, so each only
// reports the issues it can actually act on. The other tab's count is surfaced
// as a hint so a problem never silently disappears just because you switched.
const activeIssues = computed(() => stageVerificationIssues.value ?? issues.value);
const displayedIssues = computed(() =>
  activeIssues.value.filter((issue) => issueEditorMode(issue) === editorMode.value)
);
const hiddenIssueCount = computed(
  () => activeIssues.value.length - displayedIssues.value.length
);
const otherModeLabel = computed(() => (editorMode.value === 'logic' ? 'Capture Graph' : 'Logic Graph'));
const validationTitle = computed(() => {
  const scope = editorMode.value === 'logic' ? 'Logic Graph' : 'Capture Graph';
  return stageVerificationIssues.value
    ? `Map Verification: ${selectedStage.value}`
    : `Validation - ${scope}`;
});
const counts = computed(() => issueCounts(displayedIssues.value));
const selectedId = computed(() => {
  if (selection.value.kind === 'none') {
    return '';
  }
  if (selection.value.kind === 'moon') {
    return moonNodeId(selection.value.id);
  }
  return selection.value.id;
});

let autosaveTimer: number | undefined;

function scheduleAutosave() {
  window.clearTimeout(autosaveTimer);
  autosaveTimer = window.setTimeout(() => saveAutosave(workspace.value), 450);
}

// The previous fix (debouncing the *heavy computed recalculation*) still left a
// `watch(workspace, ..., { deep: true })` in place. A deep watch on the whole
// workspace has to walk every field of every node/edge/moon in the *entire game*
// on every single edit just to notice something changed — that full-tree walk is
// what was still eating ~2s per click, even with the recompute itself debounced.
//
// Almost every edit happens in one of two ways:
//  1. Structural changes (add/delete/connect/move/reset/import/load) — these all
//     already go through named functions below, so they can just call
//     onWorkspaceMutated() directly. No watcher needed for these at all.
//  2. In-place field edits (name, notes, requirement, difficulty, effort, ...) via
//     v-model in the Inspector/RequirementEditor — these mutate whatever row is
//     currently selected. Instead of deep-watching the whole game, we only need to
//     deep-watch the one (or two, for a route pair) row objects currently open in
//     the Inspector. That's a handful of fields, not the whole dataset, so it's
//     effectively instant regardless of how large the workspace is.
function onWorkspaceMutated() {
  const keepStageVerificationOpen = stageVerificationIssues.value !== null && Boolean(selectedStage.value);
  stageVerificationIssues.value = keepStageVerificationOpen ? verifySelectedStage() : null;
  scheduleAutosave();
  scheduleValidation();
  if (pathResult.value) {
    schedulePathSearch();
  }
}

let pathSearchTimer: number | undefined;
function schedulePathSearch() {
  window.clearTimeout(pathSearchTimer);
  pathSearchTimer = window.setTimeout(runPathSearch, 400);
}

const editableRows = computed(() => {
  if (selection.value.kind === 'node') {
    const node = findNode(workspace.value, selection.value.id);
    return node ? [node] : [];
  }
  if (selection.value.kind === 'edge') {
    const connection = findRouteConnection(workspace.value, selection.value.id);
    if (!connection) {
      return [];
    }
    return connection.reverse ? [connection.forward, connection.reverse] : [connection.forward];
  }
  if (selection.value.kind === 'moon') {
    const moon = findMoon(workspace.value, selection.value.id);
    return moon ? [moon] : [];
  }
  return [];
});

// editableRows also re-evaluates when the *selection* moves to a different row,
// and simply selecting something is not an edit: letting that through made every
// click on the canvas re-run autosave and the whole-workspace validation pass.
// Only fire when the rows we were already watching had a field change.
let watchedRows: object[] = [];
watch(
  editableRows,
  (rows) => {
    const sameRows =
      rows.length === watchedRows.length && rows.every((row, index) => row === watchedRows[index]);
    watchedRows = rows;
    if (sameRows) {
      onWorkspaceMutated();
    }
  },
  { deep: true }
);

// Pulls saves/kingdoms/*.json in on page load so the kingdom snapshots are there
// without pressing Load. The browser autosave still wins for a kingdom whose
// unsaved edits are newer than its file on disk -- a refresh must never throw
// away work that was never written out. A snapshot saved after the autosave
// (someone else's commit, a git pull) does win, which is the point.
async function restoreKingdomSnapshots(autosavedAt: string): Promise<number> {
  const snapshots = await loadAllKingdomSnapshots();
  const template = createDefaultWorkspace();
  let restored = 0;

  for (const snapshot of snapshots) {
    if (!snapshot.kingdom) {
      continue;
    }
    if (autosavedAt && snapshot.savedAt && snapshot.savedAt <= autosavedAt) {
      continue;
    }
    workspace.value = mergeKingdomWorkspace(
      workspace.value,
      syncWorkspaceWithTemplate(snapshot.workspace, template),
      snapshot.kingdom
    );
    restored += 1;
  }

  return restored;
}

onMounted(async () => {
  let autosavedAt = '';
  try {
    const autosave = loadAutosave();
    if (autosave) {
      workspace.value = syncWorkspaceWithTemplate(autosave.workspace, createDefaultWorkspace());
      autosavedAt = autosave.savedAt ?? '';
      notify('Autosave restored and synced with latest templates.');
    }
  } catch {
    notify('Autosave was ignored because it could not be read.');
  }

  chooseInitialArea();
  recomputeValidation();

  try {
    const restored = await restoreKingdomSnapshots(autosavedAt);
    if (restored > 0) {
      chooseInitialArea();
      recomputeValidation();
      notify(`Loaded ${restored} kingdom${restored === 1 ? '' : 's'} from saves/kingdoms.`);
    }
  } catch {
    notify('Saved kingdom layouts could not be loaded automatically.');
  }
});

watch(selectedKingdom, () => {
  const firstRoom = listRoomsForKingdom(workspace.value, selectedKingdom.value)[0];
  if (firstRoom) {
    selectedStage.value = firstRoom.stage;
  }
  selection.value = { kind: 'none' };
});

watch(selectedStage, () => {
  const keepStageVerificationOpen = stageVerificationIssues.value !== null && Boolean(selectedStage.value);
  selection.value = { kind: 'none' };
  stageVerificationIssues.value = keepStageVerificationOpen
    ? verifySelectedStage()
    : null;
});

watch(
  () => filters.showRawAnchors,
  () => {
    if (stageVerificationIssues.value !== null && selectedStage.value) {
      stageVerificationIssues.value = verifySelectedStage();
    }
  }
);

function chooseInitialArea() {
  const kingdoms = listKingdoms(workspace.value);
  selectedKingdom.value = selectedKingdom.value && kingdoms.includes(selectedKingdom.value)
    ? selectedKingdom.value
    : kingdoms[0] ?? '';

  const rooms = listRoomsForKingdom(workspace.value, selectedKingdom.value);
  selectedStage.value = selectedStage.value && rooms.some((room) => room.stage === selectedStage.value)
    ? selectedStage.value
    : rooms[0]?.stage ?? '';
}

function notify(message: string) {
  toast.value = message;
  window.setTimeout(() => {
    if (toast.value === message) {
      toast.value = '';
    }
  }, 2800);
}

function verificationOptions() {
  return { includeRawAnchors: filters.showRawAnchors };
}

function verifySelectedStage(): ValidationIssue[] {
  return verifyStageMap(workspace.value, selectedStage.value, verificationOptions());
}

function selectGraphItem(kind: 'node' | 'edge' | 'moon', id: string) {
  if (kind === 'edge' && id.startsWith('moon_edge:')) {
    selection.value = { kind: 'moon', id: id.replace('moon_edge:', '') };
    return;
  }

  if (kind === 'moon') {
    selection.value = { kind: 'moon', id: id.replace(/^moon:/, '') };
    return;
  }

  selection.value = { kind, id };
}

// Clicking a validation issue jumps to and flashes the related graph element:
// switches kingdom/map if needed, selects it, and pulses the node on the canvas.
async function focusIssue(issue: ValidationIssue) {
  let targetStage = '';
  let targetKingdom = '';
  let sel: Selection = { kind: 'none' };
  let flashNodeId = '';

  if (issue.table === 'moonAccess') {
    const moon = findMoon(workspace.value, issue.rowId);
    if (moon) {
      targetStage = moon.stage;
      targetKingdom = moon.kingdom;
      sel = { kind: 'moon', id: moonRowKey(moon) };
      flashNodeId = moonNodeId(moonRowKey(moon));
      filters.showMoons = true;
    }
  } else if (issue.table === 'routeEdges') {
    // edge_user_NNNN repeats across kingdoms, so prefer the row in the kingdom the
    // issue named; otherwise the jump can land on an unrelated route.
    const edge = issue.kingdom
      ? workspace.value.routeEdges.find(
          (row) => row.edge_id === issue.rowId && row.kingdom === issue.kingdom
        ) ?? findEdge(workspace.value, issue.rowId)
      : findEdge(workspace.value, issue.rowId);
    const endpoint = edge && (findNode(workspace.value, edge.from_node_id) ?? findNode(workspace.value, edge.to_node_id));
    if (edge && endpoint) {
      targetStage = endpoint.stage;
      targetKingdom = endpoint.kingdom;
      // Select by the canonical pair so merged doors open the connection the
      // canvas actually draws.
      sel = { kind: 'edge', id: routeConnectionIdForEdge(workspace.value, edge) };
      flashNodeId = endpoint.node_id;
    }
  } else if (issueEditorMode(issue) === 'capture') {
    setEditorMode('capture');
    const target = issue.stage && issue.targetId
      ? findCaptureTarget(
        workspace.value,
        logicNodeIndex(workspace.value),
        issue.kingdom ?? '',
        issue.stage,
        issue.targetId
      )
      : undefined;
    targetStage = issue.stage ?? '';
    targetKingdom = issue.kingdom ?? '';
    if (target?.moon) {
      targetStage = target.moon.stage;
      sel = { kind: 'moon', id: moonRowKey(target.moon) };
      flashNodeId = moonNodeId(moonRowKey(target.moon));
      filters.showMoons = true;
    } else if (target?.edge) {
      const endpoint = findNode(workspace.value, target.edge.from_node_id);
      targetStage = endpoint?.stage ?? targetStage;
      sel = { kind: 'edge', id: routeConnectionIdForEdge(workspace.value, target.edge) };
      flashNodeId = target.edge.from_node_id;
    }
    preferredCaptureTargetId.value = issue.targetId ?? '';
  } else {
    const node = findNode(workspace.value, issue.rowId);
    if (node) {
      targetStage = node.stage;
      targetKingdom = node.kingdom;
      sel = { kind: 'node', id: node.node_id };
      flashNodeId = node.node_id;
      if (isExcludedNodeRow(node)) {
        filters.showExcluded = true;
      }
    } else {
      // Stage-level issue (rowId is a stage): just navigate to that map.
      const room = getRoom(workspace.value, issue.rowId);
      if (room) {
        targetStage = room.stage;
        targetKingdom = room.kingdom;
      }
    }
  }

  if (!targetStage) {
    return;
  }

  if (targetKingdom && selectedKingdom.value !== targetKingdom) {
    selectedKingdom.value = targetKingdom;
    await nextTick();
  }
  if (selectedStage.value !== targetStage) {
    selectedStage.value = targetStage;
    await nextTick();
  }

  selection.value = sel;
  if (flashNodeId) {
    await nextTick();
    focusTarget.value = { id: flashNodeId, nonce: ++focusNonce };
  }
}

function isExcludedNodeRow(node: { node_id: string; status?: string }): boolean {
  return node.status === 'excluded';
}

function activateNode(id: string) {
  if (pathPick.value && pathPick.value.phase !== 'done') {
    pickPathNode(id);
    return;
  }
  if (!connectSource.value) {
    return;
  }

  const room = getRoom(workspace.value, selectedStage.value);
  if (!room) {
    return;
  }

  if (id === connectSource.value) {
    notify('Pick a different target node.');
    return;
  }

  if (id.startsWith('moon:')) {
    const moon = connectMoonToNode(workspace.value, id, connectSource.value);
    connectSource.value = '';
    if (moon) {
      selection.value = { kind: 'moon', id: moonRowKey(moon) };
      notify('Moon access connected.');
      onWorkspaceMutated();
    }
    return;
  }

  const alreadyLinked = !!findRouteEdgeBetween(workspace.value, connectSource.value, id);
  const edge = createRouteEdge(workspace.value, connectSource.value, id, room);
  connectSource.value = '';
  // Select by the canonical pair so the inspector opens the same connection the
  // canvas draws, even when one end is a merged door side.
  selection.value = { kind: 'edge', id: routeConnectionIdForEdge(workspace.value, edge) };
  notify(alreadyLinked ? 'These nodes were already connected in that direction.' : 'Connection created.');
  onWorkspaceMutated();
}

function updateNodePosition(id: string, position: Position) {
  workspace.value.nodePositions[id] = position;
  scheduleAutosave();
}

function addPlace() {
  const room = getRoom(workspace.value, selectedStage.value);
  if (!room) {
    return;
  }

  const node = createCustomNode(workspace.value, room);
  filters.search = '';
  selection.value = { kind: 'node', id: node.node_id };
  notify('Place added.');
  onWorkspaceMutated();
}

function startConnect(nodeId: string) {
  pathPick.value = null;
  pathResult.value = null;
  connectSource.value = nodeId;
  selection.value = { kind: 'node', id: nodeId };
  notify('Choose a target node or moon.');
}

function createReverse(connectionId: string) {
  const connection = findRouteConnection(workspace.value, connectionId);
  if (!connection || connection.reverse) {
    return;
  }

  const reverse = createReverseEdge(workspace.value, connection.forward);
  selection.value = { kind: 'edge', id: routeConnectionIdForEdge(workspace.value, reverse) };
  notify('Reverse route created with its own requirements.');
  onWorkspaceMutated();
}

function removeEdge(connectionId: string) {
  if (!window.confirm('Delete this connection and all direction rows?')) {
    return;
  }

  if (deleteRouteConnection(workspace.value, connectionId)) {
    selection.value = { kind: 'none' };
    notify('Connection deleted.');
    onWorkspaceMutated();
  }
}

// Removes one duplicate row without touching the rest of the connection. The
// canvas cannot offer this: every row for a node pair draws as the same line, so
// the inspector's duplicate list is the only place they can be told apart.
function removeEdgeRow(connectionId: string, edgeId: string) {
  if (deleteRouteEdgeRow(workspace.value, connectionId, edgeId)) {
    notify(`Removed duplicate row ${edgeId}.`);
    onWorkspaceMutated();
  }
}

function removeNode(nodeId: string) {
  if (!window.confirm('Delete this place and its routes?')) {
    return;
  }

  if (deleteCustomNode(workspace.value, nodeId)) {
    selection.value = { kind: 'none' };
    notify('Place deleted.');
    onWorkspaceMutated();
  }
}

function verifyCurrentStage() {
  stageVerificationIssues.value = verifySelectedStage();
  showValidation.value = true;

  const stageCounts = issueCounts(stageVerificationIssues.value);
  if (stageCounts.error === 0 && stageCounts.warning === 0) {
    notify('Map verification passed.');
    return;
  }

  notify(`Map verification found ${stageCounts.error} errors and ${stageCounts.warning} warnings.`);
}

function toggleWorkspaceValidation() {
  stageVerificationIssues.value = null;
  showValidation.value = !showValidation.value;
}

async function arrangeCurrentStage() {
  arrangeLayoutForStage(workspace.value, selectedStage.value);
  scheduleAutosave();
  await nextTick();
  graphCanvas.value?.fitLayout();
  notify('Area arranged into related clusters.');
}

async function arrangeCurrentStageAsMap() {
  arrangeMapLayoutForStage(workspace.value, selectedStage.value);
  scheduleAutosave();
  await nextTick();
  graphCanvas.value?.fitLayout();
  notify('Area arranged using extracted coordinates.');
}

async function saveSnapshot() {
  try {
    const fileName = await saveKingdomSnapshot(workspace.value, selectedKingdom.value);
    notify(`Saved ${selectedKingdom.value} to ${fileName}.`);
  } catch (error) {
    notify((error as Error).message);
  }
}

async function loadSnapshot() {
  try {
    const project = await loadKingdomSnapshot(selectedKingdom.value);
    const loadedWorkspace = syncWorkspaceWithTemplate(project.workspace, createDefaultWorkspace());
    workspace.value = mergeKingdomWorkspace(workspace.value, loadedWorkspace, selectedKingdom.value);
    chooseInitialArea();
    recomputeValidation();
    scheduleAutosave();
    notify(`Loaded ${selectedKingdom.value} and synced with latest templates.`);
  } catch (error) {
    notify((error as Error).message);
  }
}

async function importProject(file: File) {
  try {
    const project = parseProject(await file.text());
    workspace.value = syncWorkspaceWithTemplate(project.workspace, createDefaultWorkspace());
    chooseInitialArea();
    recomputeValidation();
    scheduleAutosave();
    notify(`Imported ${file.name} and synced with latest templates.`);
  } catch (error) {
    notify((error as Error).message);
  }
}

function startResize(event: MouseEvent) {
  event.preventDefault();
  const startX = event.clientX;
  const startWidth = sidebarWidth.value;

  function onMove(e: MouseEvent) {
    const next = startWidth + (e.clientX - startX);
    sidebarWidth.value = Math.max(200, Math.min(next, 640));
  }

  function onUp() {
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
  }

  document.addEventListener('mousemove', onMove);
  document.addEventListener('mouseup', onUp);
}

function resetCurrentMap() {
  if (!selectedStage.value) {
    return;
  }

  if (!window.confirm(`Reset only ${selectedStage.value} to the generated template data?`)) {
    return;
  }

  const template = createDefaultWorkspace();
  if (!resetStageFromTemplate(workspace.value, template, selectedStage.value)) {
    notify('No template data found for this map.');
    return;
  }

  selection.value = { kind: 'none' };
  connectSource.value = '';
  filters.search = '';
  notify('Current map restored from template data.');
  onWorkspaceMutated();
}

</script>

<template>
  <div class="app-shell" :style="{ '--sidebar-width': `${sidebarWidth}px` }">
    <Sidebar
      :workspace="workspace"
      :selected-kingdom="selectedKingdom"
      :selected-stage="selectedStage"
      :verification-counts="sidebarCounts"
      @select-kingdom="selectedKingdom = $event"
      @select-stage="selectedStage = $event"
      @add-node="addPlace"
      @save-snapshot="saveSnapshot"
      @load-snapshot="loadSnapshot"
      @export-project="downloadProject(workspace)"
      @export-csv="downloadEditableCsvs(workspace)"
      @import-project="importProject"
    />

    <div class="sidebar-resize" @mousedown="startResize"></div>

    <main class="main-workspace">
      <header class="toolbar">
        <div class="toolbar-title">
          <strong>{{ selectedKingdom }}</strong>
          <span>{{ selectedStage }}</span>
        </div>

        <div class="mode-switch" role="tablist" aria-label="Editor mode">
          <button
            type="button"
            role="tab"
            :aria-selected="editorMode === 'logic'"
            :class="{ active: editorMode === 'logic' }"
            @click="setEditorMode('logic')"
          >
            Logic Graph
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="editorMode === 'capture'"
            :class="{ active: editorMode === 'capture' }"
            @click="setEditorMode('capture')"
          >
            Capture Graph
          </button>
        </div>

        <label class="search-box">
          <Search :size="17" />
          <input v-model="filters.search" type="search" placeholder="Find nodes, moons, routes" />
        </label>

        <button
          type="button"
          class="toolbar-button"
          :class="{ active: filters.showMoons }"
          title="Toggle moon nodes"
          @click="filters.showMoons = !filters.showMoons"
        >
          <Eye v-if="filters.showMoons" :size="17" />
          <EyeOff v-else :size="17" />
          Moons
        </button>
        <button
          type="button"
          class="toolbar-button"
          :class="{ active: filters.showExcluded }"
          title="Toggle excluded/commented-out entrances"
          @click="filters.showExcluded = !filters.showExcluded"
        >
          <Eye :size="17" />
          Excluded
        </button>
        <button
          type="button"
          class="toolbar-button"
          :class="{ active: filters.showRawAnchors }"
          title="Toggle raw StageData transition anchors"
          @click="filters.showRawAnchors = !filters.showRawAnchors"
        >
          <Eye v-if="filters.showRawAnchors" :size="17" />
          <EyeOff v-else :size="17" />
          Raw
        </button>
        <button
          v-if="editorMode === 'logic'"
          type="button"
          class="toolbar-button"
          :class="{ active: Boolean(connectSource) }"
          title="Create a directed route from the selected source"
          @click="closePathFinder(); connectSource = selection.kind === 'node' ? selectedId : connectSource"
        >
          <Cable :size="17" />
          Connect
        </button>
        <button
          type="button"
          class="toolbar-button"
          :class="{ active: Boolean(pathPick) }"
          title="Find paths: click a start node, then an end node or moon, to list every distinct set of equipment that gets there"
          @click="togglePathFinder"
        >
          <Route :size="17" />
          Path
        </button>
        <button
          v-if="editorMode === 'logic'"
          type="button"
          class="toolbar-button"
          title="Reset current map to template data"
          @click="resetCurrentMap"
        >
          <RotateCcw :size="17" />
          Reset Map
        </button>
        <button type="button" class="toolbar-button" title="Cluster related nodes" @click="arrangeCurrentStage">
          <LayoutGrid :size="17" />
          Arrange
        </button>
        <button
          type="button"
          class="toolbar-button"
          title="Arrange using extracted in-game coordinates"
          @click="arrangeCurrentStageAsMap"
        >
          <Map :size="17" />
          Map
        </button>
        <button
          v-if="editorMode === 'logic'"
          type="button"
          class="toolbar-button"
          title="Verify the selected map logic"
          @click="verifyCurrentStage"
        >
          <ShieldCheck :size="17" />
          Verify
        </button>
        <button
          type="button"
          class="validation-pill"
          :class="{ error: counts.error > 0, warning: counts.error === 0 && counts.warning > 0 }"
          :title="`${validationTitle}${hiddenIssueCount ? ` (${hiddenIssueCount} more under ${otherModeLabel})` : ''}`"
          @click="toggleWorkspaceValidation"
        >
          <CheckCircle2 v-if="counts.error === 0 && counts.warning === 0" :size="17" />
          <AlertTriangle v-else :size="17" />
          {{ counts.error }} / {{ counts.warning }} / {{ counts.info }}
        </button>

        <button type="button" class="toolbar-button" title="Toggle dark theme" @click="toggleDarkTheme">
          <Moon v-if="!isDark" :size="17" />
          <Sun v-else :size="17" />
        </button>
      </header>

      <div v-if="connectSource && editorMode === 'logic'" class="connect-banner">
        <Cable :size="17" />
        <span>Source: {{ connectSource }}</span>
        <button type="button" title="Cancel connection" @click="connectSource = ''">
          <X :size="16" />
        </button>
      </div>

      <div v-if="pathBannerText" class="connect-banner path-banner">
        <Route :size="17" />
        <span>{{ pathBannerText }}</span>
        <button type="button" title="Cancel path finder" @click="closePathFinder">
          <X :size="16" />
        </button>
      </div>

      <section class="work-area">
        <GraphCanvas
          ref="graphCanvas"
          :nodes="displayGraph.nodes"
          :edges="displayGraph.edges"
          :selected-id="selectedId"
          :connect-source="editorMode === 'logic' ? connectSource : ''"
          :focus="focusTarget"
          :capture-mode="editorMode === 'capture'"
          :path-highlight="pathHighlight"
          :path-endpoints="pathEndpoints"
          @select="selectGraphItem"
          @activate-node="activateNode"
          @update-position="updateNodePosition"
        >
          <template #overlay>
            <PathFinderPanel
              v-if="pathResult"
              :result="pathResult"
              :tokens="workspace.logicTokens"
              :stage="selectedStage"
              :selected-index="pathSelected"
              :expanded-index="pathExpanded"
              :consider-difficulty="pathConsiderDifficulty"
              :scenario="pathScenario"
              :scenarios="pathScenarios"
              :node-labels="pathNodeLabel"
              @select="selectPathAlternative"
              @expand="expandPathAlternative"
              @toggle-difficulty="togglePathDifficulty"
              @set-scenario="setPathScenario"
              @repick="repickPath"
              @close="closePathFinder"
            />
            <div v-if="editorMode === 'capture' && !pathResult" class="capture-legend">
              <span><i class="todo" /> Needs review</span>
              <span><i class="ready" /> Ready</span>
              <span><i class="extra" /> Alternatives or locks only</span>
              <span><i class="error" /> Has errors</span>
              <span><i class="empty" /> Nothing yet</span>
            </div>
          </template>
        </GraphCanvas>
        <CaptureInspector
          v-if="editorMode === 'capture'"
          :workspace="workspace"
          :selection="selection"
          :stage="selectedStage"
          :issues="issues.filter((issue) => issueEditorMode(issue) === 'capture')"
          :preferred-target-id="preferredCaptureTargetId"
          @mutated="onCaptureMutated"
          @select="selectFromCaptureInspector"
        />
        <InspectorPanel
          v-else
          :workspace="workspace"
          :selection="selection"
          :stage="selectedStage"
          :visible-nodes="graph.nodes"
          :requirement-clipboard="requirementClipboard"
          :requirement-revision="requirementRevision"
          @copy-requirement="copyRequirement"
          @paste-requirement="pasteRequirement"
          @copy-moon-requirement="copyMoonRequirement"
          @paste-moon-requirement="pasteMoonRequirement"
          @create-reverse="createReverse"
          @delete-edge-row="removeEdgeRow"
          @delete-edge="removeEdge"
          @delete-node="removeNode"
          @start-connect="startConnect"
        />
        <ValidationDrawer
          v-if="showValidation"
          :issues="displayedIssues"
          :title="validationTitle"
          :hidden-count="hiddenIssueCount"
          :hidden-label="otherModeLabel"
          @focus="focusIssue"
          @show-hidden="toggleEditorMode"
        />
      </section>
    </main>

    <div v-if="toast" class="toast">{{ toast }}</div>
  </div>
</template>
