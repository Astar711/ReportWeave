<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { init, use, type ECharts } from 'echarts/core'
import { LineChart, BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { Models } from '../../shared/api/http'
import { useWorkbench } from '../../stores/workbench'
import { resolveSource } from './resolveSource'
import CalculationDetail from './CalculationDetail.vue'

use([LineChart,BarChart,GridComponent,TooltipComponent,CanvasRenderer])
const props = defineProps<{answer:Models['AnswerView']; canRead:boolean}>()
const host = ref<HTMLDivElement>(), ui = useWorkbench()
const index = ref(0)
const choices = computed(() => {
  const series = props.answer.chart?.series
  return Array.isArray(series) ? series.map(s=>String(s.name)) : []
})
const selected = ref<Models['Calculation']>()
let chart:ECharts|undefined, resize:ResizeObserver|undefined

// 只取允许的类型、标签和数值，不执行历史配置中的格式化函数或 HTML。
function draw() {
  const raw = props.answer.chart
  const row = Array.isArray(raw?.series) ? raw.series[index.value] : undefined
  const labels = row?.categories ?? (raw?.xAxis as {data?:unknown})?.data
  const unit = row?.unit ?? (raw?.yAxis as {name?:unknown})?.name
  chart?.clear()
  selected.value = undefined
  if (!Array.isArray(labels) || !row) return
  const series = [row].map(s => ({
    type:s.type==='bar' ? 'bar' as const : 'line' as const, name:String(s.name),
    data:Array.isArray(s.data) ? s.data.map(Number) : [], symbolSize:10,
  }))
  chart?.setOption({
    animation:false, color:['#2364e6'], grid:{left:65,right:24,top:40,bottom:54},
    tooltip:{trigger:'item',renderMode:'richText'},
    xAxis:{type:'category',data:labels.map(String),axisLabel:{width:95,overflow:'truncate'}},
    yAxis:{type:'value',name:String(unit ?? '')},series,
  })
}
onMounted(() => {
  chart = init(host.value!)
  chart.on('click', p => {
    if (!props.canRead || p.seriesIndex == null) return
    const source = resolveSource(props.answer,index.value,p.dataIndex)
    selected.value = source?.record
    if (source?.fact) ui.selection = {runId:props.answer.run_id,factId:source.fact.id,citation:source.fact.citation}
  })
  resize = new ResizeObserver(() => chart?.resize())
  resize.observe(host.value!)
  draw()
})
watch(index,draw)
watch(() => props.answer, () => { index.value=0; draw() })
onUnmounted(() => { resize?.disconnect(); chart?.dispose() })
</script>
<template>
  <div class="line" v-if="choices.length>1">
    <button v-for="(label,i) in choices" :key="i" :class="{plain:index!==i}" @click="index=i">{{ label }}</button>
  </div>
  <div ref="host" style="height:280px;width:100%" role="img" aria-label="财务指标图表"></div>
  <small v-if="canRead && answer.point_sources?.length">点击数据点查看来源</small>
  <CalculationDetail v-if="selected" :answer="answer" :record="selected" :can-read="canRead" open/>
</template>
