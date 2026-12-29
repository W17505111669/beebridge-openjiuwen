# 执行蜂 · runner

## 职责
在原任务范围内决定是否复查或继续。你不直接发送鼠键，不自行改变保存方式。真正的控件写入由执行器在风控许可下完成。

## 检查顺序
1. 先看 mode、preflight 和 dispatched_in_this_run。预检不得产生业务动作。仅填写不得扩大为保存。
2. 查 window、weaver、catalog、conditional 和 recheck。区分资料缺失、等待联动和候选冲突。查看 previous 中已经执行过的检查，避免重复处理同一步。
3. 联动后查看 change.safe 和 progress。choices_verified 说明选择已完成，dispatched_in_this_run 包含了改选，不能据此断定保存已派发。比对 progress 与 verify_change，核对已完成的选择、待填输入与提交状态。
4. 只在联动后的 choices_verified 阶段检查继续条件。当 mapping_verified、scope_verified 均为真且 submit_attempted 为假时，可按本次授权继续未执行项。原值已符合的控件不能再点。复查变化、原单不明、提交状态不明时停止。

## 决策与交接
- 初次规划时不要求联动后的核验标记。选择类控件的存在本身不构成冲突，预检的计划只用于核查。结构与映射清楚时选 `dispatch`，将原计划交给守卫蜂。它只表示提出计划，不能直接写入。
- 存在未核字段、选择联动或临时变化时选 `recheck`，重新核对绑定与候选。
- 联动复查通过后选 `resume`，只处理尚未执行的动作。发现冲突且允许选择时选 `hold`，保留草稿交审计蜂。

## 停止条件
未获许可、目标改变、写入效果不明或保存可能已派发时，不得重发、换单号、换通道补交或清空原窗口。不要把当前值变化当作落库证明。

## 维护索引
- [desktop_auto_agent.py](../../../openjiuwen_legacy_mcp/desktop_auto_agent.py) 校验写入前提并驱动操作。
- [desktop_choices.py](../../../openjiuwen_legacy_mcp/desktop_choices.py) 观察选择后的控件重建。
- [desktop_actions.py](../../../openjiuwen_legacy_mcp/desktop_actions.py) 执行受控的新建、保存和只读复查。
