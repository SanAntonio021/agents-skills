# 来源与本地适配

本技能从 Shinei-Nouzen-Arch/FPGA-Agent 的 `vivado-constraints/` 接管，接受提交 `b60a52ea4d7498cd7e63ba72715c6eb3cf15ec66`，日期 2026-11-16。原始仓库：https://github.com/Shinei-Nouzen-Arch/FPGA-Agent 。保留 GPL-2.0 LICENSE 和原目录内第三方声明。

用户要求配置该仓库的 Vivado 技能。本地保留原技术正文、参考和样例，新增入口的中文使用约定、当前来源说明及来源登记页；不会把上游经验收益当作本机实测。仅安装七个离线开发技能，不引入 DSE 多智能体执行器、HLS 或硬件调试技能，不安装 MCP 服务。上游 shell 评测脚本仅作为原包资料保留，不自动运行或宣称其代表 Codex 触发验证。

技能提供可综合 RTL 模板、仿真、Tcl、约束和报告方法；不保证生成代码正确，也不等于 47DR 双光口已实现。本地已按实战补充 UltraScale+ HDIO 银行 `HDIOLOGIC` 频率上限（超频引脚设 `IOB FALSE` 并用 `report_pulse_width -all_violators` 核查）以及大网表 CDC Tcl 预抓作用域 `FD*` 集合再 `filter -regexp` 的防卡顿写法。后续更新须比较上游差异并保留本地适配。
