<script setup lang="ts">
import type { Models } from '../../shared/api/http'
import { useWorkbench } from '../../stores/workbench'
defineProps<{runId:string; citations:Models['Citation'][]; canRead:boolean}>()
const ui = useWorkbench()
</script>
<template>
  <div class="sources">
    <small>引用资料</small>
    <button v-for="(citation,i) in citations" :key="i" class="chip" :disabled="!canRead"
      :title="citation.quote" @click="ui.selection={runId,citation}">[{{ i+1 }}] 第 {{ citation.pdf_page }} 页</button>
  </div>
</template>
