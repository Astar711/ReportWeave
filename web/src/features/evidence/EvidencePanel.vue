<script setup lang="ts">
import { useWorkbench } from '../../stores/workbench'
import { useReportPage } from './useReportPage'
import ReportPage from './ReportPage.vue'
import type { ApiError } from '../../shared/api/http'
const ui = useWorkbench()
const emit = defineEmits<{denied:[error:ApiError]}>()
const { url,report,error } = useReportPage(() => ui.selection, e => {
  ui.selection = undefined
  emit('denied', e)
})
</script>
<template>
  <aside v-if="ui.selection" class="evidence">
    <div class="line"><strong>原文证据</strong><button class="plain" @click="ui.selection=undefined">关闭证据</button></div>
    <h3 v-if="report">{{ report.stock_code }} · {{ report.report_year }} 年报</h3>
    <small>PDF 第 {{ ui.selection.citation.pdf_page }} 页</small>
    <blockquote>{{ ui.selection.citation.quote }}</blockquote>
    <p v-if="error" role="alert">{{ error }}</p>
    <ReportPage v-else-if="url" :key="url" :url="url" :page="ui.selection.citation.pdf_page"/>
    <p v-else>正在读取原页…</p>
  </aside>
</template>
