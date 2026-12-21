<script setup lang="ts">
import { labels } from './jobProgress'
import type { Progress } from '../../shared/api/sse'
defineProps<{events: Progress[]; incomplete:boolean; status:string}>()
</script>
<template>
  <details class="timeline">
    <summary><span role="status">{{ status }}</span> · 执行记录</summary>
    <p v-if="incomplete">部分记录已过期，仅显示可用阶段。</p>
    <p v-else-if="!events.length">暂无执行记录</p>
    <div v-for="event in events" :key="event.seq" class="line">
      <span>{{ event.seq }}　{{ labels[event.stage] }}</span>
      <small>开始后 {{ (event.elapsed_ms / 1000).toFixed(2) }} 秒</small>
    </div>
  </details>
</template>
