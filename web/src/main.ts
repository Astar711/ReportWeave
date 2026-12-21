import { createApp } from 'vue'
import { VueQueryPlugin } from '@tanstack/vue-query'
import { pinia, queries } from './app/plugins'
import { router } from './router'
import App from './app/App.vue'
import './styles.css'

createApp(App).use(pinia).use(VueQueryPlugin, { queryClient: queries }).use(router).mount('#app')
