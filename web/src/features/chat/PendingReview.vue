<script setup lang="ts">
import type { Models } from '../../shared/api/http'
defineProps<{materials:Models['ReviewView'][]}>()
</script>
<template>
  <section class="review">
    <strong>待人工复核 · 未纳入已核验结果</strong>
    <details v-for="(item,index) in materials" :key="index">
      <summary>{{ item.report_year }} 年报 · 第 {{ item.pages.join('、') }} 页 · {{ item.reason }}</summary>
      <p>{{ item.text }}</p>
    </details>
  </section>
</template>
