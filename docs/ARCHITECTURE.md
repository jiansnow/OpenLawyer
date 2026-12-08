# OpenLawyer 核心技术协议规范（V0.3 层级顺直觉重构）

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
│   ├── l1_evidence_ledgers/       # 【L1 分类分账索引】按案种证据形态分文件，严格保留原卷物理顺序
│   ├── l2_chunks.jsonl            # 【L2 原文切片库】100% 脱敏原文按卷页物理顺序切片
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

1. **体量路由阈值**：总字符 `<= 15,000` 且总页数 `<= 20` 走单次直通（`DIRECT`）；否则强制走微批次蒸馏（`CHUNKED`，每批 `<= 8,000` 字符）。
2. **L0 全局总账（`l0_master_ledger.md`）**：最顶层全局摘要与争点总纲，必须包含**两张完全独立的表格**——《案件事实时间线》与《诉讼/办案程序时间线》（严禁混排！），以及角色/代号对照、正反证据及弱点对撞；人类交付件为 `L0_全局总账.docx`。
3. **L1 分类分账索引**：中间层分类目录与坐标索引，按证据类别分册，但**分册内部严格按 `source_seq`（在案卷中的物理顺序）升序排列**；直引原话必须置于 `「……」` 内并一字不差，概括内容必须前置 `【转述】`，并指向 L2 的精确坐标。
4. **L2 原文切片库（`l2_chunks.jsonl`）**：最底层 100% 脱敏原文底座，切片 ID 从 `L2-00001` 起；每条记录含 `chunk_id`、`logical_vol`（如 `卷1（上）`）、`original_filename`、`pdf_page_range`（如 `"4-16"`）、`inner_page_range`（如 `"1-13"`）、`source_seq`（全局物理顺序号）、`evidence_type`、`text_masked`、`visual_flag`（`GREEN`/`YELLOW`/`RED`）。
5. **反向探针（`reverse_probe`）**：根据 L0 后文浮现的争议焦点关键词，全文回搜 `l2_chunks.jsonl`，自动召回前序批次未被引用的关联原文切片补入 L0/L1。

---

## 4.1 V0.6 版本化交付与增量联动（`delivery_naming.py` / `delivery_matrix.py`）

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
