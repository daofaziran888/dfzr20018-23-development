# 中药材种植溯源管理平台

种植户、质检员和采购商协作管理中药材从种源选育、田间管理、采收加工到流通溯源的全链条数据，确保每批药材可追溯至具体地块与农事操作。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              业务模块配置（18个基础模块 + 施肥结算）
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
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
| 种源管理 | `seed_source` | 种源档案 | 品种名称、种源产地、供应单位 |
| 地块台账 | `plot` | 种植地块 | 地块编号、面积亩数、土壤类型 |
| 农事记录 | `cultivation` | 农事台账 | 操作类型、操作日期、使用农资 |
| 农药施用 | `pesticide` | 施药记录 | 农药名称、稀释倍数、施用面积 |
| 施肥管理 | `fertilizer` | 施肥记录 | 肥料名称、施用量、施用方式 |
| 施肥结算 | `fertilizer_settlement` | 地块用肥结算单 | 结算单号、地块、批号、实用量、结算状态 |
| 灌溉排涝 | `irrigation` | 灌溉记录 | 灌溉方式、用水量、灌溉时段 |
| 生长观测 | `growth` | 观测记录 | 观测日期、株高厘米、叶片数 |
| 采收记录 | `harvest` | 采收批次 | 采收日期、采收部位、鲜重公斤 |
| 产地加工 | `processing` | 加工记录 | 加工方法、加工日期、成品名称 |
| 质量检测 | `quality_test` | 检测报告 | 检测项目、检测标准、检测结果 |
| 仓储管理 | `warehouse` | 入库记录 | 批次编号、入库数量、仓储条件 |
| 溯源码 | `trace_code` | 溯源码 | 溯源码号、关联批次、生成日期 |
| 认证管理 | `certification` | 认证档案 | 认证类型、认证机构、发证日期 |
| 采购订单 | `purchase` | 订单 | 采购商、药材品种、订购数量 |
| 出库发运 | `shipment` | 发运单 | 发运批次、承运单位、发运日期 |
| 退货处理 | `return_order` | 退货单 | 退货原因、退货数量、申请日期 |
| 行情监测 | `price_trend` | 行情数据 | 药材品种、市场报价、报价日期 |
| 产量年报 | `annual_output` | 年报统计 | 统计年度、总产量公斤、平均亩产 |

## 施肥结算：地块用肥结算单与第二次安排

施肥管理在通用施肥记录之外，补齐了“同次作业实际用量 → 可恢复的地块用肥结算单 → 凭单办理第二次安排”的闭环，领域逻辑集中在 `backend/app/services/fertilizer_settlement.py`，专用路由在 `backend/app/routers/fertilizer_settlement.py`，前端入口为地块台账每行的「施肥安排」按钮与侧边栏「施肥结算」页（`frontend/src/views/FertSettlementView.vue`）。

核心规则：

- **回执核对范围**：结算施肥回执只按 `(地块, 批号)` 核对；西地的用肥不会冲抵东地授权。
- **幂等结算**：同一回执按 `回执编号/幂等键` 去重；没有编号时按内容指纹去重，9 公斤重提只结算一次。
- **只认真实凭据**：`待录/草稿` 状态且未确认实用的记录不计入使用量。
- **三个数字分别查核**：`调整前批准`（如 18kg）、`使用量`（第一次结算口径，如 9kg）、`调整后剩余`（负责人更正值，如 5kg）各自留痕，见 `GET /api/fertilizer-settlement/state?plot=东地&batch=批号`。
- **额度更正**：`POST /api/fert-approvals/{id}/adjust` 记录更正前剩余、更正后剩余与原因。
- **时段与现场执行**：`POST /api/fert-slots` 登记当日时段；批准/安排创建时可保留时段；`POST /api/fert-approvals/{id}/issue` 下达现场执行；申请详情返回 `时段已保留`、`可下达现场执行`、`结算待落单`。
- **第二次安排凭单办理**：`POST /api/fert-arrangements`（或对草稿调用 `POST /api/fert-arrangements/{id}/complete`）必须引用已结算的结算单；可授权量按办理当时 `调整后剩余 − 已正式安排量` 核定，超量或跨地块单据返回 `ok:false`。
- **可恢复性**：全部数据写入 sqlite（`WORKBENCH_DB` 可指定库文件），现场断网后重新进入或重启进程，凭结算单号/回执编号仍能对上实际使用量。

主要接口（`/api/fert-*` 与 `/api/fertilizer/...` 两组路径等价）：

```text
GET  /api/fertilizer-settlement/state?plot=&batch=&date=   地块+批号查核账户
GET  /api/fertilizer-settlement/plots/{plot_ref}/entry       地块台账施肥安排入口聚合
POST /api/fert-receipts                                   提交结算回执（支持 草稿:true 暂存）
POST /api/fert-receipts/{id}/submit                        待录回执上报为实用凭据
GET  /api/fert-receipts | /api/fert-settlements | /api/fert-slots | /api/fert-approvals
POST /api/fert-slots                                       登记当日施肥时段
POST /api/fert-approvals                                   第一次施肥批准
POST /api/fert-approvals/{id}/adjust                        更正剩余额度
POST /api/fert-approvals/{id}/issue                        下达现场执行
POST /api/fert-arrangements                                凭结算单办理第二次安排（草稿/正式）
POST /api/fert-arrangements/{id}/complete                 开始提交的草稿凭单正式办理
```

领域回归测试：`cd backend && .venv/bin/python -m unittest tests.test_fertilizer_settlement -v`。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
