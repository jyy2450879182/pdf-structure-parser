# 输出字段说明（result.json）

所有坐标单位为 PDF 点（1/72 英寸），原点在页面左上角，`bbox = [x0, y0, x1, y1]`。
页码从 1 开始，与 PDF 物理页一致（不采用印刷页码）。

## 顶层

| 字段 | 类型 | 说明 |
|---|---|---|
| `case_id` | string | 案例标识，来自 `case.json`，缺失时回退为 PDF 文件名 |
| `schema` | string | 固定 `dsh-pdf-parse/1.0` |
| `input` | object | `case_json` / `pdf` / `pdf_located_by`（`cli`、`case.json`、`scan`） |
| `status` | object | `state` ∈ `ok` / `partial` / `failed`，`reasons` 为人类可读原因 |
| `backend` | string | 实际使用的解析后端：`pymupdf` / `pdfplumber` / `pypdf` / `pdftotext` |
| `parse_seconds` | number | 解析耗时 |
| `metadata` | object | `title` / `authors` / `abstract` / `doi` / `arxiv_id` |
| `pages` | array | 每页：`index` / `width` / `height` / `char_count` / `line_count` / `columns` / `ocr` / `header_footer_removed` |
| `blocks` | array | 按阅读顺序排列的正文块（见下） |
| `sections` | array | 章节树：`id` / `level` / `title` / `page` / `block_id` / `parent` |
| `tables` | array | 表格（见下） |
| `figures` | array | 图表区域：`id` / `page` / `bbox` / `caption` / `label` |
| `equations` | array | 公式：`id` / `page` / `bbox` / `text` / `number` |
| `references` | array | 参考文献：`id` / `page` / `bbox` / `raw` / `year` / `doi` |
| `quality` | object | 质量指标（见下） |
| `warnings` | array | 降级与异常说明 |
| `contract` | object | 当 `case.json` 声明 `output_contract` 时逐字段填入 |
| `contract_fields` | object | `declared`（声明的字段）与 `unfilled`（未填上的字段） |
| `evidence` | array | `id` / `type` / `page` / `bbox` / `quote` |
| `markdown` | string | 按阅读顺序渲染的全文 Markdown |
| `full_text` | string | 纯文本全文（不含图表内文字） |

## blocks[]

| 字段 | 说明 |
|---|---|
| `id` | `b0001` 形式，稳定序号 |
| `type` | `heading` / `paragraph` / `table` / `table_text` / `caption` / `equation` / `reference` / `list` / `footnote` / `author` / `figure_text` |
| `level` | 标题层级 1–4，非标题为 0 |
| `text` | 已做连字符回接与空白归一的文本；公式保留 `^{}` / `_{}` |
| `page` / `bbox` | 回指位置 |
| `size` / `bold` | 字符加权后的字号与加粗判定 |
| `lines` | 合并了几行 |
| `evidence` | `{page, bbox, method, backend}`，`method` 说明证据来源 |

`table_text` 与 `figure_text` 是落在表格/图区域内的文字：保留是为了不丢字，但**不应重复计入正文**。

## tables[]

| 字段 | 说明 |
|---|---|
| `rows` | 二维字符串数组，已按行拆分、rowspan 单元格重复填充 |
| `markdown` | 可直接渲染的 Markdown 表格 |
| `n_rows` / `n_cols` | 行列数 |
| `caption` | 最近且距离合理的 `Table/表` 题注 |
| `continued` / `pages` | 跨页续表标记与涉及页号；未跨页时字段缺省 |
| `page` / `bbox` | 表格区域位置（跨页时 bbox 为各段并集） |

## quality

| 字段 | 含义 |
|---|---|
| `text_coverage` | 字符数相对页数的粗略覆盖度（<0.05 视为异常） |
| `pages_without_text` | 无文字层页号列表 |
| `tables_detected` / `figures_detected` / `equations_detected` / `references_detected` / `sections_detected` | 各类结构化元素数量 |
| `header_footer_lines_removed` | 被剔除的页眉页脚行数 |
| `ocr_pages` | 走 OCR 的页号 |
| `single_column_pages` / `two_column_pages` / `multi_column_pages` | 版式统计 |
| `coordinates` | `real`（来自 PyMuPDF/pdfplumber 的真实 bbox）或 `synthetic`（纯文本后端，坐标只为排序占位） |
| `cross_column_blocks` | 比一栏更宽、疑似跨栏合并的正文块数量；超过 8% 时 `status` 降为 `partial` |
| `cross_column_examples` | 上述块 id 的样例，便于定位页号 |
| `body_font_size` | 正文主字号 |

## 为什么同时给 markdown 与 full_text

`markdown` 保留标题层级与表格，便于评委快速核对主线；`full_text` 是纯文本，便于逐字比对与下游检索。两者都由同一批 `blocks` 渲染，不会互相矛盾。
