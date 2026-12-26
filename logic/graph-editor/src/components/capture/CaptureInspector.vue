<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { Ban, Copy, CopyPlus, Lock, Pencil, Plus, RotateCcw, Trash2, X } from '@lucide/vue';
import CaptureRequirementModal from './CaptureRequirementModal.vue';
import type { CaptureEditRequest } from './inventory';
import { friendlyNameForPlacement } from '../../data/enemySwapData';
import {
  alternativesBlockedReason,
  buildCaptureIndex,
  captureReviewProgress,
  captureTargetLabel,
  captureTargetStatus,
  deleteCaptureRequirement,
  describeCountRule,
  findPlacement,
  listCaptureTargets,
  moonCaptureTarget,
  requirementObjects,
  routeCaptureTarget,
  saveAlternativeCapture,
  saveLogicCapture,
  setTargetLocks,
  stageTokenProgressKey,
  targetRequirementModel,
  tokenDisplayName,
  type CaptureTarget,
  type LogicCaptureSlot
} from '../../lib/captureGraph';
import { scenariosForOption } from '../../lib/optionScenarios';
import { routeDifficultyForOption, routeDifficultyLabel } from '../../lib/routeDifficulty';
import {
  availableScenariosForKingdom,
  findMoon,
  findRouteConnection,
  logicNodeIndex,
  moonRowKey,
  routeConnectionIdForEdge
} from '../../lib/workspace';
import type {
  CaptureRequirement,
  CaptureTone,
  LogicWorkspace,
  Selection,
  ValidationIssue
} from '../../lib/types';

const props = defineProps<{
  workspace: LogicWorkspace;
  selection: Selection;
  stage: string;
  issues: ValidationIssue[];
  // Target to open on when the selection has two directions.
  preferredTargetId?: string;
}>();

const emit = defineEmits<{
  mutated: [message: string];
  select: [selection: Selection, targetId?: string];
}>();

const nodeById = computed(() => logicNodeIndex(props.workspace));
const index = computed(() => buildCaptureIndex(props.workspace));
const editRequest = ref<CaptureEditRequest | null>(null);
const editNonce = ref(0);

const errorTargets = computed(() => new Set(
  props.issues
    .filter((issue) => issue.severity === 'error' && issue.stage && issue.targetId)
    .map((issue) => `${issue.stage}\0${issue.targetId}`)
));

const connection = computed(() =>
  props.selection.kind === 'edge' ? findRouteConnection(props.workspace, props.selection.id) : undefined
);
const moon = computed(() =>
  props.selection.kind === 'moon' ? findMoon(props.workspace, props.selection.id) : undefined
);

const targets = computed<CaptureTarget[]>(() => {
  if (connection.value) {
    return [connection.value.forward, connection.value.reverse]
      .filter((edge): edge is NonNullable<typeof edge> => Boolean(edge))
      .map((edge) => routeCaptureTarget(edge, nodeById.value));
  }
  if (moon.value) {
    const local = moonCaptureTarget(moon.value, 'local');
    const state = moonCaptureTarget(moon.value, 'state');
    const list = local ? [local] : [];
    if (state && targetRequirementModel(props.workspace, state).alternatives.length > 0
        && captureTargetStatus(props.workspace, state, index.value, false).slots.length > 0) {
      list.push(state);
    }
    return list;
  }
  return [];
});

const activeIndex = ref(0);
watch(
  () => [props.selection, props.preferredTargetId, targets.value.length] as const,
  () => {
    const preferred = targets.value.findIndex((target) => target.targetId === props.preferredTargetId);
    activeIndex.value = preferred >= 0 ? preferred : 0;
  },
  { immediate: true }
);

const activeTarget = computed(() => targets.value[activeIndex.value] ?? targets.value[0]);

function statusOf(target: CaptureTarget) {
  return captureTargetStatus(
    props.workspace,
    target,
    index.value,
    errorTargets.value.has(`${target.logicStage}\0${target.targetId}`)
  );
}

const status = computed(() => (activeTarget.value ? statusOf(activeTarget.value) : undefined));
const model = computed(() => (activeTarget.value ? targetRequirementModel(props.workspace, activeTarget.value) : undefined));
const availableScenarios = computed(() =>
  activeTarget.value ? availableScenariosForKingdom(props.workspace, activeTarget.value.kingdom) : []
);

const logicOptions = computed(() => {
  const target = activeTarget.value;
  if (!target || !model.value || model.value.mode !== 'custom') {
    return [];
  }
  return model.value.alternatives.map((tokens, optionIndex) => ({
    optionIndex,
    tokens,
    nodes: model.value!.nodeAlternatives[optionIndex] ?? [],
    difficulty: routeDifficultyLabel(routeDifficultyForOption(target.difficulty, optionIndex)),
    scenarios: scenariosForOption(target.optionScenarios, optionIndex, availableScenarios.value)
  }));
});

const logicSummary = computed(() => {
  switch (model.value?.mode) {
    case 'free':
      return 'Free in the Logic Graph.';
    case 'impossible':
      return 'Blocked in the Logic Graph.';
    case 'unset':
      return 'Still Todo in the Logic Graph.';
    case 'raw':
      return 'The Logic Graph requirement does not parse.';
    default:
      return '';
  }
});

const stageProgress = computed(() => {
  const target = activeTarget.value;
  if (!target) {
    return new Map();
  }
  const sameStage = listCaptureTargets(props.workspace, nodeById.value)
    .filter((candidate) => candidate.logicStage === target.logicStage);
  return captureReviewProgress(props.workspace, sameStage, index.value);
});

const targetIssues = computed(() => {
  const target = activeTarget.value;
  if (!target) {
    return [];
  }
  return props.issues.filter((issue) => issue.stage === target.logicStage && issue.targetId === target.targetId);
});

const alternativesBlocked = computed(() =>
  activeTarget.value && model.value ? alternativesBlockedReason(activeTarget.value, model.value) : ''
);

function tokenName(token: string): string {
  return tokenDisplayName(props.workspace.logicTokens, token);
}

function toneLabel(tone: CaptureTone): string {
  return { empty: 'Nothing set', todo: 'Needs review', ready: 'Ready', extra: 'Extras only', error: 'Has errors' }[tone];
}

function tabLabel(target: CaptureTarget): string {
  if (target.kind === 'moon_local') {
    return 'Moon requirement';
  }
  if (target.kind === 'moon_state') {
    return 'Moon state';
  }
  const edge = target.edge!;
  const to = nodeById.value.get(edge.to_node_id)?.display_name || edge.to_node_id;
  return `To ${to}`;
}

function objectSummary(requirement: CaptureRequirement): string {
  const objects = requirementObjects(index.value, requirement.requirement_id);
  const names = objects.slice(0, 3).map((object) => {
    const placement = findPlacement(object.placement_stage, object.object_id);
    return placement ? `${friendlyNameForPlacement(placement)} ${object.object_id}` : object.object_id;
  });
  return objects.length > 3 ? `${names.join(', ')} and ${objects.length - 3} more` : names.join(', ');
}

function ruleSummary(requirement: CaptureRequirement, verb: string): string {
  return describeCountRule(
    requirement.match_mode,
    requirement.minimum_count,
    requirementObjects(index.value, requirement.requirement_id).length,
    tokenName(requirement.capture_token),
    verb
  );
}

function slotProgress(slot: LogicCaptureSlot) {
  const target = activeTarget.value;
  if (!target) {
    return undefined;
  }
  return stageProgress.value.get(stageTokenProgressKey(target.logicStage, slot.token));
}

const expandedProgress = ref('');

function open(request: CaptureEditRequest) {
  editNonce.value += 1;
  editRequest.value = request;
}

function onSaved(message: string) {
  editRequest.value = null;
  emit('mutated', message);
}

function markNone(slot: LogicCaptureSlot) {
  const target = activeTarget.value;
  if (!target) {
    return;
  }
  if (slot.requirement && requirementObjects(index.value, slot.requirement.requirement_id).length > 0
      && !window.confirm(`Drop the objects chosen for ${tokenName(slot.token)} and mark that none work?`)) {
    return;
  }
  saveLogicCapture(props.workspace, target, slot.token, {
    match_mode: 'none',
    minimum_count: '',
    notes: slot.requirement?.notes ?? ''
  }, []);
  emit('mutated', `No ${tokenName(slot.token)} works here.`);
}

function resetSlot(slot: LogicCaptureSlot) {
  if (!slot.requirement) {
    return;
  }
  if (!window.confirm(`Put ${tokenName(slot.token)} back to "not reviewed"?`)) {
    return;
  }
  deleteCaptureRequirement(props.workspace, slot.requirement.requirement_id);
  emit('mutated', `${tokenName(slot.token)} is not reviewed any more.`);
}

function deleteAlternative(row: CaptureRequirement) {
  if (!window.confirm(`Delete the ${tokenName(row.capture_token)} alternative?`)) {
    return;
  }
  deleteCaptureRequirement(props.workspace, row.requirement_id);
  emit('mutated', `${tokenName(row.capture_token)} alternative deleted.`);
}

function objectRefs(row: CaptureRequirement) {
  return requirementObjects(index.value, row.requirement_id).map((object) => ({
    placement_stage: object.placement_stage,
    object_id: object.object_id
  }));
}

function duplicateAlternative(row: CaptureRequirement) {
  saveAlternativeCapture(props.workspace, { ...row, requirement_id: '' }, objectRefs(row));
  emit('mutated', `${tokenName(row.capture_token)} alternative duplicated.`);
}

const reverseTarget = computed(() => {
  const target = activeTarget.value;
  if (!target || target.kind !== 'route' || targets.value.length < 2) {
    return undefined;
  }
  return targets.value.find((candidate) => candidate !== target);
});

const reverseAcceptsAlternatives = computed(() => {
  const reverse = reverseTarget.value;
  return Boolean(
    reverse
    && reverse.logicStage === activeTarget.value?.logicStage
    && !alternativesBlockedReason(reverse, targetRequirementModel(props.workspace, reverse))
  );
});

function copyToReverse(row: CaptureRequirement) {
  const reverse = reverseTarget.value;
  if (!reverse) {
    return;
  }
  saveAlternativeCapture(props.workspace, {
    ...row,
    requirement_id: '',
    kingdom: reverse.kingdom,
    logic_stage: reverse.logicStage,
    target_id: reverse.targetId
  }, objectRefs(row));
  emit('mutated', `${tokenName(row.capture_token)} alternative copied to the other direction.`);
}

function removeLock(key: string) {
  const target = activeTarget.value;
  if (!target || !status.value) {
    return;
  }
  setTargetLocks(props.workspace, target, status.value.locks
    .filter((lock) => `${lock.placement_stage}::${lock.object_id}` !== key)
    .map((lock) => ({ placement_stage: lock.placement_stage, object_id: lock.object_id, notes: lock.notes })));
  emit('mutated', 'Lock removed.');
}

function lockName(placementStage: string, objectId: string): string {
  const placement = findPlacement(placementStage, objectId);
  return placement ? `${friendlyNameForPlacement(placement)} · ${objectId}` : `${placementStage}/${objectId}`;
}

function selectTarget(target: CaptureTarget) {
  if (target.moon) {
    emit('select', { kind: 'moon', id: moonRowKey(target.moon) }, target.targetId);
  } else if (target.edge) {
    emit('select', { kind: 'edge', id: routeConnectionIdForEdge(props.workspace, target.edge) }, target.targetId);
  }
}

// ---- Nothing / node selected ----------------------------------------------------

const mapProgress = computed(() => {
  if (!props.stage) {
    return [];
  }
  const sameStage = listCaptureTargets(props.workspace, nodeById.value)
    .filter((candidate) => candidate.logicStage === props.stage);
  return [...captureReviewProgress(props.workspace, sameStage, index.value).values()]
    .sort((left, right) => tokenName(left.token).localeCompare(tokenName(right.token)));
});

const nodeConnections = computed(() => {
  if (props.selection.kind !== 'node') {
    return [];
  }
  const nodeId = props.selection.id;
  const seen = new Set<string>();
  const result: Array<{ id: string; label: string; tone: CaptureTone }> = [];
  for (const edge of props.workspace.routeEdges) {
    if (edge.from_node_id !== nodeId && edge.to_node_id !== nodeId) {
      continue;
    }
    const id = routeConnectionIdForEdge(props.workspace, edge);
    if (seen.has(id)) {
      continue;
    }
    seen.add(id);
    const target = routeCaptureTarget(edge, nodeById.value);
    result.push({ id, label: captureTargetLabel(target, nodeById.value), tone: statusOf(target).tone });
  }
  return result;
});

const selectedNodeName = computed(() =>
  props.selection.kind === 'node' ? nodeById.value.get(props.selection.id)?.display_name || props.selection.id : ''
);

const heading = computed(() => {
  if (moon.value) {
    return moon.value.moon_name || moon.value.moon_id;
  }
  if (connection.value) {
    const from = nodeById.value.get(connection.value.from)?.display_name || connection.value.from;
    const to = nodeById.value.get(connection.value.to)?.display_name || connection.value.to;
    return `${from} ${connection.value.reverse ? '⇄' : '→'} ${to}`;
  }
  return '';
});
</script>

<template>
  <aside class="cg cg-inspector">
    <!-- Nothing selected -->
    <template v-if="selection.kind === 'none'">
      <h2>Capture Graph</h2>
      <ul class="cg-explainer">
        <li><span class="cg-dot todo" style="margin-top: 5px" /><span>
          <strong>Captures from the Logic Graph</strong> start as “not reviewed”. Choose the objects that actually give the
          player that capture, or say none work.</span></li>
        <li><span class="cg-dot extra" style="margin-top: 5px" /><span>
          <strong>Alternative captures</strong> add new ways to do a connection or moon once the enemy randomizer places
          that capture on objects you pick.</span></li>
        <li><Lock :size="13" style="margin-top: 3px" /><span>
          <strong>Locks</strong> keep actors a connection or moon depends on exactly as placed.</span></li>
      </ul>
      <p class="cg-hint">Click a connection or moon on the canvas to start.</p>
      <div v-if="mapProgress.length > 0" class="cg-card">
        <div class="cg-section-title">This map</div>
        <div
          v-for="entry in mapProgress"
          :key="entry.token"
          class="cg-progress"
          :class="{ done: entry.reviewed === entry.total }"
        >
          <span>
            <strong>{{ tokenName(entry.token) }}</strong>: {{ entry.reviewed }} of {{ entry.total }} uses reviewed
            <template v-if="entry.reviewed < entry.total"> · stays vanilla until all are</template>
          </span>
          <ul v-if="entry.unreviewedTargets.length > 0" class="cg-link-list">
            <li v-for="target in entry.unreviewedTargets" :key="target.targetId">
              <button type="button" @click="selectTarget(target)">{{ captureTargetLabel(target, nodeById) }}</button>
            </li>
          </ul>
        </div>
      </div>
      <p v-else class="cg-hint">The Logic Graph uses no randomizable capture in this map.</p>
    </template>

    <!-- A node -->
    <template v-else-if="selection.kind === 'node'">
      <h2>{{ selectedNodeName }}</h2>
      <p class="cg-hint">Places carry no capture rules themselves. Pick one of their connections:</p>
      <div class="cg-card">
        <p v-if="nodeConnections.length === 0" class="cg-hint">This place has no connections.</p>
        <button
          v-for="entry in nodeConnections"
          :key="entry.id"
          type="button"
          class="cg-button ghost"
          style="justify-content: flex-start"
          @click="emit('select', { kind: 'edge', id: entry.id })"
        >
          <span class="cg-dot" :class="entry.tone" />
          {{ entry.label }}
        </button>
      </div>
    </template>

    <!-- A connection or moon -->
    <template v-else-if="activeTarget && status">
      <div>
        <h2>{{ heading }}</h2>
        <p class="cg-hint">{{ activeTarget.logicStage }}</p>
      </div>

      <div v-if="targets.length > 1" class="cg-direction-tabs" role="tablist">
        <button
          v-for="(target, targetIndex) in targets"
          :key="target.targetId"
          type="button"
          role="tab"
          :class="{ active: targetIndex === activeIndex }"
          :aria-selected="targetIndex === activeIndex"
          :title="`${captureTargetLabel(target, nodeById)} · ${toneLabel(statusOf(target).tone)}`"
          @click="activeIndex = targetIndex"
        >
          <span class="cg-dot" :class="statusOf(target).tone" />
          <span>{{ tabLabel(target) }}</span>
        </button>
      </div>

      <details class="cg-card">
        <summary style="cursor: pointer; font-size: 13px; font-weight: 700">
          Logic Graph requirement
          <span class="cg-badge" :class="status.tone" style="margin-left: 6px">{{ toneLabel(status.tone) }}</span>
        </summary>
        <p v-if="logicSummary" class="cg-hint" style="margin-top: 8px">{{ logicSummary }}</p>
        <ul v-else class="cg-option-list" style="margin-top: 8px">
          <li v-for="option in logicOptions" :key="option.optionIndex">
            <span
              v-for="token in option.tokens"
              :key="token"
              class="cg-token"
              :class="{ capture: status.slots.some((slot) => slot.token === token) }"
            >{{ tokenName(token) }}</span>
            <span v-for="node in option.nodes" :key="node" class="cg-token muted">reach {{ nodeById.get(node)?.display_name || node }}</span>
            <span class="cg-token muted">{{ option.difficulty }} · sc {{ option.scenarios.join(', ') }}</span>
          </li>
        </ul>
      </details>

      <!-- Logic Graph captures -->
      <div class="cg-section-title">Captures from the Logic Graph</div>
      <p v-if="status.slots.length === 0" class="cg-hint">The Logic Graph names no capture here.</p>
      <div
        v-for="slot in status.slots"
        :key="slot.token"
        class="cg-card"
        :class="{ todo: slot.state === 'unreviewed' }"
      >
        <div class="cg-card-head">
          <strong>{{ tokenName(slot.token) }}</strong>
          <span v-if="slot.state === 'fixed'" class="cg-badge">Never randomized</span>
          <span v-else-if="slot.state === 'unreviewed'" class="cg-badge todo">Not reviewed</span>
          <span v-else-if="slot.state === 'none'" class="cg-badge ready"><Ban :size="11" /> No object works</span>
          <span v-else class="cg-badge ready">Specific objects</span>
        </div>

        <template v-if="slot.state === 'fixed'">
          <p class="cg-hint">The enemy randomizer never takes {{ tokenName(slot.token) }} away, so there is nothing to set up.</p>
        </template>
        <template v-else-if="slot.state === 'unreviewed'">
          <p class="cg-hint">
            {{ tokenName(slot.token) }} stays vanilla everywhere in this map until every connection and moon using it is
            reviewed.
          </p>
          <div class="cg-card-actions">
            <button type="button" class="cg-button primary small" @click="open({ mode: 'logic', target: activeTarget, token: slot.token })">
              Choose objects…
            </button>
            <button type="button" class="cg-button small" @click="markNone(slot)">
              <Ban :size="13" /> No {{ tokenName(slot.token) }} here works
            </button>
          </div>
        </template>
        <template v-else-if="slot.state === 'none'">
          <p class="cg-hint">Only alternative captures below can stand in for {{ tokenName(slot.token) }} here.</p>
          <div class="cg-card-actions">
            <button type="button" class="cg-button small" @click="open({ mode: 'logic', target: activeTarget, token: slot.token })">
              Choose objects instead…
            </button>
            <button type="button" class="cg-button ghost small" title="Back to not reviewed" @click="resetSlot(slot)">
              <RotateCcw :size="13" /> Undo
            </button>
          </div>
        </template>
        <template v-else-if="slot.requirement">
          <p class="cg-hint">{{ ruleSummary(slot.requirement, 'still be') }}</p>
          <p class="cg-hint" style="font-size: 11px">{{ objectSummary(slot.requirement) }}</p>
          <div class="cg-card-actions">
            <button type="button" class="cg-button small" @click="open({ mode: 'logic', target: activeTarget, token: slot.token })">
              <Pencil :size="13" /> Edit objects…
            </button>
            <button type="button" class="cg-button ghost small" title="Mark that no object works" @click="markNone(slot)">
              <Ban :size="13" />
            </button>
            <button type="button" class="cg-button ghost small" title="Back to not reviewed" @click="resetSlot(slot)">
              <RotateCcw :size="13" />
            </button>
          </div>
        </template>

        <div
          v-if="slot.state !== 'fixed' && slotProgress(slot)"
          class="cg-progress"
          :class="{ done: slotProgress(slot)!.reviewed === slotProgress(slot)!.total }"
        >
          <span>
            {{ tokenName(slot.token) }} in this map: {{ slotProgress(slot)!.reviewed }} of {{ slotProgress(slot)!.total }} uses reviewed
          </span>
          <template v-if="slotProgress(slot)!.unreviewedTargets.length > 0">
            <button
              type="button"
              @click="expandedProgress = expandedProgress === slot.token ? '' : slot.token"
            >
              {{ expandedProgress === slot.token ? 'Hide' : 'Show' }} the ones left
            </button>
            <ul v-if="expandedProgress === slot.token" class="cg-link-list">
              <li v-for="target in slotProgress(slot)!.unreviewedTargets" :key="target.targetId">
                <button type="button" @click="selectTarget(target)">{{ captureTargetLabel(target, nodeById) }}</button>
              </li>
            </ul>
          </template>
        </div>
      </div>

      <!-- Alternatives -->
      <div class="cg-section-title">Alternative captures</div>
      <div v-if="alternativesBlocked" class="cg-disabled-note">{{ alternativesBlocked }}</div>
      <template v-else>
        <p v-if="status.alternatives.length === 0" class="cg-hint">
          None yet. Add one when another capture could also get the player through.
        </p>
        <div
          v-for="row in status.alternatives"
          :key="row.requirement_id"
          class="cg-card"
          :class="{ todo: requirementObjects(index, row.requirement_id).length === 0 }"
        >
          <div class="cg-card-head">
            <strong>{{ tokenName(row.capture_token) }}</strong>
            <span class="cg-badge extra">{{ routeDifficultyLabel(row.difficulty) }}</span>
          </div>
          <p v-if="row.extra_requirement_expr" class="cg-hint">Also needs {{ row.extra_requirement_expr.replace(/@/g, 'reach ').replace(/&/g, '+') }}</p>
          <p v-if="row.option_scenarios" class="cg-hint">Scenarios {{ row.option_scenarios }}</p>
          <p class="cg-hint">{{ ruleSummary(row, 'become') }}</p>
          <p class="cg-hint" style="font-size: 11px">{{ objectSummary(row) }}</p>
          <div class="cg-card-actions">
            <button
              type="button"
              class="cg-button small"
              @click="open({ mode: 'alternative', target: activeTarget, requirementId: row.requirement_id })"
            >
              <Pencil :size="13" /> Edit…
            </button>
            <button type="button" class="cg-button ghost small" title="Duplicate" @click="duplicateAlternative(row)">
              <CopyPlus :size="13" />
            </button>
            <button
              v-if="reverseAcceptsAlternatives"
              type="button"
              class="cg-button ghost small"
              title="Copy to the other direction"
              @click="copyToReverse(row)"
            >
              <Copy :size="13" />
            </button>
            <button type="button" class="cg-button ghost small" title="Delete" @click="deleteAlternative(row)">
              <Trash2 :size="13" />
            </button>
          </div>
        </div>
        <button
          type="button"
          class="cg-button"
          @click="open({ mode: 'alternative', target: activeTarget })"
        >
          <Plus :size="15" /> Add alternative capture
        </button>
      </template>

      <!-- Locks -->
      <div class="cg-section-title">Locked actors</div>
      <p v-if="status.locks.length === 0" class="cg-hint">
        Lock an actor this {{ activeTarget.kind === 'route' ? 'connection' : 'moon' }} needs left alone, like a spawner a
        moon appears from.
      </p>
      <ul v-else class="cg-lock-list">
        <li v-for="lock in status.locks" :key="`${lock.placement_stage}::${lock.object_id}`">
          <Lock :size="13" />
          <span>{{ lockName(lock.placement_stage, lock.object_id) }}</span>
          <button
            type="button"
            class="icon-button small"
            title="Remove lock"
            @click="removeLock(`${lock.placement_stage}::${lock.object_id}`)"
          >
            <X :size="13" />
          </button>
        </li>
      </ul>
      <button type="button" class="cg-button" @click="open({ mode: 'lock', target: activeTarget })">
        <Lock :size="15" /> Lock actors…
      </button>

      <!-- Issues -->
      <template v-if="targetIssues.length > 0">
        <div class="cg-section-title">Issues ({{ targetIssues.length }})</div>
        <div class="cg-issues">
          <div v-for="issue in targetIssues" :key="`${issue.rowId}:${issue.field}:${issue.message}`" class="cg-issue" :class="issue.severity">
            {{ issue.message }}
          </div>
        </div>
      </template>
    </template>

    <template v-else>
      <p class="cg-hint">This item has no capture target.</p>
    </template>

    <CaptureRequirementModal
      v-if="editRequest"
      :key="editNonce"
      :workspace="workspace"
      :request="editRequest"
      @close="editRequest = null"
      @saved="onSaved"
    />
  </aside>
</template>
