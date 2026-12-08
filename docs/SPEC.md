# 契约与数学规格说明 (`kelp_spore_recall`)

## 1. 请求入参规范 (`spore_query_intake`)

| 字段 | 类型 | 物理意义与合法域 | 错误码 |
|---|---|---|---|
| `sea_area` | `str` | 标准牧场海区编码：`SGW`、`ZZD`、`GWU`、`SSA`、`LSH`、`YTA`（支持中文俗称映射） | `UNKNOWN_SEA_AREA` |
| `cultivar` | `str` | 海带品系编码：`HJ-901`、`DF-2`、`RN-1`、`ZK-1`、`B013`（允许 `ANY` 通配） | `UNKNOWN_CULTIVAR` |
| `sst_c` | `float` | 目标海域表层水温（统一折算 `°C`，支持 `°F` / `K` 转换）；合法区间 `[-2.0, 28.0]` | `INVALID_TEMP_BOUND` |
| `salinity_psu` | `float` | 目标海区盐度（`PSU` / `‰`）；合法区间 `[15.0, 40.0]` | `INVALID_SALINITY_BOUND` |
| `raft_depth_m` | `float` | 浮筏吊养水深（`m`）；合法区间 `[1.0, 30.0]` | `INVALID_DEPTH_BOUND` |
| `requested_quota` | `int` | 申请下海孢子帘数量；合法区间 `[1, 5000]` | `INVALID_QUOTA` |
| `observed_at_utc` | `str` | 观测时间，归一化为 ISO-8601 UTC 字符串 | `INVALID_TIMESTAMP` |

## 2. 多路召回融合公式 (`kelp_multi_recall`)

设三路原始分数为：
- 密集匹配通道 $s_{\text{dense}} = \max(0, \cos(\mathbf{v}_q, \mathbf{v}_c))$（品系特征、温盐适应度向量余弦）；
- 稀疏匹配通道 $s_{\text{sparse}}$（品系、基质、标签、水深段 BM25-like 加权得分）；
- 历史成活通道 $s_{\text{hist}}$（历史下海成活率与孢子附着密度先验）。

对每条通道 $m \in \{1, 2, 3\}$ 计算通道均值 $\mu_m$ 与标准差 $\sigma_m$（当 $\sigma_m < 10^{-9}$ 时置零偏置项）：
$$z_{m}(c) = \frac{s_m(c) - \mu_m}{\max(\sigma_m, 10^{-9})}, \qquad \tilde{z}_m(c) = \frac{1}{1 + e^{-z_m(c)}}$$

倒排秩融合得分：
$$\text{RRF}(c) = \sum_{m=1}^{3} \frac{1}{k_{\text{rrf}} + \text{rank}_m(c)}$$

最终融合得分：
$$S_{\text{fused}}(c) = w_{\text{rrf}} \cdot \frac{\text{RRF}(c)}{\max_j \text{RRF}(j)} + w_z \cdot \frac{1}{3}\sum_{m=1}^{3} \tilde{z}_m(c)$$

## 3. 赤潮与超温优先级仲裁 (`redtide_quarantine_gate`)

规则动作优先级严格按以下层级降序排列（与输入列表顺序无关）：
1. `EMBARGO_BAN`（层级 100）：强制禁运封港；
2. `TOXIN_OVERLIMIT`（层级 85）：PST 毒素或赤潮藻密度超红线；
3. `THERMAL_BLEACH_CUTOFF`（层级 70）：水温超过品系白化临界线；
4. `QUARANTINE_HOLD`（层级 55）：临近阈值暂扣复检；
5. `CONDITIONAL_RELEASE`（层级 20）：满足监测条件放行。

所有规则时间窗均按 UTC 半开区间 `[effective_from_utc, effective_until_utc)` 判定。

## 4. IPS 去偏、数值稳定化与 OOD 拒识 (`frond_ips_calibrator`)

- **截断 IPS 权重**：对历史曝光倾向度 $p_c$ 执行截断 $w_c = 1 / \max(p_c, p_{\min})$（默认 $p_{\min}=0.05$），并通过批内平均权重归一化稳定放大倍率。
- **平移稳定化**：对温度 $T > 0$ 与原始 Logits 向量 $\mathbf{x}$，设 $m = \max_i (x_i / T)$：
  $$\text{LogSumExp}_T(\mathbf{x}) = m + \ln \sum_i \exp(x_i / T - m), \qquad \text{Softmax}_T(x_i) = \frac{\exp(x_i / T - m)}{\sum_j \exp(x_j / T - m)}$$
- **Helmholtz 自由能 OOD 判定**：
  $$E(\mathbf{x}) = -T \cdot \text{LogSumExp}_T(\mathbf{x})$$
  当 $E(\mathbf{x}) > \tau_{\text{ood}}$（默认 `-1.15`）或最大对齐度低于下限时，输出 `OOD_REJECTED`。

## 5. Hamilton 最大余额整数配额 (`curtain_quota_mixer`)

给定可分配总额 $Q$ 与各育苗场/海区可用上限 $U_i$、保底量 $L_i$：
1. 计算可分配上限总额 $Q_{\text{eff}} = \min(Q, \sum_i U_i)$；
2. 先分配保底值 $a_i^{(0)} = L_i$，剩余配额 $R = Q_{\text{eff}} - \sum_i L_i$；
3. 按校准确权 $u_i$ 计算连续理想份额 $q_i = R \cdot \frac{u_i}{\sum_j u_j}$，取整得 $a_i = \min(U_i, a_i^{(0)} + \lfloor q_i \rfloor)$；
4. 余量 $R' = Q_{\text{eff}} - \sum_i a_i$ 按余数降序、得分降序、`nursery_id` 升序逐一补齐，严格保证 $\sum_i a_i = Q_{\text{eff}}$。

## 6. 离线评测状态码 (`spore_recall_eval`)

- `OK`：正常计算 `Recall@k`、`NDCG@k` 与 `MRR`。
- `EMPTY_RELEVANT_SET`：真值相关集合为空，跳过宏平均分母并计数，杜绝除零。
- `EMPTY_PREDICTIONS`：预测结果为空且真值非空，记该切片指标为 `0.0` 并单独统计。
- `ALL_NEGATIVE_BUCKET`：预测集合与相关集合全无交集，独立归类为全负分桶以便定位召回盲区。

## 7. 配额前水文校准清单 (`curtain_calibration_roster`)

校准清单在赤潮仲裁通过后、IPS/OOD 校准与整数配额分配**之前**签发，确保配额确定前每个召回候选都经过水文偏差校核。

### 7.1 单帘水文偏差判定

对每条赤潮放行候选 $c$ 与归一化请求 $q$，计算三项绝对偏差：

$$\Delta_T(c)=|\text{sst}_c(c)-\text{sst}_c(q)|,\quad \Delta_S(c)=|\text{sal}_c(c)-\text{sal}_c(q)|,\quad \Delta_D(c)=|\text{depth}_c(c)-\text{depth}_c(q)|$$

容差阈值随策略版本下发（默认 $\tau_T=2.0\,°\mathrm{C}$、$\tau_S=1.5\,\mathrm{PSU}$、$\tau_D=2.5\,\mathrm{m}$）。任一项超差即标记该帘 `withdrawn=true` 并在 `deviation_reasons` 中逐项写明超差类型、实测偏差与阈值。

### 7.2 异常影响范围与处置

设候选总数为 $N$、超差撤下数为 $W$，偏差占比 $r=W/N$，策略参数 $\rho$ 为普遍偏离阈值（默认 `0.5`）：

- `NONE`（$W=0$）：清单 `ACTIVE`，全部候选进入后续校准与配额；
- `ISOLATED`（$0<r<\rho$ 且 $W<N$）：清单 `ISOLATED_REMOVAL`，**仅撤下超差苗帘**，其余候选照常配额，不拆单照发超差帘；
- `BATCH_WIDE`（$r\ge\rho$ 或 $W=N$）：清单 `BATCH_WIDE_HOLD`，**整批挂起、禁止拆单照发**，配额计划强制置零（`allocated_total=0`、`unfulfilled_shortfall=requested_quota`），并在 `reason` 写明超差占比与挂起缘由。

裁决优先级：赤潮全拦截 `ALL_QUARANTINED` > Helmholtz `OOD_REJECTED` > 水文 `BATCH_WIDE_HOLD` > 正常 `DISPATCH_APPROVED`。

### 7.3 版本隔离与幂等签发

- **批次指纹**：对归一化请求参数（不含 `request_id`，使重试与并发同参请求收敛）、候选 `curtain_id` 集合与候选水文快照、容差阈值、`config_hash` 做规范化 JSON 的 SHA-256 摘要。
- **幂等**：同一指纹在进程内只签发一份清单（双重检查锁），并发提交与重试返回同一 `roster_id`；条目按 `curtain_id` 去重，绝不重复。
- **版本隔离**：规则发版或回滚触发下游广播，旧版签出的清单立即置 `INVALIDATED_VERSION` 并清除指纹索引（审计记录保留）；回滚后即使策略内容哈希与历史版本相同，新请求也只按回滚后的活动版本重新签发，不重用任何旧清单。

