<script setup lang="ts">
import type { CreatedWorker } from "@/composables/useWorkerActions";
import { isAdmin, session } from "@/stores/session";
import { toast } from "@/stores/ui";

// 生成节点令牌：表单与一次性令牌展示。生成请求由页面里的 useWorkerActions 发出。
defineProps<{ hubUrl: string; incomingTitle: boolean; created: CreatedWorker | null }>();
defineEmits<{ create: [] }>();
const name = defineModel<string>("name", { required: true });
const personal = defineModel<boolean>("personal", { required: true });

async function copy(text: string): Promise<void> {
  await navigator.clipboard.writeText(text);
  toast("已复制");
}
</script>

<template>
  <section id="section-add-node" class="node-section">
    <div class="section-head">
      <h2>{{ incomingTitle ? "允许其它节点连入本机" : "添加节点" }}</h2>
    </div>
    <div class="add-node-card">
      <div class="inline-form">
        <label class="field compact"
          ><span>节点名称</span><input v-model="name" placeholder="例如：我的电脑"
        /></label>
        <label v-if="isAdmin() && session.mode === 'server'" class="check-inline">
          <input v-model="personal" type="checkbox" /> 只处理我自己的任务
        </label>
        <button class="primary-button" @click="$emit('create')">生成令牌</button>
      </div>
      <div v-if="created" class="token-box">
        <p>
          「{{ created.name }}」的令牌只显示这一次（{{
            created.shared ? "共享节点，可处理所有人的任务" : "个人节点"
          }}）：
        </p>
        <code class="copyable" @click="copy(created.token)">{{ created.token }}</code>
        <p>在另一台电脑运行，或直接复制下一行粘贴到对方网页「计算服务 → 连出到外部 Hub」：</p>
        <pre class="copyable" @click="copy(`course2md worker --hub ${hubUrl} --token ${created.token}`)">
uv tool install "course2md[asr,cuda]"
course2md worker --hub {{ hubUrl }} --token {{ created.token }}</pre>
        <p class="hint">
          没有 NVIDIA 显卡时去掉 cuda；只想承担整理任务可加 --without
          asr。局域网节点连接本地应用时，本地应用需用 --host 0.0.0.0 启动。
        </p>
      </div>
    </div>
  </section>
</template>
