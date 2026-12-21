<script setup lang="ts">
const offset = defineModel<number>({required:true})
defineProps<{count:number}>()
</script>
<template>
  <div v-if="offset || count===20" class="line">
    <button class="plain" :disabled="!offset" @click="offset-=20">上一页</button>
    <small>第 {{ offset/20+1 }} 页</small>
    <button class="plain" :disabled="count<20" @click="offset+=20">下一页</button>
  </div>
</template>
