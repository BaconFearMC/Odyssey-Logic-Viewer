<script setup lang="ts">
import { computed } from 'vue';
import { Lock, Search } from '@lucide/vue';
import { placementIsTwoD } from '../../data/enemySwapData';
import { CATEGORY_GROUPS, formatDistance, type InventoryFilters, type InventoryRow } from './inventory';

function isTwoD(row: InventoryRow): boolean {
  return placementIsTwoD(row.placement);
}

const props = defineProps<{
  rows: InventoryRow[];
  totalCount: number;
  selectedKeys: Set<string>;
  hoveredKey: string;
  filters: InventoryFilters;
  scenarios: number[];
  mode: 'capture' | 'lock';
  captureName: string;
}>();

const emit = defineEmits<{
  toggle: [key: string];
  hover: [key: string];
  selectShown: [];
  selectVanilla: [];
  clear: [];
  'update:filters': [filters: InventoryFilters];
}>();

function update<K extends keyof InventoryFilters>(key: K, value: InventoryFilters[K]) {
  emit('update:filters', { ...props.filters, [key]: value });
}

function toggleGroup(id: string) {
  const groups = props.filters.groups.includes(id)
    ? props.filters.groups.filter((group) => group !== id)
    : [...props.filters.groups, id];
  update('groups', groups);
}

const selectedCount = computed(() => props.selectedKeys.size);

function rowClickable(row: InventoryRow): boolean {
  return row.availability.usable || props.selectedKeys.has(row.key);
}

function onRowClick(row: InventoryRow) {
  if (rowClickable(row)) {
    emit('toggle', row.key);
  }
}
</script>

<template>
  <section class="cg-objects">
    <div class="cg-objects-toolbar">
      <div class="cg-toolbar-row">
        <label class="cg-search">
          <Search :size="15" />
          <input
            :value="filters.search"
            type="search"
            placeholder="Search by name, object id or actor"
            @input="update('search', ($event.target as HTMLInputElement).value)"
          />
        </label>
        <select
          class="cg-select"
          :value="filters.scenario"
          title="Only show objects present in this scenario"
          @change="update('scenario', Number(($event.target as HTMLSelectElement).value))"
        >
          <option :value="0">All scenarios</option>
          <option v-for="scenario in scenarios" :key="scenario" :value="scenario">Scenario {{ scenario }}</option>
        </select>
        <select
          class="cg-select"
          :value="filters.sort"
          title="Sort order"
          @change="update('sort', ($event.target as HTMLSelectElement).value as InventoryFilters['sort'])"
        >
          <option value="distance">Nearest first</option>
          <option value="name">By name</option>
          <option value="object">By object id</option>
        </select>
      </div>
      <div class="cg-toolbar-row">
        <button
          v-for="group in CATEGORY_GROUPS"
          :key="group.id"
          type="button"
          class="cg-filter-chip"
          :class="{ active: filters.groups.includes(group.id) }"
          @click="toggleGroup(group.id)"
        >
          {{ group.label }}
        </button>
        <span style="width: 8px" />
        <button
          type="button"
          class="cg-filter-chip"
          :class="{ active: filters.selectedOnly }"
          @click="update('selectedOnly', !filters.selectedOnly)"
        >
          Selected only
        </button>
        <button
          v-if="mode === 'capture'"
          type="button"
          class="cg-filter-chip"
          :class="{ active: filters.usableOnly }"
          @click="update('usableOnly', !filters.usableOnly)"
        >
          Usable only
        </button>
      </div>
      <div class="cg-toolbar-row">
        <span class="cg-objects-summary">
          <strong>{{ selectedCount }}</strong> selected · showing {{ rows.length }} of {{ totalCount }} objects
        </span>
        <span class="cg-foot-spacer" />
        <button
          v-if="mode === 'capture'"
          type="button"
          class="cg-button small"
          :title="`Select every object in this map that already is ${captureName}`"
          @click="emit('selectVanilla')"
        >
          Select every {{ captureName }}
        </button>
        <button type="button" class="cg-button small" @click="emit('selectShown')">Select shown</button>
        <button type="button" class="cg-button small" :disabled="selectedCount === 0" @click="emit('clear')">
          Clear
        </button>
      </div>
    </div>
    <div class="cg-table-wrap">
      <table class="cg-table">
        <thead>
          <tr>
            <th style="width: 28px" />
            <th>Object</th>
            <th>Is now</th>
            <th>Scenarios</th>
            <th style="text-align: right">Distance</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in rows"
            :key="row.key"
            class="row"
            :class="{
              selected: selectedKeys.has(row.key),
              disabled: !row.availability.usable,
              hovered: hoveredKey === row.key
            }"
            @click="onRowClick(row)"
            @mouseenter="emit('hover', row.key)"
            @mouseleave="emit('hover', '')"
          >
            <td>
              <input
                type="checkbox"
                :checked="selectedKeys.has(row.key)"
                :disabled="!rowClickable(row)"
                :aria-label="`Select ${row.name} ${row.placement.object_id}`"
                @click.stop="onRowClick(row)"
              />
            </td>
            <td>
              <span class="name">{{ row.name }}</span>
              <span class="sub">
                {{ row.placement.object_id }}
                <template v-if="row.placement.stage !== row.placement.logic_stage"> · {{ row.placement.stage }}</template>
                · {{ row.category }}
                <span v-if="isTwoD(row)" class="cg-token muted">2D</span>
              </span>
              <span v-if="!row.availability.usable" class="reason">{{ row.availability.reason }}</span>
              <span v-else-if="row.availability.note" class="reason warn">{{ row.availability.note }}</span>
              <span v-if="row.note" class="reason warn"><Lock :size="11" /> {{ row.note }}</span>
            </td>
            <td>
              <span v-if="row.vanillaToken" class="cg-token capture">{{ row.vanillaToken }}</span>
              <span v-else class="cg-token muted">{{ row.placement.unit_config_name }}</span>
            </td>
            <td>{{ row.scenarios }}</td>
            <td style="text-align: right; white-space: nowrap">{{ formatDistance(row.distance) }}</td>
          </tr>
        </tbody>
      </table>
      <p v-if="rows.length === 0" class="cg-hint" style="padding: 16px">
        No objects match these filters. Try another category or clear the search.
      </p>
    </div>
  </section>
</template>
