<script setup lang="ts">
import {onMounted,onUnmounted,ref} from 'vue'
defineProps<{label:string;value?:number;total?:number}>()
const elapsed=ref(0)
let timer:ReturnType<typeof setInterval>
onMounted(()=>{
  const start=Date.now()
  timer=setInterval(()=>{elapsed.value=Math.floor((Date.now()-start)/1000)},1000)
})
onUnmounted(()=>clearInterval(timer))
</script>
<template>
  <div class="progress-box">
    <div><span role="status">{{label}}</span>
      <b v-if="total&&value!=null">{{Math.floor(value/total*100)}}%</b>
      <b v-else>已等待 {{elapsed}} 秒</b>
    </div>
    <progress v-if="total&&value!=null" :aria-label="label" :value="value" :max="total"/>
    <progress v-else :aria-label="label"/>
  </div>
</template>
<style scoped>
.progress-box{background:#eff6ff;color:#194986;border-radius:10px;padding:14px 16px;margin:12px 0;font-size:14px}
.progress-box div{display:flex;align-items:center;gap:10px;justify-content:space-between}
b{font-variant-numeric:tabular-nums;white-space:nowrap;font-size:13px}
progress{display:block;width:100%;height:8px;margin-top:10px;border:0;border-radius:5px;overflow:hidden;accent-color:#2368df}
progress:indeterminate{appearance:none;background:linear-gradient(90deg,#d6e6fc 25%,#3677dd 50%,#d6e6fc 75%) 0 / 240% 100%;animation:sweep 1.6s ease-in-out infinite alternate}
progress:indeterminate::-webkit-progress-bar{background:transparent}
@keyframes sweep{to{background-position:100%}}
@media(prefers-reduced-motion:reduce){progress:indeterminate{animation:none;background-position:center}}
</style>
