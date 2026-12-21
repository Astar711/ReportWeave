<script setup lang="ts">
const text = defineModel<string>({required:true})
defineProps<{busy:boolean; running:boolean; retry:boolean; stopping:boolean}>()
defineEmits<{ask:[]; cancel:[]}>()
</script>
<template>
  <form class="composer" @submit.prevent="!running && $emit('ask')">
    <textarea v-model="text" rows="2" maxlength="8000" :readonly="retry || busy"
      aria-label="年报问题" placeholder="输入公司、年度和你想核对的财务指标…" />
    <div class="line">
      <small>{{ text?.length || 0 }} / 8000</small>
      <button v-if="running" type="button" :disabled="busy || stopping" @click="$emit('cancel')">停止任务</button>
      <button v-else :disabled="busy || (!retry && !text?.trim())">{{ retry ? '确认上次提交' : '发送问题' }}</button>
    </div>
  </form>
</template>
