---
name: pdf-structure-parser
description: 把科研 PDF 解析成带页码与坐标证据的结构化结果——按正确阅读顺序还原正文（双栏/多栏/跨页），识别章节层级、表格结构、图表位置、公式编号与参考文献，并为每个元素保留 page+bbox 回指。当任务要求"解析论文/提取全文/还原表格/给出原文依据"时使用，尤其适用于双栏论文、booktabs 表格、含公式的排版以及无文字层的扫描件。
---

# 文献 PDF 结构化解析

把一个 PDF 变成**可复核**的结构化结果：每段文字、每张表格、每个公式、每条参考文献都能指回原文的页码与矩形坐标，读不出的地方如实标注而不是猜。

## 何时使用

- 任务要求解析论文并输出全文 / 章节 / 表格 / 图表 / 公式 / 参考文献。
- 任务要求"给出来源或依据"，即答案必须能回到原文位置。
- 输入是双栏、多栏、跨页表格、扫描件等容易串栏错行的版式。

不适用：只需要 PDF 页码计数或文件元信息；需要理解图表科学含义（本 Skill 只做结构识别）。

## 快速开始

Skill 被装到 `/skills/weekly-skill` 时（评测环境常见），一条命令完成解析：

```bash
bash /skills/weekly-skill/scripts/run.sh /input/case.json /app/output
```

在其他位置安装时，先进入 Skill 目录再运行等价命令：

```bash
cd <skill>/ && python3 scripts/parse_case.py --case /input/case.json --out /app/output
```

跑完立刻自检，只有 `"pass": true` 才交：

```bash
python3 <skill>/scripts/selfcheck.py --result /app/output/result.json
```

第一次落地时可以用离线自测确认环境可用（生成示例 PDF → 解析 → 自检，全程不联网）：

```bash
python3 <skill>/scripts/selftest.py
```

产物（`/app/output/`）：

| 文件 | 内容 |
|---|---|
| `result.json` | 主结果：`case_id` + 契约字段 + 完整结构化文档 + 证据 |
| `summary.md` | 一页纸摘要：页数、后端、状态、结构统计、质量与边界、契约填充情况 |
| `parsed.md` | 按阅读顺序渲染的 Markdown（人看、评委看） |
| `evidence.jsonl` | 每个元素一行：`id / type / page / bbox / quote` |

需要人工核对版面时，可额外渲染前几页：

```bash
python3 scripts/parse_case.py --case /input/case.json --out /app/output --render-pages 3
```

页图写到 `output/previews/pNNN.png`，`result.json.previews` 记录页数。

## 输入

`/input/case.json`（或其同目录的 `case.json`）。Skill 不假设固定结构，会递归查找：

- **挑战/案例编号**：`case_id` / `caseId` / `case` / `id` / `name` 任一字段；都没有就用 PDF 文件名。
- **PDF 路径**：`case.json` 中任意以 `.pdf` 结尾的字符串（相对路径会依次按 case 目录、`/input`、`./input`、当前目录解析）。若都没写，再扫描 `/input` 与当前目录的 `*.pdf`。
- **输出契约**：`output_contract` / `contract` / `outputs` / `required_outputs` / `deliverables` / `expected_outputs` 等键；若没有显式契约，`result.json` 仍给出完整结构。
- 显式指定 PDF：`--pdf 路径` 可跳过所有推断。

## 输出

`result.json` 顶层恒有：

```text
case_id          案例标识（必填，来自 case.json）
status           {state: ok|partial|failed, reasons: [...]}
metadata         title / authors / abstract / doi / arxiv_id
pages            每页 宽高 / 字符数 / 栏数 / 是否 OCR / 被剔除的页眉页脚
blocks           有序正文块：type(heading|paragraph|table|caption|equation|reference|list|footnote|table_text|figure_text)
                 level（标题层级）/ text / page / bbox
sections         章节树：level / title / page / parent
tables           表格：rows 二维数组 / markdown / n_rows / n_cols / caption / page / bbox
figures          图表区域：bbox / caption / label（Figure 3）
equations        公式：text（含 ^{} _{} 上下标）/ number（(3)）/ page / bbox
references       参考文献：raw / year / doi / page / bbox
quality          质量指标：栏数分布、表格数、图数、公式数、被剔除的页眉页脚数、OCR 页
warnings         解释性告警（缺文字层、缺 OCR、无后端降级等）
contract         当 case.json 声明了 output_contract 时，逐字段填入的产物
contract_fields  {declared: [...], unfilled: [...]}
evidence         证据行：id / type / page / bbox / quote
```

字段级说明见 `reference/output-schema.md`；算法细节见 `reference/method.md`。

### 契约字段怎么填

平台给的 `output_contract` 字段名不可预知，按语义匹配而不是写死键名：

| 字段名含 | 填入 |
|---|---|
| markdown / text / content / body | `parsed.md` 全文 |
| struct / json / document / parse | 元数据 + 章节 + 表格 + 图 + 公式 + 参考文献 |
| table | `tables` |
| figure / image / chart | `figures` |
| section / heading / outline | `sections` |
| reference / citation / bibliograph | `references` |
| equation / formula | `equations` |
| evidence / provenance / source / locat | `blocks` 的 page+bbox 索引 |
| status / state | `status` |
| quality / check | `quality` |

匹配不到的字段一律填入全文 Markdown，保证"声明的字段都有值"。

## 处理流程（内部）

1. **后端探测**：PyMuPDF → pdfplumber → pypdf → pdftotext，取第一个可用；缺哪个都在 `warnings` 里写明，结果降级但不断言成功。
2. **逐页取行**：保留 span 的字号、字体、粗体、基线；按字符权重判定字号与加粗（避免一个数学符号把整行标成粗体）。
3. **页眉页脚清理**：剔除页边区域内重复出现的字符串、裸页码，以及左右外边距里的竖排戳记（arXiv 编号、版权行）。
4. **栏检测与阅读顺序**：按 (x 分箱 × y 分带) 的占用网格找**垂直贯穿**的栏缝，跨栏块作为分段屏障；先读完左栏再读右栏，跨栏标题/大图不参与串栏。
5. **段落重组**：同行合并、跨行连字符保留、缩进判定新段。
6. **结构识别**：字号/粗细/编号模式判标题层级；`Fig./图` `Table/表` 判题注；数学字体（CMMI/CMSY/CMEX…）与关系符判公式，并还原上下标；`References/参考文献` 之后切参考文献，遇附录或长散文即退出。
7. **表格重建**：`find_tables` 取单元格，再按行数中位数拆分被 booktabs 版式合并的行，单行单元格按 rowspan 重复，括号未闭合的换行先回接。
8. **图表区域**：矢量绘图按邻近合并成区域，过滤表格与细小线条，关联最近的 `Figure/图` 题注。
9. **证据落盘**：每个元素写 `page + bbox + method + backend`。

## 质量门槛

`selfcheck.py` 的硬门槛（全部通过才建议提交）：

- `case_id` 非空；`status.state` ∈ {ok, partial, failed}。
- 每个 block 有合法 `page` 与落在页面内的 `bbox`；无空文本块。
- 表格 `markdown` 非空且行数 ≥ 2。
- ≥90% 证据行带 bbox。
- `output_contract` 声明的字段全部出现且非空。
- 正文无明显乱码（替换字符比例 < 0.5%）。
- 扫描页若存在，`status` 必须是 `partial` 并给出页号。

## 失败与边界

| 情况 | 行为 |
|---|---|
| 加密 PDF 需要密码 | `status=failed`，`reasons` 写"password required"，不输出推测内容 |
| 整份无文字层且无 OCR | `status=partial`，报告页数、保留图表区域，明确"文本未臆造" |
| 部分页无文字层 | 其余页正常解析，`quality.pages_without_text` 列出页号 |
| 表格检不出 | 该区域文字以 `table_text` 保留，`quality.tables_detected` 如实计数 |
| 非 PyMuPDF 后端 | 章节能识别但无 bbox 精度时，`quality.coordinates` 标为 `synthetic`、`status` 降为 `partial`，`warnings` 说明降级原因 |
| 解析崩溃 | 捕获异常写 `status=failed` + traceback 尾部，退出码 5 |

**不要**为了"看起来完整"而补写未提取到的内容；`partial` 是合法且被鼓励的结果。

## 依赖

| 依赖 | 版本 | 必需 | 缺失后果 |
|---|---|---|---|
| Python | ≥3.8（实测 3.12） | 是 | 无法运行 |
| PyMuPDF | ≥1.23（实测 2.2） | 推荐 | 降级到 pdfplumber/pypdf，失去表格与 bbox |
| pdfplumber | ≥0.10 | 可选 | 无影响（仅第二后端） |
| pytesseract + tesseract | 任意 | 可选 | 扫描件只能报 partial |
| poppler `pdftotext` | 任意 | 可选 | 最后兜底 |

全部为预装/离线可用，运行期**不联网**、不写 `/app/output` 之外的目录。

## 最小示例（示例数据，非正式案例结果）

`examples/mini/` 是一个两栏小样：

```bash
python3 scripts/parse_case.py --case examples/mini/case.json --out /tmp/mini-out
python3 scripts/selfcheck.py --result /tmp/mini-out/result.json
```

`examples/mini/expected-result.json` 是**示意输出**（手工标注的示例，用于说明字段形状），不是任何正式案例的答案。

## 方法与创新

- **贯穿式栏缝检测**：不看单行投影而看整页高度的占用，跨栏页眉/脚注不会让双栏退化成单栏。
- **字符权重字体统计**：解决数学符号导致的行级粗体误判，标题与正文的分界因此稳定。
- **booktabs 行拆分**：按行数中位数还原无行线表格的行，rowspan 单元格重复填充，括号回接修掉换行。
- **公式结构保留**：用 span 基线偏移还原 `^{}` / `_{}`，公式编号单独抽取。
- **证据优先**：每个结论都带 page+bbox，`partial` 与 `warnings` 明确边界。

## 限制

- 只做结构识别，不解释图表科学含义。
- 竖排文字、艺术字、印章不做专门处理。
- 表格若完全没有线框且列间无稳定对齐，可能只能给出 `table_text`。
- 扫描件质量取决于本机 OCR 引擎；无引擎时只报结构不给文本。
