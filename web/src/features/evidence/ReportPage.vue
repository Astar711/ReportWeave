<script setup lang="ts">
import { ref } from 'vue'
defineProps<{url:string; page:number}>()
const zoom = ref(false)
</script>
<template>
  <button class="plain" @click="zoom = !zoom">{{ zoom ? '适应宽度' : '放大原页' }}</button>
  <div class="paper"><img :class="{zoom}" :src="url" :alt="'年报原页 · 第 '+page+' 页'"></div>
</template>
