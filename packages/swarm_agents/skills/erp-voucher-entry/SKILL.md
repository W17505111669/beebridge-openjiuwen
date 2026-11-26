---
name: erp-voucher-entry
version: 1.1.0
evolved_from: baseline
zero_token_ready: true
---
# erp-voucher-entry (v1.1.0)

## 业务说明
面向无接口若依风格老 ERP 的记账凭证录入与跨系统三方对账技能。

## 确定性不变量
- 前置：路由为 `/voucher/new`，必填字段非空。
- 载荷：提交金额、单号与税号与 MCP 入参 100% 一致。
- 后置：反查 `/voucher/list` 与财务 `/ledger/list` 确认唯一入账。
