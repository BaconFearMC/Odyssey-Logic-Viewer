<script setup lang="ts">
import { computed, ref } from 'vue';
import { MapPin, Plus, X } from '@lucide/vue';
import { tokenOptionsByType } from '../../lib/requirements';
import type { LogicNode, LogicToken } from '../../lib/types';

// A single AND-list of abilities and places, for "also requires" on an
// alternative capture. Captures are deliberately not offered: an alternative
// stands for exactly one capture.
const props = defineProps<{
  tokens: LogicToken[];
  nodes: LogicNode[];
  stage: string;
  selectedTokens: string[];
  selectedNodes: string[];
}>();

const emit = defineEmits<{
  'update:selectedTokens': [value: string[]];
  'update:selectedNodes': [value: string[]];
}>();

const query = ref('');
const open = ref(false);

const tokenByName = computed(() => new Map(props.tokens.map((token) => [token.token, token])));
const nodeById = computed(() => new Map(props.nodes.map((node) => [node.node_id, node])));

const suggestions = computed(() => {
  const search = query.value.trim().toLowerCase();
  if (!search) {
    return [];
  }
  const abilities = tokenOptionsByType(props.tokens, ['ability', 'derived', 'kingdom', 'event'])
    .filter((token) => !props.selectedTokens.includes(token.token))
    .filter((token) => `${token.display_name} ${token.token} ${token.category}`.toLowerCase().includes(search))
    .slice(0, 30)
    .map((token) => ({ kind: 'token' as const, id: token.token, label: token.display_name || token.token, detail: token.category }));
  const places = props.nodes
    .filter((node) => !props.selectedNodes.includes(node.node_id))
    .filter((node) => `${node.display_name} ${node.node_id}`.toLowerCase().includes(search))
    .sort((left, right) => Number(right.stage === props.stage) - Number(left.stage === props.stage))
    .slice(0, 20)
    .map((node) => ({ kind: 'node' as const, id: node.node_id, label: `Reach ${node.display_name || node.node_id}`, detail: node.stage }));
  return [...abilities, ...places];
});

function add(entry: { kind: 'token' | 'node'; id: string }) {
  if (entry.kind === 'token') {
    emit('update:selectedTokens', [...props.selectedTokens, entry.id]);
  } else {
    emit('update:selectedNodes', [...props.selectedNodes, entry.id]);
  }
  query.value = '';
}
</script>

<template>
  <div class="cg-conjunction">
    <div class="cg-conjunction-chips">
      <span v-if="selectedTokens.length === 0 && selectedNodes.length === 0" class="cg-hint">
        Nothing else: the capture alone is enough.
      </span>
      <button
        v-for="token in selectedTokens"
        :key="token"
        type="button"
        :title="`Remove ${token}`"
        @click="emit('update:selectedTokens', selectedTokens.filter((value) => value !== token))"
      >
        {{ tokenByName.get(token)?.display_name || token }}
        <X :size="12" />
      </button>
      <button
        v-for="node in selectedNodes"
        :key="node"
        type="button"
        :title="`Remove ${node}`"
        @click="emit('update:selectedNodes', selectedNodes.filter((value) => value !== node))"
      >
        <MapPin :size="12" />
        {{ nodeById.get(node)?.display_name || node }}
        <X :size="12" />
      </button>
    </div>
    <label class="cg-search" style="min-width: 0">
      <Plus :size="14" />
      <input
        v-model="query"
        type="search"
        placeholder="Add an ability or a place to reach"
        @focus="open = true"
        @blur="open = false"
      />
    </label>
    <div v-if="open && suggestions.length > 0" class="cg-suggestions">
      <button
        v-for="entry in suggestions"
        :key="`${entry.kind}:${entry.id}`"
        type="button"
        @mousedown.prevent="add(entry)"
      >
        <span>{{ entry.label }}</span>
        <small>{{ entry.detail }}</small>
      </button>
    </div>
  </div>
</template>
