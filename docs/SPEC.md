# 领域契约与工程规格说明书 (SPEC)

## 1. 业务域与核心对象

本系统服务于港口木材现货寻源与林木检疫履约调度。输入为采购商提交的非结构化或半结构化现货寻源请求（包含树种俗称/拉丁名、含水率约束、径级、材长、气干密度、烘干要求与采购材积），输出为经过双路召回、检疫禁运裁决、堆场装车门禁过滤、展位去偏排序与产地多样性重排的现货放行清单，以及可追溯的防篡改放行审计凭证。

## 2. 模块依赖拓扑（严格 DAG）

```text
core.yard_vault (SQLite WAL 持久化底座，零向上依赖)
  ▲
  ├── M3 quarantine_block ──▶ M1 lumber_parser.contracts
  ├── M4 yard_dispatch    ──▶ M1 lumber_parser.contracts, M3 quarantine_block.contracts
  ├── M6 lot_diversifier  ──▶ M1 lumber_parser.contracts, M5 exposure_debias.contracts
  └── M7 timber_audit     ──▶ M1..M6 contracts

M2 vector_bm25_mix ──▶ M1 lumber_parser.contracts
M5 exposure_debias ──▶ M2 vector_bm25_mix.contracts, M4 yard_dispatch.contracts
```

所有跨模块导入严格限制在各子包公开门面（`__init__.py`、`contracts.py`、`service.py`），禁止跨模块穿透私有算法实现文件。

## 3. 核心数据结构与单位规约

| 概念 | 标准字段 | 规范单位 / 枚举 |
| --- | --- | --- |
| 树种标识 | `species_latin` | 植物学拉丁双名，如 `Pinus radiata`、`Picea abies`、`Quercus alba` |
| 锯切形态 | `cut_form` | `ROUND_LOG`（原木）、`SAWN_BOARD`（板材/锯材）、`TIMBER_BEAM`（方料） |
| 径级规格 | `diameter_cm` | 厘米 (`cm`)；输入中的 `mm`、`m`、`inch` 均统一换算并留存 `UnitNormalizationTrace` |
| 材长规格 | `length_m` | 米 (`m`)；输入中的英尺 `ft` 按 `0.3048` 换算 |
| 含水率 | `moisture_pct` | 百分数 (`%`)，范围钳制于 `[4.0, 80.0]`；小数比值自动乘 `100` |
| 气干密度 | `density_kg_m3` | `kg/m3`；输入中的 `g/cm3` 按 `* 1000` 换算 |
| 采购材积 | `required_volume_m3` | 立方米 (`m3` / 方) |
| 检疫动作 | `action` | `EMBARGO` (40) > `FUMIGATION_HOLD` (30) > `INSPECTION_PASS` (20) > `EXEMPT` (10) |
| 放行状态码 | `status_code` | `OK`、`OK_PARTIAL`、`DEGRADED_PARTIAL`、`EMPTY_NO_RECALL_HITS`、`EMPTY_ALL_QUARANTINED`、`EMPTY_ALL_BAYS_FROZEN`、`EMPTY_NO_DISPATCHABLE_LOTS` |

## 4. 跨模块状态传播与缓存失效协议

1. `YardVault` 在 SQLite WAL 中维护 `state_meta` (`embargo_revision`, `yard_revision`, `state_digest`)。
2. 每次调用 `QuarantineBlockService.issue_embargo` 或 `YardDispatchService.freeze_bay`：
   - 原子写入新规则或更新库位冻结标记；
   - 对应版本号 `+1`；
   - 基于全部活跃检疫规则与堆场库位快照重新计算 SHA-256 `state_digest`；
   - 将 `recall_cache` 中所有 `status='VALID'` 的历史记录标记为 `INVALIDATED` 并写入失效时间戳。
3. `LotDiversifierService` 仅允许读取 `(query_signature, current_state_digest)` 完全匹配且 `status='VALID'` 的缓存记录；状态一旦变动，旧缓存立即失效并触发端到端重算与新凭证生成。

## 5. HTTP API 契约

| 方法与路径 | 说明 |
| --- | --- |
| `GET /healthz` | 返回服务存活状态、当前双版本号与货批总数 |
| `GET /routes` | 返回全部已注册路由元信息 |
| `GET /api/state` | 返回 `embargo_revision`、`yard_revision`、`state_digest` 及缓存命中/失效计数 |
| `GET /api/bays` | 返回全部堆场库位装车能力与冻结状态 |
| `GET /api/embargoes` | 返回全部活跃检疫规则与生效时间窗 |
| `POST /api/recall` | 执行现货寻源召回与放行，返回放行清单与审计凭证 |
| `POST /api/embargoes` | 下发/更新检疫规则，返回新状态摘要、失效缓存数及重叠冲突列表 |
| `POST /api/bays/freeze` | 冻结或解冻指定堆场库位，返回新状态摘要与失效缓存数 |
| `GET /api/audit/vouchers` | 分页查看近期落库的防篡改放行审计凭证 |
| `GET /api/audit/vouchers/{id}` | 按凭证号查询完整漏斗折损、检疫拦截清单与安全评测指标 |
