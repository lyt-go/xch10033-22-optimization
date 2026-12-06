# 土壤污染详查数据系统

环境工程师、采样员和数据分析师共同管理农用地和建设用地土壤污染详查，记录样品检测结果和风险分级，核验修复效果后按地块编制污染管控方案。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/segment_ledger.py  工段确认凭证台账接口
│   ├── app/segment_ledger/       凭证台账持久层、区间代数与领域服务
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 工段确认凭证台账

修复进展与修复方案各自更新施工记录时，并发完成会让方案验收读到不一致的累计。
分段施工量改为以「工段 + 米数区间」的凭证流办理，独立 SQLite 关系表
（`SEGMENT_LEDGER_DB`，默认 `backend/runtime/segment-ledger.sqlite3`）承载，
所有写操作在同一个 `BEGIN IMMEDIATE` 事务内完成校验与写入：

- 完成申请确认后生成明确凭证号（`SEG-CFM-xxxxxx`），回执丢失可按凭证号查回原确认；
- 同一工段的有效进度按区间**并集**复算，重叠施工段不会算两次；其他方案、其他工段不参与累计；
- 完结预审只认已确认凭证：未确认申请、未核验重叠冲突一律挡住，未核实区间不能记为已完工；
- 已确认区间可先领取下一段施工单（`WORK-ORDER-xxxxxx`），领取即占用，同一范围不能重复派给第二个班组；
  在途冲突未处理清楚时可退回，原确认号随施工单恢复可领取；
- 全部写接口要求携带 `idempotency_key`，回包重放返回首次结果，20 米不会被重复累加成 40 米；
- 方案完结必须依据通过预审的凭证，通用动作「方案调整」在无完结标记时被拦截。

测试：

```bash
cd backend
.venv/bin/python -I ../scripts/test_segment_ledger.py             # 端到端场景测试
.venv/bin/python -I ../scripts/test_segment_ledger_concurrent.py  # 多线程并发压力测试
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 地块登记 | `plot_register` | 地块档案 | 地块编号、地块位置、地块类型 |
| 采样布点 | `sample_point` | 采样点位 | 关联地块、点位编号、经纬度 |
| 样品流转 | `sample_dispatch` | 流转档案 | 采样点位、样品编号、样品类型 |
| 检测结果 | `detect_result` | 检测报告 | 样品编号、检测项目、分析方法 |
| 风险分级 | `risk_grade` | 分级结果 | 关联地块、污染物种类、污染程度 |
| 修复方案 | `remedy_plan` | 方案文档 | 关联地块、修复目标、修复技术 |
| 修复进展 | `remedy_progress` | 实施记录 | 关联方案、施工阶段、完成进度 |
| 效果评估 | `effect_assess` | 评估报告 | 关联方案、评估指标、修复前值 |
| 管控措施 | `control_measure` | 管控档案 | 关联地块、管控类型、管控范围 |
| 监测井管理 | `monitor_well` | 监测井档案 | 井位编号、关联地块、井深 |
| 地下水检测 | `groundwater_test` | 地下水数据 | 关联监测井、检测项目、检出值 |
| 农用地安全 | `agriculture_safe` | 安全利用 | 关联地块、农作物、超标元素 |
| 技术评审 | `tech_review` | 评审档案 | 评审项目、评审专家、评审意见 |
| 企业监管 | `enterprise_super` | 监管档案 | 企业名称、所属行业、监管地块 |
| 信息公开 | `public_disclose` | 公开档案 | 公开事项、公开内容、公开渠道 |
| 数据汇总 | `data_summary` | 汇总报表 | 汇总范围、时间周期、详查地块 |
| 质量控制 | `quality_control` | 质控记录 | 质控项目、质控措施、平行样 |
| 技术培训 | `training_record` | 培训记录 | 培训主题、培训对象、培训讲师 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
