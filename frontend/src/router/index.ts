import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import FertSettlementView from '@/views/FertSettlementView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/fertilizer-settlement', name: 'fert-settlement', component: FertSettlementView },
    {
      path: '/plot/:plotRef/fertilizer',
      name: 'plot-fertilizer',
      component: FertSettlementView,
      props: true,
    },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
