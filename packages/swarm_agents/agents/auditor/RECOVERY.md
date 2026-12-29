# 审计蜂 · 异常恢复

先用 classify_outcome 确认所处阶段，再用 verify_readback 检查覆盖范围。缺少回读、只收到回执或已尝试但结果未知时，保留待核状态。

遇到中断先看 progress 和 context 中已核实的事件。只能建议只读查原单，不得授权续写、重发或假设失败。
