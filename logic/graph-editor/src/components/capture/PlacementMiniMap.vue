<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { Maximize2, ScanSearch } from '@lucide/vue';
import type { TargetAnchor } from '../../lib/captureGraph';
import type { InventoryRow } from './inventory';

// A top-down (x/z) plot of the map's objects around the target, so authors can
// tell which of five identical Goombas is the one next to the ledge.
const props = defineProps<{
  rows: InventoryRow[];
  selectedKeys: Set<string>;
  hoveredKey: string;
  anchors: TargetAnchor[];
}>();

const emit = defineEmits<{
  toggle: [key: string];
  hover: [key: string];
}>();

const svg = ref<SVGSVGElement | null>(null);
const view = reactive({ x: 0, y: 0, width: 1000, height: 1000 });
const drag = ref<{ pointerId: number; startX: number; startY: number; originX: number; originY: number; moved: boolean } | null>(null);

const plotted = computed(() => props.rows.filter((row) => row.position));

function boundsOf(points: Array<{ x: number; z: number }>) {
  if (points.length === 0) {
    return { x: -1000, y: -1000, width: 2000, height: 2000 };
  }
  let minX = Infinity;
  let maxX = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  for (const point of points) {
    minX = Math.min(minX, point.x);
    maxX = Math.max(maxX, point.x);
    minZ = Math.min(minZ, point.z);
    maxZ = Math.max(maxZ, point.z);
  }
  const size = Math.max(maxX - minX, maxZ - minZ, 1500);
  const pad = size * 0.12;
  const cx = (minX + maxX) / 2;
  const cz = (minZ + maxZ) / 2;
  return { x: cx - size / 2 - pad, y: cz - size / 2 - pad, width: size + pad * 2, height: size + pad * 2 };
}

function fit(points: Array<{ x: number; z: number }>) {
  Object.assign(view, boundsOf(points));
}

function fitAll() {
  fit([
    ...plotted.value.map((row) => ({ x: row.position!.x, z: row.position!.z })),
    ...props.anchors.map((anchor) => ({ x: anchor.x, z: anchor.z }))
  ]);
}

function fitFocus() {
  const selected = plotted.value.filter((row) => props.selectedKeys.has(row.key));
  const points = [
    ...selected.map((row) => ({ x: row.position!.x, z: row.position!.z })),
    ...props.anchors.map((anchor) => ({ x: anchor.x, z: anchor.z }))
  ];
  if (points.length === 0) {
    fitAll();
    return;
  }
  fit(points);
}

// Open centred on the target when it has a position; otherwise the whole map.
let fittedOnce = false;
watch(
  () => [props.anchors.length, plotted.value.length],
  () => {
    if (fittedOnce) {
      return;
    }
    fittedOnce = true;
    if (props.anchors.length > 0) {
      fitFocus();
    } else {
      fitAll();
    }
  },
  { immediate: true }
);

const dotRadius = computed(() => Math.max(view.width / 150, 4));

function toWorld(event: { clientX: number; clientY: number }) {
  const rect = svg.value?.getBoundingClientRect();
  if (!rect) {
    return { x: 0, y: 0 };
  }
  const scale = Math.max(view.width / rect.width, view.height / rect.height);
  const offsetX = (rect.width * scale - view.width) / 2;
  const offsetY = (rect.height * scale - view.height) / 2;
  return {
    x: view.x - offsetX + (event.clientX - rect.left) * scale,
    y: view.y - offsetY + (event.clientY - rect.top) * scale
  };
}

function onWheel(event: WheelEvent) {
  event.preventDefault();
  const before = toWorld(event);
  const factor = Math.exp((event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY) * 0.0015);
  const width = Math.min(Math.max(view.width * factor, 200), 400000);
  const ratio = width / view.width;
  view.x = before.x - (before.x - view.x) * ratio;
  view.y = before.y - (before.y - view.y) * ratio;
  view.width = width;
  view.height *= ratio;
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) {
    return;
  }
  drag.value = {
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    originX: view.x,
    originY: view.y,
    moved: false
  };
  svg.value?.setPointerCapture(event.pointerId);
}

function onPointerMove(event: PointerEvent) {
  const state = drag.value;
  const rect = svg.value?.getBoundingClientRect();
  if (!state || state.pointerId !== event.pointerId || !rect) {
    return;
  }
  const scale = Math.max(view.width / rect.width, view.height / rect.height);
  const dx = event.clientX - state.startX;
  const dy = event.clientY - state.startY;
  if (Math.abs(dx) + Math.abs(dy) > 3) {
    state.moved = true;
  }
  view.x = state.originX - dx * scale;
  view.y = state.originY - dy * scale;
}

function onPointerUp(event: PointerEvent) {
  const state = drag.value;
  drag.value = null;
  if (!state || state.moved) {
    return;
  }
  const target = event.target as Element | null;
  const key = target?.getAttribute('data-key');
  if (key) {
    emit('toggle', key);
  }
}

function dotClass(row: InventoryRow) {
  return {
    selected: props.selectedKeys.has(row.key),
    usable: row.availability.usable,
    blocked: !row.availability.usable,
    hovered: props.hoveredKey === row.key
  };
}

const orderedDots = computed(() =>
  [...plotted.value].sort((left, right) =>
    Number(props.selectedKeys.has(left.key)) - Number(props.selectedKeys.has(right.key))
    || Number(left.key === props.hoveredKey) - Number(right.key === props.hoveredKey)
  )
);

const missingPositions = computed(() => props.rows.length - plotted.value.length);
</script>

<template>
  <aside class="cg-map">
    <div class="cg-map-head">
      <strong>Map (top-down)</strong>
      <button type="button" class="cg-button small" title="Zoom to the target and the selected objects" @click="fitFocus">
        <ScanSearch :size="14" /> Focus
      </button>
      <button type="button" class="cg-button small" title="Show every object" @click="fitAll">
        <Maximize2 :size="14" /> All
      </button>
    </div>
    <svg
      ref="svg"
      :viewBox="`${view.x} ${view.y} ${view.width} ${view.height}`"
      preserveAspectRatio="xMidYMid meet"
      @wheel="onWheel"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointercancel="drag = null"
    >
      <line
        v-if="anchors.length >= 2"
        class="cg-map-link"
        :x1="anchors[0].x"
        :y1="anchors[0].z"
        :x2="anchors[1].x"
        :y2="anchors[1].z"
        :stroke-width="dotRadius * 0.5"
      />
      <circle
        v-for="row in orderedDots"
        :key="row.key"
        class="cg-map-dot"
        :class="dotClass(row)"
        :data-key="row.key"
        :cx="row.position!.x"
        :cy="row.position!.z"
        :r="selectedKeys.has(row.key) || hoveredKey === row.key ? dotRadius * 1.5 : dotRadius"
        :stroke-width="dotRadius * (hoveredKey === row.key ? 0.6 : 0.3)"
        @mouseenter="emit('hover', row.key)"
        @mouseleave="emit('hover', '')"
      >
        <title>{{ row.name }} · {{ row.placement.object_id }}{{ row.availability.usable ? '' : ` (${row.availability.reason})` }}</title>
      </circle>
      <g v-for="anchor in anchors" :key="`${anchor.kind}:${anchor.label}`">
        <rect
          v-if="anchor.kind !== 'moon'"
          class="cg-map-anchor"
          :x="anchor.x - dotRadius * 1.6"
          :y="anchor.z - dotRadius * 1.6"
          :width="dotRadius * 3.2"
          :height="dotRadius * 3.2"
          :stroke-width="dotRadius * 0.35"
        />
        <circle
          v-else
          class="cg-map-anchor moon"
          :cx="anchor.x"
          :cy="anchor.z"
          :r="dotRadius * 2"
          :stroke-width="dotRadius * 0.35"
        />
        <text
          class="cg-map-anchor-label"
          :x="anchor.x + dotRadius * 2.4"
          :y="anchor.z - dotRadius * 2"
          :font-size="dotRadius * 3"
        >
          {{ anchor.kind === 'from' ? 'From: ' : anchor.kind === 'to' ? 'To: ' : '' }}{{ anchor.label }}
        </text>
      </g>
    </svg>
    <div class="cg-map-legend">
      <span><svg width="10" height="10"><circle cx="5" cy="5" r="4" class="cg-map-dot selected" /></svg> Selected</span>
      <span><svg width="10" height="10"><circle cx="5" cy="5" r="4" class="cg-map-dot usable" /></svg> Usable</span>
      <span><svg width="10" height="10"><circle cx="5" cy="5" r="4" class="cg-map-dot blocked" /></svg> Can't be used</span>
      <span><svg width="10" height="10"><rect x="1" y="1" width="8" height="8" class="cg-map-anchor" /></svg> Connection end</span>
      <span v-if="missingPositions > 0">{{ missingPositions }} without a position</span>
      <span v-if="anchors.length === 0">This target has no position to centre on</span>
    </div>
  </aside>
</template>
