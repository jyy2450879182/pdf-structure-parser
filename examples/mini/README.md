# 最小示例（示例数据，非正式案例结果）

这里的 `case.json` 指向 `mini-columns.pdf`，但仓库不保存二进制文件，PDF 由脚本现场生成：

```bash
python3 ../../scripts/make_mini_example.py --out mini-columns.pdf
python3 ../../scripts/parse_case.py --case case.json --out /tmp/mini-out
python3 ../../scripts/selfcheck.py --result /tmp/mini-out/result.json
```

或者直接跑一条命令完成全部三步（生成 → 解析 → 自检）：

```bash
python3 ../../scripts/selftest.py
```

`case.json` 里的 `output_contract` 是**示意**字段，用来说明 Skill 如何把声明的字段逐个填上；`expected-result.json` 若存在也只是字段形状示意，不是任何正式案例的答案。
