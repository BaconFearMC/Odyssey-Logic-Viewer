<script setup lang="ts">
import { computed } from 'vue';
import { ArrowRight, ChevronDown, ChevronRight, Route, X } from '@lucide/vue';
import { atomLabel, type PathSearchResult } from '../lib/pathFinder';
import { routeDifficultyLabel } from '../lib/routeDifficulty';
import type { LogicToken } from '../lib/types';

const props = defineProps<{
  result: PathSearchResult;
  tokens: LogicToken[];
  stage: string;
  selectedIndex: number;
  expandedIndex: number;
  considerDifficulty: boolean;
  // '' for any scenario.
  scenario: string;
  scenarios: string[];
  // Display name of each node id the steps mention.
  nodeLabels: (id: string) => string;
}>();

const emit = defineEmits<{
  select: [index: number];
  expand: [index: number];
  toggleDifficulty: [];
  setScenario: [scenario: string];
  repick: [];
  close: [];
}>();

const summary = computed(() => {
  const count = props.result.alternatives.length;
  if (count === 0) {
    return 'No way through with the current logic.';
  }
  return `${count} distinct alternative${count === 1 ? '' : 's'}`;
});

function label(atom: string): string {
  return atomLabel(atom, props.tokens, props.stage);
}

function stepOption(atoms: string[]): string {
  return atoms.length === 0 ? 'free' : atoms.map(label).join(' + ');
}
</script>

<template>
  <aside class="path-panel" @pointerdown.stop @wheel.stop>
    <header class="path-panel-head">
      <Route :size="16" />
      <div class="path-panel-title">
        <strong :title="result.startLabel">{{ result.startLabel }}</strong>
        <ArrowRight :size="13" />
        <strong :title="result.endLabel">{{ result.endLabel }}</strong>
      </div>
      <button type="button" class="icon-button" title="Close path finder" @click="emit('close')">
        <X :size="15" />
      </button>
    </header>

    <div class="path-panel-bar">
      <span>{{ summary }}</span>
      <label title="Only count route options open in this scenario">
        <select
          class="path-scenario"
          :value="scenario"
          @change="emit('setScenario', ($event.target as HTMLSelectElement).value)"
        >
          <option value="">Any scenario</option>
          <option v-for="value in scenarios" :key="value" :value="value">Scenario {{ value }}</option>
        </select>
      </label>
      <label title="Keep an easier way even when it needs more equipment than a harder one">
        <input type="checkbox" :checked="considerDifficulty" @change="emit('toggleDifficulty')" />
        Split by difficulty
      </label>
      <button type="button" class="path-link" @click="emit('repick')">Pick again</button>
    </div>

    <p v-if="result.truncated" class="path-panel-note">
      The search hit its size limit, so some alternatives may be missing.
    </p>

    <ol class="path-list">
      <li
        v-for="(alternative, index) in result.alternatives"
        :key="index"
        class="path-alt"
        :class="{ active: index === selectedIndex }"
      >
        <button type="button" class="path-alt-main" @click="emit('select', index)">
          <span class="path-alt-index">{{ index + 1 }}</span>
          <span class="path-alt-needs">
            <span v-if="alternative.equipment.length === 0 && alternative.conditions.length === 0" class="path-chip free">
              Nothing needed
            </span>
            <span v-for="atom in alternative.equipment" :key="atom" class="path-chip equip">{{ label(atom) }}</span>
            <span v-for="atom in alternative.conditions" :key="atom" class="path-chip cond">{{ label(atom) }}</span>
          </span>
          <span class="path-alt-meta">
            <span v-if="alternative.difficulty !== 'casual'" class="path-diff" :class="alternative.difficulty">
              {{ routeDifficultyLabel(alternative.difficulty) }}
            </span>
            <span>{{ alternative.steps.length }} step{{ alternative.steps.length === 1 ? '' : 's' }}</span>
          </span>
        </button>
        <button
          type="button"
          class="path-alt-toggle"
          :title="expandedIndex === index ? 'Hide steps' : 'Show steps'"
          @click="emit('expand', index)"
        >
          <ChevronDown v-if="expandedIndex === index" :size="15" />
          <ChevronRight v-else :size="15" />
        </button>
        <ol v-if="expandedIndex === index" class="path-steps">
          <li v-for="(step, stepIndex) in alternative.steps" :key="stepIndex">
            <span class="path-step-route">
              {{ nodeLabels(step.from) }} <ArrowRight :size="11" /> {{ nodeLabels(step.to) }}
            </span>
            <span class="path-step-option">
              <template v-if="step.kind === 'door'">door</template>
              <template v-else>{{ stepOption(step.optionAtoms) }}</template>
              <template v-if="step.difficulty !== 'casual'"> ({{ routeDifficultyLabel(step.difficulty) }})</template>
            </span>
          </li>
        </ol>
      </li>
    </ol>
  </aside>
</template>
