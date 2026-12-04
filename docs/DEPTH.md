# 深度与模块验收登记表

- 项目：原木板材多路召回与检疫禁运库位实时联动引擎 (`timber_lot_recall`)
- 领域：AI/ML - 搜索与推荐
- 规模：精简
- 运行形态：纯后端 CLI + ThreadingHTTPServer API（Python 3.11 纯标准库）
- 持久化介质：SQLite WAL (`src/timber_lot_recall/core/yard_vault.py`)

## 功能模块

| 编号 | 模块名称 | 核心职责 | 核心文件 | 独立测试 |
| --- | --- | --- | --- | --- |
| M1 | `lumber_parser` | 原木/锯材树种拉丁名与俗称解析、含水率/径级/长度/密度/材积单位归一及 UTC 查询时点锁定 | `src/timber_lot_recall/lumber_parser/contracts.py`, `src/timber_lot_recall/lumber_parser/species_normalizer.py`, `src/timber_lot_recall/lumber_parser/service.py` | `tests/test_lumber_parser.py` |
| M2 | `vector_bm25_mix` | 树种规格词法 BM25F 多字段倒排、物理特性向量召回与异构尺度 RRF/分位数融合 | `src/timber_lot_recall/vector_bm25_mix/contracts.py`, `src/timber_lot_recall/vector_bm25_mix/hybrid_matcher.py`, `src/timber_lot_recall/vector_bm25_mix/service.py` | `tests/test_vector_bm25_mix.py` |
| M3 | `quarantine_block` | 林业检疫疫区禁运令显式优先级裁决、半开生效期 `[start, end)` 判定与生效窗重叠冲突检测 | `src/timber_lot_recall/quarantine_block/contracts.py`, `src/timber_lot_recall/quarantine_block/embargo_arbiter.py`, `src/timber_lot_recall/quarantine_block/service.py` | `tests/test_quarantine_block.py` |
| M4 | `yard_dispatch` | 堆场库位冻结状态、熏蒸室/装车能力硬过滤与严格 Point-in-Time 历史出库/点击特征拼装 | `src/timber_lot_recall/yard_dispatch/contracts.py`, `src/timber_lot_recall/yard_dispatch/bay_timeline.py`, `src/timber_lot_recall/yard_dispatch/service.py` | `tests/test_yard_dispatch.py` |
| M5 | `exposure_debias` | 现货大厅展位逆倾向加权（IPS）去偏打分与极端分值数值稳定 LogSumExp/Softmax 归一化 | `src/timber_lot_recall/exposure_debias/contracts.py`, `src/timber_lot_recall/exposure_debias/propensity_ranker.py`, `src/timber_lot_recall/exposure_debias/service.py` | `tests/test_exposure_debias.py` |
| M6 | `lot_diversifier` | 多产地与树种等级滑窗多样性重排、空命中显式状态码分类与状态摘要联动召回缓存失效 | `src/timber_lot_recall/lot_diversifier/contracts.py`, `src/timber_lot_recall/lot_diversifier/window_reranker.py`, `src/timber_lot_recall/lot_diversifier/service.py` | `tests/test_lot_diversifier.py` |
| M7 | `timber_audit` | 多路召回漏斗折损归因、空相关集零除安全评测指标与防篡改检疫放行审计凭证落库 | `src/timber_lot_recall/timber_audit/contracts.py`, `src/timber_lot_recall/timber_audit/voucher_ledger.py`, `src/timber_lot_recall/timber_audit/service.py` | `tests/test_timber_audit.py` |

## 陷阱登记

| 陷阱编号 | 陷阱场景 | 工程处理要点 | 处理位置 | 测试 |
| --- | --- | --- | --- | --- |
| TRAP-19 | 多条林木检疫/产地限运规则同时命中同一原木批次时的规则顺序依赖风险 | 采用显式确定性四元组 `(-priority, -action_severity, -version, rule_id)` 裁决，打乱或反转规则顺序后判决完全一致 | `src/timber_lot_recall/quarantine_block/embargo_arbiter.py` | `tests/test_quarantine_block.py::TestQuarantineBlock::test_trap19_order_invariant_multi_rule_priority_arbitration` |
| TRAP-23 | 检疫禁运令生效期端点闭区间误判导致解禁首秒仍被误拦 | 严格采用左闭右开半开区间 `effective_start_epoch <= query_ts_epoch < effective_end_epoch`，到达 `effective_end` 首秒即自动解除拦截 | `src/timber_lot_recall/quarantine_block/embargo_arbiter.py` | `tests/test_quarantine_block.py::TestQuarantineBlock::test_trap23_half_open_window_exact_boundaries` |
| TRAP-25 | 多版本检疫禁运令作用域交叉且生效窗重叠造成静默覆盖 | 对所有作用域相交的活跃规则两两校验 `max(s1, s2) < min(e1, e2)`，识别对立动作冲突与冗余重叠并附带胜出规则与重叠区间；相邻半开窗不误报 | `src/timber_lot_recall/quarantine_block/embargo_arbiter.py` | `tests/test_quarantine_block.py::TestQuarantineBlock::test_trap25_window_overlap_conflict_detection` |
| TRAP-31 | 极端正负打分或脏浮点输入下 Softmax/LogSumExp 上溢下溢产生 NaN/Inf | 在 `stable_softmax` 与 `stable_logsumexp` 中执行最大值平移 `x - max(x)`、`-700` 下溢截断与 NaN/Inf 保护，保证输出有限且概率和严格为 `1.0` | `src/timber_lot_recall/exposure_debias/propensity_ranker.py` | `tests/test_exposure_debias.py::TestExposureDebias::test_trap31_extreme_positive_and_negative_logits_softmax_stability` |
| TRAP-42 | 历史出库率与点击率特征混入查询时刻之后的未来遥测数据（穿越泄漏） | SQLite 查询与内存特征拼装双重强约束 `event_ts_epoch <= query_ts_epoch`，修改或新增未来事件绝不改变当前查询的特征向量 | `src/timber_lot_recall/yard_dispatch/bay_timeline.py` | `tests/test_yard_dispatch.py::TestYardDispatch::test_trap42_pit_features_immune_to_future_telemetry_mutations` |
| TRAP-43 | 全禁运拦截/全冻结零可用货批与空相关真值集评测引发 `0/0` 崩溃或 NaN | 召回层区分 `EMPTY_ALL_QUARANTINED`、`EMPTY_ALL_BAYS_FROZEN`、`EMPTY_NO_RECALL_HITS` 等显式状态码；评测层对空真值集返回 `NO_RELEVANT_GROUND_TRUTH` 且全部指标有限无除零 | `src/timber_lot_recall/lot_diversifier/window_reranker.py`, `src/timber_lot_recall/timber_audit/voucher_ledger.py` | `tests/test_lot_diversifier.py::TestLotDiversifier::test_trap43_empty_all_quarantined_status_code`, `tests/test_timber_audit.py::TestTimberAudit::test_trap43_empty_relevant_ground_truth_metrics_avoid_zero_division` |
| TRAP-50 | BM25F 词法分与物理属性余弦分尺度异构，且展厅头部位置存在曝光偏置 | 采用 RRF 与经验秩分位数融合消除尺度量纲差异（任意正数倍缩放任一通道不改变排序），并在打分层叠加裁剪 IPS 位置去偏权重 | `src/timber_lot_recall/vector_bm25_mix/hybrid_matcher.py`, `src/timber_lot_recall/exposure_debias/propensity_ranker.py` | `tests/test_vector_bm25_mix.py::TestVectorBM25Mix::test_trap50_scale_invariance_under_lexical_and_vector_rescaling`, `tests/test_exposure_debias.py::TestExposureDebias::test_trap50_ips_debiasing_lifts_buried_slot_over_top_slot_at_equal_ctr` |
| TRAP-54 | 检疫禁运令换版或堆场库位冻结状态变更后继续命中陈旧召回缓存 | `YardVault` 在更新禁运令或冻结库位时原子递增 `embargo_revision`/`yard_revision`、重算 `state_digest` 并将 `recall_cache` 中旧条目置为 `INVALIDATED`，触发下次寻源强制重算 | `src/timber_lot_recall/core/yard_vault.py`, `src/timber_lot_recall/lot_diversifier/service.py` | `tests/test_lot_diversifier.py::TestLotDiversifier::test_trap54_embargo_revision_change_auto_invalidates_recall_cache`, `tests/test_end_to_end.py::TestEndToEndPipeline::test_cross_module_embargo_propagation_invalidates_cache_and_updates_audit` |
