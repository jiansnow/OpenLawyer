---
name: openlawyer
description: 全案种本地脱敏、证据总账、法源门禁与文书交付。
version: 1.0.0
author: Hermes Agent
license: Apache-2.0
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [legal, 全案种, 脱敏, 证据台账, 法源, docx, xlsx]
    category: legal
---

# OpenLawyer · 数字律师 全案种办案引擎（开源通用版）

OpenLawyer 是一套**纯 Python 标准库**实现的本地办案引擎，覆盖刑事、民商事、劳动人事、行政诉讼与复议、非诉专项。当下大模型的推理智力早已达标，办案丢三落四、Token 消耗极高的根源在于无法稳定完整获取案件事实。本技能基于 **`L0–L2` 三层全量数据化蒸馏架构**（`L0 顶层全局总账` → `L1 中间层分类证据索引` → `L2 底层100%脱敏原文切片与SQLite电子数据底座`），在首次接收案件时一次性完成全量事实蒸馏并保留原卷物理结构，既方便使用者与 AI 极速溯源，又方便 AI 对争点逐一深度推理，并在法源门禁、版式锁死与**全文中文全角符号**标准下稳定交付详实《案件提纲》（黄色底纹标冲突）、双样式 Excel 总台账与各类诉讼文书。

本文件是开源发布版，不包含任何个人主机路径。代码入口在 `src/openlawyer/`，规范在 `docs/ARCHITECTURE.md` 与 `docs/DOCUMENT_AND_EXCEL_SPEC.md`。喜欢本项目欢迎前往 GitHub 点亮 **Star ⭐** 并提出宝贵意见建议！

## When to Use

- 需要把一个案件从零做成可回溯的本地证据总账：卷册、目录、脱敏、L0/L1/L2、Excel、文书。
- 需要先过隐私免责、三档视觉、拆分卷归组、目录 1:1 对账，再让模型读材料。
- 需要核法条、拦截旧法、生成精算、交付双样式 Excel 或标准 DOCX。
- 不要用于：纯口头法律咨询、纯排版美化、与案卷无关的写作；这些走对应案种或排版技能。

## 第 0 秒：免责声明与开工门禁

读取任何案卷、文件名、截图或 PDF 页之前，先原样展示以下四条，并取得明确确认：

```text
【重要隐私风险告知与免责声明】
1. 视觉模型直读原图风险：若本案包含微信原始截图、辨认笔录照片页、手写签名捺印、公章骑缝章或现场照片等需调用云端多模态视觉模型识别的材料，云端视觉模型将直接看到未经脱敏的原始图像（包含真实人脸、姓名、证件号、账号、印章全称及案卷原文）。
2. 本地文本脱敏客观局限：本地脱敏虽可替换绝大部分常规实体，但受限于生僻姓名、未提前报备的绰号/简称及扫描件 OCR 形近字误差，仍可能存在少量敏感信息未能 100% 拦截。
3. 高敏与刑事案卷建议：依法不公开审理案件、未成年人案件、商业秘密及涉密材料严禁将原图上传公有云；处理敏感刑事卷宗强烈建议选择「模式 A：零原图上云（本机离线 OCR + 本地人工核图卡片）」。
4. 非执业代理与命名合规声明：「OpenLawyer · 数字律师」仅为开源法律文档整理与证据总账 AI 辅助引擎的技术项目代号，并非律师事务所或持有律师执业证书的执业律师，绝不以律师名义对外承接业务或提供收费法律服务；本工具产出仅供执业律师快速校对案件事实或供当事人本人自助梳理参考，提交司法机关前请务必人工逐项复核。
```

硬门禁：`privacy_disclaimer_acknowledged` 必须为布尔 `true`，`visual_privacy_mode` 必须是 A/B/C 的枚举键。缺一项即停止，不得先读卷再补确认。

```bash
python3 -m openlawyer disclaimer --intake <case>/intake.json --ack
python3 -m openlawyer intake --intake <case>/intake.json --answers <answers.json>
```

## 开工 8 问

1. 使用者身份：执业律师/法务，还是当事人/家属本人？
2. 案件大类与阶段：刑事、民商事（含执行/商事仲裁）、劳动人事仲裁、行政诉讼与复议、非诉专项；当前在公安/检察院/一审/二审/执行哪个阶段？
3. 本方立场与具体代理对象：代表哪一方？同案多人时具体代理哪一位，主副线如何区分？
4. 核心目标与卷外底牌：刑事问认罪方向与会见隐情；民商事/劳动问诉请、保全、口头变更、现金还款、代持、质量异议；行政问原告诉求或被告内部程序疏漏。
5. 拆分卷归组确认：展示 `卷1（上/中/下） ↔ 原始文件名` 列表请用户确认；加密 PDF 只问密码，不写入 `volume_map.json`、日志或模型上下文。
6. 隐私与视觉安全档位：选 A/B/C，并录入核心人名、公司名、绰号、微信备注名。
7. 专业台账与文书交付勾选：是否生成《全案综合证据总台账.xlsx》？提示语固定为：**强烈推荐律师勾选，以便后期快速校对文书事实**。需要哪些诉讼文书？若法院要求要素式起诉状/答辩状，请用户提供受诉法院空白要素表 `.docx`，由系统原格式原位填格，绝不自行捏造。
8. 当事人辅助包：是否生成《证据补正与诉前准备实操指引》与《大白话案情解读与庭审应对手册》？

## 三档视觉模式

| 模式 | 键 | 允许 | 适用 |
|---|---|---|---|
| A 零原图上云 | `MODE_A_ZERO_CLOUD_IMAGE` | 仅本机离线 OCR + 文本脱敏；纯视觉点出《本地人工肉眼核图卡片》 | 刑事、高敏、默认推荐 |
| B 混合均衡 | `MODE_B_HYBRID` | 常规页本机 OCR；疑难页逐页知情同意后送视觉 | 普通民商事、扫描质量差 |
| C 私有/公开直读 | `MODE_C_PRIVATE_DIRECT` | 内网私有模型或已公开裁判文书 | 严禁用于公有云未公开案卷 |

每次上传原图前仍要逐页告知；不得用“已选模式 B”代替逐页同意。

## 工作区契约

```text
<case>/
├── intake.json
├── volume_map.json
├── .case_secret.lawmap          # PBKDF2-HMAC-SHA256，0600，绝不上传/不进日志/不进模型
├── 00_raw_masked/
├── 01_ledger_db/
│   ├── toc_baseline.json
│   ├── l0_master_ledger.md
│   ├── l1_evidence_ledgers/
│   ├── l2_chunks.jsonl
│   ├── l2_distilled/              # L2 按卷/子任务蒸馏底稿（带 [UNIT:U001] 头卡）
│   ├── distillation_plan.json / distillation_manifest.json
│   ├── page_profile.json
│   ├── verified_laws.json / verified_cases.json
│   ├── delivery_manifest.json
│   ├── electronic_records.sqlite
│   ├── open_clues.json / entity_graph.json
│   ├── visual_pending_pages.json / guidance_state.json
│   ├── calc_sheet.json
│   └── toc_reconcile_report.json
├── 02_drafts_masked/
└── 03_deliverables_restored/
```

安装与运行：

```bash
pip install -e .
python3 -m openlawyer --help
```

## 跨平台离线 OCR 路由

读取 PDF 页先走四层路由，严禁一上来就调用云视觉：

1. **第 0 层 原生文字层**：优先 `pymupdf`；macOS 无 `pymupdf` 时用内置 Swift PDFKit。有效字符 ≥30 且无 `辨认照片/印章/骑缝章/手写/涂改` 等强制核图标记，直接采用，跳过 OCR。
2. **第 1 层 macOS**：优先 `swiftpdf` 目录下的 `ocrboxes`；不存在则调用 `src/openlawyer/ocr_backends/mac_vision.swift`，Apple Vision 语言 `zh-Hans/zh-Hant/yue-Hans/en-US`，`swiftc -O` 编译缓存至用户缓存目录，返回逐页文本与归一化框。
3. **第 2 层 Windows/Linux/老 Mac**：`pymupdf` 渲染 200 DPI + `rapidocr_onnxruntime.RapidOCR()`（wheel 内置 PP-OCRv4 模型，运行时 0 次联网）；微信截图用 `reconstruct_chat_bubbles()` 按横坐标还原 `[对方]:` / `[我方]:` / `[系统时间]:`。
4. **第 3 层 Windows 零 pip**：`ocr_backends/win_ocr.ps1` 调 `Windows.Media.Ocr`，并提示运行 `scripts/install_ocr_cn.bat`。

```bash
python3 -m openlawyer ocr-doctor
python3 -m openlawyer extract-pages <case>/source \
  --volume-map <case>/volume_map.json --intake <case>/intake.json \
  --out <case>/00_raw_masked/pages.json --cards-docx <case>/本地人工肉眼核图卡片.docx
```

`MODE_A_ZERO_CLOUD_IMAGE` 下 RED 页（辨认照片/印章/骑缝章/手写涂改/低置信度）严禁上传云端，只生成本地《本地人工肉眼核图卡片.docx》。Windows/Linux 缺 RapidOCR 时，用 `scripts/install_ocr_cn.bat` 或 `.command` 以清华镜像安装。

## MCP 工具优先调用模式（宿主已挂载 openlawyer-mcp 时）

若宿主已挂载 `openlawyer-mcp`，优先直接调用以下 10 个 MCP 工具，不再拼装 shell 命令：

1. `openlawyer_init_case`：展示免责声明与开工 8 问；确认后写入 intake；
2. `openlawyer_ingest_volumes`：预扫、拆分卷、OCR、脱敏、L2；
3. `openlawyer_inspect_visual_pages`：用户逐页确认后返回原生 image 块，识别结果脱敏回写 L2；
4. `openlawyer_read_l2_chunks`：按 batch、chunk_ids 或 `unit_id`/`task_id` 读取，每批 ≤8000 字符，超限给 `next_cursor`；
5. `openlawyer_search_evidence`：12 组同义词 + BM25 + 2 跳反向探针 + 4 跳实体图 + 电子数据检索；
6. `openlawyer_validate_and_reconcile_ledgers`：`stage="l2_distill"` 落 L2 蒸馏；默认进入 L1/L0 前先过 `assert_l2_complete` 门禁；L1>10000字自动分片；`cause_of_action`/`charge` 可附 Checklist 覆盖率；
7. `openlawyer_calculate`：Decimal 精算（含诉讼费、保全费、执行费）；
8. `openlawyer_legal_research`：法条/类案双检并生成置顶来源声明；
9. `openlawyer_deliver_package`：版本化命名、五类联动、本地还原写 `.xlsx`/`.docx`；`edit_mode="patch"` 走原位修补，输出 `_V(n+1)`，绝不覆盖源文件；
10. `openlawyer_verify_delivery`：三重门禁 + 红军挑刺官复核包。

MCP 参数与返回值不得出现口令、真名清单或未脱敏正文；本机主密钥自动托管。宿主未挂载 MCP 时，无缝回退到 `openlawyer` CLI，流程和门禁不变。

V0.6/V0.7 新增硬约束：

- 所有新建交付件一律 `YYYYMMDD 文书名_Vn.后缀`，版本记录在 `01_ledger_db/delivery_manifest.json`；绝不覆盖旧版或律师手改稿；
- 《案件提纲》（`YYYYMMDD 案件提纲_Vn.docx`）每次入库与每次补材料**无条件必出**，且必须写得**详实透彻，让执业律师单看这一份提纲就能直接吃透全案**（严禁写成简报）：必须完整涵盖 **①案件概况与程序/强制措施时间轴、②全案事实脉络详述与资金履约闭环、③查封/扣押/冻结财物及电子数据提取逐件核查专章（逐件列出扣押物哪些提取了电子数据、哪些未提取，必须写清不能提取或未提取的原因是什么！）、④鉴定意见/审计报告/勘验专项审查（资质、检材链、漏算项与冲突点）、⑤言词供述演变与辨认核查、⑥核心冲突汇总与调取补证清单**；凡遇**证据冲突、前后矛盾、已扣押未提取及原因存疑、检材断链、鉴定差额**，一律用 `==……==`（或 `【冲突：……】`/`【未提取：……】`）在 Word 中渲染**原生黄色荧光底纹**！V2 起第一节必须是“一、本次更新与前版提纲差异说明”；正式诉讼文书/法院证据目录默认只提示，`regenerate_pleadings=true` 才出新版；
- L1 单本 >10,000 字自动分片为 `L1_<类别号>-<分片号>_<范围标签>.md`（每片 ≤8,000 字）；L0 ≤6,000 字永不拆；
- `.csv/.xlsx/.html/.json` 先全量脱敏入 `electronic_records.sqlite`，命中行才进 L2；`补1`、`对方证1`、`法调1`、`电1（机主）` 独立编号；
- 复杂图片/辨认/印章/手写先看 `pending_vision_pages`；调用 `openlawyer_inspect_visual_pages` 必须用户逐页确认；模式 A 只出人工核图卡；
- 法条与类案必须用 `openlawyer_legal_research` 登记并置顶来源声明；检索单次返回 ≤3,000 字。
### V0.7 交付联动（宿主、MCP、CLI 必须同一口径）

| 项 | 触发时点 | 必须动作 | 边界 |
|---|---|---|---|
| 命名与版本链 | 任何新建交付 | 统一 `YYYYMMDD 文书名_Vn.后缀`；写 `01_ledger_db/delivery_manifest.json`，记录版本、路径、SHA-256 | 旧版和律师手改稿只增不覆盖；同日同名自动递增 Vn |
| 五类交付矩阵 | 首次入库、每次补材料、勾选交付 | ①《案件提纲_Vn.docx》无条件必出；V2+ 第一节必须置顶“一、本次更新与前版提纲差异说明”，含新增材料/L1 分片变化、已解悬念、`【前版记载】→【新版更正】（依据卷页）`、策略调整、既有诉讼文书/法院证据目录联动提示，并读取旧版提纲的手改内容；②《全案综合证据总台账_Vn.xlsx》勾选即同步新版；③《本地人工肉眼核图卡片_Vn.docx》只列“本次新增待核页 + 前版未核完页”；④当事人两件套同步销项已补材料、刷新金额与问答并出新版；⑤正式诉讼文书/法院证据目录默认不自动重写，只在提纲第一节提示并等 `regenerate_pleadings=true` | 不得用旧版覆盖；V1 不强制差异节；缺口写“待补充”不编造 |
| 电子数据与补卷 | `.csv/.xlsx/.html/.json` 入库、`补1`、`对方证1`、`法调1`、`电1（机主）` | 先全量脱敏写 `01_ledger_db/electronic_records.sqlite`，仅命中行转 L2；`append` 复用 `.case_secret.lawmap`，仅保留未变化的 L2 编号，变更卷重建，更新 `open_clues.json`，实时重算体量；超限自动 `CHUNKED`；L1 单本 >10,000 字拆 `L1_<类别号>-<分片号>_<范围标签>.md`（每片 ≤8,000 字），L0 ≤6,000 字永不拆 | 原始电子数据不得整表进模型；密码/映射表不进日志、不进上下文 |
| 视觉二次确认 | ingest 发现 RED/独立图片、每次上传前 | 第一次 ingest 返回 `pending_vision_pages` 清单；第二次在调用 `openlawyer_inspect_visual_pages` 前把 page id、图片名、拟上传理由再次逐页让用户确认；传 `user_confirmed_vision=true` 才返回 MCP 原生 `type:"image"`；`action="save_findings"` 前再次确认识别结论，经 `Masker` 脱敏回写 L2；模式 A 只出《本地人工肉眼核图卡片》 | 一次总同意不算逐页同意；模式 A 原图上云即硬拒绝 |
| 法源/类案置顶 | 检索、成稿、交付 | `openlawyer_legal_research` 同时支持 `law` 与 `case`；法条必须命中 `verified_laws.json`，类案写入 `verified_cases.json`；来源声明置顶在会话最前、提纲最前、每份文书最前；单次返回 ≤3,000 字 | 不得凭记忆写旧法；行政诉讼区分行为时法/现行法；无来源不得写成确定结论 |
| 动态指导与红军复核 | init、每次 validate、交付后 | `openlawyer_init_case` / `openlawyer_validate_and_reconcile_ledgers` 返回 `guidance_mode`；直引命中率<100%、实质记录平均<40字、双时间线未过或漏人→`GUIDED`，连续两次全绿→`PRO`。交付后复制 `red_team_review`、交付目录、目录/法源/页码清单到**独立短上下文**，只按六条“红军挑刺官”清单复核，不带案卷全文；结论回写完工报告 | 不得把整库案卷或真名带进短上下文；红军复核不能替代律师终审 |

**刑事样式 A《3 讯问与询问笔录》16 列硬锁**：编号统一 `R001...`（辨认 `I001...`、书证/电子数据 `E001...`）；`综合推定第几次` 必须结合首页右上角编号、正文“与上次不一致/之前交代”追问、时间序三维判定，跳号或前次未移送写入《7 证据缺口》；`讯问/询问地点` 与 `办案人及记录人` 分列，办案人列严禁纯数字且必须提取全部办案人员（法定 ≥2 人；仅 1 人或同时间跨地分身自动标排非瑕疵）；严禁 `问数` 列；`核心供述要点` 必须以 `【核心争点结论：……｜首次/稳定/改口/翻供】` 开头；`validate_xlsx` 对列名与上述字段逐行硬校验，缺项即失败。


## v1.0.0 入卷、逐页核图及增量复核

先读 [逐项复核规范](../../docs/DISTILLATION.md)。安装 vision 扩展。核对 screening 的应检、成功和失败页数。逐个 visual_id 的 elements 分项提交 element_id、status、finding，有缺口时另填 reason、action。漏检另编 M 号和 bbox。不得把未识别写成不存在。禁止保存页图副本。每次实质办案用争点检索 search_evidence，按 review_alerts 提醒核原件，注明卷页、所见、未能确认之处及核查动作。recheck 重新授权，模式 A 仍限人工。

1. 首次以独立原卷目录运行 `openlawyer_ingest_volumes`。排除草稿、密钥和交付件。递归需显式开启。按文件名设前置页数，核对程序卷号与封面。补卷或替换用 `ingest_mode="append"`，同一来源按本次完整目录比对，另一来源只增加该批材料。先核实移除或改名，再传 `confirm_removed=true`。同批同名件分目录处理，电子表使用唯一文件名。查看 changes、review_volumes 和 reused_tasks。历史库没有完整来源清单时保留原库，在独立工作区重建，禁止删除旧数据库或手截切片。
2. 按 `distillation_plan.tasks` 和 `units` 取任务。读 `openlawyer_read_l2_chunks` 的 task_id 或 unit_id，按 next_cursor 续读至空，核实实际卷号和页码。交叉卷号、原件冲突、关键引语、反证、金额或签章疑点要定点回查。无目录的整卷单元须另做人工逐件清单，目录、原件、底稿三方核对。
3. RED 页和聊天截图进入 `visual_units`，漏检的照片、签章、手写、图表等用 `visual_pages` 传入 logical_vol 与 pdf_page 补列，再取新计划。逐图核对图号、位置、可见特征、对应文字和异常。模式 A 只许本地人工核图。B/C 仅在本人逐页确认后指定 pages 并传 user_confirmed_vision=true，逐页 save_findings，仍须提交核图记录。不得把授权扩展到其余页。
4. 每批调用 `openlawyer_validate_and_reconcile_ledgers`，传 stage=l2_distill、当前 plan_id、task_id、logical_vol、page_start、page_end、markdown_content 和 visual_reviews。每个 UNIT 独占一行头卡，如 `[UNIT:U001 | 卷1 P1-2 | 合同]`，下一行起写非空中性正文。跨批只写该材料与本任务的交集页码，未编目页逐项写。每个 visual_id 交一项，填写 kind、location、description、review、method（manual 或 confirmed_vision）。辨认类 kind 含“辨认”，另填 expected 及 candidates，逐人列 group、number、person_code、identity_check、source，均用非空字符串和代号。按当组原件人数复核，禁止占位。原件未载或看不清要逐项记明，不猜测。
5. 先查本次 ok、result.errors、missing_units 和 missing_pages，拒收后补全整批。再查 coverage.ok、pending_tasks、pending_visual_ids 及逐卷缺页。历史跳过 l2_audit.skipped 必须标未核验。复核受影响的 L1/L0、旧文书和待办，只给修改提示，不自动改交付件。结构覆盖、提取准确性和推理是否成立分别报告。
6. 刑事按人逐次对照言词变化、强制措施和提取保管链。辨认逐组查组织者、辨认人、时间地点、对象来源、辨认前接触、人数、编号顺序、外观可比性、指认原话、签名修改及笔录照片名册三处坐标。民商事核合同、交付、发票和资金，执行核财产及期限。行政分别核职权、程序、证据、送达。劳动按月核工时、报酬与支付。电子数据核账号归属、提取范围及未命中底表，关键词命中页不代表全表已读。

## V0.7 内核升级（开源镜像）

- **同源双投影**：`01_ledger_db/` 下的 `l2_distilled/L2_<卷册>_P<起>-<止>.md`、`l1_evidence_ledgers/L1_*.md`、`l0_master_ledger.md`、`l2_chunks.jsonl`、`electronic_records.sqlite` 是 AI 读取的核心蒸馏库；`03_deliverables_restored/` 的 `.docx/.xlsx` 是同一事实的人类投影。`.md` 不当人类成品，`.docx/.xlsx` 只增不覆盖。
- **原位修补**：`excel_exporter.patch_workbook()` / `docx_builder.patch_docx()` 只改目标 OpenXML 节点，保留列宽、批注、自定义列、页眉页脚、图片与未改段落；源文件 SHA-256 不变，输出 `_V(n+1)`。MCP 用 `openlawyer_deliver_package(edit_mode="patch")`，CLI 用 `patch-excel`/`patch-docx`。
- **按卷全量 L2 蒸馏**：`openlawyer_ingest_volumes` 生成 `distillation_plan.json` 与 `units[]`；单卷 ≤50 页且 ≤35,000 字为 `DISTILL-<卷册>`，超限连续无重叠拆 `DISTILL-<卷册>-1 [P1-50]` 等。`stage="l2_distill"` 落 `l2_distilled/*.md`（80–120 字 `[UNIT:U001 | ...]` 头卡）并更新 `distillation_manifest.json`；默认 `stage="l1_l0"` 必须先过 `assert_l2_complete()`，未完成报 `L2_DISTILLATION_INCOMPLETE`。历史纯 L2 用例显式 `skip_l2_barrier=true`。
- **v0.7.1 逐项核对**：按同一任务完整提交。每个编号独占一行头卡，如 `[UNIT:U001 | 卷1 P1-2 | 合同]`，下一行开始写正文。跨批用该材料与当前任务的交集页码。逐一处理未编目页。提交后先查顶层 `ok`，拒收时按 `result.errors`、`missing_units`、`missing_pages` 补全整批再交，旧版已保存的覆盖率不代表本次提交成功。历史模式 `l2_audit.skipped=true` 必须标为未核验。按新计划补交未通过复核的任务。结构核验通过后仍需复核内容和证据关系。
- **L1 争点 Map-Reduce**：命中 L2 正文 >12,000 字时 `plan_l1_dispute_mapreduce()` 返回 `MAP_REDUCE`，每批 ≤10,000 字、中间结论 ≤4,000 字、分片 `L1_<争点ID>-<序号>_<子范围>.md`；≤12,000 字为 `DIRECT`。
- **四路融合检索**：`openlawyer_search_evidence` 查询先过 `mask_query`（真名/别名归一化），BM25（法律词表＋2/3-gram）＋反向探针＋实体图 2–4 跳＋SQLite 电子数据始终合并；单次 ≤3,000 字。
- **可选的旧页面探针，默认逐页检查由 page_review.py 完成**：`page_probe.py` 零 Token 分流 `TEXT`/`TABLE_OR_FORM`/`TEXT_PLUS_OBJECTS`/`FULL_PAGE_IMAGE`/`VISUAL_DEFERRED`；`_mask_page()` 保留 `ocr_boxes` 的 `line_id + bbox`，不存字符偏移；红色印记只输出 `red_mark_candidate`、`verified_by=None`。
- **中性抽取与 Checklist**：第一遍 L2 只做客观事实抽取，不写有利/不利或罪名定性；核账阶段用 `checklist_audit.py` 的 8 套高频案由清单计算覆盖率，未命中优雅跳过，不反向驱动抽取、不改原卷目录。

## 标准流程

### 1. 预扫与卷册

```bash
PYTHONPATH=src python3 -m openlawyer scan-volumes <case>/source --out <case>/volume_map.json
```

核对每个 `logical_vol` 都绑定 `original_filename`；两份为 `卷1（上）/（下）`，三份为 `卷1（上/中/下）`，四份以上为 `卷1（一）/（二）…`。不凭文件名猜页码偏移；偏移按封面/目录实际页回填。

### 2. 目录 1:1 对账

```bash
PYTHONPATH=src python3 -m openlawyer reconcile-toc \
  --baseline <case>/01_ledger_db/toc_baseline.json \
  --l1 <case>/01_ledger_db/l1_entries.json \
  --persons <case>/source/persons.json \
  --excel-count <实际Excel明细行数> \
  --out <case>/01_ledger_db/toc_reconcile_report.json
```

必须做到 **目录条目数 == L1 分账数 == Excel 明细行数**；`missing_entries`、`extra_entries`、`missing_persons`、`anomalies` 清零才算过。页码缺口放 `page_gaps` 单列，由人裁定是否补扫。

### 3. 脱敏

```bash
python3 -m openlawyer mask \
  --vault <case>/.case_secret.lawmap --create \
  --input <case>/source/全案材料.txt \
  --output <case>/00_raw_masked/全案材料_masked.txt \
  --persons <case>/source/persons.json
```

口令用环境变量 `OPENLAWYER_VAULT_PASSPHRASE` 或隐藏输入，绝不写命令历史/日志。脱敏后中间件只读 `00_raw_masked/`；不得把原文直接塞进模型。

### 4. L2 原文切片

```bash
python3 -m openlawyer build-l2 \
  --pages <case>/00_raw_masked/pages_masked.json \
  --out <case>/01_ledger_db/l2_chunks.jsonl
```

总字符 ≤15,000 且页数 ≤20 可 `DIRECT`；否则 `CHUNKED`，每批 ≤8,000 字符。即使 DIRECT 也先落 L2，否则后文无法回溯。

### 5. L1 分类分账 → L0 全局总账

L1 按证据类别分册，但册内严格按 `source_seq`（原卷物理顺序）升序；直引必须整体放 `「……」` 且与 L2 原文一字不差；概括句必须前置 `【转述】`。

L0 必须有两张独立表：**《案件事实时间线》**与**《诉讼/办案程序时间线》**，严禁合并；正反证据对撞中，凡写“不利”必须紧跟“弱点在于……”。缺证据单列《证据缺口清单》。

### 6. 反向探针

```bash
python3 -m openlawyer probe \
  --l2 <case>/01_ledger_db/l2_chunks.jsonl \
  --keyword "共管账户" --keyword "抵债"
```

后文出现新争点时，用关键词回搜全文 L2，召回前序批次漏掉的切片；`new_hits` 必须逐条回原文核，不得直接照抄进文书。

## 四级法源：T1 优先华宇元典 MCP

按固定顺序，**T1 优先、逐级降级，任一成功即登记**：

1. **T1 专业 MCP（首选华宇元典）**：`mcp__yuandian_law__yuandian_search_legal_articles`、`yuandian_get_legal_article_detail`、`yuandian_search_laws_and_regulations`；案例用 `mcp__yuandian_case__yuandian_search_judicial_cases`、`yuandian_get_case_detail`；主体用 `mcp__yuandian_company__yuandian_search_companies`。调用前先 `tool_search` → `tool_describe` → `tool_call`。
2. **T2 国家官方源**：`CHINA_LAW_API_URL` 指向的国家库服务/`flk_*` MCP；**严禁直连已改版返回 HTML 的旧 `flk.npc.gov.cn/api/`，严禁 vercel.app**。
3. **T3 `LawRefBookClient`**：中文路径 `urllib.parse.quote`、按文件名 `(YYYY-MM-DD)` 选最新日期版、阿拉伯数字条号转中文条号；作为 T1/T2 失败兜底。
4. **T4 本地缓存**：`verified_laws.json`/`raw/` 离线快照。

法源硬门禁：查询词先 `sanitize_law_query()` 剥离代号、真名、证件号、手机号；成稿每个《法名》第X条必须命中本案 `verified_laws.json`；`repealed=true` 的旧法直接拦截；行政诉讼同时拉行为时版本与现行版本并显性标注；严禁内置静态死法条库，严禁凭记忆写条号、施行日、司法解释文号。

```bash
python3 -m openlawyer fetch-law --case-dir <case> --law 民法典 --article 670 --purpose 砍头息
python3 -m openlawyer register-laws --case-dir <case> --input <citations.json>
```

## 精算与双样式 Excel

涉及金额、利率、工资、期限，一律用 `calculators.py`（Decimal + datetime），禁止心算：

```bash
python3 -m openlawyer calc --kind civil_interest --input calc.json
```

`--kind` 常用：`civil_interest`、`lpr_interest`、`penalty`、`labor_base`、`severance`、`criminal_credit`、`appeal_deadline`、`defense_deadline`。

Excel 只允许两套硬编码 8 表：

- **样式 A：刑事专用**：`0 封面与卷册映射`、`1 各案卷索引目录`、`2 人员一表通`、`3 讯问与询问笔录`、`4 辨认笔录核查`、`5 书证物证鉴定与电子数据`、`6 辩点—法条—证据映射`、`7 证据缺口与补正调取清单`。
- **样式 B：民行劳非诉通用**：`0 封面与卷册映射`、`1 各案卷索引目录`、`2 主体与法律关系一表通`、`3 合同公文与权属书证`、`4 履约交付与资金票据`、`5 电子沟通与言词视听`、`6 争点—法条—证据对撞映射`、`7 证据补正清单与专项核算`；仅在有精算数据时增挂 `8 专项数额与法定期限精算明细表`。

交付前问用户：**是否生成《全案综合证据总台账.xlsx》？（强烈推荐律师勾选，以便后期快速校对文书事实）** 未勾选也要在交付清单里记录。

排版与排序硬规则：三行式表头，第 3 行固定列头、灰底加粗、自动换行，冻结 `ySplit="3"`；页码只保留 `PDF页码`、`卷内页码` 两列，单元格写 `4-16` 或 `23`，无卷内页填 `-`；除人员/主体汇总表与争点映射表外，所有明细行按 `(逻辑卷序, PDF起始页, 卷内起始页)` 物理排序；`0 封面与卷册映射` 与 `1 各案卷索引目录` 必须显性写原始文件名；生成后必须 `verify-delivery` 回读校验。

```bash
python3 -m openlawyer export-excel --case-type criminal \
  --data <case>/01_ledger_db/excel_data.json \
  --out "<case>/03_deliverables_restored/<YYYYMMDD 全案综合证据总台账_Vn.xlsx>"
python3 -m openlawyer verify-delivery \
  --xlsx "<case>/03_deliverables_restored/<YYYYMMDD 全案综合证据总台账_Vn.xlsx>" --style criminal
```

## 标准文书与法院要素表

默认使用用户提供的标准法律文书母版 `00 文书模板.docx`：标题居中、正文仿宋、首行缩进 2 字符、固定行距 29 磅、一级 `一、`、二级 `（一）`、三级 `1.` 自动编号、全文全角标点。

- 起诉状/答辩状落款：**具状人署当事人本人**（自然人签名、法人全称＋盖章），不署代理律师；
- 证据目录：`sanitize_evidence_for_court()` 过滤 `internal_only`、`adverse`、`weakness`、`内部备注`；对外清单不得出现内部弱点；
- 当事人辅助包：固定五节，不得增删/重排；《大白话》第三节必须用 `【对方可能说】…… → 【你可以这样答】……（翻看材料第X页）`，第四节 5–10 问，第五节有必带清单与调解底线。

法院要素表必须由用户提供空白 `.docx`，系统只做原格式原位填格：

```bash
python3 -m openlawyer build-docx --kind fill-template \
  --template <法院空白要素表.docx> \
  --fields <fields.json> \
  --out "<case>/03_deliverables_restored/<YYYYMMDD 起诉状（要素式）_Vn.docx>"
```

规则：解析表格标签单元格，保留原行高、列宽、字体、合并格；只在原 run 级写值；不新增/删除行；不自行设计要素表；填完回读每个标签，防止串格。

## 交付前三重门禁

1. **零代号残留**：还原后全文扫描 `【人/单/址/证/电/号/车/代】`，有残留即拒绝交付；
2. **法源门禁**：成稿所有法条命中 `verified_laws.json`，旧法/废止法拦截；
3. **目录与页码**：`toc_reconcile_report.json` 份数/漏人/异常清零；`PDF页码` 不超过原 PDF 总页数。

再跑：

```bash
python3 -m openlawyer verify-delivery --xlsx <xlsx> --docx <docx> --style <A/B>
```

交付只给 `.docx`/`.xlsx` 成品；`.md` 只做内部底稿，**人类交付目录（含 `sample_output/`）不得残留任何裸 `.md`**。需要把 L0 全局总账、证据补正诊断等 Markdown 交给人看时，先 `markdown_to_docx()` 转成标准母版 `.docx`，再放入交付目录。所有成品放案件目录，不把 `.lawmap`、密码、原始未脱敏材料放进同步盘或 Git。

## 常见返工点

- 把“拆分卷”当独立新卷，导致 `卷1（上）/（下）` 与原始文件名脱钩；先看 `volume_map.json` 的 `signals` 和 `confidence`。
- 目录已有条目但 L1 未录、或 L1 有人但人员表未收录；不要用“差不多”过账，`missing_*` 必须清零或写明人工裁定。
- 身份证脱敏把性别/出生年月一起涂掉；地址把省市区一起涂掉。保留适格特征，只换门牌细节。
- 金额、利率、日期被打码；这些是 `NO_MASK` 区，严禁脱敏。
- L1 直引没有 `「」`、转述没有 `【转述】`、按证据类型分册后没有按 `source_seq` 排序。
- L0 把事实时间线和程序时间线合并；或写了“不利”却不写“弱点在于……”。
- 法源直接写记忆中的条号，或引用已废止旧法；先 T1 元典，再 T2/T3/T4，最后过 `gate`。
- Excel 自己加列、拆页码列、按时间而不是按卷页排序；一律回到 `excel_exporter.py` 的硬编码定义。
- 法院要素表被重新排版；只允许原位填格，不允许重建表格。

## 完成标准

- `intake.json` 有免责确认与视觉模式；
- `volume_map.json` 每个逻辑卷绑定原始文件名；
- `toc_reconcile_report.json` 三方份数一致、漏人漏项为零（或有人工裁定记录）；
- `l2_chunks.jsonl` 可按 `chunk_id` 回溯，L1 直引命中原文；
- `verified_laws.json` 覆盖成稿全部法条，旧法已拦截；
- Excel 为规定 8 表、页码两列、物理排序；
- DOCX 符合母版；对外证据目录不含内部弱点；
- 零代号残留、`verify-delivery` 通过；
- 交付清单逐项打勾，成品路径明确。
