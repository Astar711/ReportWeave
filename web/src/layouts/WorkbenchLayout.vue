<script setup lang="ts">
import { useWorkbench } from '../stores/workbench'
const ui = useWorkbench()
</script>
<template>
  <section class="desk" :class="{ reading: ui.selection, compact: ui.collapsed }">
    <slot v-if="!ui.collapsed" name="sessions"/>
    <section class="thread">
      <div class="toolbar">
        <button class="plain" @click="ui.collapsed = !ui.collapsed">{{ ui.collapsed ? '展开会话' : '收起会话' }}</button>
        <strong>年报研究工作台</strong>
      </div>
      <slot/>
    </section>
    <slot v-if="ui.selection" name="evidence"/>
  </section>
</template>
