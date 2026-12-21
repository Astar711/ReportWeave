<script setup lang="ts">
import { computed } from 'vue'
import type { Models } from '../../shared/api/http'
import FactTable from './FactTable.vue'
import { operands } from './resolveSource'
const props = defineProps<{answer:Models['AnswerView']; record:Models['Calculation']; canRead:boolean}>()
const rows = computed(() => operands(props.answer, props.record))
const growth = computed(() => props.record.operation === 'growth')
</script>
<template>
  <details class="calculation">
    <summary>{{ growth ? '增长率' : '差额' }} · {{ record.result }} {{ record.unit }}　查看计算依据</summary>
    <template v-if="rows.length===2">
      <p>{{ rows[0]!.metric }} · 统一为{{ rows[0]!.unit }}后计算</p>
      <code>({{ rows[0]!.value }} − {{ record.base_value }}){{ growth ? ' ÷ '+record.base_value+' × 100%' : '' }} = {{ record.result }}{{ record.unit }}</code>
      <p v-if="record.comparative_row">本期报表比较行 · {{ record.comparative_row }}</p>
      <FactTable :run-id="answer.run_id" :facts="rows" :can-read="canRead"/>
    </template>
    <p v-else>操作数来源不完整，无法追溯。</p>
  </details>
</template>
