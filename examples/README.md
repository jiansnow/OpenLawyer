# 虚构示例案卷

本目录下的两套案卷均为 **100% 虚构测试数据**，用于验证 OpenLawyer 的卷册归组、脱敏、L0 全局总账 / L1 分类分账 / L2 原文切片、反向探针、精算与 Excel/DOCX 交付能力。

- 不含任何真实案件材料、真实姓名、真实身份证号、真实手机号、真实银行账号或真实地址。
- 所有 PDF 均为程序生成的页数夹具（正文为英文占位符），中文案情文本在各自 `source/pages.json` / `source/全案材料.txt` 中。
- `work/` 下保留 `l2_chunks.jsonl`（L2 原文切片库）与 `l0_master_ledger.md`（L0 全局总账底稿）；脱敏映射库 `.lawmap` 已在 `.gitignore` 中排除，不要提交、不要外传。

## 1. `case_criminal_split_vols/`

虚构刑事拆分卷：

- `诉讼证据卷一_001-060.pdf` 与 `诉讼证据卷一_061-120.pdf` 自动归组为 `卷1（上）` / `卷1（下）`，并绑定原始文件名；
- 卷内目录 17 项与 L1 分账 1:1 对账；
- 多人多次讯问翻供、辨认程序瑕疵；
- 产出刑事 8 表 Excel、阅卷笔录、辩护词、质证意见。

## 2. `case_civil_chunked_probe/`

虚构民商事长卷：

- 全案材料总字符数实测 ≥ 20,000（见 `sample_output/pipeline_report.json`）；
- 第一份协议第 3 页页脚埋入“共管账户”收款限制条款；
- 中间穿插砍头息、分期还款流水与日常闲聊；
- 末尾埋入“转给第三人老刘抵债”抗辩；
- 跑通脱敏 → CHUNKED L2 原文切片 → L1 分类分账 → L0 全局总账 → 反向探针命中前文条款 → 精算冲抵；
- 产出民行 8 表 Excel、民事起诉状、证据目录、大白话两件套，并做零代号残留自检。

## 复现

在仓库根目录执行：

```bash
PYTHONPATH=src python3 examples/build_samples.py
```

该脚本会重新生成两套案卷并覆盖 `sample_output/`；也可直接查看已生成的 `pipeline_report.json`。
