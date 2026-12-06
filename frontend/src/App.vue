<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">土壤污染详查数据系统</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">环境工程师、采样员和数据分析师共同管理农用地和建设用地土壤污染详查，记录样品检测结果和风险分级，核验修复效果后按地块编制污染管控方案。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "跨模块仪表板", path: "/dashboard" }, { label: "工段凭证台账", path: "/segment-ledger" }, { label: "地块登记", path: "/plot_register" }, { label: "采样布点", path: "/sample_point" }, { label: "样品流转", path: "/sample_dispatch" }, { label: "检测结果", path: "/detect_result" }, { label: "风险分级", path: "/risk_grade" }, { label: "修复方案", path: "/remedy_plan" }, { label: "修复进展", path: "/remedy_progress" }, { label: "效果评估", path: "/effect_assess" }, { label: "管控措施", path: "/control_measure" }, { label: "监测井管理", path: "/monitor_well" }, { label: "地下水检测", path: "/groundwater_test" }, { label: "农用地安全", path: "/agriculture_safe" }, { label: "技术评审", path: "/tech_review" }, { label: "企业监管", path: "/enterprise_super" }, { label: "信息公开", path: "/public_disclose" }, { label: "数据汇总", path: "/data_summary" }, { label: "质量控制", path: "/quality_control" }, { label: "技术培训", path: "/training_record" }]
</script>
