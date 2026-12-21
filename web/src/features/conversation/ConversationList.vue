<script setup lang="ts">
import { computed } from 'vue'
import { useConversations } from './useConversations'
import { labels } from '../chat/jobProgress'
const props = defineProps<{user:string; current:string; status?:string; busy:boolean}>()
defineEmits<{create:[]}>()
const { rows, statuses, list } = useConversations(props.user, props.current, computed(() => props.status))
const { hasNextPage, fetchNextPage, isFetching, isError, refetch } = list
</script>
<template>
  <aside class="sessions">
    <button class="new" :disabled="busy" @click="$emit('create')">新建会话</button>
    <h3>最近会话</h3>
    <RouterLink v-for="row in rows" :key="row.id" :to="'/chat/'+row.id" class="session">
      <b>{{ row.title }}</b>
      <small>{{ new Date(row.updated_at).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) }}
        {{ labels[statuses[row.id] || ''] }}</small>
    </RouterLink>
    <p v-if="!rows.length && !isFetching && !isError">暂无历史会话</p>
    <button v-if="isError" class="plain" @click="refetch()">重新加载</button>
    <button v-else-if="hasNextPage" class="plain" :disabled="isFetching" @click="fetchNextPage()">更多会话</button>
  </aside>
</template>
