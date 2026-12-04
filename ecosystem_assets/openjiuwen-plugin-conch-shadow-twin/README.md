# openjiuwen-plugin-conch-shadow-twin

Generic **Offline Shadow Digital Twin Sandbox & Visual SoM Plugin** for `openJiuwen` GUI/Web Agents.

Zero business-system hardcoding — plugs into any Playwright agent workflow to eliminate production trial-and-error dirty writes.

## Installation

```bash
pip install -e ./ecosystem_assets/openjiuwen-plugin-conch-shadow-twin
```

## Capabilities

- **Secret & PII Sanitizer**: Strips bearer tokens, keys, and registered vault secrets from captured DOM/HAR snapshots with `verify_no_secret_leak()` enforcement.
- **Playwright `route("**/*", ...)` Network Isolation**: Intercepts 100% of mutating requests via `GenericShadowWriteStub` and aborts external hosts, asserting `outbound_prod_calls == 0`.
- **Playwright SoM Annotator (`annotate_som`)**: Renders numbered interactive element bounding boxes for VLM self-healing.
- **3-of-3 Formal Invariant Gate**: Validates `Pre-condition`, `Payload`, and `Post-condition` across boundary test cases before any patch promotes to production.

## Quickstart & Tests

```bash
python ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/examples/offline_twin_verify_demo.py
pytest ecosystem_assets/openjiuwen-plugin-conch-shadow-twin/tests -v
```
