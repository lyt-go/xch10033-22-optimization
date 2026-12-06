import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import SegmentLedgerView from '@/views/SegmentLedgerView.vue'
import SoilPollutionDashboard from '@/views/SoilPollutionDashboard.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/dashboard', name: 'dashboard', component: SoilPollutionDashboard },
    { path: '/segment-ledger', name: 'segment-ledger', component: SegmentLedgerView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
