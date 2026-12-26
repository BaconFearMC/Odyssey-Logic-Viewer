<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue';
import { X } from '@lucide/vue';

const props = withDefaults(
  defineProps<{
    title: string;
    subtitle?: string;
    size?: 'large' | 'medium';
  }>(),
  { subtitle: '', size: 'large' }
);

const emit = defineEmits<{ close: [] }>();

const dialog = ref<HTMLElement | null>(null);
let previousFocus: Element | null = null;

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.stopPropagation();
    emit('close');
    return;
  }
  if (event.key !== 'Tab' || !dialog.value) {
    return;
  }
  // Keep keyboard focus inside the dialog while it is open.
  const focusable = [...dialog.value.querySelectorAll<HTMLElement>(
    'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )];
  if (focusable.length === 0) {
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

onMounted(async () => {
  previousFocus = document.activeElement;
  document.addEventListener('keydown', onKeydown, true);
  await nextTick();
  dialog.value?.querySelector<HTMLElement>('[data-autofocus]')?.focus();
});

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown, true);
  if (previousFocus instanceof HTMLElement) {
    previousFocus.focus();
  }
});
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop" @pointerdown.self="emit('close')">
      <section
        ref="dialog"
        class="modal-shell"
        :class="props.size"
        role="dialog"
        aria-modal="true"
        :aria-label="title"
      >
        <header class="modal-head">
          <div class="modal-title">
            <h2>{{ title }}</h2>
            <p v-if="subtitle">{{ subtitle }}</p>
          </div>
          <slot name="head-actions" />
          <button type="button" class="icon-button" title="Close (Esc)" @click="emit('close')">
            <X :size="18" />
          </button>
        </header>
        <div class="modal-body">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="modal-foot">
          <slot name="footer" />
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 3vh 3vw;
  background: rgba(20, 28, 34, 0.5);
}

.modal-shell {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-height: 100%;
  border: 1px solid #c8d2da;
  border-radius: 12px;
  background: #ffffff;
  box-shadow: 0 30px 80px rgba(15, 23, 30, 0.35);
  overflow: hidden;
}

.modal-shell.large {
  max-width: 1680px;
  height: 94vh;
}

.modal-shell.medium {
  max-width: 880px;
  max-height: 86vh;
}

.modal-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid #dbe1e6;
}

.modal-title {
  flex: 1;
  min-width: 0;
}

.modal-title h2 {
  margin: 0;
  font-size: 18px;
  line-height: 1.25;
}

.modal-title p {
  margin: 3px 0 0;
  overflow: hidden;
  color: #62717d;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.modal-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
  display: flex;
}

.modal-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 18px;
  border-top: 1px solid #dbe1e6;
  background: #f7fafb;
}
</style>

<style>
html.dark .modal-shell {
  border-color: #33424e;
  background: #141d24;
  color: #dbe4ea;
}

html.dark .modal-head,
html.dark .modal-foot {
  border-color: #2a3640;
}

html.dark .modal-foot {
  background: #182229;
}

html.dark .modal-title p {
  color: #8fa2b1;
}
</style>
