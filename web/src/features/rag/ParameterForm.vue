<script setup lang="ts">
import type { Schema, Values } from './api'
defineProps<{schema:Schema}>()
const model=defineModel<Values>({required:true})
import {labels} from './display'
function visible(key:string){
  const v=model.value
  if(key==='docling_ocr')return v.parser==='docling'
  if(key==='detect_tables')return v.parser==='pymupdf'
  if(['strip_headers','normalize_tables','link_tables'].includes(key))return v.clean
  if (key==='include_section_path') return v.text_strategy==='section'
  if (key==='rows_per_chunk') return v.table_strategy==='rows'
  if (key==='data_token_budget') return v.table_strategy==='tokens'
  if (key.startsWith('rerank_')) return v.rerank
  return key!=='rrf_k'||v.mode==='hybrid'
}
function adjust(){
  if(model.value.text_strategy==='fixed') model.value.include_section_path=false
}
</script>
<template>
  <div class="parameters">
    <template v-for="(spec,key) in schema" :key="key">
      <label v-if="visible(key)">{{ labels[key]||key }}
        <select v-if="spec.enum" v-model="model[key]" @change="adjust">
          <option v-for="opt in spec.enum" :key="opt" :value="opt">{{ labels[opt]||opt }}</option>
        </select>
        <input v-else-if="spec.type==='boolean'" type="checkbox" v-model="model[key]">
        <input v-else type="number" v-model.number="model[key]" required :min="spec.minimum" :max="spec.maximum">
      </label>
    </template>
  </div>
</template>
<style scoped>
.parameters {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
label{display:flex;flex-direction:column;justify-content:space-between;align-items:flex-start;font-size:13px;color:#48617b}
input[type=checkbox]{width:21px;height:21px;accent-color:#205bd7;margin:12px 0}
</style>
