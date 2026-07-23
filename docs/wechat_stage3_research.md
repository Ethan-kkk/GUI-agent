# 三阶段微信预研笔记

日期：2026-07-16  
状态：搜索打开 + VLM 选结果 + 点击进会话 **已端到端验证**（文件传输助手）  
对照任务：打开微信 → 搜索「火眼审阅」→ 选服务号 → 关注 → 发私信  
安全联调目标：`文件传输助手`（`target_kind=function`）

## 1. 预研结论（已验证主路径）

微信 **不能按 WPS 的 UIA 对话框路线做**。已验证主路径：

```text
attach/restore 主窗（有主窗禁止二次 launch）
  → 点击左侧搜索条锚点（Ctrl+F 不可靠）
  → Ctrl+A + 剪贴板粘贴目标名
  → 视觉判定搜索面板打开
  → 截主窗 live_search → VLM 输出 window_relative 点击
  → 换算屏幕坐标点击 → 截图确认会话标题
```

UIA 只用于：

- 找主窗 / 前置
- 记录“控件树有多空”的证据
- 偶尔捡到的顶栏/登录窗控件

## 2. 架构边界（对齐 WPS）

| 模块 | 职责 |
|------|------|
| `src/manual_agent/desktop_tool.py` | 通用 open/attach/observe/press/type/screenshot |
| `src/manual_agent/wechat_app.py` | 微信领域：exe 发现、窗口打分、open/focus |
| `experiments/wechat_uia_probe.py` | 探测：列表窗、dump 树、截图、Ctrl+F 对比 |
| `manuals/wechat*.yaml` | 意图手册（现阶段仍是占位） |

**不要**把微信选择器写进 `desktop_tool.py` 或通用 Planner prompt。

## 3. 本机已发现

- 安装路径候选命中：`C:\Program Files\Tencent\Weixin\Weixin.exe`
- 用户数据目录存在：`%APPDATA%\Tencent\WeChat`、`xwechat` 等
- 仓库原有占位：`manuals/wechat.yaml`（`fallback.vision/windows`）

## 3.1 实测（2026-07-16）

### 重要纠正

用户反馈：**主微信其实已打开**。先前探测到的 `mmui::LoginWindow` 是因为脚本 **再次启动 Weixin.exe**，在已登录会话下会弹出第二实例登录壳，**不能**据此认为用户未登录。

正确做法：已有主窗时 **只 attach，不 launch**。

### 启动 / 附着

| 项 | 结果 |
|----|------|
| exe | `C:\Program Files\Tencent\Weixin\Weixin.exe` |
| 主窗标题 | `微信` |
| **主窗 win32 class** | **`Qt51514QWindowIcon`** |
| 主窗几何 | 约 1017×725（非登录小窗） |
| 二次 launch 壳 class | `mmui::LoginWindow`（有更多按钮 Name，但是假路径） |

### 主聊天窗 UIA（关键证据）

文件：`logs/wechat_uia_probe_current_main.json`、`logs/wechat_uia_tree_current_main.txt`

| 指标 | 主聊天窗 | 登录壳（对照） |
|------|----------|----------------|
| control_count | **3** | ~29 |
| named_count | **3** | ~12 |
| 子节点 | `Weixin` pane + `MMUIRenderSubWindow` | `进入微信` / `扫码登录` 等按钮 |
| 搜索/服务号/关注/发送 | **无** | 无 |
| Ctrl+F 后 | 4 个节点，仍无搜索 Edit | 无业务增益 |

具名节点几乎只有：

1. `WindowControl` name=`微信` class=`Qt51514QWindowIcon`
2. `PaneControl` name=`Weixin`
3. `PaneControl` name=`MMUIRenderSubWindow`

**结论（可写进汇报）：**

1. 新版 Weixin（Qt）主界面业务区 **基本无 UIA 业务树**，Inspect 空树判断成立。  
2. 登录壳反而 Name 更多，容易误导自动化走错窗——必须用 **class + 窗口面积** 区分，并默认 **禁止在已登录时二次启动**。  
3. Stage-3 主路径只能是：**附着主窗 → 点搜索条锚点 → 粘贴 → 截图 + VLM 坐标点击**。  
4. UIA 保留用途：找主窗、前置、判断是否误附着登录壳。

### 产物

- `logs/wechat_uia_probe_current_main.json` — 主窗 dump  
- `logs/screenshots/wechat_probe_current_main.png`  
- `logs/wechat_uia_tree_current_after_ctrl_f.txt`  
- `logs/wechat_uia_probe.json` — 早期登录壳误探测（保留作对照）

## 4. 第一刀命令

只列表：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python experiments/wechat_uia_probe.py --list-windows
```

附着已开微信并 dump（推荐先手动登录并打开主界面）：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python experiments/wechat_uia_probe.py --no-launch
```

可启动客户端：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python experiments/wechat_uia_probe.py
```

搜索热键探测（只按 Ctrl+F，不输入文字）：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python experiments/wechat_uia_probe.py --no-launch --hotkey-smoke
```

产物：

- `logs/wechat_uia_probe.json`
- `logs/wechat_uia_tree.txt`
- `logs/screenshots/wechat_probe.png`
- 若 `--hotkey-smoke`：`logs/wechat_uia_tree_after_ctrl_f.txt`、`wechat_probe_after_ctrl_f.png`

JSON 中重点字段：

- `observe.control_count` / `named_count` / `named_ratio`
- `keyword_hits`
- `verdict`：`uia_sparse_use_vision` | `uia_partial_keyboard_first` | …
- `conclusion_hints`

## 5. stage3 minimal 目标菜谱（尚未实现）

| 步骤 | 优先策略 | 成功条件 | 状态 |
|------|----------|----------|------|
| open | attach 主窗（有主窗禁止 launch）+ restore | 主窗前置，非扫码登录态 | 已验证 |
| search | 点搜索条锚点 + 粘贴目标名 | 视觉特征确认面板打开 | 已验证（文件传输助手） |
| open chat / service | **VLM 看 live_search → window_relative 坐标点击** | 会话标题/选中行为目标 | 已验证（文件传输助手） |
| follow | 视觉点「关注」；已关注则跳过 | 按钮变「发消息/已关注」 | 未做 |
| send message | 点输入区 + 粘贴 + Enter | 会话区出现发出文本 | 未做 |

验收约定建议：

1. **预登录**（不自动扫码）
2. 锁定微信版本号
3. 单显示器 / 固定 DPI 下跑
4. 每步截图落盘

## 6. 下一步

1. ~~主聊天窗 UIA dump~~ — 已完成，sparse 成立。  
2. ~~搜索打开 + VLM 选结果 + 点击~~ — 文件传输助手已端到端验证，见 §10。  
3. 产品化：`wechat_app` restore/搜索锚点/面板判定；`manuals/wechat/open_wechat.yaml` + `search_and_open_chat.yaml`。  
4. 会话内发消息（文件传输助手）。  
5. 扩到服务号「火眼审阅」：选号 → 关注 → 私信。

## 7. 明确不做

- 内存 hook / 逆向协议
- 把微信特化写进通用 DesktopTool
- 一上来做通用微信 ReAct 助手
- 依赖企业微信（WeCom）路径冒充个微

## 8. 自由探索记录（2026-07-16 续）

环境：主窗 `Qt51514QWindowIcon`，面积 ~1017×725；可能被托盘隐藏（`IsWindowVisible=0`），需 `ShowWindow(SW_RESTORE)` 再操作。

### 操作链实测（文件传输助手）

| 步骤 | 结果 | 证据 |
|------|------|------|
| 恢复隐藏主窗 | 成功 | `ShowWindow(SW_RESTORE)` + `AttachThreadInput` 强制前置 |
| UIA 节点数 | 仍 2～4 | 全程无好友/输入 Edit |
| `Ctrl+F` | **不可靠** | 常打开历史/空态，不能当主路径 |
| 点击左侧搜索条锚点 | **有效** | 首锚点 `rx=0.14, ry=0.075` 打开面板 |
| 剪贴板粘贴「文件传输助手」 | **有效** | 结果列表出现「功能」分组 |
| **直接 `Enter` 打开** | **❌ 不行** | 焦点默认在网络结果 |
| 盲点左侧列表比例坐标 | 不稳定 | `08_click*` 系列 |
| **VLM 出坐标 + 点击** | **成功** | 见 §10 验证 |
| 点底部输入区发消息 | 待确认 | — |

### 关键纠正：搜索结果不是“第一条就是目标”

用户截图（文件传输助手搜索态）显示，结果列表大致分块：

1. **搜索网络结果**（顶部，一堆网页问答）  
2. **功能** ← 真正的「文件传输助手」入口在这里（绿色传输图标那一行）  
3. **聊天记录**（历史片段）

所以：

- **粘贴名字之后不能直接回车**。焦点默认落在网络结果区，Enter 会打开错误项。  
- 正确目标是 **「功能」分组下带绿色图标的那一行**。  
- 键盘路径 **不** 用固定 Down 次数。  
- 对「火眼审阅」这类服务号同理：要避开网络结果，点到 **服务号 / 公众号** 分组里的正确条目。

### 工程含义（修订）

1. **打开会话 = 打开搜索面板 + 粘贴 + VLM 选对行再点**，不是 `paste + Enter`，也不是死记 `Down` 次数 / 固定结果坐标。  
2. **打开搜索主路径：点击左侧会话列表顶部搜索条**（相对窗 `rx≈0.12~0.22, ry≈0.068~0.082`），**不要依赖 Ctrl+F**。  
3. **结果选择主路径：VLM 看 `live_search` 截图 → 输出 `window_relative` 点击坐标**。  
4. **选择规则示例**（写进 VLM prompt，不靠死记行号）：  
   - 文件传输助手：优先「功能」分组下、名称精确匹配、带绿色传输图标的行；**排除**「搜索网络结果」「聊天记录」  
   - 服务号（火眼审阅）：优先「服务号/公众号/官方账号」等分组下精确匹配行；排除网络结果  
   - 联系人/群：优先「联系人」「群聊」分组下精确匹配  
5. **明确不做的假捷径**：  
   - ❌ 固定 `Down` N 次再 Enter  
   - ❌ 盲点左侧列表某一比例坐标（结果行）  
   - ❌ 永远点第一条结果 / paste 后直接 Enter  
   - ❌ 纯 OCR 只读字不理解分组（可作辅助校验，不作唯一决策）  
   - ❌ 依赖 Ctrl+F 打开搜索  
6. **键盘**只负责：粘贴关键词、必要时确认/发送；**不负责**打开搜索面板、也不负责在结果列表里“数行数”。  
7. **VLM 主责**：搜索结果选中（已验证）；服务号关注按钮、发送失败兜底（后续）。  
8. 输入框仍可先用相对坐标（右栏底部），成功后再换视觉。  
9. 窗口可能 invisible，`wechat_app` 需 restore 隐藏主窗（目前脚本内 ad-hoc，待产品化）。  
10. 文件传输助手仍是最安全联调对象；验收标准 = **点进正确会话**，不是“按了什么键 / 模型说可以”。

### 9. 约定接口：VLM 选结果并出坐标

**调用时机**：搜索条锚点点击 + 粘贴目标名之后，搜索面板已展开（视觉特征确认）。

**该截哪张图给 VLM**

| 截图 | 用途 | 结论 |
|------|------|------|
| `00_clean.png` | 清理后主窗基线 | 不当 VLM 输入 |
| 锚点点击后中间态 | 调试搜索是否打开 | 不当最终输入 |
| **`live_search.png`** | **VLM 选结果** | **唯一正确输入**：主窗 client 截图，含完整搜索下拉（网络结果 / 功能 / 聊天记录） |
| `after_click` | 验证是否进会话 | 点后截图；可能是全屏 BMP，需转换后再看 |

**不要**用：旧缓存截图、登录壳、被托盘隐藏前的图、只裁左栏/只裁结果区（除非后续做精修且坐标空间同步改）。

**输入（给模型）**

| 字段 | 说明 |
|------|------|
| `image` | `live_search.png`：微信主窗截图（必须含搜索下拉面板） |
| `window_rect` | 主窗屏幕矩形 `(left, top, right, bottom)`，用于坐标换算 |
| `target_name` | 如「文件传输助手」「火眼审阅」 |
| `target_kind` | 可选：`function` / `service_account` / `contact` / `group` / `auto` |
| `hints` | 中文规则：优先分组、必须排除项 |

**输出（模型必须结构化返回）**

```json
{
  "found": true,
  "reason": "功能分组下名称精确匹配，绿色传输图标",
  "label": "文件传输助手",
  "group": "功能",
  "click": {
    "coord_space": "window_relative",
    "x": 0.19,
    "y": 0.18
  },
  "bbox": {
    "coord_space": "window_relative",
    "x": 0.07,
    "y": 0.15,
    "w": 0.38,
    "h": 0.08
  }
}
```

约定：

- **优先 `window_relative` 归一化坐标**（相对微信主窗宽高 0~1）。  
- 屏幕换算：
  ```text
  sx = left + rel_x * (right - left)
  sy = top  + rel_y * (bottom - top)
  ```
- 也允许 `pixel_in_image`（相对截图像素）；若模型吐出像素量级数字，脚本需 normalize 到 0~1。  
- `found=false` 时**禁止瞎点**，上报失败或换关键词/人工。  
- 脚本只做：校验字段 → 算屏幕坐标 → `SetCursorPos` + 鼠标点击 → 再截图确认是否进会话。

**代码侧伪流程（已验证）**

```text
attach 主窗（main present → 禁止 launch）
restore + force foreground（SW_RESTORE + AttachThreadInput）
Escape 清理浮层
click 搜索条锚点（首选 rx=0.14, ry=0.075；可试 0.12~0.22 × 0.068~0.082）
视觉判定面板打开（greenish / whiteish 相对基线上升）
Ctrl+A + paste(target_name)
sleep 等结果
shot = screenshot(window)  →  live_search.png
decision = vlm.select_search_result(shot, window_rect, target_name, target_kind, hints)
if not decision.found: fail
sx, sy = to_screen(decision.click, window_rect)
click(sx, sy)
verify: 会话标题/左侧选中行 = target_name
```

**边界**

- VLM 逻辑放在微信领域层（`wechat_app` / manuals / 后续 capability），**不**写进通用 `desktop_tool`。  
- Planner 仍只调通用工具 + 手册；领域知识在手册 prompt / 领域模块。

### 10. 端到端验证（2026-07-16，文件传输助手）

探针：`experiments/wechat_vlm_select_probe.py`  
产物：`logs/wechat_research_fresh/vlm_fts_click/`

| 项 | 值 |
|----|----|
| 主窗 | `Qt51514QWindowIcon` / `微信` / 1017×725 |
| window_rect | `[677, 464, 1694, 1189]` |
| 搜索打开 | `used_anchor` `rx=0.14, ry=0.075`；greenish 273→2204，whiteish 19271→61432 |
| VLM 输入图 | `shots/live_search.png`（1017×725） |
| 模型 | `Qwen3-VL-30B-A3B-Instruct`（aiping），~10s |
| 决策 | `found=true`，`group=功能`，`label=文件传输助手` |
| 点击 | window_relative `(0.19, 0.18)` → 图内像素 `(193, 130)` → 屏幕 `(870, 594)` |
| 点后验证 | 左侧列表「文件传输助手」选中；标题栏为「文件传输助手」 |

对照失败（旧路径，勿复用）：

- `logs/wechat_vlm_probe/live_fts/`：Ctrl+F / 粘贴不稳 → 面板无目标 → VLM `found=false`。

命令复现：

```bash
PYTHONPATH=src PYTHONIOENCODING=utf-8 python experiments/wechat_vlm_select_probe.py \
  --live --click --target 文件传输助手 --target-kind function \
  --out-dir logs/wechat_research_fresh/vlm_fts_click
```

### 11. 下一步（产品化）

1. 把 restore/force-foreground / 搜索条锚点打开 / 面板视觉判定，从探针收进 `wechat_app`。  
2. 新增 `manuals/wechat/open_wechat.yaml`、`search_and_open_chat.yaml`（VLM 选结果走领域模块，不进通用 DesktopTool）。  
3. 会话打开后：输入框锚点 + 发消息（先文件传输助手）。  
4. 再扩到服务号「火眼审阅」：选号 → 关注（若需）→ 发私信。  
5. `after_click` 全屏 BMP 问题：统一窗口 client 截图，避免验证时误读。
