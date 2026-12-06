<script setup lang="ts">
import { computed } from "vue";

import { useSpringMesh } from "@/composables/useSpringMesh";
import {
  ariaLabel,
  arrowPath,
  HEIGHT,
  KIND_NAMES,
  labelSide,
  type MeshGroup,
  type MeshNode,
  type Placed,
  placeGroup,
  shorten,
  WIDTH,
} from "@/utils/meshLayout";

export type { MeshKind, MeshNode, MeshStatus } from "@/utils/meshLayout";

const props = defineProps<{
  hub: MeshNode;
  local: MeshNode[];
  remote: MeshNode[];
  external: MeshNode[];
  /** 哪些分组末尾显示「＋」入口 */
  addable: Partial<Record<MeshGroup, string>>;
  selectedKey?: string;
}>();

const emit = defineEmits<{
  select: [node: MeshNode];
  add: [kind: MeshGroup];
}>();

const placed = computed<Placed[]>(() => [
  ...placeGroup("local", props.local, props.addable.local),
  ...placeGroup("remote", props.remote, props.addable.remote),
  ...placeGroup("external", props.external, props.addable.external),
]);

const hubKey = computed(() => `hub:${props.hub.id}`);

const { svg, dragKey, pointOf, hubPoint, startDrag, moveDrag, endDrag, click, keydown } = useSpringMesh(
  placed,
  hubKey,
);

function arrowOf(item: Placed): string {
  return arrowPath(item, hubPoint.value, pointOf(item.key, item.home));
}

function activate(item: Placed): void {
  if (item.node) emit("select", item.node);
  else emit("add", item.kind);
}
</script>

<template>
  <div class="mesh-canvas">
    <svg
      ref="svg"
      class="mesh-topology"
      :viewBox="`0 0 ${WIDTH} ${HEIGHT}`"
      role="group"
      aria-label="计算服务网状拓扑，节点可拖动"
      preserveAspectRatio="xMidYMid meet"
    >
      <g class="mesh-edges">
        <line
          v-for="item in placed"
          :key="`edge-${item.key}`"
          class="mesh-edge"
          :class="[
            `kind-${item.kind}`,
            item.node ? `status-${item.node.status}` : 'status-add',
            { selected: item.node && selectedKey === item.key },
          ]"
          :x1="hubPoint.x"
          :y1="hubPoint.y"
          :x2="pointOf(item.key, item.home).x"
          :y2="pointOf(item.key, item.home).y"
        />
      </g>

      <g class="mesh-arrows" aria-hidden="true">
        <template v-for="item in placed" :key="`arrow-${item.key}`">
          <path
            v-if="arrowOf(item)"
            class="mesh-arrow"
            :class="[
              `kind-${item.kind}`,
              `status-${item.node?.status ?? 'add'}`,
              { selected: item.node && selectedKey === item.key },
            ]"
            :d="arrowOf(item)"
          />
        </template>
      </g>

      <g
        v-for="item in placed"
        :key="item.key"
        class="mesh-vertex"
        :class="[
          `kind-${item.kind}`,
          item.node ? `status-${item.node.status}` : 'status-add',
          { selected: item.node && selectedKey === item.key, dragging: dragKey === item.key },
        ]"
        role="button"
        tabindex="0"
        :aria-label="ariaLabel(item, addable[item.kind])"
        :transform="`translate(${pointOf(item.key, item.home).x} ${pointOf(item.key, item.home).y})`"
        @pointerdown="startDrag($event, item.key)"
        @pointermove="moveDrag"
        @pointerup="endDrag"
        @pointercancel="endDrag"
        @click="click(item.key, () => activate(item))"
        @keydown="keydown($event, item.key, () => activate(item))"
      >
        <title v-if="item.node">{{ item.node.label }}</title>
        <template v-if="item.node">
          <rect
            v-if="item.kind === 'local'"
            class="mesh-shape"
            x="-24"
            y="-20"
            width="48"
            height="40"
            rx="10"
          />
          <circle v-else-if="item.kind === 'remote'" class="mesh-shape" r="22" />
          <rect
            v-else
            class="mesh-shape"
            x="-18"
            y="-18"
            width="36"
            height="36"
            rx="5"
            transform="rotate(45)"
          />
          <circle class="mesh-dot" cx="17" cy="-17" r="5.5" />
        </template>
        <template v-else>
          <circle class="mesh-shape mesh-add-shape" r="17" />
          <path class="mesh-plus" d="M-6 0H6M0 -6V6" />
        </template>

        <text
          class="mesh-label"
          :class="{ 'mesh-label-add': !item.node }"
          :x="labelSide(item.kind) === 'left' ? -34 : labelSide(item.kind) === 'right' ? 34 : 0"
          :y="labelSide(item.kind) === 'below' ? 44 : item.node?.sub ? -2 : 4"
          :text-anchor="
            labelSide(item.kind) === 'left' ? 'end' : labelSide(item.kind) === 'right' ? 'start' : 'middle'
          "
        >
          {{ item.node ? shorten(item.node.label) : (addable[item.kind] ?? "") }}
        </text>
        <text
          v-if="item.node?.sub"
          class="mesh-sub"
          :x="labelSide(item.kind) === 'left' ? -34 : labelSide(item.kind) === 'right' ? 34 : 0"
          :y="labelSide(item.kind) === 'below' ? 60 : 14"
          :text-anchor="
            labelSide(item.kind) === 'left' ? 'end' : labelSide(item.kind) === 'right' ? 'start' : 'middle'
          "
        >
          {{ item.node.sub }}
        </text>
      </g>

      <g
        class="mesh-vertex mesh-hub kind-hub"
        :class="{ selected: selectedKey === hubKey, dragging: dragKey === hubKey }"
        role="button"
        tabindex="0"
        :aria-label="`${KIND_NAMES.hub} ${hub.label}，点击查看详情，方向键推动`"
        :transform="`translate(${hubPoint.x} ${hubPoint.y})`"
        @pointerdown="startDrag($event, hubKey)"
        @pointermove="moveDrag"
        @pointerup="endDrag"
        @pointercancel="endDrag"
        @click="click(hubKey, () => emit('select', hub))"
        @keydown="keydown($event, hubKey, () => emit('select', hub))"
      >
        <circle class="mesh-halo" r="62" />
        <circle class="mesh-shape" r="46" />
        <text class="mesh-hub-title" y="-3" text-anchor="middle">{{ hub.label }}</text>
        <text v-if="hub.sub" class="mesh-hub-sub" y="16" text-anchor="middle">{{ hub.sub }}</text>
      </g>
    </svg>
  </div>
</template>
