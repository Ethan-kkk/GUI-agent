# 操作手册增强型 GUI Agent

这是一个第一阶段技术预研框架，目标是用“操作手册/领域知识”增强通用 GUI Agent 的桌面和网页操控能力，减少重复截图理解、减少大模型调用，并提升速度与稳定性。

当前阶段只包含项目框架、Playwright 浏览器 baseline、manual 管理、evaluator 日志，以及 Windows/UIA 和视觉兜底接口 stub。

## 安装

推荐使用 conda：

```powershell
conda env create -f environment.yml
conda activate manual-agent
playwright install chromium
```

也可以使用已有 Python 环境：

```powershell
pip install -r requirements.txt
playwright install chromium
```

## 运行知乎 baseline

```powershell
python experiments/run_zhihu_baseline.py
```

脚本会启动有界面的 Chromium，打开知乎首页，检测登录状态，并在已登录时尝试进入写文章页面。默认用户数据目录是 `.browser-data/zhihu`，第一次运行时如果需要登录，可以在弹出的浏览器中手动完成，后续会复用登录态。

常用参数：

```powershell
python experiments/run_zhihu_baseline.py --login-wait-seconds 120
python experiments/run_zhihu_baseline.py --keep-open --keep-open-seconds 120
python experiments/run_zhihu_baseline.py --headless
```

运行结果会写入：

- `logs/evaluator_runs.jsonl`
- `logs/manual_agent.log`

## 项目结构

```text
manuals/                 # YAML/JSON 操作手册
src/manual_agent/         # 核心 Python 包
experiments/              # baseline 和实验入口
reports/system_design.md  # 第一阶段系统设计文档
logs/                     # 运行日志
```

## Manual 格式

manual 使用 YAML/JSON 保存，基本 schema 如下：

```yaml
task_name: zhihu_open_write_article
description: 打开知乎并进入写文章页面
steps:
  - name: open_zhihu_home
    action: open_page
    params:
      url: https://www.zhihu.com/
fallback:
  planner: true
  vision: true
  windows: false
```

第一阶段只提供知乎 baseline manual；WPS 和微信仅保留占位 manual，后续接入 Windows-MCP/UIA 与视觉兜底后再扩展。

## 模块说明

- `browser_tool.py`：Playwright 封装，提供打开页面、点击、输入、取文本、查找元素、等待元素等基础动作。
- `manual_manager.py`：读取、写入、列出 YAML/JSON 操作手册，并按任务名获取步骤。
- `executor.py`：统一执行接口，优先 manual，其次 planner stub，最后 fallback stub。
- `windows_tool.py`：Windows-MCP/UIA 预留接口。
- `vision_tool.py`：UI-TARS Desktop 或多模态视觉兜底预留接口。
- `evaluator.py`：记录任务耗时、token 消耗、成功状态和失败原因。

更多架构说明见 [reports/system_design.md](reports/system_design.md)。

