<script setup lang="ts">
import type { Models } from '../../shared/api/http'
import { useWorkbench } from '../../stores/workbench'
defineProps<{runId:string; facts:Models['Fact'][]; canRead:boolean}>()
const ui = useWorkbench()
</script>
<template>
  <div class="table-wrap">
    <table>
      <thead><tr><th>指标</th><th>财年</th><th>口径</th><th>金额 / 数值</th><th>出处</th></tr></thead>
      <tbody>
        <tr v-for="fact in facts" :key="fact.id" :class="{chosen:ui.selection?.runId===runId && ui.selection.factId===fact.id}">
          <td>{{ fact.metric }}</td><td>{{ fact.year }}</td>
          <td>{{ fact.basis || '未标明' }}{{ fact.restated ? ' · 重述' : '' }}</td>
          <td><button class="plain amount" :disabled="!canRead || !fact.citation"
            @click="ui.selection={runId,factId:fact.id,citation:fact.citation}">{{ fact.value }} {{ fact.unit }}</button></td>
          <td>{{ fact.citation ? '第 '+fact.citation.pdf_page+' 页' : '无出处' }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
