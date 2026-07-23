# 让 Claude（VS Code）稳定跑本仓库实验脚本

## 为什么 Agent 里 Bash 会显示 rejected

常见两种原因（见会话 transcript）：

1. **`[Request interrupted by user for tool use]`**  
   在 Bash 权限弹窗还没处理时：按了 Stop/Esc、又发了一条消息、或切换模式 → Harness 记成 `rejected`，**不等于**你点了「拒绝」。

2. **未放行命令**  
   `python experiments/...` 默认会弹 Bash 权限；未加入 allowlist 时每次都要点 Allow。

## 已做的项目配置

- **`.claude/settings.json`**：`permissions.allow` 里放了**尽量窄**的实验相关规则（见该文件）。
- **`scripts/run_wps_deep_probe.sh`**：固定 `conda activate manual-agent` + `PYTHONPATH=src` + 探测脚本，便于只放行一条命令。

Agent 推荐调用：

```bash
bash scripts/run_wps_deep_probe.sh
```

或（你已手动 `conda activate manual-agent` 时）：

```bash
export PYTHONPATH=src && python experiments/wps_deep_probe.py
```

## 你需要在 VS Code / Claude 里做的

1. **权限模式**  
   扩展里不要用过于严格的「每次必问且易中断」组合；对**本项目**至少允许一次 Bash，或依赖上面的 allowlist 自动放行。

2. **跑长命令时不要 interrupt**  
   `wps_deep_probe` 约 1–2 分钟。弹窗出现时只点 **Allow**，不要 Stop、不要连发新消息。

3. **（可选）用户级放行**  
   若项目 allow 不生效，可在 **用户** `~/.claude/settings.json` 合并同样 `permissions.allow`（不要比项目更宽，避免 `Bash(python:*)`）。

4. **Conda 在 Git Bash**  
   若报 `conda init`：用包装脚本 `bash scripts/run_wps_deep_probe.sh`，或在本机执行一次 `conda init bash` 后重开终端。

5. **桌面自动化**  
   探测会操作 WPS 窗口。跑的时候尽量别全屏挡 WPS；沙箱若拦 GUI，Agent 可对**该条** Bash 使用 `dangerouslyDisableSandbox`（仅实验脚本，慎用）。

## 验证 Agent 能否跑通

在 Claude 里让 Agent 执行：

```bash
bash scripts/run_wps_deep_probe.sh
```

成功标志：终端有 `Summary: logs/wps_deep_probe/summary.json` 和 `Done.`。

## 安全说明

allowlist **故意不包含** `Bash(python:*)` / `Bash(bash:*)` 等宽规则，只覆盖 `experiments/wps_*.py` 与包装脚本。新增实验请往 `.claude/settings.json` 加**单条**窄规则，不要 wildcard 整个解释器。