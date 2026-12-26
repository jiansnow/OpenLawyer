# OpenLawyer v1.0.0 入卷、逐项复核与回查

## 使用顺序

1. 安装 `python -m pip install -e ".[vision]"`。仅使用本地 PyMuPDF 检查像素。扫描件另配置可用的本机文字识别后端。先完成用户确认和隐私模式选择。初次对独立来源目录调用 `openlawyer_ingest_volumes`。
2. 比对 `screening.expected / checked / failed`。范围是可分页的 PDF 和独立图像。电子表、纯文本仍走原有路径。加密、不可读、页数不符、格式不支持须停下处理或记录失败。首轮逐页渲染。补卷复验指定来源，其他来源核整卷指纹并复用通过验证的记录。
3. 按 `distillation_plan.visual_units` 列出卷页与元素。原文、文字框、OCR 来源和候选记录在本机 `00_raw_masked/pages.json`。卷页定点调用 `openlawyer_read_l2_chunks` 后查 `page_checks`。每次最多返回 20 页，按单页精确读。卷册、物理页、元素编号共同定位，卷内页独立核偏移。
4. 每个候选均需说明所见。人工发现漏项用 M1、M2 等编号补录。自动筛查只产生候选，误报也要记录核对依据。任何重点材料、页边裁切、跨页印迹、照片组或有争议的页面都可通过 `visual_pages` 增列，重取计划。大图与表格可能合并多个对象，触发 overflow 时须检查全页并分项补录。
5. 模式 A 严禁向宿主发送图片。B/C 先展示待核页、用途、去向、可识别信息和范围，再逐页征得明确授权。调用 `openlawyer_inspect_visual_pages`，传 `pages` 和 `user_confirmed_vision=true`。默认 inspect 看整页，指定 element_id 仅看选区。局部授权不覆盖整页。看图后用户确认观察，再逐页 save_findings。不得以单个裁图宣称其他区域已核。复核方式 manual 或 confirmed_vision，检查失败只接受人工核对或修复后重入卷。
6. 按下文的任务格式交稿。核对 coverage.screening 的 accounted、remaining 和 unresolved。未检查和遗漏不能过关，部分提取或不可反映的内容保留原因与后续动作。完成人工记录和证明事实属实是两项判断。旧版无逐页检查记录的案件请保留原库，在独立目录重建，切勿手工补完成标记。

## 一页两项的提交示例

把下列对象放入 visual_reviews。编号以当前计划为准，实际可能还有多个 critical、image、ink 等项目。辨认类另按后文填候选名册。

```json
{
  "visual_id": "替换为计划中的页编号",
  "method": "manual",
  "kind": "落款",
  "location": "卷1 P8 右下",
  "description": "可见红色圆形图案与深色笔迹",
  "review": "已人工核对整页，姓名部分模糊",
  "elements": [
    {"element_id":"E1","status":"已提取","finding":"圆形印迹压住日期末位"},
    {"element_id":"E2","status":"部分提取","finding":"签字栏有深色笔迹","reason":"末笔被遮挡","action":"请核纸质原件及同期样本"},
    {"element_id":"M1","kind":"页边痕迹","bbox":[0.94,0.3,0.06,0.12],"status":"当前载体无法反映","finding":"右边缘被裁断","reason":"跨页印迹缺失","action":"调相邻页与装订原件"}
  ]
}
```

## 后续争议

每次实质办案以用户争点调用 `openlawyer_search_evidence`。主动展示 review_alerts 和 review_scope。按 next_review_cursor 续传 review_cursor。页面命中保留具体卷页和元素，文档级提醒 scope=document 表示相关范围内可能需要核纸质材料。核账时可传 issue。诊断缺口也读取报告中的提醒。词语未命中时仍应按语义回查，必要时改用签名、用印、骑缝、压痕或真实性等明确词语。旧库、卷页变动或审计异常先重新核实。对已完成的页面，重新逐页获准后用 action=recheck 回看登记区域，修订后重交整个任务。原件核对单独留痕。

## 开发和验收

- `distillation.py` 负责任务、单元、变动和验收规则，`page_review.py` 负责本机坐标、候选、逐项校验和争点触发，二者不导入隐私、MCP 或模型服务。`review_index.py` 从受验的来源页与清单构造索引，`ledger_engine.py` 兼容既有入口并校验落盘数据。外层 `privacy.py` 管理授权、映射调用、输出字段和核图权限，`masker.py` 保留加密映射与还原。电子表保护后再索引。禁止绕过隐私层、记录原图或让任意调用参数决定本机原件路径。
- 核心接口为 `screen_document(path, logical_vol, rows)`、`review_errors(page, elements)`、`reminders(pages, reviews, issue)`、`render_region(path, fingerprint, page, element_id)`。最后一个仅供受控本地调用，返回内存 PNG。reviews 以卷号和物理页二元组为键。
- 页字段为 logical_vol、pdf_page（1 起）、size、rotation、text_source、ocr_backend、ocr_status（not_run/ok/empty/failed）、ocr_confidence（不可得为 null）、scan_status（checked/failed）、needs_review、elements、limitations。原件 SHA-256 存入本机来源清单，不公开原件路径。bbox 以旋转后的可见页左上为原点，顺序 x、y、宽、高，均归一化至 0–1。候选与复核记录分开，原始候选标记尚未检查，当前结果以逐项复核为准。
- 视觉类型 red、ink、image、drawing、annotation、critical、unread、uncertain、overflow、uninspected、context 分别指色迹、残余笔画、图像、绘图、批注、重点页、未读清、低置信度、超限、筛查失败、其他上下文。不得据此认定签章存在或缺失。
- 六种状态为已提取、部分提取、已发现但无法识别、尚未检查、当前载体无法反映、经核查未发现。最后一项须限定核查范围。后两类载体与观察结论不得互换。每项填 finding，存在缺口另填 reason 和 action。尚未检查禁止验收。结果在 `01_ledger_db/distillation_manifest.json`，更新时旧复核保存在 review_history.jsonl。默认不另存页图。使用 OCR 时个别后端需要临时文件，用后清理。
- 分开验收纯文字、红迹、黑笔、混排与旋转、OCR 无结果、渲染异常、逐项漏核、人工补录、源文件变化、权限拦截、无图留存、争点触发和无关查询。只用虚构资料。运行 `python -m unittest discover -s tests` 与 `python benchmarks/score_submission.py --self-test`。跳过图像测试不能报告为验证通过。结构覆盖率与识别准确率分别说明。只使用产品版本。

## 任务、名册及登记细节

1. 首次以独立原卷目录运行 `openlawyer_ingest_volumes`。排除草稿、密钥和交付件。递归需显式开启。按文件名设前置页数，核对程序卷号与封面。补卷或替换用 `ingest_mode="append"`，同一来源按本次完整目录比对，另一来源只增加该批材料。先核实移除或改名，再传 `confirm_removed=true`。同批同名件分目录处理，电子表使用唯一文件名。查看 changes、review_volumes 和 reused_tasks。历史库没有完整来源清单时保留原库，在独立工作区重建，禁止删除旧数据库或手截切片。
2. 按 `distillation_plan.tasks` 和 `units` 取任务。读 `openlawyer_read_l2_chunks` 的 task_id 或 unit_id，按 next_cursor 续读至空，核实实际卷号和页码。交叉卷号、原件冲突、关键引语、反证、金额或签章疑点要定点回查。无目录的整卷单元须另做人工逐件清单，目录、原件、底稿三方核对。
3. RED 页和聊天截图进入 `visual_units`，漏检的照片、签章、手写、图表等用 `visual_pages` 传入 logical_vol 与 pdf_page 补列，再取新计划。逐图核对图号、位置、可见特征、对应文字和异常。模式 A 只许本地人工核图。B/C 仅在本人逐页确认后指定 pages 并传 user_confirmed_vision=true，逐页 save_findings，仍须提交核图记录。不得把授权扩展到其余页。
4. 每批调用 `openlawyer_validate_and_reconcile_ledgers`，传 stage=l2_distill、当前 plan_id、task_id、logical_vol、page_start、page_end、markdown_content 和 visual_reviews。每个 UNIT 独占一行头卡，如 `[UNIT:U001 | 卷1 P1-2 | 合同]`，下一行起写非空中性正文。跨批只写该材料与本任务的交集页码，未编目页逐项写。每个 visual_id 交一项，填写 kind、location、description、review、method（manual 或 confirmed_vision）。辨认类 kind 含“辨认”，另填 expected 及 candidates，逐人列 group、number、person_code、identity_check、source，均用非空字符串和代号。按当组原件人数复核，禁止占位。原件未载或看不清要逐项记明，不猜测。
5. 先查本次 ok、result.errors、missing_units 和 missing_pages，拒收后补全整批。再查 coverage.ok、pending_tasks、pending_visual_ids 及逐卷缺页。历史跳过 l2_audit.skipped 必须标未核验。复核受影响的 L1/L0、旧文书和待办，只给修改提示，不自动改交付件。结构覆盖、提取准确性和推理是否成立分别报告。
6. 刑事按人逐次对照言词变化、强制措施和提取保管链。辨认逐组查组织者、辨认人、时间地点、对象来源、辨认前接触、人数、编号顺序、外观可比性、指认原话、签名修改及笔录照片名册三处坐标。民商事核合同、交付、发票和资金，执行核财产及期限。行政分别核职权、程序、证据、送达。劳动按月核工时、报酬与支付。电子数据核账号归属、提取范围及未命中底表，关键词命中页不代表全表已读。

### 示例

以下均为虚构格式。使用当前计划实际返回的编号，并填齐该任务所有材料和核图记录。非辨认材料省略 expected 和 candidates。模式 A 的 manual 表示已经人工核过原件。

```json
{
  "stage":"l2_distill",
  "case_dir":"<本机案件工作区>",
  "plan_id":"<当前计划编号>",
  "task_id":"DISTILL-卷1",
  "logical_vol":"卷1",
  "page_start":1,
  "page_end":1,
  "markdown_content":"[UNIT:U001 | 卷1 P1 | 照片附件]\n附件见图一，按编号排列。",
  "visual_reviews":[{
    "visual_id":"<本页视觉编号>",
    "kind":"辨认照片",
    "location":"卷1 P1 图一",
    "description":"两幅示意图并列",
    "review":"编号与本页名册相符，背景有差异",
    "method":"manual",
    "expected":2,
    "candidates":[
      {"group":"A","number":"1","person_code":"甲","identity_check":"已核对","source":"卷1 P1 左"},
      {"group":"A","number":"2","person_code":"乙","identity_check":"已核对","source":"卷1 P1 右"}
    ]
  }]
}
```

### 维护和兼容

- v2 计划和清单保存在 01_ledger_db，核图记录随任务存入 distillation_manifest.json。只读取当前清单引用且验收通过的底稿，旧目录可能保留历史文件。distillation_impact.json 指示待核卷号。源文件的路径和摘要保存在本地 volume_map.json，案件工作区禁止纳入源码管理。
- 同批次再次导入会重新提取该来源并比对内容，未变卷可复用先前核验过的任务。非当前来源仍需可读。请串行入卷和交稿。入卷中断保留锁时先核对完整备份，切勿带着不一致的工作区继续交付。
- 支持 PDF、可读图片、TXT、MD 和电子数据表 CSV、XLSX、HTML、HTM、JSON。电子表保留本机脱敏底表，命中行组成逻辑页，无命中时保留筛选说明。目录不支持的格式先另行归类，不能静默跳过。程序卷号冲突时检查附卷后缀，核对与原卷的对应关系。
