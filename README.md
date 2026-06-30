# Manual-Augmented Desktop/Web MCP Server

这是一个“操作手册增强型桌面/网页自动化 MCP 能力层”。项目最终形态不是知乎自动发文脚本，而是一个可被 OpenCode / Hermes / Pi 或其他开源 Agent 调用的 MCP Server。

核心目标是把浏览器自动化、Windows 桌面自动化、视觉兜底、manual 经验复用、日志评测等能力封装成可组合 tools。知乎完整闭环只是第一个 benchmark，用来验证工具层能否操作真实网页、复用操作手册、记录指标，并组合出新任务。

当前阶段已经包含：

- 通用 Playwright browser tools。
- manual 读取、校验与执行能力。
- manual candidate 候选补丁机制。
- 知乎 benchmark manual，不作为公共 MCP 专用工具暴露。
- MCP Server 最小入口。
- Windows/UIA 和视觉兜底 stub。
- tool call / step / experiment 日志。

## 安装

推荐使用 conda：

```powershell
conda env create -f environment.yml
conda activate manual-agent
pip install -e .
playwright install chromium
```

也可以使用已有 Python 环境：

```powershell
pip install -r requirements.txt
pip install -e .
playwright install chromium
```

如果要运行 MCP Server，请确保安装了 MCP SDK：

```powershell
pip install -r requirements.txt
```

## MCP Server

启动 stdio MCP Server：

```powershell
python -m manual_agent.mcp_server
```

启动 streamable HTTP MCP Server：

```powershell
python -m manual_agent.mcp_server --transport streamable-http
```

用 MCP stdio client 做最小端到端验证：

```powershell
python examples/mcp_client_smoke.py
```

如需同时验证 `browser_observe()` 可启动浏览器：

```powershell
python examples/mcp_client_smoke.py --with-browser
```

当前暴露的工具包括：

- `browser_open_url(url)`
- `browser_observe()`
- `browser_detect_blockers()`
- `browser_get_element_state(selector)`
- `browser_click_text(text)`
- `browser_click_selector(selector)`
- `browser_fill_selector(selector, value)`
- `browser_press(key)`
- `browser_wait_for_selector(selector)`
- `browser_screenshot()`
- `manual_list()`
- `manual_get(name)`
- `manual_validate(name)`
- `manual_run(name, args, dry_run=True)`
- `manual_candidate_create/list/get/apply/reject(...)`
- `log_recent_tool_calls()`
- `log_failure_screenshots()`
- `manual_stats()`
- `desktop_open_app()` / `desktop_observe()`
- `vision_screenshot()` / `vision_analyze_screen()`

默认 MCP 工具列表不暴露 `zhihu_*`、`wps_*`、`wechat_*` 这类站点/应用专用工具。领域知识应放进 `manuals/`，由 `manual_run()` 执行。

当 `manual_run()` 成功执行某一步且命中 fallback selector 时，系统会自动生成一条 manual candidate，建议把该 selector 提升优先级。candidate 只写入候选日志，不会自动修改正式 YAML；确认后再调用 `manual_candidate_apply(candidate_id)`。

当页面出现登录、验证码、安全验证或访问异常时，`manual_run()` 会返回 `status=needs_human`，并尽量保存截图到 `logs/screenshots/`。这不是自动绕过反爬，而是让上层 Agent 提示用户在当前浏览器里完成登录/验证，之后再继续观察或重试 manual。

对于收藏/取消收藏、点赞/取消点赞、关注/取消关注这类 toggle 操作，manual 应使用状态感知步骤，而不是盲目点击按钮。通用模式是先读取元素状态，再确保它达到目标状态：

```yaml
states:
  favorite_inactive:
    selector_key: favorite_button
    any:
      - attribute_equals: {name: aria-pressed, value: "false"}
      - text_not_contains: 已收藏
steps:
  - name: ensure_unfavorite
    tool: browser_ensure_element_state
    selector_key: favorite_button
    desired_state: favorite_inactive
```

`browser_observe()` 返回压缩页面状态，包括 URL、标题、body 摘要、可交互元素摘要和弹窗文本，不返回完整 HTML。

每个工具调用会写入：

- `logs/tool_calls.jsonl`

字段包括 `run_id`、`tool_name`、`arguments`、`start_time`、`end_time`、`duration`、`success`、`skipped`、`error_message`、`screenshot_on_failure`、`llm_enabled`、`llm_calls`、`token_usage`。

## Manual 驱动示例

任务 A：“在知乎搜索 AI Agent，打开第一篇文章并收藏。”

工具组合：

```text
manual_run("zhihu/search", {"keyword": "AI Agent"}, dry_run=True)
browser_observe()
manual_run("zhihu/article_actions", {"confirm_social": false}, dry_run=True)
```

本地示例：

```powershell
python examples/zhihu_search_and_like_via_mcp.py --keyword "AI Agent"
```

任务 B：“在知乎写一篇文章并发布，然后搜出来评论。”

工具组合：

```text
manual_run("zhihu/publish_article", {"title": title, "body": body}, dry_run=True)
manual_run("zhihu/search", {"keyword": title}, dry_run=True)
manual_run("zhihu/article_actions", {"comment_text": comment}, dry_run=True)
```

本地 benchmark 示例：

```powershell
python examples/zhihu_full_benchmark_via_mcp.py --dry-run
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
python experiments/run_zhihu_baseline.py --timeout-ms 90000 --goto-retries 2
```

运行结果会写入：

- `logs/evaluator_runs.jsonl`
- `logs/manual_agent.log`

如果知乎首页打开较慢并出现 `Page.goto: Timeout ... exceeded`，优先增加 `--timeout-ms` 和 `--goto-retries`。默认脚本会在最后一次导航超时后继续检测当前页面状态；如需严格失败，可加 `--strict-navigation`。

## 运行知乎发文 MVP

知乎发文 MVP 会打开写文章页面，填写测试标题、正文和本地生成的配图，并检测发布按钮。默认是 `dry_run=True`，不会点击发布：

```powershell
python experiments/run_zhihu_publish_mvp.py
```

常用参数：

```powershell
python experiments/run_zhihu_publish_mvp.py --pause-on-success
python experiments/run_zhihu_publish_mvp.py --keep-open --keep-open-seconds 120
python experiments/run_zhihu_publish_mvp.py --draft-ready-wait-ms 10000 --pause-on-success
python experiments/run_zhihu_publish_mvp.py --image-upload-wait-ms 60000 --pause-on-success
python experiments/run_zhihu_publish_mvp.py --image-insert-position after_body --pause-on-success
python experiments/run_zhihu_publish_mvp.py --title "AI Agent 如何改变桌面自动化"
python experiments/run_zhihu_publish_mvp.py --body-file .\article.txt
```

`--pause-on-success` 会在任务成功后让浏览器停留在当前页面，直到你在终端按 Enter。
`--image-insert-position` 控制配图插入位置：`after_body` 表示正文末尾，`before_body` 表示正文开头，`current_cursor` 表示保持当前光标位置。默认是 `after_body`。
如果知乎提示“草稿加载中，请等待加载完成后再次修改”，可以把 `--draft-ready-wait-ms` 调大一些；脚本会自动识别这个弹窗并点击其中安全的“确定”。
如果图片出现预览但随后提示上传失败，优先使用 `--image-upload-wait-ms 60000` 观察完整上传结果；脚本会检测“上传失败、网络错误、重试”等页面提示。

真实发布需要同时传入 `--no-dry-run` 和 `--explicit-publish`：

```powershell
python experiments/run_zhihu_publish_mvp.py --no-dry-run --explicit-publish
```

发文 MVP 会写入这些诊断文件：

- `logs/zhihu_article_steps.jsonl`：每一步的耗时、成功状态、失败原因和命中的 selector。
- `logs/screenshots/`：步骤失败时的页面截图。
- `logs/artifacts/`：本地生成的 SVG/PNG 配图。
- `manuals/zhihu.yaml`：知乎 manual 索引。实际可执行流程位于 `manuals/zhihu/*.yaml`。

## 运行知乎完整闭环

完整闭环会复用发文 MVP，并继续支持搜索文章、打开文章、检测评论入口、检测点赞/收藏/赞同按钮。默认仍然是 dry-run，不会真实发布、评论或点击社交按钮：

```powershell
python experiments/run_zhihu_baseline.py --workflow full_chain
python experiments/run_zhihu_manual.py
```

如果 dry-run 没有真实发布文章，后续搜索/打开文章会在未提供目标时自动跳过；也可以传入已有文章用于验证后半段流程：

```powershell
python experiments/run_zhihu_baseline.py --workflow full_chain --target-title "已有文章标题"
python experiments/run_zhihu_manual.py --target-url "https://zhuanlan.zhihu.com/p/..."
```

只调试已发布文章的评论、点赞、收藏、赞同流程时，可以跳过写文章阶段：

```powershell
python experiments/run_zhihu_manual.py --skip-publish --target-url "https://zhuanlan.zhihu.com/p/..." --dry-run
python experiments/run_zhihu_baseline.py --workflow full_chain --skip-publish --target-url "https://zhuanlan.zhihu.com/p/..." --dry-run
```

真实副作用需要分步确认：

```powershell
python experiments/run_zhihu_baseline.py --workflow full_chain --no-dry-run --explicit-publish
python experiments/run_zhihu_manual.py --no-dry-run --explicit-publish --confirm-comment --confirm-social
```

参数含义：

- `--explicit-publish`：允许真实点击发布。
- `--confirm-comment`：允许真实发表评论。
- `--confirm-social`：允许真实点赞、收藏、赞同。

## Baseline / Manual / MCP Tool 对比实验

对比实验默认跑 `baseline`、`manual`、`mcp_tool` 三种模式，且默认 dry-run。这里的 `mcp_tool` 模式已经改为通过 `manual_run("zhihu/full_benchmark")` 执行，不再调用 `zhihu_*` 专用 MCP 工具：

```powershell
python experiments/run_zhihu_compare.py --runs 5
```

只跑 MCP tool 模式：

```powershell
python experiments/run_zhihu_compare.py --runs 1 --modes mcp_tool --skip-publish --target-url "https://zhuanlan.zhihu.com/p/..."
```

结果会写入：

- `logs/experiment_results.jsonl`
- `reports/zhihu_experiment_report.md`

如果传入真实副作用参数且 `runs > 1`，脚本会拒绝运行；只有明确加 `--allow-repeat-real-actions` 才允许多次真实发布/互动。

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
task_name: zhihu_search
description: 打开知乎搜索页并抽取结果
args_schema:
  keyword:
    type: string
    required: true
selectors:
  search_result_link:
    primary: a[href*="zhihu.com"]
    fallback:
      - .SearchResult-Card a
steps:
  - name: open_search_page
    tool: browser_open_url
    args:
      url_template: https://www.zhihu.com/search?type=content&q={keyword_url}
    success_conditions:
      - url_contains: zhihu.com/search
```

当前已经提供知乎 baseline manual、完整链路 manual，以及 `manuals/zhihu/search.yaml`、`manuals/zhihu/article_actions.yaml`、`manuals/zhihu/publish_article.yaml` 等子任务 manual。WPS 和微信仍保留占位 manual，后续接入 Windows-MCP/UIA 与视觉兜底后再扩展。

## 模块说明

- `browser_tool.py`：Playwright 封装，提供打开页面、点击、输入、取文本、查找元素、等待元素等基础动作。
- `tool_runtime.py`：MCP-style 通用工具实现层，只包含 browser/manual/log/candidate/desktop/vision 原语。
- `mcp_server.py`：FastMCP Server 入口，把通用工具层暴露给外部 Agent。
- `llm_planner.py`：自然语言到 tool plan 的 planner stub，输出 `manual_run` 或通用 browser 工具计划。
- `manual_manager.py`：读取、写入、列出 YAML/JSON 操作手册，并按任务名获取步骤。
- `manual_executor.py`：通用 YAML manual runner，按 step 的 `tool` 字段调度通用原语。
- `manual_candidate.py`：记录、读取、确认应用或拒绝 manual 候选补丁。
- `executor.py`：统一执行接口，优先 manual，其次 planner stub，最后 fallback stub。
- `windows_tool.py`：Windows-MCP/UIA 预留接口。
- `vision_tool.py`：UI-TARS Desktop 或多模态视觉兜底预留接口。
- `evaluator.py`：记录任务耗时、token 消耗、成功状态和失败原因。

更多架构说明见 [reports/system_design.md](reports/system_design.md)。
