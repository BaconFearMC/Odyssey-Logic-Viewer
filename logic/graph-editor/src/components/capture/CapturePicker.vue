<script setup lang="ts">
import { computed, ref } from 'vue';
import { Search } from '@lucide/vue';
import { captureTokenForPlacement } from '../../data/enemySwapData';
import { alternativeTokenSet, captureHasSafeProducer, placementsInLogicStage } from '../../lib/captureGraph';
import type { LogicToken } from '../../lib/types';

const props = defineProps<{
  tokens: LogicToken[];
  logicStage: string;
  // Captures the Logic Graph already names on this target.
  logicCaptures: string[];
}>();

const emit = defineEmits<{ pick: [token: string] }>();

const search = ref('');

const inMap = computed(() => {
  const counts = new Map<string, number>();
  for (const placement of placementsInLogicStage(props.logicStage)) {
    const token = captureTokenForPlacement(placement);
    if (token) {
      counts.set(token, (counts.get(token) ?? 0) + 1);
    }
  }
  return counts;
});

const entries = computed(() => {
  const query = search.value.trim().toLowerCase();
  const allowed = alternativeTokenSet(props.tokens);
  return props.tokens
    .filter((token) => allowed.has(token.token))
    .map((token) => ({
      token: token.token,
      name: token.display_name || token.token,
      safe: captureHasSafeProducer(token.token),
      count: inMap.value.get(token.token) ?? 0,
      fromLogic: props.logicCaptures.includes(token.token)
    }))
    .filter((entry) => !query || `${entry.name} ${entry.token}`.toLowerCase().includes(query))
    .sort((left, right) =>
      Number(right.safe) - Number(left.safe)
      || Number(right.count > 0) - Number(left.count > 0)
      || left.name.localeCompare(right.name)
    );
});
</script>

<template>
  <div class="cg-picker">
    <div>
      <h3 style="margin: 0 0 4px; font-size: 16px">Which capture could also do this?</h3>
      <p class="cg-hint">
        Pick a capture that works here once the enemy randomizer puts it in this map. Next you will choose which
        objects are close enough to become it.
      </p>
    </div>
    <label class="cg-search">
      <Search :size="15" />
      <input v-model="search" type="search" placeholder="Search captures" data-autofocus />
    </label>
    <div class="cg-picker-grid">
      <button
        v-for="entry in entries"
        :key="entry.token"
        type="button"
        class="cg-picker-card"
        :disabled="!entry.safe"
        :title="entry.safe ? `Choose ${entry.name}` : 'The randomizer never places this capture, so it cannot be an alternative.'"
        @click="emit('pick', entry.token)"
      >
        <strong>{{ entry.name }}</strong>
        <small>{{ entry.token }}</small>
        <small v-if="!entry.safe">Never placed by the randomizer</small>
        <small v-else-if="entry.fromLogic">Already used here by the Logic Graph</small>
        <small v-else-if="entry.count > 0">{{ entry.count }} already in this map</small>
        <small v-else>None in this map yet</small>
      </button>
    </div>
  </div>
</template>
