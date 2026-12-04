> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 原木板材多路召回与检疫禁运库位实时联动引擎 (`timber_lot_recall`)

面向港口木材现货交易与林业检疫履约场景的多路召回与库位放行引擎。系统完全基于 Python 3.11 标准库实现（零第三方依赖），围绕「木材现货寻源请求 → 树种规格召回集与检疫禁运履约放行单」构建 7 个物理隔离的业务子包与 SQLite WAL 状态联动仓库。

## 系统架构与模块职责

```text
寻源请求 ─▶ M1 lumber_parser (树种拉丁名/径级单位归一/UTC时点锁定)
         ─▶ M2 vector_bm25_mix (BM25F词法 + 物理属性向量 + RRF/分位数异构融合)
         ─▶ M3 quarantine_block (显式优先级裁决 + 半开时间窗[start,end) + 重叠冲突检出)
         ─▶ M4 yard_dispatch (堆场库位冻结/装车能力硬过滤 + Point-in-Time历史特征拼装 + 合供池)
         ─▶ M5 exposure_debias (展厅位置IPS去偏 + 极端值稳定LogSumExp/Softmax)
         ─▶ M6 lot_diversifier (产地/树种等级滑窗重排 + 空命中安全态 + 版本联动缓存)
         ─▶ M8 cross_batch_consolidator (跨批合供放行排位 + 同库吊装余量台账 + 拆批/短驳/窗口成本裁决)
         ─▶ M7 timber_audit (多路召回折损归因 + 空相关集安全指标 + 防篡改放行审计凭证)
```

所有跨模块可变状态（检疫禁运令版本 `embargo_revision`、堆场库位冻结状态 `yard_revision`、聚合状态摘要 `state_digest`、时序出库遥测、召回缓存与吊装占位台账 `allocation_holds`）统一落盘于 `src/timber_lot_recall/core/yard_vault.py` 管理的 SQLite WAL 数据库中。下发新禁运令或冻结堆场库位后，状态版本号递增、自动作废全部陈旧召回缓存，并即时撤销命中批次的吊装占位（原占位不保留、重跑不新增）。

单批材积不足整单时，M8 将合规批次（含 M4 合供池）按去偏综合分排位后做跨批合供裁决：同库吊装余量按实际占用共享扣减、不重复分给多个批次；拆批可补足缺口但多占吊装并增加短驳，少拆省运力却可能凑不足或错过装车窗口，由成本模型（缺口罚 + 拆批费 + 吊装作业费 + 短驳费 + 窗口罚）确定性裁决；加总仍不足则保留缺口，方案与占位一并写入可复核凭证。

## 快速启动

### 1. 本地运行测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 命令体验

```bash
# 运行基线召回 -> 缓存命中 -> 下发紧急禁运令 -> 自动失效重算全流程
PYTHONPATH=src python3 -m timber_lot_recall.cli demo

# 运行脏数据与降级场景（全禁运空命中、冲突豁免、解禁首秒边界、缺单位异常大单）
PYTHONPATH=src python3 -m timber_lot_recall.cli degraded

# 执行单条现货寻源查询
PYTHONPATH=src python3 -m timber_lot_recall.cli recall \
  --query "辐射松 含水率<=28% 径级340mm 6米 需求50方" \
  --query-ts "2026-11-15T10:00:00Z" \
  --top-k 5

# 冻结指定堆场库位（自动作废陈旧召回缓存并撤销命中占位）
PYTHONPATH=src python3 -m timber_lot_recall.cli freeze-bay \
  --bay-id LS-C07 --reason "岚山港龙门吊检修封仓"

# 跨批合供：单批不足时多批加总凑单，保留缺口与吊装台账
PYTHONPATH=src python3 -m timber_lot_recall.cli recall \
  --query "欧洲云杉 需求150方" \
  --query-ts "2026-11-15T10:00:00Z" \
  --top-k 5

# 查阅指定时点的活跃吊装占位与各库位占用台账
PYTHONPATH=src python3 -m timber_lot_recall.cli holds --now-ts "2026-11-15T10:30:00Z"

# 查阅放行审计凭证
PYTHONPATH=src python3 -m timber_lot_recall.cli audit --limit 10
```

### 3. 启动 HTTP 服务与 Docker Compose

```bash
# 本地启动标准库 ThreadingHTTPServer
PYTHONPATH=src TIMBER_PORT=8000 python3 -m timber_lot_recall.server

# 或通过 Docker Compose 启动（宿主机 18209 映射容器 8000）
docker compose up --build
```

主要接口：`GET /healthz`、`GET /routes`、`GET /api/state`、`GET /api/bays`、`GET /api/embargoes`、`POST /api/recall`、`POST /api/embargoes`、`POST /api/bays/freeze`、`GET /api/audit/vouchers`、`GET /api/holds`、`POST /api/demo`、`POST /api/degraded`。

## 深入文档

- 模块清单与算法陷阱登记见 [docs/DEPTH.md](docs/DEPTH.md)
- 领域契约、数据字典与状态传播规范见 [docs/SPEC.md](docs/SPEC.md)
