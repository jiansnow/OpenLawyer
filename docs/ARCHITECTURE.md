# OpenLawyer 核心技术协议规范（v1.0.0）

本文档定义 OpenLawyer 覆盖**刑事、民商事、劳动人事、行政诉讼与非诉专项**的底层数据结构、案卷拆分归组、脱敏编码、L0/L1/L2 总分账与四级法源瀑布流协议。Excel 表头与文书固定框架详见配套规范 [`DOCUMENT_AND_EXCEL_SPEC.md`](./DOCUMENT_AND_EXCEL_SPEC.md)。

---

## 1. 单案标准工作区目录契约（Per-Case Workspace）

```text
<case_workspace>/
├── intake.json                    # 开工8问确认记录（含必签的隐私与视觉风险知情标志、视觉模式 A/B/C）
├── volume_map.json                # 案卷预检结果：逻辑卷号 卷1（上/中/下） ↔ 原始文件名、页数、前置偏移、目录基线
├── .case_secret.lawmap            # 本地 PBKDF2-HMAC-SHA256 加密映射库（严禁进入任何 LLM 上下文）
├── 00_raw_masked/                 # 脱敏后的纯文本输入件（按卷页标记组织）
├── 01_ledger_db/
│   ├── toc_baseline.json          # 从各卷《卷内文件目录》或文件清点提取的份数与全员花名册对账基准
│   ├── l0_master_ledger.md        # 【L0 全局总账】角色对照表、事实/程序双时间线、正反证据及弱点、反向探针补遗
│   ├── distillation_plan.json     # 按卷/材料单元的 L2 蒸馏任务与 units[] 清单
│   ├── distillation_manifest.json # 已完成蒸馏任务、页码、unit_ids 与落盘路径
│   ├── l1_evidence_ledgers/       # 【L1 分类分账索引】按案种证据形态分文件，严格保留原卷物理顺序
│   ├── l2_chunks.jsonl            # 【L2 原文切片库】100% 脱敏原文按卷页物理顺序切片
│   ├── l2_distilled/              # 【L2 全量蒸馏库】按卷/子任务落盘的中性事实底稿，带 [UNIT:U001] 头卡
│   ├── page_profile.json          # 零 Token 页面结构探针概况（可选；不替代 OCR/视觉）
│   ├── entity_graph.json          # 4 跳检索用脱敏实体图（零 Token 本地构图）
│   ├── open_clues.json            # 未闭合问题池，补卷时自动撞回
│   ├── verified_laws.json         # 【单案现行有效法源快照】记录法条全文、时效状态及 source_tier (T1~T4)
│   ├── calc_sheet.json            # Python 算账与期限脚本输出的确定性计算结果
│   └── toc_reconcile_report.json  # 卷内目录 1:1 三方防漏核对报告（份数差额、漏人名单、缺页断号）
├── 02_drafts_masked/              # 基于代号生成的中间文书与结构化表格 JSON
└── 03_deliverables_restored/      # 面向人类用户的最终交付件（100% 为 .xlsx 与 .docx，严禁直接交付裸 .md 导致无 Obsidian 用户无法打开！）
```

---

## 2. 案卷预检、拆分卷归组与卷内目录 1:1 对账协议（`volume_scanner.py`）

### 2.1 大体积拆分案卷智能归组规则
当同一逻辑卷宗因体积或扫描限制被拆分为多个 PDF / Word 文档时，依据以下四项特征归组：
1. 文件名分卷模式（如 `第一卷_1.pdf` / `第一卷_2.pdf`、`卷四_1-158.pdf` / `_159-316.pdf`、`part1/part2`）；
2. 首份文件含案卷封面及《卷内文件目录》，后续文件第 1 页无封面目录直接承接正文；
3. 前后文件首尾的卷内编码连续（如前卷末页 `086`、后卷首页 `087`）；
4. 跨文件同一份笔录/合同正文未完续接。
- **标准逻辑卷号命名**：
  - 未拆分：`卷1`、`卷2`……
  - 拆为 2 份：`卷1（上）`、`卷1（下）`
  - 拆为 3 份：`卷1（上）`、`卷1（中）`、`卷1（下）`
  - 拆为 ≥4 份：`卷1（一）`、`卷1（二）`、`卷1（三）`、`卷1（四）`……
- **强制文件名映射披露**：`volume_map.json` 必须精确记录 `{ "logical_vol": "卷1（上）", "original_filename": "诉讼证据卷一_001-120.pdf", "pdf_pages": 120, "front_offset": 4 }`，并在总纲与 Excel 台账中显性展示。

### 2.2 与《卷内文件目录》1:1 防漏三方对账
1. 提取各册《卷内文件目录》全部条目（序号、材料名称、涉案人员姓名、起止卷内页）存入 `toc_baseline.json`；
2. 蒸馏及建表完成后，执行 `reconcile_with_toc()`：
   - 核对 **目录应有条目数 == L1 分账录入数 == Excel 明细总行数**；
   - 提取目录、笔录表头、指控/起诉文书中的所有姓名（支持同人异写/绰号归并），与《人员/主体一表通》逐名比对，输出 `missing_persons` 与 `missing_entries`（必须清零方可标记完结，确系原卷有目无文的列入异常报告）。

---

## 3. 前置视觉隐私防线与特征保留脱敏协议（`masker.py`）

### 3.1 无条件前置免责与三档视觉模式
- 任何案件启动时，`intake.json` 必须校验 `privacy_disclaimer_acknowledged == true`（明确告知云端多模态视觉模型读取原始截图、辨认照片、印章签字时将直接看到真实敏感信息）。
- `visual_privacy_mode` 枚举：
  - `MODE_A_ZERO_CLOUD_IMAGE`（零原图上云 · 刑事及高敏默认）：仅允许本机离线 OCR + 文本脱敏，纯视觉核验点输出《本地人工肉眼核图卡片》由用户勾选填回；
  - `MODE_B_HYBRID`（混合均衡）：常规扫描件本机离线 OCR 脱敏，仅疑难视觉页在用户知情同意下按需读取；
  - `MODE_C_PRIVATE_DIRECT`（内网私有模型/公开文书直读）。

### 3.2 特征保留脱敏编码规则
- 代号格式：`【<类型字><6位32进制码>】`（字符表 `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`）。
- **身份证特征保留**：`【证7K3M2Q｜男,1988年05月生】`（还原正则 `【证([2-9A-HJ-NP-Z]{6})(?:｜[^】]*)?】` 兼容带与不带备注的无损还原）。
- **地址管辖特征保留**：保留 `省/自治区/直辖市 + 市 + 区/县` 三级行政区划，仅替换后续乡镇路名门牌号（如 `广东省深圳市罗湖区【址98D3WQ】`）。
- **永不脱敏保护（`NO_MASK`）**：所有精确金额、比例、利率、日期时间、法律术语严禁打码。

---

## 4. L0 / L1 / L2 三层总分账与反向探针协议（`ledger_engine.py`）

> **同源双投影**：`01_ledger_db/` 下的 `l2_distilled/*.md`、`l1_evidence_ledgers/L1_*.md`、`l0_master_ledger.md`、`l2_chunks.jsonl`、`electronic_records.sqlite` 是给 AI 读取的核心蒸馏库；`03_deliverables_restored/` 的 `.docx/.xlsx` 是同一事实的人类投影。前者保证零遗漏与低 Token 推理，后者允许律师手调与提交；`.md` 不得作为人类成品直接交付。

1. **体量路由阈值**：总字符 `<= 15,000` 且总页数 `<= 20` 走单次直通（`DIRECT`）；否则强制走微批次蒸馏（`CHUNKED`，每批 `<= 8,000` 字符）。
2. **L0 全局总账（`l0_master_ledger.md`）**：最顶层全局摘要与争点总纲，必须包含**两张完全独立的表格**——《案件事实时间线》与《诉讼/办案程序时间线》（严禁混排！），以及角色/代号对照、正反证据及弱点对撞；人类交付件为 `L0_全局总账.docx`。
3. **L1 分类分账索引**：中间层分类目录与坐标索引，按证据类别分册，但**分册内部严格按 `source_seq`（在案卷中的物理顺序）升序排列**；直引原话必须置于 `「……」` 内并一字不差，概括内容必须前置 `【转述】`，并指向 L2 的精确坐标。
4. **L2 原文切片库（`l2_chunks.jsonl`）**：最底层 100% 脱敏原文底座，切片 ID 从 `L2-00001` 起；每条记录含 `chunk_id`、`logical_vol`（如 `卷1（上）`）、`original_filename`、`pdf_page_range`（如 `"4-16"`）、`inner_page_range`（如 `"1-13"`）、`source_seq`（全局物理顺序号）、`evidence_type`、`text_masked`、`visual_flag`（`GREEN`/`YELLOW`/`RED`）。
5. **反向探针（`reverse_probe`）**：根据 L0 后文浮现的争议焦点关键词，全文回搜 `l2_chunks.jsonl`，自动召回前序批次未被引用的关联原文切片补入 L0/L1。

---

## 4.0 v1.0.0 处理边界

MCP 入口核验隐私模式，原始材料仅在本机提取和筛查。privacy.py 负责模式、身份保护和模型出图控制。distillation.py 及 page_review.py 独立完成任务规划、检查和逐项验收。review_index.py 关联页与复核结果，ledger_engine.py 管理持久化。批注、图像与红迹为候选。下文既有接口继续兼容，逐项验收与授权以 [当前操作规范](DISTILLATION.md) 为准。

MCP 在本地为每个来源登记目录、原件、全文件 SHA-256 和逻辑卷号。入卷暂存后更新逐页记录、目录、切片、图谱和任务。任务修订依据来源、范围、材料清单、切片及视觉编号计算。未变化的任务还需核验实际底稿和核图记录。变化影响记入 distillation_impact.json，供复核 L1、L0 及原交付件。具体协议见 [入卷与验收](DISTILLATION.md)。下列旧版约定中，重新入卷按当前计划只补交未通过复核的任务。

## 4.1 V0.7 按卷全量 L2 蒸馏与两阶段门禁（`ledger_engine.py`）

1. **规划**：`plan_volume_distillation(volume_map, pages, toc_baseline)` 逐卷生成 `distillation_plan.json`。单卷 `pdf_pages <= 50` 且 `chars <= 35,000` 为一个整卷任务 `DISTILL-<卷册>`；超限按连续、无重叠的 50 页窗口拆成 `DISTILL-<卷册>-1 [P1-50]` 等子任务。`units[]` 从卷内目录生成（`U001...`，含 `name/evidence_type/logical_vol/pdf_page_start/end/inner_page_start/end/char_count/chunk_ids/status`）；目录缺失时以整卷为一个材料单元。
2. **落盘**：`write_l2_distilled_md(case_dir, task_id, logical_vol, page_start, page_end, markdown_content, *, unit_ids=None)` 写入 `01_ledger_db/l2_distilled/L2_<卷册>_P<起>-<止>.md`。每份证据使用 80–120 字轻量头卡 `[UNIT:U001 | 卷页 | 类型 | 主体 | 时间 | 金额 | 一句话中性事实]`，后接详实原文蒸馏；`distillation_manifest.json` 记录任务、页码、unit_ids 和路径。
3. **硬门禁**：`assert_l2_complete(case_dir)` 校验每卷 100% 页码与 100% 材料单元。`openlawyer_validate_and_reconcile_ledgers` 的默认 `stage="l1_l0"` 在进入 L1/L0 前强制检查；存在未完成任务时返回 `L2_DISTILLATION_INCOMPLETE`。`stage="l2_distill"` 仅用于保存单任务并更新覆盖率；历史纯 L2 切片直传模式可显式 `skip_l2_barrier=true`。没有 `distillation_plan.json` 的历史用例自动跳过门禁。
   - v0.7.1 以计划材料区间和本批页码的交集为基准。逐张解析独立起行的 `[UNIT:U001 | 卷1 P1-2 | 合同]` 及其正文。跨批同号按片段核对，未编目页单列，编号不能重复或用参数代替。整批拒收保留上一版，`result` 描述本次尝试，`coverage` 描述已落盘的批次。报告核对的是页码范围和头卡结构，正文含义及视觉信息须另行复核。
   - 校验重新读取落盘文件。新计划带 `plan_id`，新清单带内容 SHA-256。旧版无这些字段时仍核对实际头卡与正文。已有计划损坏或清单与底稿不符时不放行。历史兼容跳过标明 `l2_audit.skipped`，不应宣称已核验。
4. **Map-Reduce**：`plan_l1_dispute_mapreduce(dispute_id, dispute_name, matched_l2_items)` 在命中正文 `<= 12,000` 字时返回 `DIRECT`；超过则切成每批 `<= 10,000` 字的 `map_batches`，中间结论限 `<= 4,000` 字，输出 `L1_<争点ID>-<序号>_<子范围>.md`，再由 `reduce_step` 归并。它只做输入侧分治，不改变 L1 的原卷物理顺序。

## 4.2 页面探针与行级坐标（`page_probe.py` / `privacy._mask_page`）

- `probe_page(profile...)` 输出 `page_profile`：`page_kind/route/chars/lines/avg_line_len/short_ratio/img_count/img_cov/red_pct/drawings/page_sha256/red_components`，按 `TEXT`、`TABLE_OR_FORM`、`TEXT_PLUS_OBJECTS`、`FULL_PAGE_IMAGE`、`VISUAL_DEFERRED` 分流；`pymupdf` 是可选依赖，缺失时返回 `available=false`，不崩溃。
- 纯文字页即使正文提到“照片/印章/签名”也判 `TEXT`；整页无文字且图片覆盖 ≥80% 才判 `FULL_PAGE_IMAGE`，避免关键词误报。
- 红色连通域只输出 `kind="red_mark_candidate"`、`verified_by=None` 及归一化 bbox/fill_ratio；不得写成“指纹”“伪造”或真伪结论。
- `_mask_page()` 保留 `ocr_boxes`/`line_boxes`：每行有 `line_id`、`bbox`、`text_masked`、`confidence`；只脱敏显示文本，绝不改行框坐标，也不存字符偏移（避免脱敏替换长度漂移）。

## 4.3 原位修补：OpenXML 局部修改（`patch_workbook` / `patch_docx`）

- `patch_workbook(source_xlsx, patches, out_xlsx)` 与 `patch_docx(source_docx, patches, out_docx)` 都以源文件为基底、只改目标 XML 节点，源文件 SHA-256 不变。
- Excel 支持 `set_cell`、`append_row`、`highlight_row/highlight_cell`、`delete_row`；保留 `styles.xml`、`<cols>` 列宽、批注、合并格、公式、自定义列与未触碰成员。
- Word 支持 `replace_text`、`insert_after`、`set_table_cell`、`delete_paragraph`；Run 级替换继承首个 Run 的 `w:rPr`，支持全角标点与黄色高亮，保留页边距、页眉页脚、批注、图片和未改段落。
- 输出只允许新版本 `YYYYMMDD 文书名_V(n+1).后缀`，由 `delivery_manifest.json` 登记；MCP `openlawyer_deliver_package(edit_mode="patch")` 只接受 `03_deliverables_restored/` 内源文件，CLI 为 `patch-excel` / `patch-docx`。

## 4.4 中性抽取与 Checklist 覆盖率审计（`checklist_audit.py`）

- 第一遍 L2 只做客观中性事实抽取：时间、人物、地点、行为、金额、扣押/鉴定、原话直引；不得提前写“有利/不利”“核心争点结论”或罪名定性。定性、争点对撞与矛盾标注全部后置到 L1/L0 与交付层。
- `checklist_audit.py` 内置 8 套高频刑事罪名/民商事劳动行政案由要件清单，核账阶段按 L1 摘要计算 `coverage_rate` 与 `uncovered_elements`；只用于覆盖率审计，不驱动抽取、不修改原卷目录。未命中内置清单时优雅跳过。

## 4.5 V0.6 版本化交付与增量联动（`delivery_naming.py` / `delivery_matrix.py`）

- 新交付件只允许 `YYYYMMDD 文书名_Vn.docx/.xlsx`；`DeliveryManifest` 记录版本、路径与 SHA-256，旧版与律师手改稿永不覆盖。
- 《案件提纲》每次入库必出；V2+ 第一节固定 `一、本次更新与前版提纲差异说明`，含新增材料/L1 变化、已解悬念、`【前版记载】→【新版更正】`、策略调整、既有诉讼文书联动提示。
- 《全案综合证据总台账》《本地人工肉眼核图卡片》《当事人两件套》按勾选与补材料同步出新版；正式诉讼文书与法院证据目录默认只提示，显式 `regenerate_pleadings=true` 才出新版。

## 5. 四级渐进降级法源瀑布流与出稿三重门禁（`law_validator.py`）

1. **四级瀑布流（`LawWaterfall`）**：
   - `T1_PRO_MCP`：专业法律 MCP（如华宇元典 `mcp__yuandian_law/case/company__*`；行政诉讼同步拉取“行为作出时版本”与“现行版本”）；
   - `T2_OFFICIAL_NPC`：国家法律法规数据库官方源（探测本地 MIT 开源国家库服务 `CHINA_LAW_API_URL` / `flk_*` MCP，或限定 `site:npc.gov.cn` / `site:court.gov.cn` 官方域名直检）；
   - `T3_LAWREFBOOK_FALLBACK`：标准库 `LawRefBookClient` 按需拉取 GitHub `LawRefBook/Laws` 同名法规中 `(YYYY-MM-DD)` 最新修正版并精准抽取条文（中文路径强制 `urllib.parse.quote` 编码）；
   - `T4_LOCAL_CACHE`：本地 `~/.cache/openlawyer/laws/` 离线缓存。
2. **检索隐私清洗**：一切外部法源查询词先经 `sanitize_law_query()` 剥离全部代号与真名。
3. **交付前三重硬门禁**：
   - **门禁 1（零代号残留）**：还原后全文扫描无任何未还原代号；
   - **门禁 2（法条有效性与反旧法）**：文书中全部法条引注必须命中本案 `verified_laws.json` 快照，硬拦截误引已废止旧法；
   - **门禁 3（目录对账与页码越界核查）**：`PDF页码` 不超出对应原始 PDF 总页数，且与 `toc_baseline.json` 对账通过。
