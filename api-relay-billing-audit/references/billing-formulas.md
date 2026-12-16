# 计费公式与统一口径

## 1. 先确认 Token 语义

定义：

- `T_in_total`：站点报告的总输入 Token
- `T_in_uncached`：按普通输入价计费的 Token
- `T_cache_read`：缓存读取 Token
- `T_cache_write`：缓存写入 Token
- `T_out`：输出 Token
- `P_in`、`P_cache_read`、`P_cache_write`、`P_out`：每 1M Token 单价

如果协议说明缓存读取是总输入的子集：

```text
T_in_uncached = max(T_in_total - T_cache_read, 0)
```

如果接口已经单独返回未缓存输入，不再相减。缓存写入是否包含在输入中取决于协议，必须查字段定义，不能套用固定假设。

## 2. 按公开单价计算基础成本

```text
B_base =
  T_in_uncached / 1,000,000 * P_in
  + T_cache_read / 1,000,000 * P_cache_read
  + T_cache_write / 1,000,000 * P_cache_write
  + T_out / 1,000,000 * P_out
  + fixed_fee
```

`B_base` 的货币单位由价格表决定，通常是 USD。价格表和模型快照必须带采集时间。

若站点按基础成本再乘倍率：

```text
expected_station_debit = B_base * M_applicable * K_credit
M_applicable = product(被站点公式明确采用的倍率)
```

- `K_credit`：每 1 单位基础货币对应多少站内 credit
- `M_applicable` 可能包含分组、渠道或活动倍率
- 基础价格若已经体现模型价，不要再次乘同义的 `model_ratio`

## 3. 按加权 Token 与 quota 计费

部分 One API/New API 类系统先把 Token 加权，再换算 quota：

```text
T_weighted =
  T_in_uncached
  + T_cache_read * R_cache_read
  + T_cache_write * R_cache_write
  + T_out * R_output

expected_quota = T_weighted * R_model * R_group * Q_scale + fixed_quota
```

`R_*` 和 `Q_scale` 必须来自该站点当时的公式、配置或请求记录。不同部署可能修改默认值；不能因为界面相似就假定公式相同。

## 4. 日志直接返回最终扣费

如果日志字段明确是最终扣费：

```text
observed_station_debit = log_debit
```

此时倍率只用于复核，不再乘到 `log_debit` 上。先确认字段单位：`quota` 可能是内部整数，不一定等于 credit、USD 或 CNY。

如果只能看到 quota：

```text
observed_station_credit = quota / quota_per_credit
```

`quota_per_credit` 必须从站点证据取得；未知就写 `not_evaluable`。

## 5. 充值换算成人民币

单批充值：

```text
R_cny_per_credit = paid_cny / credited_station_credit
real_cny_cost = debited_station_credit * R_cny_per_credit
```

`credited_station_credit` 使用实际到账数，包含明确到账的赠送；支付手续费计入 `paid_cny`。

多批充值可用：

- 加权平均：适合估算一段时间整体成本
- FIFO：适合能证明额度消费顺序的精确核算

必须注明采用哪一种。不能既用充值折扣，又把站内 credit 当人民币再次换算。

## 6. 偏差与有效倍率

```text
delta = observed_station_debit - expected_station_debit
relative_error = delta / expected_station_debit
```

预期值为零时，相对误差写 `not_evaluable`。

若 1 credit 已证明等于 1 单位基础货币：

```text
observed_effective_multiplier = observed_station_debit / B_base
```

单位关系未证明时，改报：

```text
effective_cny_per_base_currency = real_cny_cost / B_base
```

不要把带单位的比值误称为无量纲倍率。

## 7. 余额对账

```text
implied_usage_debit =
  opening_balance
  + sum(non_usage_credits)
  - sum(non_usage_debits)
  - closing_balance

unexplained_gap = implied_usage_debit - sum(request_debits)
```

`non_usage_credits` 包含充值、赠送、退款和人工加款；`non_usage_debits` 包含提现、转出、过期扣除和人工减款。先统一单位和时间边界。

## 8. 多站同负载比较

对站点 `s`：

```text
C_s = expected_debit_s * R_cny_per_credit_s
```

先按第 9、10 节核对缓存折算和 Token 放大。只有模型、真实原始输入量、负载结构和计费时间点一致时，才可直接按 `C_s` 排名。倍率更低不一定人民币更便宜，因为基础价、倍率组合、站内单位和充值成本都可能不同。

## 9. 不同缓存档分组比较与缓存折算核验

本节先按未放大的 Token 数计算。若同时存在整体放大，按第 10 节分开核对放大系数和缓存保留比例。

部分中转站会按分组把上游真实命中的缓存读取量 `T_cache_orig` 乘以保留系数 `s`（`0 < s <= 1`）并按站内规则取整得到计费缓存 `T_cache_billed`，将差额 `T_cache_orig - T_cache_billed` 划回普通未缓存输入。遇到“低倍率+低缓存”与“高倍率+高缓存”分组比价时，按以下顺序核验与计算：

1. **识别返回层折算线索**：对照同模型上游原生缓存粒度（如 OpenAI 原生缓存通常为 128 Token 整块）；若同一分组内大量非零缓存记录持续偏离原生整块、且稳定吻合某一候选系数 `s` 的逐笔折算与取整规则（注意不同取整顺序如总缓存量乘 `s` 取整与按块取整结果可能不同），可作为返回层存在缓存折算的强线索，并按 `T_cache_billed / s` 反推候选原始缓存量（须复核不超过总输入）。折算规则或取整顺序未核实时，按候选假设处理，不直接当作唯一实测值。
2. **用 E1 单笔实扣确认服务端扣费口径**：返回层折算只能证明响应字段被改写，不能单独证明后台按改写值扣余额。必须用服务端单笔请求明细（`E1`），分别拿 `T_cache_billed` 与 `T_cache_orig` 套入单价和分组倍率与实际扣费对照，确认后台究竟按哪一口径扣费，以及缓存单价占比 `k_cache`（如 5% 或 10%）。
3. **按真实负载算等效成本与盈亏平衡**：确认后台按折算后缓存扣费，且在无额外缓存写入费和固定请求费、各分组基础单价、其他倍率及站内单位一致的前提下，令用户真实上游缓存命中率为 `c_true`、输出与总输入之比为 `r_out`、缓存单价与输入单价之比为 `k_cache`、输出与输入单价之比为 `k_out`。某分组（分组倍率 `M`、取整后的实际有效缓存保留比例 `s`）每 1 单位总输入的等效输入成本系数为：

```text
E(M, s) = M * ((1 - s * c_true) + k_cache * s * c_true + k_out * r_out)
        = M * (1 - (1 - k_cache) * s * c_true + k_out * r_out)
```

直接代入标称保留系数只适用于忽略取整的快速估算；若站点存在逐块取整等规则，盈亏平衡点附近可能改变胜负，须按实际取整规则拿用户历史请求逐笔重算，并覆盖各分组标注的 `s` 上下限，给出盈亏平衡条件（例如 `c_true` 或 `s` 达到多少时高倍率高缓存分组更便宜），不拿单一假设点代表整个区间。若确认后台仍按 `T_cache_orig` 扣费、仅改写返回展示，且基础价格、其他倍率、单位换算与计费负载均相同时，可直接按 `M` 比较；若含缓存写入费、固定请求费或混合计费，仍按前文完整公式逐项核算。

4. **免费 Fast / 优先档口径区分**：请求带 `service_tier: priority` 且分组包含免费 Fast 时，核对单笔实扣是否按标准档单价乘倍率结算。在同一统计范围、统一分组倍率 `M` 且优先档统一按标准档 2 倍展示原价的前提下，若汇总统计的 `total_cost` 保留优先档基数而 `actual_cost` 按标准档折算，汇总 `actual_cost / total_cost` 会表现为 `M / 2`；核对分组倍率须以单笔明细的计费基数为准。

## 10. 核查 Token 整体放大并按真实原始输入比价

`alpha` 是上报 Token 数与放大前原始 Token 数之比。跨站比价或核查低倍率分组时，按站点、模型和分组逐笔核查。同站不同分组可能接入不同上游，放大系数和各线路占比都可能不同。

1. **先看原始响应。** 若 `usage.attribution` 完整列出该笔不重复的原始用量，对输入、输出和推理分别算 `alpha_x = usage 中的字段 x / attribution 各项对应字段之和`。字段缺失或分母为零时，该项无法计算。推理通常已含在输出中，不重复计费。各项比值一致且大于 1，才支持统一放大。缓存另查保留比例。
2. **缺少明细时交叉核对。** 优先找同模型、同输入的已有对照。核对同一会话切站前后历史内容基本不变时的 `input_tokens` 跳变，比较客户端版本、工具和系统提示相同的新会话首轮输入分布。对同语言、同类纯文本，再比较 `字数 / (输出 Token - 已含的推理 Token)`。只有这些间接线索时，给候选值或区间，不能认定固定倍数。
3. **用 E1 确认实扣。** 按请求 ID 匹配服务端单笔扣费，用当时的单价、档位、分组倍率和缓存规则分别代入原始量和上报量。只有放大后的金额在记账容差内吻合，且能排除原始量计费，才能确认该笔按放大值实扣。两者无法区分时保留两种估算。缺少服务端代码，不能据此判定站方意图或网关故障。

沿用第 9 节的符号。`c_true` 和 `r_out` 分别用原始缓存命中量和原始输出量除以真实原始总输入量。若输入、输出和折算前的缓存都按同一 `alpha` 放大并实扣，折掉的缓存按普通输入价计费，且无额外缓存写入费或固定请求费，每 1 单位真实原始输入的等效输入成本系数为

```text
E_real = M * alpha * (1 - (1 - k_cache) * s * c_true + k_out * r_out)
每百万真实原始输入的费用 = P_in * E_real
```

缓存全保留时取 `s = 1`。有原始命中时，按实际计费量算 `s = T_cache_billed / (alpha * T_cache_orig)`。只放大上报、按原始量扣费时，上述计费公式中取 `alpha = 1`。若各项放大系数不同、另收缓存写入费或固定请求费，按实际规则逐项计费。跨站比较时，先计入各站其他适用倍率并统一货币，再用总费用除以原始输入总量（以百万 Token 计），不对实扣再乘一次 `alpha`。

同一分组混用按原始量和按放大值扣费的线路时，令 `p` 为按放大值扣费的请求占**真实原始输入总量**的比例。分别算两条线路每百万真实原始输入的费用 `C_normal` 和 `C_scaled`，用 `C_mix = (1 - p) * C_normal + p * C_scaled` 加权。两条线路的单位成本固定、只知道 `p` 的范围时，代入两端取较小值和较大值作为成本区间。每笔输入长短不一时，不能直接用请求数占比。

若客户端按上报量判断窗口占用，实际可用的上下文约为 `窗口上限 / alpha`。另设自动压缩阈值时，约在真实用量达到 `阈值 / alpha` 时触发。这里用输入上报倍数，与后台是否按放大值扣费无关。

## 11. 计算示例

已知：

- 总输入 9M，其中缓存读取 7M
- 输出 0.4M
- 输入/缓存/输出单价分别为 5/0.5/30 USD 每 1M
- 分组倍率 0.08，且已证明无其他倍率、1 credit = 1 USD 基础额度

```text
T_in_uncached = 9M - 7M = 2M
B_base = 2 * 5 + 7 * 0.5 + 0.4 * 30 = 25.5 USD
expected_station_debit = 25.5 * 0.08 = 2.04 credit
```

若账本实际减少 50 credit：

```text
delta = 50 - 2.04 = 47.96 credit
observed_effective_multiplier = 50 / 25.5 = 1.960784...
```

这只能证明现有假设无法解释扣费。继续检查时间范围、其他请求、历史倍率、单位和账本调整；不能直接断言站点多扣。

## 12. 精度与容差

- 中间计算保留原始精度，最后显示再四舍五入。
- 容差至少覆盖站点最小记账单位和已知逐请求取整规则。
- 聚合前逐请求取整与聚合后一次取整可能不同，按站点实际记账顺序复现。
