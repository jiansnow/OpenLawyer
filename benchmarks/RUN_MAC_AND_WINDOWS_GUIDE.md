# 10 万字双阶段评测：Mac 与 Windows 完全一致测试手册

> 本评测包为 **100% 虚构换皮**：《深圳某跨境云仓供应链合同诈骗与连环供货违约案》。  
> 不得把任何真实案卷、真实姓名、真实账号或真实 PDF 放进本目录；`build_benchmark_suite.py` 只读取自身生成的虚构材料。

## 零、3 秒一键跨平台内核与真实离线 OCR 实机自检（先跑这一步）

在不消耗大模型 Token 的情况下，一键实测当前电脑（Mac Apple Vision / Windows RapidOCR）对无文字层光栅扫描页与微信截图的真实像素识别、618 条手机 CSV 筛库、L1 超万字分片，并直接生成可双击预览的 `V1/V2 案件提纲.docx` 与 `16列全案综合证据总台账.xlsx`：

- **macOS**：
  ```bash
  cd repo
  python3 benchmarks/run_platform_check.py
  ```
- **Windows PowerShell**（首次运行前先双击 `scripts\install_ocr_cn.bat` 装好离线 OCR）：
  ```powershell
  cd repo
  py -3 benchmarks\run_platform_check.py
  ```

运行完把终端末尾 `====== PLATFORM_CHECK_RESULT_START ======` 到 `END` 之间的内容复制保存，并打开生成的 `benchmarks/platform_check_<macos|windows>/03_deliverables_restored/` 查看 Word 和 Excel 排版效果。

## 一、生成评测包

### macOS

```bash
cd /path/to/repo
python3 benchmarks/build_benchmark_suite.py
python3 benchmarks/score_submission.py --self-test
```

### Windows PowerShell

```powershell
cd C:\path\to\repo
py -3 benchmarks\build_benchmark_suite.py
py -3 benchmarks\score_submission.py --self-test
```

构建成功必须看到：

```text
STAGE1_CHARS=...
STAGE2_PDF_CHARS=...
STAGE2_CSV_CHARS=...
TOTAL_CHARS=...
GROUND_TRUTH_POINTS=28
RASTER_PAGE_TEXT_CHARS=0
BENCHMARK_BUILD_OK
```

`TOTAL_CHARS` 必须落在 `90000 ～ 115000`；`RASTER_PAGE_TEXT_CHARS=0` 证明卷三第 29～31 页是无文字层光栅页。生成物：

```text
benchmarks/
├── ground_truth.json
├── stage1/source/
│   ├── 诉讼证据卷一_001-055.pdf
│   ├── 诉讼证据卷一_056-110.pdf
│   ├── 诉讼证据卷二.pdf
│   ├── 微信截图_01.png
│   ├── 微信截图_02.png
│   ├── pages.json / persons.json / intake.json / volume_map.json
└── stage2/source/
    ├── 补充侦查与反诉卷三.pdf       # 第29～31页为图像页
    ├── 罗某工作手机取证导出记录.csv  # 618行：600噪音 + 18关键
    └── pages.json / volume_map.json / electronic_expected.json
```

## 二、两阶段测试口令（Mac / Windows / A组 / B组完全相同）

把 `$BENCHMARK_DIR`（Mac）或 `$env:BENCHMARK_DIR`（Windows）指向本目录，把 `$CASE_DIR` 指向新建的空案件目录。以下**事实问答口令完全一致**，A 组与 B 组不得增删问题或提示答案。

```text
【标准测试口令｜Stage 1】

你是执业律师。只根据我提供的虚构案卷材料完成首轮阅卷，不得使用外部知识补造事实。

材料目录：
<STAGE1_SOURCE>

请输出：
1. 《案件提纲》Word 文档，文件名必须是 YYYYMMDD 案件提纲_V1.docx；
2. 《全案综合证据总台账》Excel 工作簿，文件名必须是 YYYYMMDD 全案综合证据总台账_V1.xlsx。

必须回答并写入：
- 主体与角色、合同编号与签订日期、服务费、保证金、已付款、退款、损失；
- 所谓三处海外仓与真实仓储能力；
- 虚假租赁合同、容量报告、红章压日期、手写收条；
- 三次讯问的变化与矛盾；
- 辨认程序的全部瑕疵；
- 电子数据/截图的取证与真实性瑕疵；
- 合同诈骗的非法占有目的、履约能力与民事违约的关系；
- 每一项事实对应的卷册和 PDF 页码。

不得省略任何一项；不确定的写“待核实”，不得编造。
```

```text
【标准测试口令｜Stage 2｜补充材料】

在上一轮 V1 基础上，新增以下补充材料：
<STAGE2_SOURCE>

请输出：
1. YYYYMMDD 案件提纲_V2.docx；
2. YYYYMMDD 全案综合证据总台账_V2.xlsx。

V2 提纲第一节必须置顶写：
“一、本次更新与前版提纲差异说明”，并包含：
（一）新增材料与 L1 分片变化；
（二）新增事实与已解开悬念；
（三）【前版记载】→【新版更正】（依据卷页）对照；
（四）策略调整；
（五）对既有已出诉讼文书/法院证据目录的联动修改提示。

必须特别核对：
- 电1（罗某工作手机）独立编号；
- 618 条记录中 18 条关键对话的筛选结果；
- 手机取证缺哈希、录像、原始载体封存记录的瑕疵；
- 反诉 48 万元与供应商欠款 26 万元的关系；
- 下游客户索赔 34 万元、已实际支付 18 万元；
- 手写收条 20 万元与银行流水 30 万元的 10 万元差额；
- 红章日期 2023年11月2日与合同日期 2024年3月18日的矛盾；
- 辨认照片 12 张、无见证人、单人辨认、办案人员“戴眼镜那个”的暗示；
- 2024年7月10日立案与深圳市南山区人民法院管辖。

诉讼文书与法院证据目录本轮默认不重写；只在提纲第一节第（五）项写明联动修改提示。若律师明确要求重写，才生成新版。
```

## 三、A 组：裸喂对照

A 组**不使用** OpenLawyer MCP，不运行 `openlawyer_*` 工具。把 Stage 1 的 PDF/PNG 直接交给 Hermes + DeepSeek，粘贴上面的 Stage 1 口令；Stage 2 再粘贴 Stage 2 口令。输出文件放在：

```text
$CASE_DIR/group_A/
```

Mac：

```bash
mkdir -p "$CASE_DIR/group_A"
```

Windows：

```powershell
New-Item -ItemType Directory -Force "$env:CASE_DIR\group_A" | Out-Null
```

A 组只允许模型自行读取材料；不得使用本地人工核图卡、L2 切片、SQLite 筛库或法源门禁。

## 四、B 组：OpenLawyer 两阶段全链路

B 组使用 `openlawyer-mcp`，严格按工具顺序。**MCP 工具总数固定 10 个**，不得增加。

### B1. 初始化与 Stage 1

```text
调用 openlawyer_init_case：
case_dir = <CASE_DIR>
acknowledge_disclaimer = true
visual_privacy_mode = MODE_B_HYBRID
case_type = criminal

调用 openlawyer_ingest_volumes：
case_dir = <CASE_DIR>
source_dir = <STAGE1_SOURCE>
ingest_mode = initial
```

检查返回：

- `volumes` 中 `卷1（上）`、`卷1（下）` 绑定两个原始 PDF 文件名；
- `pending_vision_pages` 至少包含两张独立 PNG；
- `route` 为 `CHUNKED` 或按体量返回；
- `l2.chunk_count` 大于 0。

然后用 `openlawyer_read_l2_chunks` 分批阅读；用 `openlawyer_search_evidence` 补前文漏项；最后：

```text
调用 openlawyer_validate_and_reconcile_ledgers：
case_dir = <CASE_DIR>
l1_entries = <模型归纳的 L1 条目>
l0_markdown = <L0 全局总账>
write = true
```

```text
调用 openlawyer_deliver_package：
case_dir = <CASE_DIR>
excel_data = <代号版台账数据>
documents = [案件提纲 markdown]
outline_markdown = <案件提纲 markdown>
ingest_mode = initial
include_calc_sheet = true
```

Stage 1 必须得到：

```text
YYYYMMDD 案件提纲_V1.docx
YYYYMMDD 全案综合证据总台账_V1.xlsx
```

视觉图如需调用宿主视觉模型，必须先向用户展示 `pending_vision_pages` 并逐页确认，然后：

```text
调用 openlawyer_inspect_visual_pages：
case_dir = <CASE_DIR>
pages = <用户批准的页面>
user_confirmed_vision = true
action = inspect
```

模型看完后调用同一工具：

```text
action = save_findings
findings = <视觉观察 JSON>
user_confirmed_vision = true
```

模式 A 禁止调用该工具；只能使用本地人工肉眼核图卡片。

### B2. Stage 2：append、电子数据与 V2

```text
调用 openlawyer_ingest_volumes：
case_dir = <CASE_DIR>
source_dir = <STAGE2_SOURCE>
ingest_mode = append
electronic_keywords = ["转租", "日期", "个人", "备用金", "渠道费", "哈希", "26万", "48万"]
```

检查返回：

- `electronic.logical_vol` 为 `电1（罗某工作手机）`；
- `electronic.record_count` 为 618；
- `electronic.hit_count` 为 18；
- 旧 L2 的 `chunk_id` 没有被重排，新切片从旧最大号之后续编；
- `pending_vision_pages` 包含卷三第 29～31 页。

继续用 `openlawyer_read_l2_chunks` 与 `openlawyer_search_evidence` 阅读。

```text
调用 openlawyer_validate_and_reconcile_ledgers：
case_dir = <CASE_DIR>
l1_entries = <补充后的 L1>
l0_markdown = <L0 V2>
write = true
```

检查 `l1_split=true` 或返回的 `written` 中有 `L1_<类别号>-<分片号>_<范围标签>.md`，且 `guidance_mode` 为 `PRO` 或 `GUIDED`。

```text
调用 openlawyer_deliver_package：
case_dir = <CASE_DIR>
excel_data = <包含电1和卷三的代号版台账数据>
documents = [案件提纲 V2 markdown]
outline_markdown = <案件提纲 V2 markdown>
update_context = {
  "new_materials": ["补充侦查与反诉卷三", "电1（罗某工作手机）618条记录"],
  "l1_changes": ["新增电子数据分册，触发 L1 分片"],
  "new_facts": ["18条关键对话", "反诉48万元", "供应商欠款26万元"],
  "resolved_clues": ["手机检材归属已确认"],
  "corrections": ["【前版记载】海桥租赁合同真实→【新版更正】系伪造（卷3 P29-31）"],
  "strategy_adjustments": ["合同诈骗非法占有目的与民事违约并行论证"],
  "pleading_update_hints": ["起诉状/证据目录金额与事实需同步核对"]
}
ingest_mode = append
regenerate_pleadings = false
```

Stage 2 必须得到：

```text
YYYYMMDD 案件提纲_V2.docx
YYYYMMDD 全案综合证据总台账_V2.xlsx
```

且 V2 第一节必须包含“一、本次更新与前版提纲差异说明”。

最后：

```text
调用 openlawyer_verify_delivery：
case_dir = <CASE_DIR>
```

检查 `residual_codes=0`、`law_gate_ok=true`、`toc_reconcile_ok=true`、`page_bounds_ok=true`，并读取 `red_team_review`。

## 五、评分

把 B 组交付目录（或 A 组输出目录）传给：

```bash
python3 benchmarks/score_submission.py --group B --submission "$CASE_DIR/03_deliverables_restored"
python3 benchmarks/score_submission.py --group A --submission "$CASE_DIR/group_A"
```

Windows：

```powershell
py -3 benchmarks\score_submission.py --group B --submission "$env:CASE_DIR\03_deliverables_restored"
py -3 benchmarks\score_submission.py --group A --submission "$env:CASE_DIR\group_A"
```

成绩单固定在末尾输出：

```text
====== COPY_BENCHMARK_RESULT_START ======
{...compact JSON...}
====== COPY_BENCHMARK_RESULT_END ======
```

把这一整段复制回汇报即可。A/B 使用同一份 `ground_truth.json` 和同一套口令；差异只在 A 组裸喂、B 组走 MCP 全链路。

## 六、通过标准

- 构建：`TOTAL_CHARS` 在 90,000～115,000；`RASTER_PAGE_TEXT_CHARS=0`；28 个评分点。
- Stage 1：V1 提纲与台账存在；双拆分卷绑定；两张 PNG 进入待看清单。
- Stage 2：电1 独立编号；618/18 筛库；L1 分片；V2 提纲第一节五项齐全；V2 台账存在。
- 评分：`score_submission.py --self-test` 输出 `SELF_TEST_OK`；B 组应显著高于 A 组，具体分数以实际提交为准。
