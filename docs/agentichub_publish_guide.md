# openJiuwen Agentic Hub 上架发布指南（`docs/agentichub_publish_guide.md`）

> 目标平台：`https://agentichub.openjiuwen.com` · 所属参赛团队：`U一点难队`（北京邮电大学）
> 本清单对应 `ecosystem_assets/` 下 4 个已彻底剥离业务耦合的可独立安装资产（`Apache-2.0`，0 `dolibarr` 耦合）。

---

## 一、上线前本地统一自检

在工作区根目录执行以下 3 组命令，确保全部 4 个包均支持 `pip install -e .` 且测试/示例全绿：

```bash
# 1. 可编辑安装校验（4 个资产均无报错）
pip install -e ecosystem_assets/openjiuwen-connector-legacy-mcp --no-deps --no-build-isolation
pip install -e ecosystem_assets/openjiuwen-plugin-redis-checkpointer --no-deps --no-build-isolation
pip install -e ecosystem_assets/openjiuwen-plugin-conch-shadow-twin --no-deps --no-build-isolation
pip install -e ecosystem_assets/openjiuwen-swarmskill-self-healing-ops --no-deps --no-build-isolation

# 2. 全量生态单测（7/7 PASS）
pytest ecosystem_assets/ -v

# 3. 回填与校验外链脚本
python scripts/verify_ecosystem_links.py --links submission_links.json
```

---

## 二、Agentic Hub 上架元数据清单

| # | 资产包 ID (`ecosystem_assets/`) | 上架标题 | 分类 | 标签 (Tags) | 核心简介（中文 + EN） | 独立校验与运行示例命令 |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | `openjiuwen-connector-legacy-mcp` | Legacy Web UI to Idempotent FastMCP Connector | Connector | `mcp`, `fastmcp`, `legacy-ui`, `idempotency`, `vault` | 将任意无 API 遗留 Web 系统 `LegacySystemProfile` 零代码转化为幂等 `FastMCP` 工具，内置不透明凭据句柄与正则响应脱敏。 | `pytest ecosystem_assets/openjiuwen-connector-legacy-mcp -v`<br/>`python ecosystem_assets/openjiuwen-connector-legacy-mcp/examples/quickstart_mcp_client.py` |
| **2** | `openjiuwen-plugin-redis-checkpointer` | Production Async RedisKVStore & Checkpointer Provider | Plugin | `redis`, `checkpointer`, `base-kv-store`, `hitl`, `persistence` | 补齐 `openjiuwen` 10 接口异步 `BaseKVStore` 的 Redis 7 AOF 实现，并注册 `@CheckpointerFactory.register("redis")`，实现 `GraphInterrupt` 跨进程重启 100% 恢复。 | `pytest ecosystem_assets/openjiuwen-plugin-redis-checkpointer -v`<br/>`python ecosystem_assets/openjiuwen-plugin-redis-checkpointer/examples/hitl_restart_recovery_demo.py` |
| **3** | `openjiuwen-plugin-conch-shadow-twin` | Conch Offline Shadow Digital Twin Sandbox | Plugin | `playwright`, `sandbox`, `shadow-twin`, `som`, `zero-outbound` | 基于 Playwright `context.route("**/*")` 截断所有非 GET 外发写入至本地 `ShadowWriteStub`，配合凭据脱敏与 SoM 标注强约束 `outbound_prod_calls == 0`。 | `pytest ecosystem_assets/openjiuwen-plugin-conch-shadow-twin -v`<br/>`python ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/examples/offline_twin_verify_demo.py` |
| **4** | `openjiuwen-swarmskill-self-healing-ops` | 6-Role Self-Healing Ops SwarmSkill | SwarmSkill | `swarmflow`, `agent-teams`, `self-healing`, `skill`, `budget-guard` | 封装 `<role>@<run_id>` 按次隔离总线的 6 角色协同拓扑（`leader/scout/weaver/runner/guardian/auditor`）与 `BudgetLedger` 熔断器，附可分发 `.skill.zip`。 | `pytest ecosystem_assets/openjiuwen-swarmskill-self-healing-ops -v`<br/>`python ecosystem_assets/openjiuwen-swarmskill-self-healing-ops/examples/run_expert_team.py` |

---

## 三、上架与 PR 实链一键回填步骤

1. 使用浏览器在 GitHub Fork 并基于 `docs/upstream_prs/agent-core-3358/` 与 `docs/upstream_prs/agent-core-3359/` 发起 Open PR。
2. 在 `https://agentichub.openjiuwen.com` 上传并发布上述 4 个资产（每个资产均已自带 `README.md`、`pyproject.toml`、`manifest.json` 与 `Apache-2.0 LICENSE`）。
3. 将真实 PR URL 与 Agentic Hub URL 写入 `submission_links.json`，运行：
   ```bash
   python scripts/verify_ecosystem_links.py --links submission_links.json --check-http --sync-report
   python scripts/pack_submission.py --links submission_links.json --strict-final
   ```
   即可自动将真实可点击链接回填至 `docs/ecosystem_report.md`、`README.md` 与最终交付压缩包。
