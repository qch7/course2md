<script setup lang="ts">
// 拓扑图下方的图例与在线计数。
type Count = { online: number; total: number };

defineProps<{
  counts: { local: Count; remote: Count; external: Count };
  showExternal: boolean;
}>();
</script>

<template>
  <div class="mesh-foot">
    <ul class="mesh-legend">
      <li class="kind-hub"><span class="swatch"></span><strong>本机 Hub</strong></li>
      <li class="kind-local">
        <span class="swatch"></span><strong>本机节点</strong
        ><small>{{ counts.local.online }} / {{ counts.local.total }} 在线</small>
      </li>
      <li class="kind-remote">
        <span class="swatch"></span><strong>连入的节点</strong
        ><small>{{ counts.remote.online }} / {{ counts.remote.total }} 在线</small>
      </li>
      <li v-if="showExternal" class="kind-external">
        <span class="swatch"></span><strong>外部 Hub</strong
        ><small>{{ counts.external.online }} / {{ counts.external.total }} 在线</small>
      </li>
    </ul>
    <span class="mesh-tip">点击查看详情，可拖动 · 虚线离线，流动的线执行中</span>
    <span class="mesh-tip mesh-arrow-tip"
      >箭头 = 发起连接的一方 → 被连接的 Hub（任务下发方向与箭头相反）</span
    >
  </div>
</template>
