# 硬化与旧敏感数据清理

## 密钥脱敏（运行时）

`sidecar/laap_redact.py` 在以下边界把常见 token/API key/密码字段替换为
`[REDACTED...]`：感知存储（情景/叙事/语义索引/工作记忆/记忆场）、Vault 写入、
`remember` 写路径、召回结果、动力学广播、意识流帧、self_packet/状态中的记忆片段。
模式覆盖 `github_pat_*`、`ghp_*`、`sk-*`、`AKIA*`、Bearer、password/token 赋值、
PEM 私钥。它只是最后的表面防护，不等于已经清理旧数据。

## 离线清洗旧状态（`scripts/scrub_secrets.py`）

```bash
# 先看报告（默认 dry-run，不改文件）
python scripts/scrub_secrets.py --state-dir ~/.laap
# 停掉 sidecar 后执行，先备份再改写
python scripts/scrub_secrets.py --state-dir ~/.laap --apply
```

- 扫描状态目录中的 UTF-8 文本文件（lifeform、stream、memory_field、
  semantic_index、narrative、dynamics、nervous_system、cultivation、world、
  relationship、voice、usermodel、provenance、ground_truth、predict 等），
  排除 `backups/`、`.git`、`__pycache__`。
- 跳过二进制/加密文件（`memory.vault`、`*.db`、图片等）并在报告列出；这些需要
  后续“口令感知的 Vault 清洗”，或直接轮换已泄露凭据。
- `--apply` 先复制变更文件到 `backups/secret-scrub-<ts>/` 再原子改写；幂等。
- 测试：`python sidecar/test_scrub.py`。

## 已知仍需硬化

- 旧 Vault（`memory.vault`）内可能仍有历史密钥（加密存储）：已提供
  `scripts/scrub_vault.py --state-dir ~/.laap --passphrase <口令> [--apply]`，
  按口令逐条重写并先备份；重写会提升 version/重新签名，未保留旧 embedding。
- 默认 Vault 口令 `laap-local` 仍是弱口令：sidecar 启动会告警，`vault` stats
  含 `weak_passphrase`；请更换 `LAAP_VAULT_PASSPHRASE`。`laap_port.py` 导出包含
  完整状态（含加密 Vault），请妥善保管。
- 备份/恢复使用 `sidecar/laap_port.py`（manifest SHA-256、路径安全、非空保护）；
  迁移前停 sidecar 或接受移动快照风险。
- 统一回归入口：`python scripts/check_all.py`（全部 sidecar 测试 +
  `node --check index.js`）；性能/帧增长与长程压缩仍需下一轮评估。
