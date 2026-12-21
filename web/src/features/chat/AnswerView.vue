<script setup lang="ts">
import { computed, defineAsyncComponent } from 'vue'
import { formatAnswer, readerText } from './answerMarkdown'
import { identity } from '../auth/useSession'
import type { Models } from '../../shared/api/http'
import FactTable from '../visualization/FactTable.vue'
import CitationList from '../evidence/CitationList.vue'
import PendingReview from './PendingReview.vue'
import CalculationDetail from '../visualization/CalculationDetail.vue'
const FinancialChart = defineAsyncComponent(() => import('../visualization/FinancialChart.vue'))
const props = defineProps<{answer:Models['AnswerView']}>()
const canRead = computed(() => !!identity.value?.permissions.includes('report:read'))
// 正文中已含计算说明的旧轮次不重复展示。
const extra = computed(() => (props.answer.calculations || []).filter(line => !props.answer.answer.includes(line)).map(readerText))
const content = computed(() => formatAnswer(props.answer.answer))
</script>
<template>
  <article class="answer">
    <div class="byline"><span aria-hidden="true">R</span> ReportWeave <small v-if="answer.status==='pending_review'">部分待复核</small></div>
    <div class="prose" v-html="content.html"></div>
    <aside v-if="content.notes.length" class="answer-notes">
      <strong>资料说明</strong>
      <div v-for="(note,i) in content.notes" :key="i" v-html="note"></div>
    </aside>
    <FactTable v-if="answer.table?.length" :run-id="answer.run_id" :facts="answer.table" :can-read="canRead"/>
    <p v-for="line in extra" :key="line">{{ line }}</p>
    <CalculationDetail v-for="record in answer.computation_records" :key="record.id"
      :record="record" :answer="answer" :can-read="canRead"/>
    <FinancialChart v-if="answer.chart" :answer="answer" :can-read="canRead"/>
    <CitationList v-if="answer.citations?.length" :run-id="answer.run_id" :citations="answer.citations" :can-read="canRead"/>
    <PendingReview v-if="answer.pending_review?.length" :materials="answer.pending_review"/>
  </article>
</template>
