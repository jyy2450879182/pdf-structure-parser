# pdf-structure-parser

把科研 PDF 解析成**带页码与坐标证据**的结构化结果：按正确阅读顺序还原正文（双栏/多栏/跨页），识别章节层级、表格结构、图表位置、公式编号与参考文献，每个元素都能指回原文的 `page + bbox`。

面向玻尔（Bohrium）AI Product Challenge 北化分站赛「阅读01｜文献文档解析」赛题，提交形态是一个可被 Agent 直接调用的 Skill（`SKILL.md` + 脚本 + 文档），平台评测时用官方 DeepSeek Harness 在固定案例上运行。

## 为什么不是"又一个 pdftotext 包装"

| 常见失败 | 本实现 |
|---|---|
| 双栏论文串栏、左右栏交错 | 用**文本左边界聚类**找栏位：跨栏大图/标题不再填满栏缝，先读完左栏再读右栏 |
| 一个数学符号把整行标成粗体，标题/段落判断崩掉 | 按**字符数加权**统计字号与加粗 |
| 三线表被压成一行/一个单元格 | 按**行数中位数**拆分被合并的行，rowspan 单元格重复填充，括号断行先回接 |
| 公式丢失上下标 | 用 span 基线偏移还原 `^{}` / `_{}`，编号单独抽取 |
| 只有"看起来像全文"的文本，无法核对 | 每个块、表、图、公式、文献都有 `page + bbox`；读不出就标 `partial` |
| 扫描件直接报错或胡编 | 有 OCR 引擎就用，没有就明确报 `partial` 并列出页号 |

## 快速开始

```bash
bash scripts/run.sh /input/case.json /app/output
python3 scripts/selfcheck.py --result /app/output/result.json
```

离线自测（生成示例 PDF → 解析 → 自检，全程不联网）：

```bash
python3 scripts/selftest.py
```

## 输出

`result.json` 恒有 `case_id` 与 `status`，并按 `case.json` 声明的 `output_contract` 逐字段填充：

- `metadata`：标题 / 作者 / 摘要 / DOI / arXiv id
- `blocks`：阅读顺序正文块，`type` ∈ heading / paragraph / table / caption / equation / reference / list / footnote
- `sections`：章节树（层级 + 父节点）
- `tables`：二维单元格 + Markdown + 行列数 + 题注
- `figures` / `equations` / `references`：结构元素与证据位置
- `evidence`：每个元素的 `id / type / page / bbox / quote`
- `quality` / `warnings` / `status.reasons`：覆盖度、栏数分布、缺文字层页、OCR 页

字段级说明见 [`reference/output-schema.md`](reference/output-schema.md)，算法细节见 [`reference/method.md`](reference/method.md)。

## 在真实论文上的实测

用 4 篇公开论文（Attention、BERT、ResNet、CLIP）做了回归，指标是"解析结果字符多集与 PyMuPDF 原文的重合率"（衡量有没有漏字/错字）：

| 论文 | 页数 | 原文去空白字符 | 解析字符 | 字符召回 | 表格 | 图 | 参考文献 |
|---|---|---|---|---|---|---|---|
| Attention Is All You Need | 15 | 33,401 | 33,418 | **99.9%** | 4 | 11 | 47 |
| BERT | 16 | 53,921 | 53,635 | **99.5%** | 7 | 9 | 45 |
| ResNet | 12 | 49,574 | 49,407 | **99.7%** | 14 | 12 | 71 |
| CLIP | 48 | — | — | — | 14 | 66 | 133 |

版式判定：Attention（单栏）全部判为单栏；BERT 14/16 页判为双栏；CLIP 32 页双栏。扫描件（无文字层）在无 OCR 引擎的环境下返回 `partial` 并报告页号，不编造文本。

> 说明：上表是本地回归记录，不是赛事官方评分；正式评分以平台固定案例与评审判定为准。

## 目录

```text
SKILL.md                     Agent 调用说明（frontmatter + 流程 + 边界）
scripts/parse_pdf.py         版面分析核心：栏检测、阅读顺序、段落、标题、表格、图、公式、文献
scripts/parse_case.py        契约适配入口：/input/case.json -> /app/output/result.json
scripts/selfcheck.py         交付前机械自检（14 项）
scripts/selftest.py          离线自测
scripts/run.sh               一条命令入口
scripts/make_mini_example.py 生成示例 PDF（保持仓库纯文本）
reference/method.md          算法与取舍
reference/output-schema.md   字段说明
examples/mini/               最小示例（示例数据，非正式案例结果）
```

## 依赖

Python ≥3.8；推荐 PyMuPDF ≥1.23（缺失时自动降级到 pdfplumber → pypdf → pdftotext，并在 `warnings` 说明）。OCR 可选（pytesseract + tesseract）。运行期不联网。

## 限制

只做结构识别，不解释图表科学含义；竖排文字与手写批注不做专门处理；完全没有线框且列间无稳定对齐的表格只能以 `table_text` 保留原文。

## License

MIT
