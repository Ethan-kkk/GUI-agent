# WPS / Desktop UIA 探测笔记

日期：2026-07-10  
环境：`manual-agent`，WPS `12.1.0.26895`  
`C:\Program Files (x86)\WPS Office\12.1.0.26895\office6\wps.exe`

## 已落地代码

| 文件 | 作用 |
|------|------|
| `src/manual_agent/desktop_tool.py` | DesktopTool：open/attach、observe、click、type、press、`save_as`、`new_blank_document`、screenshot |
| `src/manual_agent/manual_executor.py` | ManualRunner desktop 注入 + `desktop_*` / nested `manual_run` |
| `experiments/wps_uia_probe.py` | 启动/附着、dump、`--style-smoke`、`--save-as` |
| `experiments/wps_stage2_run.py` | stage-2 手册 e2e（0 LLM tokens） |
| `manuals/wps/*.yaml` | open/new/write/format/save/export + `stage2_benchmark` |

## 环境注意

1. **窗口枚举不要用** `GetRootControl().GetChildren()`：本机上会卡住。  
   DesktopTool 已改为 `win32gui.EnumWindows` + `ControlFromHandle`。
2. **observe 深度/数量**：默认太浅会误判「树很瘦」。Writer 编辑态需约 `max_depth=12~14`、`max_controls=2000+`。
3. **区分窗口**：
   - PDF：`xxx.pdf - WPS Office`，子窗 `… - WPS PDF`
   - 文字：`文字文稿1 - WPS Office` / `Hello GUI.docx - WPS Office`，子窗 `… - WPS 文字`（`KxWpsMainWindow`）
   - 首页：标题恰好 `WPS Office`（无文件名）→ 不算编辑态

## 探测结论对比

| 场景 | 控件数（浅 dump） | 有用 Name |
|------|-------------------|-----------|
| PDF 阅读 `项目要求.pdf` | ~20–40 | 几乎只有「新建」 |
| 空白文字 `文字文稿1`（浅） | ~40 | 仍像很瘦 |
| 空白文字 **深 dump** | **~248**，named ~72 | 功能区 + 另存为对话框完整 |
| **WPS 首页（冷启动）** | named ~6 | 仅 `新建`（tab/侧栏）、`打开`、`稻壳AI模板`；**无「空白/文字」ListItem** |

### 冷启动 / 新建空白（2026-07-10 已修）

| 现象 | 原因 | 修复 |
|------|------|------|
| 只启动 `wps.exe` 停在首页 | 首页是 Qt 自绘，空白模板无 UIA Name | **用空白 seed docx 启动**：`wps.exe artifacts/wps/_blank_seed.docx` |
| 点侧栏/顶栏「新建」不进文字 | 按钮只切新建面板，不打开 Writer 文档 | 不用点新建；走 seed 或文档态 `Ctrl+N` |
| 坐标点「空白」卡片失败 | 卡片无控件、布局随窗口变 | 放弃坐标点击 |
| 已在文档态再新建 | 标题含 `.docx` / `文字文稿` | `new_blank_document` → `Ctrl+N` → 常得到 `文字文稿1` |

实现：

- `ensure_blank_docx_seed()` — 生成最小 OOXML blank
- `open_wps_writer(ensure_document=True)` — 已有文档则附着；首页/冷启动则打开 seed
- `new_blank_document()` / `desktop_new_blank_document`
- manuals：`open_writer.yaml`、`new_document.yaml` 已接上

### Writer 编辑态已确认可见（UIA）

**壳 / 文档**

- 主窗：`文字文稿1 - WPS Office` / `KPromeMainWindow`
- 文字子窗：`… - WPS 文字` / `KxWpsMainWindow`
- 文档 MDI：`文字文稿1 *`（未保存时带 `*`）
- 顶栏：`新建`（`KPromeNewTabButton`）

**功能区 Tab（Button / CheckBox）**

- `文件`（CheckBox `KWpsRbTabFileButton`）
- `开始` `插入` `页面` `引用` `审阅` `视图` `工具` `WPS AI` …（`KRbTabButton`）

**另存为对话框（F12 / Ctrl+S 触发后，嵌在主窗树内，UIA 完整）**

- 标题/文本：`另存为`（`KcfdTitleLabel`，非独立顶层窗）
- `文件名称(N)` ComboBox（`KcfdComboBox`）+ 子 Edit `kd::KDTextField`
- `文件类型(T)` ComboBox，含：
  - `Microsoft Word 文件(*.docx)`
  - `WPS文字 文件(*.wps)`
  - **`PDF 文件格式(*.pdf)`**  ← 导出 PDF 可走这里
- 按钮：`保存(S)` `取消`（`kd::KDButton`）

**输入**

- 焦点在文档后 `SendKeys` / `type_text` 可用（探针已写入中英文）
- 编辑区本身几乎无稳定 Edit/Document Name → **写正文用键盘，不靠 UIA 找编辑框**

**样式**

- 快捷键可用：`Ctrl+B`、`Ctrl+Shift+L`（列表）等；标题/大纲可再降级点「开始」
- Ribbon 自绘多，**不依赖**精确点标题1图标

## 另存为关键踩坑（2026-07-10 已修）

| 现象 | 原因 | 修复 |
|------|------|------|
| 对话框已打开、路径框看起来有字，但文件不出现 | `ValuePattern.SetValue` 对 WPS `KcfdComboBox` / `kd::KDTextField` **是 no-op**（读回值不变） | 用 **剪贴板 Ctrl+V** 填绝对路径；失败再 SendKeys 重打 |
| 选完文件类型后文件名被重置 | 类型 ListItem 选择会改默认扩展名/名 | **先选类型，再填路径** |
| Click 保存无效 / 慢 | Qt 按钮 | 优先 **Invoke**，再 Click / Alt+S / Enter |
| 覆盖确认 | 已存在同名文件 | 轮询点 `替换` / `是(Y)` / `确定` |
| 成功条件误判 | 旧实现文件未写出仍 `return exists=false` | `save_as` 未落盘则 **raise**，便于手册 failure_handlers 截图 |

## 推荐 WPS 手册策略（已 e2e 验证，含冷启动）

```text
1. open_wps_writer(ensure_document=True)
   - 已有文字文档 → attach
   - 冷启动/首页 → wps.exe + artifacts/wps/_blank_seed.docx
2. new_blank_document
   - 已在文档态 → Ctrl+N → 文字文稿N
   - 否则再走 seed
3. 写正文       focus_document + type_text
4. 样式         Ctrl+Home / Shift+End / Ctrl+B / Ctrl+Shift+L
5. 保存 docx    desktop_save_as path=... file_type=docx
6. 导出 PDF     desktop_save_as path=... file_type=pdf
```

**不要依赖**：在主编辑区用 UIA 精确定位每一个工具栏图标（自绘多）；不要依赖首页「空白」卡片 UIA/坐标。  
**要依赖**：空白 seed 冷启动 + 快捷键 + 另存为对话框 UIA（剪贴板填路径 + Invoke 保存）。

## 格式矩阵验证（2026-07-10）

```text
python experiments/wps_format_matrix.py
# → logs/wps_format_matrix.json + artifacts/wps/format_matrix.docx
```

### 结论：9/9 快捷键全部可用，**不仅限第一行**

| case | 行 | action | hotkey | ok | 说明 |
|------|----|--------|--------|----|------|
| S01  | 1  | bold   | Ctrl+B | ✓ | 标题行加粗 |
| S02  | 2  | italic | Ctrl+I | ✓ | 非首行倾斜 |
| S03  | 2  | underline | Ctrl+U | ✓ | 同行叠加下划线 |
| S04  | 3  | align_center | Ctrl+E | ✓ | 非首行居中 |
| S05  | 2  | font_grow | Ctrl+] | ✓ | 增大字号 |
| S06  | 4  | bullet | Ctrl+Shift+L | ✓ | 项目符号 |
| S07  | 1  | heading1 | Ctrl+Alt+1 | ✓ | 标题样式 |
| S08  | 5  | bold   | Ctrl+B | ✓ | **第5行可选中加粗** |
| S09  | 3  | font_grow_alt | Ctrl+Shift+> | ✓ | 备选字号键 |

OOXML 解析 `format_matrix.docx` 确认：`bold_runs=2, italic_runs=1, underline_runs=1`，文档中有 `sz=22`（默认字号）。

**关键结论：`DesktopTool` 的原语（`press` / `apply_format`）可对任意行操作，不仅是第一行。**
选区靠键盘导航：`Ctrl+Home` → `Down×(N-1)` → `Home` → `Shift+End` = 选第 N 行。

### 原语架构（Agent 可组合）

新增薄 helper（均为键序列封装，无 UIA 专用依赖）：

| 方法 | 作用 |
|------|------|
| `go_line(n)` | 光标移至第 N 行首 |
| `select_line(n)` | 选中第 N 行（Home..End） |
| `select_all` | Ctrl+A 全选 |
| `apply_format(action, line=n, select=...)` | 选区后施加格式热键 |

可被手册（YAML `desktop_apply_format`）和 ReAct Agent 直接调用。

---

### 字体对话框内下拉（2026-07-12，**可产品化**，非颜色）

探针：`python experiments/wps_font_dialog_lists_probe.py` → `logs/wps_font_dialog_lists_probe/report.json`

均在 **`Name=字体` / `KxWpsFontDlg`** 同一棵 UIA 树内；展开后有 **`ListItem` 具名**（与独立色板 `WPS` 窗不同）。

| 控件 | Selector 要点 | ListItem 示例 |
|------|----------------|---------------|
| 中文字体 | `Name=中文字体(T),ControlType=ComboBox` | 黑体、宋体、微软雅黑 |
| 西文字体 | `Name=西文字体(X),ControlType=ComboBox` | Times New Roman |
| 字形 | `Name=FontStyleList` / `字形(L)` | 常规、加粗、倾斜、加粗 倾斜 |
| 字号（磅+中文档） | `Name=FontSizeList` / `FontSize` | 12、小四、初号 |
| 着重号 | `Name=着重号&,ControlType=ComboBox` | (无)、.、、 |
| 效果 | `CheckBox` Name | 删除线(K)、上标(P)、下标(B)、隐藏文字(H)… |

**字体颜色 / 更多颜色 / RGB**：不产品化（独立 Qt 窗，见上文）。

实现：`wps_app.set_wps_font_dialog_combo` + `set_wps_font_style` / …（见手册表）。

### 段落对话框（2026-07-12，**可产品化**）

打开：`Alt+O` → `P`（或 `Ctrl+Shift+M` 探针），`wait_for_name("段落")`。  
探针：`python experiments/wps_paragraph_dialog_lists_probe.py`  
历史：`logs/wps_color_para_probe/para_dialog_named.json`

| 控件 | ListItem / 行为 | 手册 |
|------|-----------------|------|
| 行距(N) | 单倍行距、1.5 倍行距、2 倍行距、固定值、多倍行距 | `set_line_spacing.yaml`、`set_double_line_spacing.yaml` |
| 特殊格式(S) | 首行缩进、悬挂缩进 | `set_first_line_indent.yaml`、`set_hanging_indent.yaml` |
| 对齐方式(G) | 左/居中/右/两端/分散对齐 | `set_alignment_paragraph.yaml`（ribbon 另有 `set_alignment.yaml`） |
| 段前/段后 + 数值 Edit | 未单独产品化 | — |
| 缩进 Tab「缩进(I)」 | 未探本轮 | — |
| 文档网格 CheckBox | 未做 | — |

实现：`set_wps_paragraph`（`alignment` / `line_spacing` / `first_line_indent` / `special_format`）。

---

## 操作手册颗粒度（对齐项目设计）

**一个手册 = 一个用户意图**（§4.2 颗粒度定义）。

| 手册 | 意图 | 依赖原语 |
|------|------|---------|
| `wps/apply_bold.yaml` | 把第 N 行加粗 | `desktop_apply_format` |
| `wps/apply_italic.yaml` | 倾斜 | `desktop_apply_format` |
| `wps/set_alignment.yaml` | 对齐（center/left/right） | `desktop_apply_format` |
| `wps/apply_list.yaml` | 项目符号 | `desktop_apply_format` |
| `wps/grow_font.yaml` | 增大字号 | `desktop_apply_format` |
| `wps/shrink_font.yaml` | 减小字号 | `desktop_apply_format` |
| `wps/apply_underline.yaml` | 下划线 | `desktop_apply_format` |
| `wps/apply_heading.yaml` | 标题 1/2/3 | `desktop_apply_format` |
| `wps/set_indent.yaml` | 增减缩进 | `desktop_apply_format` |
| `wps/set_font_size.yaml` | **绝对字号（磅）** | `desktop_set_font_size` → `set_wps_font_size` |
| `wps/set_font_name.yaml` | **中文字体名** | `desktop_set_font_name` → `set_wps_font_name` |
| `wps/set_font_style.yaml` | **字形** | `desktop_set_font_style` |
| `wps/set_chinese_font_size.yaml` | **中文字号档** | `desktop_set_chinese_font_size` |
| `wps/set_western_font_name.yaml` | **西文字体** | `desktop_set_western_font_name` |
| `wps/set_emphasis_mark.yaml` | **着重号** | `desktop_set_emphasis_mark` |
| `wps/set_font_effect.yaml` | **效果复选框** | `desktop_set_font_effect` |
| `wps/apply_bold_dialog.yaml` | 加粗（对话框字形） | `desktop_set_font_style` |
| `wps/apply_italic_dialog.yaml` | 倾斜（对话框） | `desktop_set_font_style` |
| `wps/apply_strikethrough.yaml` | 删除线 | `desktop_set_font_effect` |
| `wps/set_line_spacing.yaml` | **行距** | `desktop_set_paragraph` |
| `wps/set_double_line_spacing.yaml` | **2 倍行距** | `desktop_set_paragraph` |
| `wps/set_first_line_indent.yaml` | **首行缩进** | `desktop_set_paragraph` |
| `wps/set_hanging_indent.yaml` | **悬挂缩进** | `desktop_set_paragraph` |
| `wps/set_alignment_paragraph.yaml` | **对齐（段落框）** | `desktop_set_paragraph` |
| `wps/format_styles.yaml` | 组合意图（标题粗+列表） | `manual_run` 嵌套上面 |

编排型 benchmark（`stage2_benchmark`）**不在 manuals/**，已在 `experiments/wps_stage2_run.py`。

Agent 拿到 `manual_catalog` 后可匹配「把正文居中」「标题加粗」等自然语言，走手册确定性执行（0 Token）；
无手册时仍可用 `desktop_press("Ctrl+E")` 等原语走 ReAct。

---

## stage-2 验收（PASS，冷启动 + 意图手册编排）

```text
python experiments/wps_stage2_run.py --basename stage2_demo
```

- `success: true`，`llm_tokens: 0`，约 **76s**（含格式化步骤）
- 产物：
  - `artifacts/wps/stage2_demo.docx`（含加粗/居中/列表/字号变化）
  - `artifacts/wps/stage2_demo.pdf`
  - seed：`artifacts/wps/_blank_seed.docx`
- 指标：`logs/wps_stage2_result.json` / `logs/wps_stage2_steps.jsonl`

---

## 产物文件

- `logs/wps_uia_tree.txt` — 最近一次控件树
- `logs/wps_stage2_result.json` / `logs/wps_stage2_steps.jsonl` / `logs/wps_stage2_cold_run.txt`
- `logs/screenshots/save_as_*.png`、`wps_probe.png`、`wps_cold_open_new.png`
- `artifacts/wps/stage2_demo.docx` / `.pdf` / `_blank_seed.docx`

## 命令

```powershell
conda activate manual-agent
$env:PYTHONPATH="src"
python experiments/wps_uia_probe.py --list-windows
python experiments/wps_uia_probe.py --no-launch --prefer-writer
python experiments/wps_stage2_run.py --dry-run
# 冷启动：先结束 WPS 再跑
python experiments/wps_stage2_run.py --basename stage2_demo
```

## DesktopTool 通用化重构（2026-07-10）

**目标**：对齐 BrowserTool 的「零网站特化」原则——通用原语留在框架，领域知识剥离到外部模块。

### 重构前后对比

| 维度 | 重构前 | 重构后 |
|------|--------|--------|
| desktop_tool.py WPS 引用 | 91+ | **0** |
| WPS 专用方法 on DesktopTool | 4（open_wps_writer / _open_wps_blank / new_blank_document / select_file_type with 硬编码） | **0**（全部移至 wps_app） |
| DesktopToolConfig WPS 字段 | 3（prefer_writer / exclude_pdf / blank_seed_path） | **0** |
| save_as 对话框选择器 | 硬编码 `文件名称(N)` / `保存(S)` 等 | **profile 驱动**（SaveAsProfile dataclass） |
| focus_document | 硬编码 `WPS 文字` 窗口名 | **通用 DocumentControl/EditControl 搜索 + 中心点击 fallback** |
| 窗口排序 | `_window_score` 写死 WPS 逻辑 | `_score_fn` 回调，由 wps_app 注入 |

### 新文件结构

```text
src/manual_agent/
├── desktop_tool.py     ← 通用 UIA 原语（零 WPS 引用）
│   ├── DesktopToolConfig   （通用配置）
│   ├── open_app / find_window / attach_window（_score_fn 回调）
│   ├── focus_document      （DocumentControl/EditControl + 中心点击）
│   ├── save_as(profile=)   （profile 驱动对话框选择器）
│   └── go_line / select_line / apply_format / ...
│
└── wps_app.py          ← WPS 领域知识（唯一入口）
    ├── discover_wps_writer_exe
    ├── ensure_blank_docx_seed
    ├── is_writer_document_title / wps_window_score
    ├── SaveAsProfile / WPS_SAVE_AS_PROFILE
    ├── open_wps_writer(dt, ...)
    └── new_wps_blank_document(dt, ...)
```

### 接入方式

Agent/Executor 通过 `from manual_agent.wps_app import ...` 导入 WPS 领域函数，  
调用时注入到通用 DesktopTool：

```python
from manual_agent.wps_app import open_wps_writer, WPS_SAVE_AS_PROFILE

info = open_wps_writer(desktop, ensure_document=True)
desktop.save_as(path, file_type="pdf", profile=WPS_SAVE_AS_PROFILE)
```

Dry-run 验证通过：`python experiments/wps_stage2_run.py --dry-run` → PASS。

---

## 状态

- [x] DesktopTool attach 过滤 / observe 加深 / `save_as` helper  
- [x] 冷启动：`ensure_document` + blank seed + `new_blank_document`  
- [x] manuals：`open_writer` / `new_document` / `save_document` / `export_pdf`（意图级）  
- [x] ManualRunner `desktop_*`（含 `desktop_new_blank_document` / `desktop_apply_format` / `desktop_select_line`）  
- [x] 格式矩阵：9/9 快捷键全通过，任意行可选中  
- [x] 意图手册：`apply_bold` / `set_alignment` / `apply_italic` / `apply_list` / `grow_font`
- [x] 意图手册：`apply_underline` / `shrink_font` / `apply_heading` / `set_indent`（2026-07-12）
- [x] benchmark 编排在 `experiments/`，手册只留意图单元  
- [x] stage-2 实验 e2e（docx + pdf，0 LLM，~76s，含格式化）  
- [x] DesktopTool 通用化重构（WPS 知识剥离到 wps_app，0 WPS 引用）
- [x] 深探测：`experiments/wps_deep_probe.py`（字体对话框 / Ribbon / 顶层窗，2026-07-11）
- [x] Planner `DESKTOP_TOOLS_SECTION` 去 WPS 领域知识（仅通用 `desktop_*`）
- [x] Ribbon 深走树 + ElementFromPoint + 悬停 Tooltip + 分组对话框（2026-07-11）
- [x] **绝对字号 30**：Ctrl+D → Name=FontSize → 填值 → 确定；OOXML `w:sz=60`（2026-07-11）
- [x] 产品化：`fill_control_text` + `set_wps_font_size` + `manuals/wps/set_font_size.yaml` + executor/manual_executor 接线
- [x] **中文字体名 黑体**：Ctrl+D → Name=中文字体(T) → fill → 确定；OOXML `eastAsia=黑体`（2026-07-12）
- [x] 产品化：`set_wps_font_name` + `manuals/wps/set_font_name.yaml` + executor/manual_executor 接线
- [x] **段落行距 + 首行缩进**：Alt+O,P → 行距/特殊格式 ListItem → 确定；OOXML `line=360` + `firstLine`（2026-07-12）
- [x] 产品化：`set_wps_paragraph` + `set_line_spacing` / `set_first_line_indent` manuals + executor 接线
- [ ] 完整桌面 ReAct Planner 对照（二阶段后半 / 可选）
- [ ] （可选）字体颜色：色板无稳定 UIA Name，暂不产品化
- [ ] （可选）查找/替换（Ctrl+F/H UIA 已可见）
- [ ] （可选）`desktop_observe` 增强：附带顶层对话框摘要 / 或 `attach` 到 `KxWpsFontDlg`
- [ ] （可选）Ribbon 悬停解析：`KTipWidget` 顶层窗读命令名 + 坐标点击（仅 L3 降级，不进 Planner）

---

## 深探测：字体对话框 / Ribbon / observe 范围（2026-07-11）

命令：

```text
python experiments/wps_deep_probe.py
# → logs/wps_deep_probe/summary.json + 各场景 *.txt / *.png
```

环境：附着已有 Writer 文档 `blog_desktop_automation.docx - WPS Office`（`KPromeMainWindow`）。

### 1. 字体对话框 **可以被 UIA 观察到**（嵌在主窗树内，非独立顶层）

| 快捷键 | 是否弹出 | 附着主窗 observe | 说明 |
|--------|----------|------------------|------|
| **Ctrl+D** | ✓ | 控件 **150 → 358**；`字体` 命中 46 次 | 对话框类 **`KxWpsFontDlg`**，`WindowControl` Name=`字体`，depth=1 |
| Ctrl+Shift+P | ✗ | 150，无字体关键字 | 本机 WPS 未映射到字体框 |
| Ctrl+Shift+F | ✗ | 150 | 同上 |
| Ctrl+Shift+M | ✗ | 150 | 段落缩进类，非字体 |

**Ctrl+D 后可见控件（节选，可写入手册 / `wps_app` profile）：**

- `中文字体(T)` / `西文字体(X)` — `ComboBox`（`KComboBoxEx`）
- `字形(Y)`、`字号(S)` — Label + `FontStyleList` / `FontSizeList`
- `确定` / `取消` / `默认` / `预览`
- ListItem：`主题字体`、`最近使用字体`、`云字体`、`本机字体`

**结论（纠正旧认知）：**

- 弹窗**不是**「完全没有 UIA」；与「另存为」类似，**嵌在已附着主窗子树**里，`desktop_observe` **在对话框打开且仍 attach 主窗时能看到**。
- Agent 日志里「打开字体框后 observe 找不到」更可能是因为：**焦点/顶层窗变了**、**只扫了浅层**、或 **Planner 在对话框里乱试 UIA 点选失败**——不是 observe 天生盲。
- **仍不建议**把「设具体字号/字体名」作为默认 ReAct 路径：`SetValue`/下拉选择仍可能像另存为一样踩 Qt 坑；**手册优先** `font_grow` / `font_shrink`（Ctrl+]/[），精确值若要做应沉淀为 **WPS 专用步骤 + 探测过的 selector**（在 `wps_app` / YAML，**不进 planner**）。

另存为对比：Ctrl+D 时出现 **1 个 new top-level 候选**，但 **attached 树已含完整 `KxWpsFontDlg`**；另附着 `dialog_<hwnd>.txt` 也有树（208 controls）。

### 2. 查找 / 替换对话框（对照）

| 快捷键 | new_windows | attached 控件数 | 备注 |
|--------|-------------|-----------------|------|
| Ctrl+H | 1 | 214 | 有独立 dialog hwnd，主树也变胖 |
| Ctrl+F | 1 | 206 | 同上 |

说明：**模态 UI 会显著改变主窗 UIA 子树**；ReAct 应用 `observe` 前后对比或 `wait_for_name` 判断弹窗是否打开。

### 3. Ribbon 浅探测（开始 / 文件 / 插入 / Alt）

- 基线与点击 Tab 后 **control_count 均为 150**（本次 `max_controls=3000` 上限未打满，实际树 capped）。
- 点击 `开始` / `文件` / `插入`、按 `Alt` 后 **named_ribbonish 样本未出现「加粗/字号」等细粒度 Name**（与「Ribbon 自绘多」一致）。
- Tab 级 Name 仍可见（历史探测：`开始`、`文件` 等 `KRbTabButton`）；**格式按钮仍靠快捷键 + `apply_format`，不靠点 Ribbon 图标**。

### 4. 对 Agent / 手册的建议

| 层级 | 建议 |
|------|------|
| **Planner** | 只列通用 `desktop_*`；**禁止**写 WPS 段落编号、禁止字体快捷键清单 |
| **手册** | 意图级：`grow_font`、`apply_bold`…；若将来「设字号 12」→ 单独手册，步骤写死 Ctrl+D + UIA 字段（经实测的 ComboBox），并带 `Esc` 关闭 |
| **ReAct** | 意外弹窗 → `Esc` → 再 `observe`；不要无限循环点字体框内控件 |
| **DesktopTool（可选增强）** | `observe` 时附带 `list_top_windows` 摘要；或 `wps_app` 提供 `attach_font_dialog_if_open()` |

### 5. 产物

- `logs/wps_deep_probe/summary.json`
- `logs/wps_deep_probe/font_ctrl_d_attached.txt`、`font_ctrl_d_dialog_*.txt`
- `logs/wps_deep_probe/ribbon_*.txt`、`find_*` / `replace_*`

---

## Ribbon 深走树（2026-07-11 续探）

命令：

```text
python experiments/wps_ribbon_probe.py
python experiments/wps_ribbon_deep_walk.py
python experiments/wps_ribbon_efp_hover.py
# → logs/wps_ribbon_probe/  logs/wps_ribbon_deep/
```

### 1. 树上「很多按钮」vs 有 Name 的很少

| 指标 | 结果 |
|------|------|
| 主窗 walk 节点 | ~163–200+ |
| 有 `Name` | ~30（主要是 Tab / 状态栏 / 文件名） |
| `HelpText` / `AccessKey` / `AutomationId` | **0** |
| Legacy Name | 仅镜像已有 Name，无额外命令名 |
| `KToolButton` / `KMenuButton` 等 | **节点在树上、几何矩形完整**，但 Name/Help/Id 全空 |
| InvokePattern on 功能区 `KToolButton` | **多数无**（`ControlType=GroupControl`，不是 Button） |
| Alt KeyTips | 本机构建未暴露 AccessKey / HelpText 提示 |

**类结构（存在，但无命令语义）：**

```text
KxWpsMainWindow
  └ KRbCategory          # 当前 Tab 内容区
       └ KRbLogicGroup × N   # 剪贴板 / 字体 / 段落 / 样式…（Name 仍空）
            └ KRbToolbarContainer
                 └ KToolButton / KMenuButton / KQuickMenuButton  # 24×24 图标壳，Name 空
                 └ KRbLogicGroup_Button   # 组右下角「对话框启动器」小三角
```

**开始 Tab 上实测到的 shell 按钮约 47 个**（`KToolButton` 等），`ElementFromPoint` 命中同一批空 Name 节点。

### 2. 突破口 A：悬停 Tooltip（顶层 `KTipWidget`）

功能区控件本身没有 Name，但 **鼠标悬停 ~0.5s 后** 桌面根下出现独立顶层窗：

- Class：`KTipWidget`
- Name：`KToolTipWidget`
- **子控件 Name 有完整中文命令 + 快捷键**

抽样（`logs/wps_ribbon_deep/efp_hover_decoded.txt`）：

| 坐标（约） | Tooltip 标题 |
|-----------|--------------|
| (652,128) | 剪切 (Ctrl+X) |
| (652,156) | 复制 (Ctrl+C) |
| (693,156) | **加粗 (Ctrl+B)** |
| (721,156) | **倾斜 (Ctrl+I)** |
| (893,128) | **增大字号 (Ctrl+])** |
| (921,128) | **减小字号 (Ctrl+[)** |
| (957,156) | 字体颜色 |
| (1118,128) | 减少缩进量 (Shift+Alt+,) |
| (1146,128) | 增加缩进量 (Shift+Alt+.) |
| (1222,128) | 显示/隐藏编辑标记 |

含义：

- **视觉上「超级多按键」真实存在于 UIA 几何层**；
- **语义不在控件 Name，而在悬停后的顶层 Tooltip**；
- 若将来做 L3「按命令名点 Ribbon」，路径应是：扫 `KToolButton` 矩形 → 悬停 → 读 `KTipWidget` 子 Name → 匹配再 Click；**不**指望 `observe` 默认树里直接出现「加粗」。

### 3. 突破口 B：组对话框启动器（`KRbLogicGroup_Button`）

「开始」Tab 底部 4 个小三角按钮，点击后 **主树/对话框出现大量有 Name 控件**（与 Ctrl+D 同级可观测性）：

| 组位置 x≈ | 打开内容 | 新 Name 数（约） | 代表字段 |
|-----------|----------|------------------|----------|
| 662 | 剪贴板相关（本次几乎只见「自动保存」） | 1 | 弱 |
| **1003** | **字体对话框** | **108** | `中文字体(T)` `字号(S)` `加粗` `倾斜` `确定` `FontSize`… |
| **1296** | **段落对话框** | **61** | `居中对齐` `左对齐` `行距(N)` `首行缩进` `确定`… |
| 1582 | 样式面板 | 7 | `清除格式` `新样式` `AI 排版` |

**重要：** 字体组启动器 ≈ **Ctrl+D** 的 UIA 路径；段落组启动器提供 **对齐/行距** 的对话框级 UIA（快捷键仍更稳时优先热键）。

### 4. 对「顶端很多按键」的最终判断

| 路径 | 能否驱动 | 推荐 |
|------|----------|------|
| 默认 `desktop_observe` 点 Name=「加粗」 | ✗ 树中无此 Name | 不要 |
| 热键 / `apply_format` | ✓ 矩阵 9/9 | **默认 / 手册** |
| Ctrl+D / 字体组启动器 → 对话框 UIA | ✓ 字段齐全 | 精确字号/字体名手册 |
| 段落组启动器 → 段落对话框 UIA | ✓ | 无热键的段落属性 |
| 悬停 Tooltip → 坐标 Click | ✓ 可解析命令名 | 仅 L3 降级；坐标随 DPI/窗口变 |
| Alt KeyTips | 本机构建无 AccessKey | 暂不用 |

### 5. 产物

- `logs/wps_ribbon_probe/summary.json`、`baseline_tree.txt`
- `logs/wps_ribbon_deep/summary.json`、`toolbuttons.json`、`efp_hover.json`、`efp_hover_decoded.txt`
- 脚本：`experiments/wps_ribbon_probe.py`、`wps_ribbon_deep_walk.py`、`wps_ribbon_efp_hover.py`

---

## 绝对字号=30 产品路径（2026-07-11）

探针：`python experiments/wps_font_size_probe.py`  
结果：`logs/wps_font_size_probe/summary.json` → **`success=true`**

### 路径（已验证）

```text
选区（select_line / select_paragraph / select_all）
  → Ctrl+D
  → wait_for_name("字体")   # KxWpsFontDlg 嵌在主窗树
  → find Name=FontSize（Edit；备选 AutomationId / 字号 ComboBox）
  → fill_control_text(size)  # 剪贴板优先，失败 SendKeys + force
  → click 确定
  → Esc 兜底关框
```

OOXML：`w:sz` 为半磅 → 30pt → **`sz_half_points=[60]`**，`has_30pt=true`。  
产物：`artifacts/wps/font_size_30.docx`。

### 踩坑

| 现象 | 处理 |
|------|------|
| `ValuePattern.SetValue` 对 FontSize 常 no-op | 与另存为相同：剪贴板 / SendKeys |
| 剪贴板偶发 `SetClipboardData` 句柄无效 | `fill_control_text` 自动降级 SendKeys + force |
| 仅相对字号 `Ctrl+]` | **不够**；绝对字号必须走对话框 |

### 产品接线（WPS 知识仅在 wps_app / 手册）

| 层 | 内容 |
|----|------|
| `DesktopTool.fill_control_text` | 通用控件填值（无 WPS 名） |
| `wps_app.set_wps_font_size` | Ctrl+D + FontSize selectors + OK |
| tool | `desktop_set_font_size`（executor + manual_executor） |
| 手册 | `manuals/wps/set_font_size.yaml`（args: size / line / paragraph / select） |
| Planner | 仅列工具名；**不**写 Ctrl+D / FontSize 细节 |

相对增大仍用 `grow_font` / `desktop_apply_format(font_grow)`；**绝对磅值**用 `set_font_size`。

---

## 中文字体名=黑体 产品路径（2026-07-12）

探针：`python experiments/wps_font_name_probe.py --font 黑体`  
结果：`logs/wps_font_name_probe/summary.json` → **`success=true`**

### 路径（已验证）

```text
选区
  → Ctrl+D
  → wait_for_name("字体")
  → find Name=中文字体(T),ControlType=ComboBox
  → fill_control_text(font)   # clipboard → current_value 匹配
  → click 确定
  → Esc 兜底
```

OOXML：`w:rFonts w:eastAsia="黑体"`。产物：`artifacts/wps/font_name_probe.docx`。

### 产品接线

| 层 | 内容 |
|----|------|
| `wps_app.set_wps_font_name` | Ctrl+D + 中文字体 selectors + OK（可选 ListItem 回退） |
| tool | `desktop_set_font_name`（executor + manual_executor） |
| 手册 | `manuals/wps/set_font_name.yaml`（args: font / line / paragraph / select） |
| Planner | 仅列工具名；不写 ComboBox 细节 |

### 热键意图补齐（同日）

| 手册 | action / 键 |
|------|-------------|
| `apply_underline` | underline / Ctrl+U |
| `shrink_font` | font_shrink / Ctrl+[ |
| `apply_heading` | heading{level} / Ctrl+Alt+1..3 |
| `set_indent` | indent_increase|decrease / Shift+Alt+.|, |

`desktop_apply_format` 已登记 indent 键；`manual_executor` 补传 `paragraph` 参数。

### 常用文档功能覆盖（现实对照）

| 常见功能 | 状态 |
|----------|------|
| 打开/新建/写正文 | ✓ 手册 |
| 保存 docx / 导出 PDF | ✓ |
| 加粗/倾斜/下划线 | ✓ |
| 对齐 | ✓ set_alignment |
| 列表 | ✓ apply_list |
| 相对字号 / 绝对字号 | ✓ grow/shrink + set_font_size |
| 中文字体名 | ✓ set_font_name |
| 标题样式 | ✓ apply_heading |
| 缩进 | ✓ set_indent（热键） |
| 行距 | ✓ set_line_spacing（段落对话框） |
| 首行缩进 | ✓ set_first_line_indent（段落对话框） |
| 字体颜色 | ✗ 色板无稳定 UIA Name（KDColorCombobox）；暂不产品化 |
| 查找/替换 | 对话框 UIA 可见，未产品化 |
| 插入表格/图片/页眉 | 未探 |

---

## 段落对话框产品路径（2026-07-12）

探针：`python experiments/wps_color_para_probe.py --only paragraph`  
产品验证：`python experiments/wps_paragraph_product_verify.py`  
结果：`logs/wps_color_para_probe/summary.json` → **paragraph.success=true**

### 路径（已验证）

```text
选区（select_paragraph / select_line / select_all）
  → Alt+O, P   # 或备选 Ctrl+Shift+M
  → wait_for_name(段落|行距|缩进和间距)
  → 行距(N) ComboBox → ListItem "1.5 倍行距" / "单倍行距" / "2 倍行距"
  → 特殊格式(S) ComboBox → ListItem "首行缩进"
  → click 确定
  → Esc 兜底
```

OOXML：
- 1.5 倍行距 → `w:spacing w:line="360" w:lineRule="auto"`
- 首行缩进 → `w:ind w:firstLine="420" w:firstLineChars="200"`（具体值随默认字符宽度）

产物：`artifacts/wps/paragraph_probe.docx` / `paragraph_product.docx`。

### 产品接线

| 层 | 内容 |
|----|------|
| `wps_app.set_wps_paragraph` | Alt+O,P + 行距/特殊格式 ListItem + OK |
| tool | `desktop_set_paragraph`（executor + manual_executor） |
| 手册 | `set_line_spacing.yaml`、`set_first_line_indent.yaml` |
| Planner | 仅列工具名；不写 Alt+O / ComboBox 细节 |

别名：`1.5` / `single` / `double` → 对应 ListItem 中文名。

### 字体颜色（同日探测，未产品化）

- 字体对话框有 `Name=字体颜色(C),ControlType=Group` class `kd::expand::KDColorCombobox`
- 展开后 **无稳定命名色块 ListItem**（点「自动」易误触 chrome「自动保存」）
- OOXML 无 `w:color` → `success=false`
- 后续若要支持：需 L3 坐标色板 / 其他入口；**不进当前手册**

### 常用文档功能覆盖（现实对照）

| 常见功能 | 状态 |
|----------|------|
| 打开/新建/写正文 | ✓ 手册 |
| 保存 docx / 导出 PDF | ✓ |
| 加粗/倾斜/下划线 | ✓ |
| 对齐 | ✓ set_alignment |
| 列表 | ✓ apply_list |
| 相对字号 / 绝对字号 | ✓ grow/shrink + set_font_size |
| 中文字体名 | ✓ set_font_name |
| 标题样式 | ✓ apply_heading |
| 缩进（热键增减） | ✓ set_indent |
| 行距 | ✓ set_line_spacing |
| 首行缩进 | ✓ set_first_line_indent |
| 字体颜色 | ✗ 色板无稳定 UIA Name |
| 查找/替换 | 对话框 UIA 可见，未产品化 |
| 插入表格/图片/页眉 | 未探 |
