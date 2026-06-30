# 操作手册增强型 GUI Agent 第一阶段系统设计

## 0. 产品定位更新

本项目最终产品形态是 **Manual-Augmented Desktop/Web MCP Server**，而不是单一网站自动化脚本。系统本体是一个可被 OpenCode / Hermes / Pi 或其他开源 Agent 调用的 MCP 能力层，负责暴露通用浏览器工具、manual 工具、Windows/UIA stub、视觉兜底 stub、经验候选补丁和日志评测能力。

知乎完整闭环是第一个 benchmark，用来验证通用 MCP tools 和 YAML manual 是否能组合完成真实网页任务。后续不再为每个网站或软件新增 `zhihu_*`、`wps_*`、`wechat_*` 公共工具；领域知识应沉淀到 `manuals/` 中，由 `manual_run("zhihu/search", {...})` 这类通用入口执行。

LLM 的职责是自然语言任务理解和工具计划生成，不直接乱点网页。默认执行层仍然优先使用 Playwright/DOM；Windows 客户端后续接 Windows-MCP/UIA；视觉模型和 UI-TARS 只作为 fallback。

## 1. 背景与目标

本项目面向“AI 桌面操控能力特化”任务，核心思路是把领域操作经验沉淀为可复用的“操作手册”，让 Agent 在网页和桌面软件中优先执行确定性步骤，减少重复截图理解、减少大模型调用、提升速度与稳定性。

第一阶段只交付技术预研、环境搭建、系统框架和一个最小 baseline，不追求完整业务闭环。当前 baseline 聚焦知乎网页：启动浏览器、打开知乎、检测登录状态，并在已登录时尝试进入写文章页面。

## 2. 系统架构

整体采用“manual first, planner second, fallback last”的执行链路：

1. Manual Manager 读取 YAML/JSON 操作手册，提供任务步骤。
2. Manual Runner 统一调度步骤，优先执行 manual 中的确定性动作。
3. Browser Tool 基于 Playwright 处理网页动作。
4. Planner 当前为 stub，后续接入 LLM 生成缺失步骤。
5. Windows Tool 当前为 stub，后续对接 Windows-MCP/UIA。
6. Vision Tool 当前为 stub，后续对接 UI-TARS Desktop 或多模态模型。
7. Evaluator 记录任务耗时、token 消耗、成功率相关字段和失败原因。

该架构的关键收益是把低成本、可复现的操作放在前面，把昂贵的大模型和视觉兜底放在后面。

## 3. 模块职责

- `manual_manager.py`：管理 YAML/JSON manual，支持读取、写入、列出 manual，并按 `task_name` 获取步骤。
- `manual_executor.py`：通用 YAML manual runner。每个 step 只能调用通用 browser/manual 原语，selector 和成功条件来自 manual。
- `executor.py`：保留统一执行入口。加载 manual 步骤并映射到 browser/windows/vision 工具；没有可执行步骤时调用 planner stub；最终才进入 fallback stub。
- `tool_runtime.py`：MCP-style 通用工具实现层，包含 browser/manual/log/candidate/desktop/vision 原语，不包含站点专用公共工具。
- `manual_candidate.py`：记录“候选补丁”，只有确认 apply 后才写入正式 manual，避免错误经验自动污染手册。
- `manual_executor.py` 在步骤成功且 fallback selector 命中时自动生成候选补丁；候选只进入日志，必须显式 `manual_candidate_apply` 才会修改 YAML。
- `human_checkpoint.py`：检测登录、验证码、安全验证、访问异常等需要人工接管的可恢复状态；系统只暂停和提示，不尝试绕过反爬。
- 状态感知 manual step：通过通用 DOM 状态读取与 `browser_ensure_element_state` 实现幂等 toggle 操作，避免收藏/点赞/关注类任务被重复点击导致状态反转。
- `browser_tool.py`：封装 Playwright async API，提供 `open_page`、`click`、`fill`、`get_text`、`find_element`、`element_exists`、`wait_for`。
- `windows_tool.py`：预留 Windows-MCP/UIA 接口，包括 `open_app`、`click_element`、`type_text`、`get_ui_tree`、`wait_for_element`。
- `vision_tool.py`：预留 UI-TARS/multimodal fallback 接口，包括 `screenshot`、`locate_element_by_text`、`click_by_coordinates`、`analyze_screen`。
- `evaluator.py`：输出 JSONL 实验日志，字段包括 `start_time`、`end_time`、`duration`、`token_usage`、`success`、`error_message`。
- `experiments/run_zhihu_baseline.py`：第一阶段知乎 baseline，使用有头持久化浏览器目录保存登录态。

## 4. 技术路线

第 1 周：完成当前框架、Playwright baseline、manual/evaluator 基础能力和设计文档。

第 2 周：把知乎任务改造成 manual-driven executor 流程，补充 manual 命中率、fallback 次数、重试次数等指标；形成“无 manual baseline vs manual enhanced”对比实验，并保持 MCP 公共工具面通用化。

第 3 周：接入 Windows-MCP/UIA，优先实现 WPS 的打开、新建、输入、保存、导出 PDF 等客户端基础动作；保持 Windows Tool 接口稳定。

第 4 周：接入 UI-TARS Desktop 或多模态模型作为视觉兜底，用于处理未知弹窗、按钮漂移和 UIA 不可见元素；汇总知乎、WPS、微信三类任务的速度、成功率和 token 消耗对比，准备答辩报告。

## 5. 实验指标

- 任务耗时：从 executor/baseline 开始到结束的秒数。
- token 消耗：第一阶段默认为 0，后续接入 LLM 后按模型调用累计。
- 成功率：同一任务运行 N 次后的成功比例。
- 失败原因：未登录、元素未找到、页面跳转失败、fallback 未接入等。
- manual 命中率：任务中由 manual 直接完成的步骤占比。
- fallback 次数：触发 planner、vision 或 Windows fallback 的次数。

## 6. 第一阶段边界

第一阶段不接真实大模型 API，不接真实 Windows-MCP，不接真实 UI-TARS，也不把知乎、WPS、微信完整流程一次性写死。当前重点是保证代码结构清晰、接口可扩展、baseline 可运行、实验日志可沉淀。
