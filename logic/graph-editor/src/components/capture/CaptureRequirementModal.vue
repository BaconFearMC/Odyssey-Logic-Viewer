<script setup lang="ts">
import { computed, ref } from 'vue';
import { ArrowLeftRight, Ban, Lock, Trash2, X } from '@lucide/vue';
import ModalShell from '../ModalShell.vue';
import CapturePicker from './CapturePicker.vue';
import ConjunctionPicker from './ConjunctionPicker.vue';
import ObjectInventoryTable from './ObjectInventoryTable.vue';
import PlacementMiniMap from './PlacementMiniMap.vue';
import { CATEGORY_GROUPS, groupForPlacement, type CaptureEditRequest, type InventoryFilters, type InventoryRow } from './inventory';
import { captureTokenForPlacement, categoryForPlacement, enemyRuleByPlacement, friendlyNameForPlacement } from '../../data/enemySwapData';
import {
  alternativesBlockedReason,
  applicableScenarios,
  buildCaptureIndex,
  buildPlacementContext,
  captureReviewProgress,
  captureTargetLabel,
  captureTokenSet,
  deleteCaptureRequirement,
  describeCountRule,
  describeScenarioSet,
  distanceToAnchors,
  findPlacement,
  listCaptureTargets,
  logicCaptureSlots,
  placementAvailabilityFor,
  placementKey,
  placementScenarios,
  placementsInLogicStage,
  placementWorldPosition,
  requirementObjects,
  saveAlternativeCapture,
  saveLogicCapture,
  scenarioCoverage,
  setTargetLocks,
  targetAnchors,
  targetLocks,
  targetRequirementModel,
  tokenDisplayName,
  usesCount,
  type PlacementAvailability
} from '../../lib/captureGraph';
import { scenariosForOption } from '../../lib/optionScenarios';
import { isNodeRequirementAtom, parseRequirementExpression } from '../../lib/requirements';
import { routeDifficultyForOption, routeDifficultyLabel, ROUTE_DIFFICULTY_LEVELS } from '../../lib/routeDifficulty';
import { availableScenariosForKingdom, logicNodeIndex } from '../../lib/workspace';
import type { CaptureMatchMode, CaptureRequirement, EnemySwapPlacement, LogicWorkspace } from '../../lib/types';

const props = defineProps<{
  workspace: LogicWorkspace;
  request: CaptureEditRequest;
}>();

const emit = defineEmits<{
  close: [];
  saved: [message: string];
}>();

const target = props.request.target;
const nodeById = logicNodeIndex(props.workspace);
// Snapshot the surrounding state once: the dialog edits a draft, so the rest of
// the workspace does not change underneath it.
const index = buildCaptureIndex(props.workspace);
const progress = captureReviewProgress(props.workspace, listCaptureTargets(props.workspace, nodeById), index);
const context = buildPlacementContext(index, progress);
const model = targetRequirementModel(props.workspace, target);
const captureTokens = captureTokenSet(props.workspace.logicTokens);
const availableScenarios = availableScenariosForKingdom(props.workspace, target.kingdom);
const availableScenarioNumbers = availableScenarios.map(Number).filter(Number.isInteger);
const anchors = targetAnchors(target, nodeById);
const targetLabel = captureTargetLabel(target, nodeById);
const logicCaptures = logicCaptureSlots(props.workspace, target, index, model, captureTokens).map((slot) => slot.token);

const existingAlternative: CaptureRequirement | undefined = props.request.mode === 'alternative' && props.request.requirementId
  ? props.workspace.captureRequirements.find((row) => row.requirement_id === (props.request as { requirementId: string }).requirementId)
  : undefined;
const existingLogic: CaptureRequirement | undefined = props.request.mode === 'logic'
  ? logicCaptureSlots(props.workspace, target, index, model, captureTokens)
    .find((slot) => slot.token === (props.request as { token: string }).token)?.requirement
  : undefined;
const existing = existingAlternative ?? existingLogic;

const mode = props.request.mode;
const captureToken = ref(
  props.request.mode === 'logic'
    ? props.request.token
    : existingAlternative?.capture_token ?? (props.request.mode === 'alternative' ? props.request.token ?? '' : '')
);
const difficulty = ref(existingAlternative?.difficulty || 'casual');
const scenarioSelection = ref<string[]>(
  existingAlternative?.option_scenarios.trim()
    ? scenariosForOption(existingAlternative.option_scenarios, 0, availableScenarios)
    : [...availableScenarios]
);
const initialExtra = parseRequirementExpression(
  existingAlternative?.extra_requirement_expr ?? '',
  props.workspace.logicTokens.map((token) => token.token)
);
const extraTokens = ref<string[]>(
  (initialExtra.alternatives[0] ?? []).filter((atom) => !isNodeRequirementAtom(atom))
);
const extraNodes = ref<string[]>(initialExtra.nodeAlternatives[0] ?? []);
const matchMode = ref<CaptureMatchMode>(existing?.match_mode ?? 'any');
const minimumCount = ref(existing?.minimum_count || '1');
const notes = ref(existing?.notes ?? '');

const initialKeys = mode === 'lock'
  ? targetLocks(index, target).map((lock) => placementKey(lock.placement_stage, lock.object_id))
  : existing
    ? requirementObjects(index, existing.requirement_id).map((object) => placementKey(object.placement_stage, object.object_id))
    : [];
const selectedKeys = ref(new Set<string>(initialKeys));
const lockNotes = new Map(
  targetLocks(index, target).map((lock) => [placementKey(lock.placement_stage, lock.object_id), lock.notes])
);
const hoveredKey = ref('');

const captureName = computed(() => captureToken.value
  ? tokenDisplayName(props.workspace.logicTokens, captureToken.value)
  : 'a capture');

function draftSnapshot(): string {
  return JSON.stringify({
    token: captureToken.value,
    difficulty: difficulty.value,
    scenarios: [...scenarioSelection.value].sort(),
    extraTokens: extraTokens.value,
    extraNodes: extraNodes.value,
    matchMode: matchMode.value,
    minimumCount: usesCount(matchMode.value) ? minimumCount.value : '',
    notes: notes.value,
    keys: [...selectedKeys.value].sort()
  });
}
const initialSnapshot = draftSnapshot();
const dirty = computed(() => draftSnapshot() !== initialSnapshot);

// ---- Inventory ------------------------------------------------------------

const stagePlacements = placementsInLogicStage(target.logicStage);
const membershipByPlacement = new Map<string, string[]>();
for (const row of props.workspace.captureRequirements) {
  if (row.logic_stage !== target.logicStage || row.requirement_id === existing?.requirement_id) {
    continue;
  }
  for (const object of requirementObjects(index, row.requirement_id)) {
    const key = placementKey(object.placement_stage, object.object_id);
    const list = membershipByPlacement.get(key) ?? [];
    list.push(tokenDisplayName(props.workspace.logicTokens, row.capture_token));
    membershipByPlacement.set(key, list);
  }
}

const baseRows = stagePlacements.map((placement) => {
  const position = placementWorldPosition(placement);
  return {
    key: placementKey(placement.stage, placement.object_id),
    placement,
    name: friendlyNameForPlacement(placement),
    category: categoryForPlacement(placement),
    vanillaToken: captureTokenForPlacement(placement),
    scenarios: describeScenarioSet(placementScenarios(placement)),
    position,
    distance: distanceToAnchors(position, anchors)
  };
});

function availabilityFor(placement: EnemySwapPlacement): PlacementAvailability {
  if (mode === 'lock') {
    const rule = enemyRuleByPlacement.get(placementKey(placement.stage, placement.object_id));
    return !rule || rule.policy === 'keep'
      ? { usable: true, vanilla: true, note: 'Never randomized anyway; locking only documents the dependency.' }
      : { usable: true, vanilla: true };
  }
  if (!captureToken.value) {
    return { usable: false, reason: 'Choose a capture first.' };
  }
  return placementAvailabilityFor(placement, captureToken.value, context);
}

const rows = computed<InventoryRow[]>(() => baseRows.map((row) => {
  const locks = context.lockedPlacements.get(row.key) ?? [];
  const usedBy = membershipByPlacement.get(row.key);
  let note: string | undefined;
  if (mode === 'lock' && usedBy?.length) {
    note = `Also listed for ${[...new Set(usedBy)].join(', ')}`;
  } else if (mode !== 'lock' && locks.length > 0 && captureTokenForPlacement(row.placement) === captureToken.value) {
    note = 'Locked, so it always stays as it is';
  }
  return { ...row, availability: availabilityFor(row.placement), note };
}));

const selectedGroups = new Set(
  initialKeys
    .map((key) => {
      const [stage, objectId] = key.split('::');
      const placement = findPlacement(stage, objectId);
      return placement ? groupForPlacement(placement) : '';
    })
    .filter(Boolean)
);
const filters = ref<InventoryFilters>({
  search: '',
  groups: mode === 'lock'
    ? CATEGORY_GROUPS.map((group) => group.id)
    : [...new Set(['capture', 'enemy', ...selectedGroups])],
  selectedOnly: false,
  usableOnly: false,
  scenario: 0,
  sort: anchors.length > 0 ? 'distance' : 'name'
});

const visibleRows = computed(() => {
  const search = filters.value.search.trim().toLowerCase();
  const shown = rows.value.filter((row) => {
    const selected = selectedKeys.value.has(row.key);
    if (!selected && !filters.value.groups.includes(groupForPlacement(row.placement))) {
      return false;
    }
    if (filters.value.selectedOnly && !selected) {
      return false;
    }
    if (filters.value.usableOnly && !selected && !row.availability.usable) {
      return false;
    }
    if (filters.value.scenario > 0) {
      const scenarios = placementScenarios(row.placement);
      if (scenarios && !scenarios.has(filters.value.scenario)) {
        return false;
      }
    }
    return !search
      || `${row.name} ${row.placement.object_id} ${row.placement.unit_config_name} ${row.vanillaToken} ${row.placement.stage}`
        .toLowerCase()
        .includes(search);
  });
  const byName = (left: InventoryRow, right: InventoryRow) =>
    left.name.localeCompare(right.name) || left.placement.object_id.localeCompare(right.placement.object_id, undefined, { numeric: true });
  if (filters.value.sort === 'distance') {
    shown.sort((left, right) =>
      (left.distance ?? Infinity) - (right.distance ?? Infinity) || byName(left, right));
  } else if (filters.value.sort === 'object') {
    shown.sort((left, right) =>
      left.placement.object_id.localeCompare(right.placement.object_id, undefined, { numeric: true }));
  } else {
    shown.sort(byName);
  }
  return shown;
});

function toggle(key: string) {
  const next = new Set(selectedKeys.value);
  if (next.has(key)) {
    next.delete(key);
  } else {
    const row = rows.value.find((candidate) => candidate.key === key);
    if (!row || !row.availability.usable) {
      return;
    }
    next.add(key);
  }
  selectedKeys.value = next;
}

function selectShown() {
  const next = new Set(selectedKeys.value);
  for (const row of visibleRows.value) {
    if (row.availability.usable) {
      next.add(row.key);
    }
  }
  selectedKeys.value = next;
}

function selectVanilla() {
  const next = new Set(selectedKeys.value);
  for (const row of rows.value) {
    if (captureToken.value && row.vanillaToken === captureToken.value && row.availability.usable) {
      next.add(row.key);
    }
  }
  selectedKeys.value = next;
}

// ---- Rule --------------------------------------------------------------------

const selectedPlacements = computed(() => [...selectedKeys.value]
  .map((key) => rows.value.find((row) => row.key === key))
  .filter((row): row is InventoryRow => Boolean(row)));

const slotOptionIndices = computed(() => mode === 'logic'
  ? logicCaptureSlots(props.workspace, target, index, model, captureTokens)
    .find((slot) => slot.token === captureToken.value)?.optionIndices ?? []
  : []);

const logicOptions = computed(() => {
  if (model.mode !== 'custom') {
    return [];
  }
  return model.alternatives.map((alternative, optionIndex) => ({
    optionIndex,
    tokens: alternative,
    nodes: model.nodeAlternatives[optionIndex] ?? [],
    difficulty: routeDifficultyLabel(routeDifficultyForOption(target.difficulty, optionIndex)),
    scenarios: scenariosForOption(target.optionScenarios, optionIndex, availableScenarios)
  }));
});

const usedByOptions = computed(() => logicOptions.value.filter((option) =>
  mode === 'logic' ? option.tokens.includes(captureToken.value) : true));

const coverageScenarios = computed(() => applicableScenarios(
  target,
  mode === 'logic' ? slotOptionIndices.value : undefined,
  mode === 'alternative'
    ? (scenarioSelection.value.length === availableScenarios.length ? '' : scenarioSelection.value.join(','))
    : undefined,
  availableScenarios
));

const coverage = computed(() => mode === 'lock' || matchMode.value === 'none'
  ? []
  : scenarioCoverage(
    selectedPlacements.value.map((row) => row.placement),
    matchMode.value,
    minimumCount.value,
    coverageScenarios.value,
    (placement) => availabilityFor(placement).usable
  ));

const sentence = computed(() => mode === 'lock'
  ? ''
  : describeCountRule(
    matchMode.value,
    minimumCount.value,
    selectedKeys.value.size,
    captureName.value,
    mode === 'logic' ? 'still be' : 'become'
  ));

const blockedReason = mode === 'alternative' ? alternativesBlockedReason(target, model) : '';

const problems = computed(() => {
  const list: string[] = [];
  if (blockedReason) {
    list.push(blockedReason);
  }
  if (mode === 'alternative' && !captureToken.value) {
    list.push('Choose a capture.');
  }
  if (mode === 'lock') {
    return list;
  }
  if (matchMode.value !== 'none' && selectedKeys.value.size === 0) {
    list.push(mode === 'logic'
      ? `Select the objects that work, or choose "No object works".`
      : 'Select at least one object.');
  }
  if (usesCount(matchMode.value)) {
    const count = Number.parseInt(minimumCount.value, 10);
    if (!Number.isInteger(count) || count < 1 || count > selectedKeys.value.size) {
      list.push(`The count must be between 1 and ${Math.max(1, selectedKeys.value.size)}.`);
    }
  }
  if (mode === 'alternative' && scenarioSelection.value.length === 0) {
    list.push('Pick at least one scenario.');
  }
  const unusable = selectedPlacements.value.filter((row) =>
    !row.availability.usable && !row.availability.pending);
  if (unusable.length > 0) {
    list.push(`${unusable.length} selected object${unusable.length === 1 ? ' is' : 's are'} no longer usable; unselect ${unusable.length === 1 ? 'it' : 'them'}.`);
  }
  return list;
});

const coverageWarning = computed(() => coverage.value.length > 0 && !coverage.value.some((entry) => entry.ok)
  ? 'No scenario can be satisfied with these objects.'
  : '');

function toggleScenario(scenario: string) {
  scenarioSelection.value = scenarioSelection.value.includes(scenario)
    ? scenarioSelection.value.filter((value) => value !== scenario)
    : [...scenarioSelection.value, scenario].sort((a, b) => Number(a) - Number(b));
}

function setMode(value: CaptureMatchMode) {
  matchMode.value = value;
  if (usesCount(value)) {
    const count = Number.parseInt(minimumCount.value, 10);
    if (!Number.isInteger(count) || count < 1) {
      minimumCount.value = '1';
    }
  }
}

// ---- Copy from ---------------------------------------------------------------

const copySources = computed(() => {
  const sources: Array<{ id: string; label: string; keys: string[] }> = [];
  const targets = listCaptureTargets(props.workspace, nodeById)
    .filter((candidate) => candidate.logicStage === target.logicStage);
  const labelFor = (targetId: string) => {
    const match = targets.find((candidate) => candidate.targetId === targetId);
    return match ? captureTargetLabel(match, nodeById) : targetId;
  };
  if (mode === 'lock') {
    const byTarget = new Map<string, string[]>();
    for (const lock of props.workspace.captureLocks) {
      if (lock.logic_stage !== target.logicStage || lock.target_id === target.targetId) {
        continue;
      }
      const list = byTarget.get(lock.target_id) ?? [];
      list.push(placementKey(lock.placement_stage, lock.object_id));
      byTarget.set(lock.target_id, list);
    }
    for (const [targetId, keys] of byTarget) {
      sources.push({ id: targetId, label: `Locks on ${labelFor(targetId)}`, keys });
    }
    return sources;
  }
  for (const row of props.workspace.captureRequirements) {
    if (row.logic_stage !== target.logicStage || row.requirement_id === existing?.requirement_id) {
      continue;
    }
    const keys = requirementObjects(index, row.requirement_id)
      .map((object) => placementKey(object.placement_stage, object.object_id));
    if (keys.length === 0) {
      continue;
    }
    sources.push({
      id: row.requirement_id,
      label: `${tokenDisplayName(props.workspace.logicTokens, row.capture_token)} on ${labelFor(row.target_id)} (${keys.length})`,
      keys
    });
  }
  return sources.sort((left, right) => left.label.localeCompare(right.label));
});

function copyFrom(event: Event) {
  const select = event.target as HTMLSelectElement;
  const source = copySources.value.find((candidate) => candidate.id === select.value);
  select.value = '';
  if (!source) {
    return;
  }
  const next = new Set(selectedKeys.value);
  for (const key of source.keys) {
    const row = rows.value.find((candidate) => candidate.key === key);
    if (row && row.availability.usable) {
      next.add(key);
    }
  }
  selectedKeys.value = next;
}

// ---- Save / close ---------------------------------------------------------------

function requestClose() {
  if (dirty.value && !window.confirm('Discard the changes in this dialog?')) {
    return;
  }
  emit('close');
}

function objectRefs() {
  return [...selectedKeys.value].map((key) => {
    const [placement_stage, object_id] = key.split('::');
    return { placement_stage, object_id };
  });
}

function save() {
  if (problems.value.length > 0) {
    return;
  }
  if (mode === 'lock') {
    setTargetLocks(props.workspace, target, objectRefs().map((ref) => ({
      ...ref,
      notes: lockNotes.get(placementKey(ref.placement_stage, ref.object_id)) ?? ''
    })));
    emit('saved', `${selectedKeys.value.size} locked actor${selectedKeys.value.size === 1 ? '' : 's'} saved.`);
    return;
  }
  if (mode === 'logic') {
    saveLogicCapture(props.workspace, target, captureToken.value, {
      match_mode: matchMode.value,
      minimum_count: minimumCount.value,
      notes: notes.value
    }, objectRefs());
    emit('saved', `${captureName.value} objects saved.`);
    return;
  }
  const allScenarios = scenarioSelection.value.length === availableScenarios.length;
  saveAlternativeCapture(props.workspace, {
    requirement_id: existingAlternative?.requirement_id ?? '',
    kind: 'alternative',
    kingdom: target.kingdom,
    logic_stage: target.logicStage,
    target_id: target.targetId,
    capture_token: captureToken.value,
    extra_requirement_expr: [...extraTokens.value, ...extraNodes.value.map((node) => `@${node}`)].join(' & '),
    difficulty: difficulty.value,
    option_scenarios: allScenarios ? '' : scenarioSelection.value.join(','),
    match_mode: matchMode.value,
    minimum_count: minimumCount.value,
    notes: notes.value
  }, objectRefs());
  emit('saved', existingAlternative ? `${captureName.value} alternative saved.` : `${captureName.value} added as an alternative.`);
}

function deleteExisting() {
  if (!existing) {
    return;
  }
  const question = mode === 'logic'
    ? `Forget the objects chosen for ${captureName.value}? It goes back to "not reviewed".`
    : `Delete the ${captureName.value} alternative?`;
  if (!window.confirm(question)) {
    return;
  }
  deleteCaptureRequirement(props.workspace, existing.requirement_id);
  emit('saved', mode === 'logic' ? `${captureName.value} is not reviewed any more.` : `${captureName.value} alternative deleted.`);
}

const title = mode === 'lock'
  ? 'Locked actors'
  : mode === 'logic'
    ? `Capture requirements · ${tokenDisplayName(props.workspace.logicTokens, captureToken.value)}`
    : existingAlternative
      ? `Alternative capture · ${tokenDisplayName(props.workspace.logicTokens, captureToken.value)}`
      : 'Add an alternative capture';
const subtitle = `${target.logicStage} · ${targetLabel}${target.kind === 'route' ? '' : ' (moon)'}`;
const showPicker = computed(() => mode === 'alternative' && !captureToken.value);
const pickerOpen = ref(false);

function pickCapture(token: string) {
  captureToken.value = token;
  pickerOpen.value = false;
  // Objects that could not become the previous capture may be usable now, and
  // the reverse; keep only those that still work.
  selectedKeys.value = new Set([...selectedKeys.value].filter((key) => {
    const availability = rows.value.find((row) => row.key === key)?.availability;
    return availability && (availability.usable || availability.pending);
  }));
}
</script>

<template>
  <ModalShell :title="title" :subtitle="subtitle" @close="requestClose">
    <div v-if="showPicker || pickerOpen" class="cg" style="display: flex; width: 100%; min-height: 0">
      <CapturePicker
        :tokens="workspace.logicTokens"
        :logic-stage="target.logicStage"
        :logic-captures="logicCaptures"
        @pick="pickCapture"
      />
    </div>
    <div v-else class="cg cg-modal" :class="{ 'lock-mode': mode === 'lock' }">
      <aside class="cg-rule">
        <template v-if="mode === 'lock'">
          <div class="cg-capture-header">
            <Lock :size="22" />
            <div>
              <strong>Actors this {{ target.kind === 'route' ? 'connection' : 'moon' }} needs</strong>
              <small>{{ selectedKeys.size }} locked</small>
            </div>
          </div>
          <p class="cg-hint">
            Tick every actor that has to stay exactly as the game placed it for this to work, like the spawner a moon
            appears from. Locked actors are never randomized, in any swap mode.
          </p>
          <div class="cg-field">
            <span class="cg-field-label">Locked</span>
            <ul class="cg-lock-list">
              <li v-for="row in selectedPlacements" :key="row.key">
                <Lock :size="13" />
                <span>{{ row.name }} · {{ row.placement.object_id }}</span>
                <button type="button" class="icon-button small" :title="`Unlock ${row.name}`" @click="toggle(row.key)">
                  <X :size="13" />
                </button>
              </li>
              <li v-if="selectedPlacements.length === 0" class="cg-hint" style="border-style: dashed">Nothing locked yet.</li>
            </ul>
          </div>
        </template>

        <template v-else>
          <div class="cg-capture-header">
            <div>
              <strong>{{ captureName }}</strong>
              <small>{{ mode === 'logic' ? 'From the Logic Graph' : 'Alternative capture' }}</small>
            </div>
            <button
              v-if="mode === 'alternative'"
              type="button"
              class="cg-button small"
              title="Choose a different capture"
              @click="pickerOpen = true"
            >
              <ArrowLeftRight :size="13" /> Change
            </button>
          </div>

          <p class="cg-hint">
            <template v-if="mode === 'logic'">
              Pick the objects in this map that give the player {{ captureName }} here. When the enemy randomizer runs,
              it keeps enough of them as {{ captureName }} for this rule to hold.
            </template>
            <template v-else>
              {{ captureName }} becomes another way to do this once the randomizer turns enough of the objects you pick
              into {{ captureName }}. It never forces that to happen unless the target has no other way.
            </template>
          </p>

          <div v-if="blockedReason" class="cg-issue error">{{ blockedReason }}</div>

          <div v-if="mode === 'logic' && usedByOptions.length > 0" class="cg-field">
            <span class="cg-field-label">Used by</span>
            <ul class="cg-option-list">
              <li v-for="option in usedByOptions" :key="option.optionIndex">
                <span
                  v-for="token in option.tokens"
                  :key="token"
                  class="cg-token"
                  :class="{ capture: token === captureToken }"
                >
                  {{ tokenDisplayName(workspace.logicTokens, token) }}
                </span>
                <span v-for="node in option.nodes" :key="node" class="cg-token muted">reach {{ nodeById.get(node)?.display_name || node }}</span>
                <span class="cg-token muted">{{ option.difficulty }} · sc {{ option.scenarios.join(', ') }}</span>
              </li>
            </ul>
          </div>

          <template v-if="mode === 'alternative'">
            <div class="cg-field">
              <span class="cg-field-label">Difficulty</span>
              <div class="cg-segmented">
                <button
                  v-for="level in ROUTE_DIFFICULTY_LEVELS"
                  :key="level.value"
                  type="button"
                  :class="{ active: difficulty === level.value }"
                  :title="level.description"
                  @click="difficulty = level.value"
                >
                  {{ level.label }}
                </button>
              </div>
            </div>
            <div class="cg-field">
              <span class="cg-field-label">Scenarios</span>
              <div class="cg-scenarios">
                <button
                  v-for="scenario in availableScenarios"
                  :key="scenario"
                  type="button"
                  :class="{ active: scenarioSelection.includes(scenario) }"
                  @click="toggleScenario(scenario)"
                >
                  {{ scenario }}
                </button>
              </div>
            </div>
            <div class="cg-field">
              <span class="cg-field-label">Also requires</span>
              <ConjunctionPicker
                v-model:selected-tokens="extraTokens"
                v-model:selected-nodes="extraNodes"
                :tokens="workspace.logicTokens.filter((token) => !captureTokens.has(token.token))"
                :nodes="workspace.logicNodes"
                :stage="target.logicStage"
              />
            </div>
          </template>

          <div class="cg-field">
            <span class="cg-field-label">How many</span>
            <div class="cg-rules">
              <label class="cg-rule-option" :class="{ active: matchMode === 'any' }">
                <input type="radio" name="cg-count" :checked="matchMode === 'any'" @change="setMode('any')" />
                <span>Any one of them<small>The easiest rule: one object is enough.</small></span>
              </label>
              <label class="cg-rule-option" :class="{ active: matchMode === 'all' }">
                <input type="radio" name="cg-count" :checked="matchMode === 'all'" @change="setMode('all')" />
                <span>All of them<small>Every selected object is needed, e.g. a group puzzle.</small></span>
              </label>
              <label class="cg-rule-option" :class="{ active: matchMode === 'at_least' }">
                <input type="radio" name="cg-count" :checked="matchMode === 'at_least'" @change="setMode('at_least')" />
                <span>
                  At least
                  <input
                    v-model="minimumCount"
                    type="number"
                    min="1"
                    :max="Math.max(1, selectedKeys.size)"
                    @focus="setMode('at_least')"
                  />
                  <small>A minimum number of them.</small>
                </span>
              </label>
              <label class="cg-rule-option" :class="{ active: matchMode === 'at_most' }">
                <input type="radio" name="cg-count" :checked="matchMode === 'at_most'" @change="setMode('at_most')" />
                <span>
                  One, but no more than
                  <input
                    v-model="minimumCount"
                    type="number"
                    min="1"
                    :max="Math.max(1, selectedKeys.size)"
                    @focus="setMode('at_most')"
                  />
                  <small>Needs one, and caps how many can be it.</small>
                </span>
              </label>
              <label
                v-if="mode === 'logic'"
                class="cg-rule-option none-option"
                :class="{ active: matchMode === 'none' }"
              >
                <input type="radio" name="cg-count" :checked="matchMode === 'none'" @change="setMode('none')" />
                <span>
                  <Ban :size="13" /> No object here works
                  <small>Only alternative captures can stand in for {{ captureName }} on this target.</small>
                </span>
              </label>
            </div>
          </div>

          <p class="cg-sentence">{{ sentence }}</p>

          <div v-if="coverage.length > 0" class="cg-field">
            <span class="cg-field-label">Scenario check</span>
            <ul class="cg-coverage">
              <li v-for="entry in coverage" :key="entry.scenario" :class="{ bad: !entry.ok }">
                <strong>Scenario {{ entry.scenario }}</strong>
                <span v-if="entry.ok">{{ entry.usable }} usable present ✓</span>
                <span v-else-if="matchMode === 'all'">{{ entry.present }} of {{ selectedKeys.size }} present ✗</span>
                <span v-else>{{ entry.usable }} usable present, needs {{ entry.needed }} ✗</span>
              </li>
            </ul>
            <p v-if="coverageWarning" class="cg-issue error">{{ coverageWarning }}</p>
          </div>

          <div class="cg-field">
            <label for="cg-notes">Notes</label>
            <textarea id="cg-notes" v-model="notes" class="cg-textarea" placeholder="Why these objects? Anything to re-check later?" />
          </div>
        </template>
      </aside>

      <ObjectInventoryTable
        v-model:filters="filters"
        :rows="visibleRows"
        :total-count="rows.length"
        :selected-keys="selectedKeys"
        :hovered-key="hoveredKey"
        :scenarios="availableScenarioNumbers"
        :mode="mode === 'lock' ? 'lock' : 'capture'"
        :capture-name="captureName"
        @toggle="toggle"
        @hover="hoveredKey = $event"
        @select-shown="selectShown"
        @select-vanilla="selectVanilla"
        @clear="selectedKeys = new Set()"
      />

      <PlacementMiniMap
        :rows="visibleRows"
        :selected-keys="selectedKeys"
        :hovered-key="hoveredKey"
        :anchors="anchors"
        @toggle="toggle"
        @hover="hoveredKey = $event"
      />
    </div>

    <template #footer>
      <div class="cg" style="display: contents">
        <button
          v-if="existing && mode !== 'lock'"
          type="button"
          class="cg-button danger"
          @click="deleteExisting"
        >
          <Trash2 :size="14" />
          {{ mode === 'logic' ? 'Reset to not reviewed' : 'Delete alternative' }}
        </button>
        <select
          v-if="!showPicker && !pickerOpen && copySources.length > 0"
          class="cg-select"
          title="Add the objects another requirement in this map uses"
          @change="copyFrom"
        >
          <option value="">Copy objects from…</option>
          <option v-for="source in copySources" :key="source.id" :value="source.id">{{ source.label }}</option>
        </select>
        <span class="cg-foot-spacer" />
        <span v-if="problems.length > 0" class="cg-dirty" :title="problems.join('\n')">{{ problems[0] }}</span>
        <span v-else-if="dirty" class="cg-dirty">Unsaved changes</span>
        <button type="button" class="cg-button" @click="requestClose">Cancel</button>
        <button
          type="button"
          class="cg-button primary"
          :disabled="problems.length > 0 || showPicker || pickerOpen || (!dirty && Boolean(existing || mode === 'lock'))"
          @click="save"
        >
          Save
        </button>
      </div>
    </template>
  </ModalShell>
</template>
