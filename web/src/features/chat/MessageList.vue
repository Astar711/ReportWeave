<script setup lang="ts">
import { ref, watch, nextTick, onMounted } from 'vue'
import type { Turn } from '../conversation/useMessageHistory'
import AnswerView from './AnswerView.vue'
const props = defineProps<{turns:Turn[]; pending?:string}>()
const feed = ref<HTMLElement>()
// 加载更早消息时保留滚动位置，只有尾部变化时才滚动到底部。
async function scrollEnd() {
  await nextTick()
  if (feed.value) feed.value.scrollTop = feed.value.scrollHeight
}
watch(() => [props.turns.at(-1)?.run_id, props.pending].join(':'),scrollEnd)
onMounted(scrollEnd)
</script>
<template>
  <div class="feed" ref="feed">
    <slot name="older"/>
    <section v-for="row in turns" :key="row.run_id">
      <div class="bubble">{{ row.question }}</div>
      <AnswerView :answer="row"/>
    </section>
    <div v-if="pending" class="bubble">{{ pending }}</div>
    <slot/>
  </div>
</template>
