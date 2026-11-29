<script setup lang="ts">
import { computed, ref } from "vue";

import { stageIndex, stageNames, stageOrder } from "@/utils/format";

// 流水线是一条有先后顺序的轨道：用两个滑块选「从哪一站开始、到哪一站为止」，比两个下拉框直观。
// 轨道上直接标出三种状态——起点之前复用已有结果，起点到终点会运行，终点之后不运行。
const props = defineProps<{
  from?: string;
  until: string;
  /** 只有终点滑块，起点固定为第一站（新建课程时「处理到哪一站」）。 */
  single?: boolean;
  /** 已经有结果、可以复用的阶段。 */
  done?: readonly string[];
  /** 上次失败的阶段。 */
  failed?: readonly string[];
  /** 被设置关闭、会跳过的阶段。 */
  skipped?: readonly string[];
  compact?: boolean;
}>();
const emit = defineEmits<{ "update:from": [stage: string]; "update:until": [stage: string] }>();

const last = stageOrder.length - 1;
const track = ref<HTMLElement | null>(null);
const fromIndex = computed(() => (props.single ? 0 : Math.max(0, stageIndex(props.from ?? stageOrder[0]))));
const untilIndex = computed(() => Math.max(fromIndex.value, stageIndex(props.until)));

function position(index: number): string {
  return `${(index / last) * 100}%`;
}

type Zone = "reuse" | "run" | "idle";
function zone(index: number): Zone {
  if (index < fromIndex.value) return "reuse";
  return index <= untilIndex.value ? "run" : "idle";
}

const stops = computed(() =>
  stageOrder.map((name, index) => {
    const state = zone(index);
    return {
      name,
      index,
      zone: state,
      label: stageNames[name],
      done: props.done?.includes(name) ?? false,
      failed: props.failed?.includes(name) ?? false,
      skipped: props.skipped?.includes(name) ?? false,
      // 要复用却还没有结果：会和后面的阶段一起运行，在轨道上标出来
      missing: state === "reuse" && !(props.done?.includes(name) ?? false),
    };
  }),
);

function setFrom(index: number): void {
  if (props.single) return;
  emit("update:from", stageOrder[Math.min(Math.max(index, 0), untilIndex.value)]);
}
function setUntil(index: number): void {
  emit("update:until", stageOrder[Math.min(Math.max(index, fromIndex.value), last)]);
}

/** 点击轨道或阶段名：移动离它最近的滑块。 */
function pick(index: number): void {
  if (props.single) return setUntil(index);
  if (index <= fromIndex.value) return setFrom(index);
  if (index >= untilIndex.value) return setUntil(index);
  if (index - fromIndex.value <= untilIndex.value - index) setFrom(index);
  else setUntil(index);
}

function indexAt(clientX: number): number {
  const rect = track.value?.getBoundingClientRect();
  if (!rect || rect.width === 0) return 0;
  return Math.round(Math.min(Math.max((clientX - rect.left) / rect.width, 0), 1) * last);
}

let dragging: "from" | "until" | null = null;
function startDrag(which: "from" | "until", event: PointerEvent): void {
  dragging = which;
  (event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId);
}
function drag(which: "from" | "until", event: PointerEvent): void {
  if (dragging !== which) return;
  const index = indexAt(event.clientX);
  if (which === "from") setFrom(index);
  else setUntil(index);
}
function endDrag(): void {
  dragging = null;
}

function onKey(which: "from" | "until", event: KeyboardEvent): void {
  const current = which === "from" ? fromIndex.value : untilIndex.value;
  const keys: Record<string, number> = {
    ArrowLeft: current - 1,
    ArrowDown: current - 1,
    ArrowRight: current + 1,
    ArrowUp: current + 1,
    Home: 0,
    End: last,
  };
  if (!(event.key in keys)) return;
  event.preventDefault();
  if (which === "from") setFrom(keys[event.key]);
  else setUntil(keys[event.key]);
}

function names(from: number, to: number): string {
  return stageOrder
    .slice(from, to + 1)
    .map((name) => stageNames[name])
    .join("、");
}

/** 图例同时是对轨道的一句话说明，读它就知道点「重新运行」会发生什么。 */
const legend = computed(() => {
  const items: { zone: Zone; verb: string; text: string }[] = [];
  const from = fromIndex.value;
  const until = untilIndex.value;
  if (from > 0) items.push({ zone: "reuse", verb: "复用", text: names(0, from - 1) });
  items.push({
    zone: "run",
    verb: props.single ? "处理" : "运行",
    text:
      from === until
        ? stageNames[stageOrder[from]]
        : `${stageNames[stageOrder[from]]} → ${stageNames[stageOrder[until]]}`,
  });
  if (until < last)
    items.push({ zone: "idle", verb: props.single ? "稍后继续" : "不运行", text: names(until + 1, last) });
  return items;
});
const unresolved = computed(() => stops.value.filter((stop) => stop.missing).map((stop) => stop.label));
</script>

<template>
  <div class="stage-range" :class="{ compact }">
    <div class="range-body">
      <div
        ref="track"
        class="range-track"
        :class="{ together: !single && fromIndex === untilIndex }"
        @click.self="pick(indexAt($event.clientX))"
      >
        <span class="range-rail" aria-hidden="true"></span>
        <span
          class="range-fill"
          aria-hidden="true"
          :style="{ left: position(fromIndex), width: `${((untilIndex - fromIndex) / last) * 100}%` }"
        ></span>
        <span
          v-for="stop in stops"
          :key="stop.name"
          class="range-stop"
          :class="[`zone-${stop.zone}`, { done: stop.done, failed: stop.failed, missing: stop.missing }]"
          :style="{ left: position(stop.index) }"
          aria-hidden="true"
        ></span>
        <button
          v-if="!single"
          type="button"
          class="range-thumb thumb-from"
          role="slider"
          aria-label="从哪个阶段开始"
          aria-orientation="horizontal"
          :aria-valuemin="0"
          :aria-valuemax="untilIndex"
          :aria-valuenow="fromIndex"
          :aria-valuetext="stageNames[stageOrder[fromIndex]]"
          :style="{ left: position(fromIndex) }"
          @pointerdown.prevent="startDrag('from', $event)"
          @pointermove="drag('from', $event)"
          @pointerup="endDrag"
          @pointercancel="endDrag"
          @keydown="onKey('from', $event)"
        ></button>
        <button
          type="button"
          class="range-thumb thumb-until"
          role="slider"
          :aria-label="single ? '处理到哪个阶段' : '运行到哪个阶段'"
          aria-orientation="horizontal"
          :aria-valuemin="fromIndex"
          :aria-valuemax="last"
          :aria-valuenow="untilIndex"
          :aria-valuetext="stageNames[stageOrder[untilIndex]]"
          :style="{ left: position(untilIndex) }"
          @pointerdown.prevent="startDrag('until', $event)"
          @pointermove="drag('until', $event)"
          @pointerup="endDrag"
          @pointercancel="endDrag"
          @keydown="onKey('until', $event)"
        ></button>
      </div>
      <div class="range-labels">
        <button
          v-for="stop in stops"
          :key="stop.name"
          type="button"
          class="range-label"
          :class="[`zone-${stop.zone}`, { skipped: stop.skipped, failed: stop.failed }]"
          :style="{ left: position(stop.index) }"
          :title="
            stop.skipped
              ? `${stop.label}：当前设置下会被跳过`
              : stop.failed
                ? `${stop.label}：上次失败`
                : stop.label
          "
          tabindex="-1"
          @click="pick(stop.index)"
        >
          {{ stop.label }}
        </button>
      </div>
    </div>
    <p class="range-legend" aria-live="polite">
      <span v-for="item in legend" :key="item.zone" class="legend-item" :class="`zone-${item.zone}`">
        <i aria-hidden="true"></i><b>{{ item.verb }}</b> {{ item.text }}
      </span>
    </p>
    <p v-if="unresolved.length && !single" class="range-note">
      「{{ unresolved.join("、") }}」还没有可复用的结果，会和后面的阶段一起运行。
    </p>
  </div>
</template>
