# OpenLawyer · Digital Lawyer

[简体中文](./README.md) | English

**v1.0.0** screens pages locally, tracks individual observations and review gaps, and flags disputes requiring originals. Install with `python -m pip install -e ".[vision]"`. [Release notes](./RELEASE-v1.0.0.md) · [Usage and migration](./docs/DISTILLATION.md)

[![CI](https://github.com/jiansnow/OpenLawyer/actions/workflows/ci.yml/badge.svg)](https://github.com/jiansnow/OpenLawyer/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](./pyproject.toml)

> OpenLawyer · Digital Lawyer can serve as a co-counsel to practising lawyers or as a representative for ordinary litigants.
>
> **Compliance positioning statement:** "OpenLawyer · Digital Lawyer" is the project codename of an open-source local legal-document-organisation and evidence-ledger AI assistance engine. **It is not a law firm or a practising lawyer**, and it does not offer any paid legal representation or formal legal opinion.

> **A local-first de-identification and L0–L2 full-data-distillation legal case engine covering all case types (criminal · civil and commercial · administrative · non-litigation)**
> **Three-in-one: "zero-trust local MCP Server + Agent Skill + Python CLI".** Practising lawyers who do not use a command line can mount it in Cherry Studio / Claude Desktop / Cursor / Hermes: the first pass over a case file distils everything into data and produces a detailed Case Brief (conflicting facts highlighted in yellow) and a standard dual-style Excel evidence ledger. It also helps ordinary litigants make sense of messy material, spot gaps, and face a hearing with composure.
> ⭐ **If you like this project, please click the Star button in the top-right corner — thank you! Feedback and suggestions are very welcome.**

---

## Why this project? (Model intelligence is already sufficient — so why does your AI keep losing facts in your case?)

Today's frontier models already have the legal reasoning ability needed. Yet whether a practising lawyer faces a dozen volumes and a thousand pages of a criminal or administrative file, or a litigant holds hundreds of messy contracts, bank statements and WeChat screenshots, asking AI to handle the case directly still runs into three fatal problems: **facts go missing, token consumption is very high, and qualified legal documents cannot be produced reliably**.

**The root cause is not that the AI is not smart enough; it is that the AI cannot "obtain the facts of the case stably and completely" from the source material:**

- On every follow-up question or drafting task, an ordinary agent re-reads or spot-checks the raw PDFs and hundreds of chat records in fragments — burning a fortune in tokens and triggering the long-context **lost-in-the-middle effect**, missing a key change of testimony halfway through, a seized phone whose electronic data was never extracted, or a round-trip offset of funds.
- Worse, a bare agent's table headers drift randomly from run to run, the original volume order is scrambled, half-width punctuation and repealed statutes slip in, and checking an AI draft costs the lawyer more effort than rewriting it.

### The way out: "one full data distillation at intake" on the `L0–L2` three-layer architecture

This project (and its bundled `openlawyer` Skill / MCP) adopts a **`L0–L2` three-layer full data-distillation architecture**: **the first time it receives the case material, the AI distils all of it into structured data in one pass while preserving 100% of the original volume structure and page coordinates** — the original file is read once, and all subsequent issue analysis and drafting works from the local structured ledgers:

| Layer | Role and storage | Pain point it solves |
| :-- | :-- | :-- |
| **`L0` top layer · master ledger** | `l0_master_ledger.md` (kept under 6,000 Chinese characters, never split): two timelines for facts and procedure, core issues, and a head-to-head sandbox of supporting and opposing evidence | Keeps the AI at a god's-eye view of the whole case so it reasons over every issue and never misses the forest for the trees |
| **`L1` middle layer · categorised evidence index** | `l1_evidence_ledgers/`: separate books by evidence category, but **preserving the original volume's physical order** and volume/page coordinates inside each book (auto-split over 10,000 characters) | Lets the AI locate an evidence chain by issue in seconds, and lets the lawyer trace back in the original order |
| **`L2` bottom layer · full de-identified text and electronic-data base** | `l2_chunks.jsonl` (numbered from `L2-00001`) + `electronic_records.sqlite` filtering table: all original text chunks after feature-preserving local de-identification at intake | The original is read once; 600+ messages of mobile-phone noise are filtered before entering the ledger; drafting pulls the original text from L2 by L1 coordinates, eliminating repeated whole-file scans and token waste |

**Mutual benefit:** the lawyer can trace any fact back to the original volume in a second, and the AI can reason carefully over every disputed issue, delivering a complete set of standard full-width Chinese legal documents with **low token cost, zero omissions and high stability**.

---

## Core pipeline: privacy gate + L0–L2 three-layer full data distillation + dual-track locked delivery

```mermaid
flowchart TD
    S0["Step 0: mandatory privacy and non-practice compliance notice<br/>choose visual safety mode (A: no original images to cloud / B: hybrid / C: private direct read)"] --> S1
    S1["Step 1: file pre-check + split-volume grouping (vol.1 upper/middle/lower ↔ original filenames) + local offline OCR + SQLite pre-filter for electronic data"] --> S2
    S2["Step 2 (L2 base): local feature-preserving de-identification and full text chunks<br/>PBKDF2 local encryption (.lawmap) · ID keeps sex/birth date · address keeps province/city"] --> S3
    S3{"Step 3 (L1→L0 distillation): first full data distillation<br/>1:1 leak-proof reconciliation against the volume file catalogue"}
    S3 -- "small" --> S3A["Single pass: L0 master ledger + L1 classified ledgers + L2 text chunks"]
    S3 -- "large / supplement over limit" --> S3B["Micro-batch close reading of L2 → L1 classified ledgers (strict original order · auto-split over 10k chars)"]
    S3B --> S3C["Merge L0 master ledger (fact/procedure timelines) + 4-hop entity graph and reverse probes to fill gaps"]
    S3A & S3C --> S4["Step 4: four-tier legal-source / precedent verification pinned at the top + Python-accurate calculations (including fee caps)"]
    S4 --> S5["Step 5: pull original text from L2 by coordinates + dual-track delivery with full-width Chinese punctuation"]
    S5 --> O1["Lawyer overview & proofreading track<br/>1. detailed Case Brief .docx every time (seized-but-not-extracted checks / forensic review / conflicts in yellow highlight)<br/>2. hard-coded dual-style Master Evidence Ledger .xlsx (criminal 8 sheets × 16 columns / civil-administrative 8 sheets)"]
    S5 --> O2["Court filing track & client-assistance track<br/>1. master litigation documents in full-width Chinese / in-place fill of blank court element forms + court evidence catalogue<br/>2. Evidence Supplementation Guide + plain-language case handbook and hearing response manual"]
    O1 & O2 --> S6["Step 6: three-gate validation (zero leftover aliases · 1:1 catalogue completeness · statutes in force) + red-team adversarial review"]
```

### V0.7's dual projection from one source: AI reads the `.md` ledgers, people read the `.docx/.xlsx` deliverables

`01_ledger_db/` is not a temporary cache but the core asset of the whole engine: **the same facts are first projected into Markdown / JSONL / SQLite for low-token AI reasoning, then projected into Word / Excel that a lawyer can open, edit and file directly.** The original file is read once; all later searches, issue analysis, briefs, ledgers and pleadings start from this distilled database.

```text
<case>/01_ledger_db/
├── l2_distilled/
│   ├── L2_卷1_P1-50.md          # neutral fact notes per volume/subtask (with [UNIT:U001] header cards)
│   └── L2_卷2_P51-100.md
├── l2_chunks.jsonl               # 100% de-identified text chunks, from L2-00001, for precise trace-back
├── l1_evidence_ledgers/
│   ├── L1_01-01_seq1-80.md       # classified ledgers; a book over 10,000 chars auto-splits, each part ≤8,000
│   └── L1_02-01_seq81-160.md
├── l0_master_ledger.md           # ≤6,000-char global master ledger; separate fact and procedure timelines, never merged
├── electronic_records.sqlite     # electronic data de-identified into SQLite first; only matched rows rise to L2
├── distillation_plan.json        # per-volume/material-unit distillation tasks and units[]
├── distillation_manifest.json    # completed tasks, pages, unit_ids and output paths
├── page_profile.json             # zero-token page-structure probe (optional, for routing and vision budget)
└── delivery_manifest.json        # human deliverables: versions, paths and SHA-256
```

- **The L2 ledger is the engine, not a deliverable:** `l2_distilled/*.md` holds neutral fact notes written by the model after reading each volume/subtask; `l2_chunks.jsonl` is the traceable de-identified text base; `l1_evidence_ledgers/*.md` and `l0_master_ledger.md` are the classified indexes and the master ledger. Together they ensure the AI misses no fact and reasons at low token cost.
- **Dual projection from one source:** the same facts are also projected into `03_deliverables_restored/YYYYMMDD 文书名_Vn.docx/.xlsx`. `.docx/.xlsx` are the deliverables for people — a lawyer may adjust column widths, annotate, edit the text; `.md` is never handed to a person as a deliverable.
- **Versions only grow, never overwrite:** human deliverables are always `YYYYMMDD 文书名_Vn.ext`, with version and SHA-256 recorded in `delivery_manifest.json`; old versions and lawyer-edited files are never overwritten, and local changes go through in-place patching rather than rebuilding the whole file.

### V0.7 core upgrades (current)

Building on V0.6's L0–L2 ledgers, dual-style Excel and versioned delivery, V0.7 completes six cores: "read everything, patch precisely, retrieve back, hold the gates":

1. **In-place patching, not rebuilding:** `excel_exporter.patch_workbook()` and `docx_builder.patch_docx()` unzip the original OpenXML and change only the target cells/paragraphs, preserving the lawyer's column widths, comments, custom columns, headers/footers, images and untouched paragraphs. The source file's SHA-256 stays unchanged; only `_V(n+1)` is output. Exposed through MCP `openlawyer_deliver_package(edit_mode="patch")` and CLI `patch-excel` / `patch-docx`.
2. **Per-volume full L2 distillation with a two-stage hard gate:** `openlawyer_ingest_volumes` creates `distillation_plan.json` and `units[]`; a volume of ≤50 pages and ≤35,000 characters is one task, larger ones split into contiguous non-overlapping subtasks. `stage="l2_distill"` checks all required IDs, coordinates and bodies before writing to `l2_distilled`; `assert_l2_complete()` verifies 100% of page numbers and 100% of material units for each volume before L1/L0 is allowed. Otherwise it returns `L2_DISTILLATION_INCOMPLETE` (legacy pure-L2 cases may pass `skip_l2_barrier=true` explicitly).
3. **L1 issue Map-Reduce:** when one issue's L2 text exceeds 12,000 characters, `plan_l1_dispute_mapreduce()` splits it into Map sub-packages of ≤10,000 characters each (intermediate conclusion ≤4,000 characters), then merges them by `reduce_step`; ≤12,000 characters goes `DIRECT`, so the whole database is never stuffed into context.
4. **Four-way fused multi-hop retrieval:** queries first pass `mask_query` for real-name/alias normalisation and de-identification; `_tokenize` uses a legal vocabulary plus amounts/codes plus 2/3-grams; `search_evidence` always fuses BM25, reverse probes, entity-graph 2–4-hop paths and SQLite electronic data, deduplicated by chunk_id. Unified `entity_graph.json` and `open_clues.json`; a single return is ≤3,000 characters.
5. **Page probe and line-level coordinates:** `page_probe.py` routes `TEXT` / `TABLE_OR_FORM` / `TEXT_PLUS_OBJECTS` / `FULL_PAGE_IMAGE` / `VISUAL_DEFERRED` at zero token cost; `_mask_page()` keeps `line_id + bbox` of `ocr_boxes` (no character offsets); red connected components only emit `red_mark_candidate`, `verified_by=None`, and never conclude "fingerprint/forgery".
6. **Neutral extraction and checklist coverage audit:** the first L2 pass extracts only neutral times, people, acts, amounts, seizures/forensics and quotations; characterisations, issues and contradictions come later in L1/L0. The audit stage uses `checklist_audit.py`'s eight frequent cause-of-action element checklists to compute `coverage_rate` and `uncovered_elements`; it audits only, does not drive extraction and does not write to the original catalogue.

> V0.7 local acceptance: `PYTHONPATH=src python3 -m unittest discover -s tests -v` — **69 tests, 100% PASS**; MCP tool count is strictly **== 10**; the repository privacy scan finds no personal paths, real party names or keys.

### Six core highlights

1. **All case types & two mandatory core deliverables: a detailed Case Brief (conflicts in yellow highlight) + a hard-coded dual-style Master Evidence Ledger.xlsx**
   - Native coverage of **criminal, civil and commercial (including enforcement / arbitration), administrative litigation and non-litigation projects**;
   - **Every intake and supplementation unconditionally produces a detailed `Case Brief.docx`**, built so a practising lawyer can grasp the whole case at once: complete facts and fund flows, an **item-by-item check table of seized / detained / frozen property and electronic-data extraction (which seized items yielded data, which did not and why)**, a **dedicated forensic-opinion / audit-report review**, and the evolution of testimony. Wherever there is an **evidence conflict, a seized-but-not-extracted anomaly, a broken chain of custody or an amount discrepancy**, Word-native yellow highlight is applied so the breakthrough stands out on the first page you open. When a supplementation produces V2, a difference note against the previous version is placed at the top of section 1;
   - **A hard-coded dual-style `Master Evidence Ledger.xlsx`**: the headers and frozen panes are locked for **Criminal (8 sheets × 16 columns, transcript edition)** and **Civil/Administrative general (8 sheets)**; a built-in **`Index of volume catalogues`** sheet recognises large split volumes `卷1（上/中/下）` and binds them to the original file names; all rows are sorted strictly in the physical order of the volume; page numbers are compressed to `PDF page｜page in volume` (e.g. `4-16`), made for fast proofreading of facts when drafting.
2. **1:1 tri-party completeness check against the volume file catalogue + Reverse Probe**
   - Automatically compares the number of entries in each volume's catalogue, the full roster of people involved and the number of ledger rows; one missing person or page raises an immediate alert. When a new issue appears later, a full-text reverse probe automatically searches earlier batches for what was missed.
3. **An honest visual privacy line + cross-platform, no-VPN offline OCR + feature-preserving de-identification**
   - Before starting, it explicitly warns about the risk of letting a multimodal vision model read original images, and offers **"no original image to the cloud (local offline OCR + manual image-check cards)"** as the high-sensitivity mode;
   - Built-in offline OCR routing for all platforms: macOS calls native **Apple Vision** directly (bundled Swift bridge, zero download); Windows/Linux call **`RapidOCR (ONNXRuntime)`** (a 15 MB Baidu PP-OCRv4 model is bundled in the wheel; zero network download at run time; a one-click install script with the Tsinghua mirror and a Win10/11 native OCR fallback are included);
   - Text de-identification keeps sex, birth date and province/city jurisdiction, and **all human-facing deliverables are exported 100% as `.docx` and `.xlsx`** (no Obsidian or Markdown reader required — double-click in WPS/Office).
4. **Four-tier progressive-degradation legal-source waterfall + exact Python calculation**
   - Falls back in order: "professional legal MCP (e.g. Huayu Yuandian) → official national laws database → `LawRefBook/Laws` online latest → local cache", writing a `verified_laws.json` snapshot for verification; principal/interest offset, wage base, sentence credit and administrative deadlines are all computed exactly in Python.
5. **Standard legal document masters (full-width Chinese punctuation enforced) + in-place filling of court element forms**
   - Typeset strictly to the standard official / litigation master (three-level auto numbering, **automatic conversion of all body and table punctuation to full-width Chinese**, 29 pt fixed line spacing); when an element-based pleading is required, a blank `.docx` from the receiving court can be passed in and filled in place in its original layout.
6. **Mandatory supplementation notice when evidence is incomplete + two plain-language client tools**
   - Diagnoses gaps in the evidence chain and outputs a fixed-framework **Evidence Supplementation Guide** and a **plain-language hearing response handbook**.

---

## V0.6 base capabilities (retained in V0.7)

- **Naming rule:** every new deliverable is `YYYYMMDD 文书名_Vn.docx/.xlsx`, with version and SHA-256 recorded in `01_ledger_db/delivery_manifest.json`; old versions and lawyer-edited files are never overwritten;
- **Five-class linkage:** the Case Brief is unconditional, with a difference note at the top of section 1 for V2+; ledger / image-check cards / two client handbooks are updated in sync; pleadings and the court evidence catalogue are only prompted by default and produce a new version only when `regenerate_pleadings=true`;
- **Electronic data:** `.csv/.xlsx/.html/.json` are de-identified into `electronic_records.sqlite` first; only matched rows enter L2; `补1` (supplement 1), `对方证1` (opponent evidence 1), `法调1` (court-retrieved 1) and `电1（机主）` (electronic evidence 1, device owner) are numbered independently;
- **Direct vision:** standalone images are included in scanning; `openlawyer_inspect_visual_pages` requires page-by-page user confirmation and returns MCP-native `image` blocks; mode A only produces manual image-check cards;
- **Retrieval:** 12 synonym groups + BM25 + 2-hop reverse probe + 4-hop `entity_graph.json` + `open_clues.json`, ≤3,000 characters per return;
- **Legal sources / cases:** `openlawyer_legal_research` registers them uniformly, with the source statement pinned at the top;
- **Criminal 16-column hard validation:** style A "3 Interrogation and inquiry transcripts" locks 16 columns, codes `R001`/`I001`/`E001`, separate columns for `综合推定第几次` (inferred occurrence number), location and investigator, the forbidden `问数` (question count), and `核心供述要点` (core testimony points) must start with `【核心争点结论：……｜首次/稳定/改口/翻供】`, validated row by row by `validate_xlsx`;
- **Exact fees:** litigation fee, preservation fee (capped at RMB 5,000) and enforcement fee added;
- **Telemetry:** `AdaptiveGuidanceController` switches automatically between `PRO` and `GUIDED`; MCP tool count is strictly `== 10`.

## V0.6 six base capabilities in detail

### 1. Multi-hop recall control: not "keyword search" but reviewable relation trace-back

- When L2 chunks are written, `01_ledger_db/entity_graph.json` is built at the same time; nodes come from de-identified aliases, amounts, dates, volume/page numbers and other entities, built locally at **0 tokens**;
- `openlawyer_search_evidence` includes 12 groups of legal synonyms (loan/lending/debt, transfer/payment/statement, contract/agreement/clause, chat/WeChat/SMS, repayment/offset, interest/service fee/liquidated damages, guarantee/mortgage/pledge, breach/damages/termination, identity/subject, etc.);
- A query first runs a **2-hop reverse probe**, then a **4-hop `multi_hop_trace`** over the entity graph; unresolved questions go into `open_clues.json` and are matched again when material is added;
- A single retrieval returns a hard-capped **≤3,000 characters**, truncated by matched paragraph with a continuation cursor — so "one search" never stuffs the whole database back into context;
- Matched rows of electronic data join the same search surface, and can be traced by source code such as `电1（机主）`.

### 2. Behaviour-telemetry-driven adaptive guidance granularity

`AdaptiveGuidanceController` does not bind model names; it observes only reviewable behaviour:

| Indicator | Red light | Green light |
|---|---|---|
| Verbatim quotation hit rate of key statements | < 100% | 100% |
| Average characters per substantive record | < 40 | ≥ 40 |
| Case-fact timeline + procedure timeline | not passed on first try | both tables pass |
| People involved | anyone missing | no one missing |

- Any red → `GUIDED`: list the checklist first, give volume/page coordinates, quote key statements in full before drawing a conclusion;
- Two consecutive all-green → `PRO`: conclusions may be given directly, still with coordinates and legal sources;
- `openlawyer_init_case` and `openlawyer_validate_and_reconcile_ledgers` both return `guidance_mode`, stored in `01_ledger_db/guidance_state.json`;
- The mechanism turns "model self-discipline" into an "observable working rhythm", not a score for the model.

### 3. Electronic-data filtering and full-cycle incremental supplementation

- `.csv/.xlsx/.html/.json` are **100% de-identified** into the `01_ledger_db/electronic_records.sqlite` base table; only rows hitting case keywords become L2, so 600 chats of small talk never pollute the context;
- `补1`, `对方证1`, `法调1`, `电1（机主/检材名）` are numbered separately; append mode reuses `.case_secret.lawmap`; old L2 numbers are frozen and new chunks continue the sequence;
- Every supplementation updates `open_clues.json` and recomputes size in real time; over the limit it upgrades automatically to `CHUNKED`;
- An L1 book over **10,000 characters** auto-splits into `L1_<category>-<part>_<range label>.md` (each part ≤8,000 characters); L0 is hard-capped at **≤6,000 characters** and never split;
- Full-cycle version sync: the `Case Brief_Vn.docx` is regenerated unconditionally, with V2+ putting `一、本次更新与前版提纲差异说明` (differences from the previous brief) at the top of section 1; `Master Evidence Ledger_Vn.xlsx` syncs when ticked; image-check cards list only new items plus previously unchecked ones; the two client handbooks refresh their crossed-off items; formal pleadings / court evidence catalogue are prompted by default and rewritten only with explicit `regenerate_pleadings=true`.

### 4. MCP-native connection to the host vision model + zero-trust one-way gate

- Fixes missed scans of standalone `.jpg/.jpeg/.png/.webp/.bmp/.tif`; recognises seven classes of images that must be seen first (identification photos, seals over dates, noisy handwritten receipts, etc.) and runs `detect_ocr_chaos` as an initial OCR-chaos check;
- `openlawyer_inspect_visual_pages` first verifies page-by-page user confirmation (`user_confirmed_vision=true`), then returns MCP-native `type:"image"` multimodal blocks that **the host's own vision model reads directly**, no longer detouring through third-party OCR;
- Vision findings must go through `action="save_findings"` and are masked locally by `Masker` before writing back to L2; mode A permanently refuses to send original images to the cloud and only creates local manual check cards;
- Zero-trust one-way gate: MCP parameters never accept passphrases or real-name lists; files are de-identified, chunked and recorded locally; tool returns contain only aliases and counts; real names are restored only at local delivery and never enter the model context.

### 5. Pinned, transparent legal-source and case-source mechanism

- `openlawyer_legal_research` supports both `law` and `case`: statutes go through the four-tier waterfall and are written to `verified_laws.json`, precedents to `verified_cases.json`;
- Generates a `【法源与案例来源声明（置顶）】` (legal-source and case-source statement, pinned) inserted **at the top of the conversation, the Case Brief and every document**;
- Every `《法名》第X条` (Article X of Law Y) in the final text must hit the case snapshot; administrative litigation distinguishes the law at the time of the act from current law; no conclusion may be stated as certain without a source;
- A single return is ≤3,000 characters; source tier, version date and whether repealed are all explicit.

### 6. Versioned five-class delivery + a standalone short-context "red-team reviewer"

- All new deliverables: `YYYYMMDD 文书名_Vn.ext`, with version, path and SHA-256 in `delivery_manifest.json`; old versions and lawyer-edited files only grow, never overwrite;
- Five-class matrix: ① brief unconditional; ② ledger synced when ticked; ③ image-check cards list only new + unchecked; ④ two client handbooks refreshed for crossed-off items; ⑤ pleadings / evidence catalogue not rewritten by default, waiting for `regenerate_pleadings=true`;
- After delivery, `openlawyer_verify_delivery` returns `red_team_review`; copy that review package, the delivery directory listing, and the catalogue / legal-source / page-number reconciliation results into a **separate short context** — no whole database, no real names, no mapping table — and let the "red-team reviewer" attack item by item against six checklists;
- Red-team review does not replace the lawyer's final review; it is only there to expose the weakest points before delivery.

## Mac / Windows 100,000-character two-platform benchmark (Hermes + DeepSeek V4.1)

> Benchmark file: `benchmarks/` (100% fictional, re-skinned "Shenzhen cross-border cloud-warehouse supply-chain contract fraud and chained supply default case", **103,276 characters** in total: a 140-page split-volume PDF, 2 standalone WeChat screenshot PNGs, a 40-page second supplementary volume [pages 29–31 are **pure raster scans with no text layer**: identification photo layout, seal over date, handwritten noisy receipts] and **618 rows** of mobile-forensic export CSV).
> Comparison setup: **Group A** is a strong agent (with its own Python terminal) running bare without this engine; **Group B** uses the full OpenLawyer pipeline (local offline OCR + `.lawmap` encrypted de-identification + SQLite pre-filter for electronic data + L0/L1/L2 ledgers + hard-coded dual-style ledger and three-gate validation).

| Platform & offline OCR backend | Group | 28 core fact / visual / CSV recall | Excel ledger consistency & 16-column gate | Electronic-data noise reduction & Case Brief completeness | Privacy masking / legal-source snapshot / 1:1 catalogue reconciliation | V1→V2 incremental linkage |
|---|---|---|---|---|---|---|
| **macOS** (Apple Vision native offline OCR) | **A (bare baseline)** | **100.0%** (28/28) | ❌ **0% pass** (V1 invented 11 sheets → V2 became 14 sheets, 9 validation errors) | ❌ no SQLite filter: 600 irrelevant daily chats mixed into sheets, heavy noise | ❌ 0% masked (real names and 618 chats in plain text), no legal-source snapshot, no reconciliation report | text append only; sheet structure drifts |
| **macOS** (Apple Vision native offline OCR) | **B (OpenLawyer)** | **100.0%** (28/28) | ✅ **100% pass** (V1/V2 locked to the standard **8 sheets + criminal 16 columns**, 0 errors) | ✅ local SQLite filters 618 rows down to **18** case rows + mandatory detailed Case Brief | ✅ `.lawmap` encryption + **0 leftover aliases** + legal-source snapshot and catalogue reconciliation complete | ✅ V2 brief leads with five differences + versioned SHA-256 anti-overwrite |
| **Windows** (RapidOCR PP-OCRv4 offline engine) | **A (bare baseline)** | **98.5%** (27/28; missed the independent `电1` source code) | ❌ **0% pass** (V1 built 7 sheets → V2 became 11, headers completely different from the Mac bare run) | ❌ raw chat logs stuffed into sheets unfiltered; review and cross-examination very hard | ❌ 0% masked, no legal-source snapshot, no reconciliation report | headers rebuilt again; cannot reuse across platforms |
| **Windows** (RapidOCR PP-OCRv4 offline engine) | **B (OpenLawyer)** | **100.0%** (28/28) | ✅ **100% pass** (pixel-identical standard **8 sheets + 16 columns** as macOS Group B, 0 errors) | ✅ local SQLite filters 618 rows down to **18** case rows + mandatory 21,000-character detailed Case Brief | ✅ `.lawmap` encryption + **0 leftover aliases** + legal-source snapshot and catalogue reconciliation complete | ✅ V2 brief leads with five differences + versioned SHA-256 anti-overwrite |

**Core finding:** even a top coding-capable AI agent produces a **different number of sheets on every bare run (`11→14` vs `7→11`) and drifts header names, mixes 600 irrelevant chats into the ledger and leaves all privacy in plain text**. With **OpenLawyer**, both macOS and Windows keep **100% (28/28)** recall of complex facts and scanned pages while producing a **100% identical 8-sheet, 16-column lawyer-proofreading ledger, a detailed Case Brief with yellow-highlighted conflicts every time, zero-residue local encrypted de-identification and full auditable traceability**. Reproduction instructions: [`benchmarks/RUN_MAC_AND_WINDOWS_GUIDE.md`](./benchmarks/RUN_MAC_AND_WINDOWS_GUIDE.md).

## Roadmap (V0.8+ planned)

- **Senior-lawyer-style "favourable-fact reasoning + red/blue rebuttal" loop** (V0.8 core feature to be built): **master the favourable facts and answer in court like a senior lawyer.**
  - **Strictly post-hoc, never polluting the fact base:** triggered only after L2/L1 neutral full distillation is done, physically separated from the objective evidence ledger;
  - **Internal red/blue check → explicit three-part output:** the AI first reasons about facts and conclusions favourable to our side from the full file, then is forced to switch to the opponent's viewpoint for one rebuttal check and re-organise the facts using the whole file's evidence; the final version presents three parts clearly: ① **the validated favourable facts and core judgments for our side in full** (with evidence page anchors), ② **a separate paragraph of the opponent's likely rebuttals and attack points**, ③ **our courtroom response lines and strengthening strategy, item by item**;
  - **Three outputs in sync:** written to the AI-side `.md` ledger, a dedicated section of the Case Brief, and the hearing-type documents for the client/lawyer (hearing outline, cross-examination/questioning outline, hearing response plan, etc.), so lawyer and client can see the AI's thinking at a glance and face the hearing with composure.

## Support and contributions (Star ⭐ and feedback welcome)

If **OpenLawyer · Digital Lawyer**'s `L0–L2` three-layer full data distillation, its detailed Case Brief and standard master evidence ledger are useful to your practice, your own rights protection or legal-AI research, **please give the project a Star ⭐ on GitHub — thank you for your support!**

Legal practice varies endlessly. We very much welcome candid experience, criticism and suggestions from front-line lawyers, in-house counsel, litigants and developers — open an **Issue** or **Pull Request** at any time and help us make it more solid and more usable.

## Documentation

- [`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md): core data protocols, L0/L1/L2 specification, four-tier legal-source waterfall and de-identification specification
- [`docs/DOCUMENT_AND_EXCEL_SPEC.md`](./docs/DOCUMENT_AND_EXCEL_SPEC.md): the eight intake questions, exact column definitions of the criminal/civil dual-style Excel sheets, document templates and the fixed frameworks of the two plain-language client handbooks
- [`benchmarks/RUN_MAC_AND_WINDOWS_GUIDE.md`](./benchmarks/RUN_MAC_AND_WINDOWS_GUIDE.md): the 100,000-character two-stage fictional benchmark pack; standard prompts for Group A (bare) vs Group B (full pipeline) on Mac/Windows

---

## Important privacy and legal compliance disclaimer (Privacy, PRC Lawyers Law & UPL Compliance Disclaimer)

1. **Project naming and non-practice boundary (Article 13 of the PRC Lawyers Law and international UPL safeguards):**
   - **"OpenLawyer · Digital Lawyer"** is only the technical project codename of an open-source computer software and local evidence-ledger engineering framework. The project and its developers/contributors **do not establish a law firm under this name, do not hold or impersonate a practising lawyer's status to solicit business, and do not undertake any paid or unpaid litigation representation, criminal defence or formal legal consulting** (strictly complying with Article 13 of the Lawyers Law of the People's Republic of China and the Unauthorized Practice of Law rules of each jurisdiction).
   - The engine is positioned as a **"lost-in-the-middle prevention and ledger proofreading efficiency tool" for practising lawyers** and a **"self-help evidence-organisation and procedure-literacy assistant" for ordinary litigants**. Any ledger, brief or draft document it produces does not constitute formal legal advice and does not create a lawyer–client relationship.
2. **Vision model and local de-identification boundary:**
   - If case material contains original screenshots, identification photos, seals or signatures and the user actively enables a cloud multimodal vision model, **the cloud vision model will directly read the un-masked original images and the sensitive information in them**; local text de-identification also has objective limits for rare names, nicknames not entered in advance, and OCR similar-character errors on scans. For criminal investigation files, juvenile cases, trade secrets, non-public hearings or classified material, always choose **"Mode A: no original image to the cloud (pure local offline OCR + manual image-check cards)"** or a locally deployed private model.
3. **Human final-review obligation:**
   - Before submitting any material to a people's court, people's procuratorate, public security organ or arbitration institution, the user (practising lawyer or litigant) **must personally verify every fact, volume/page number, amount calculation and the current validity of every statute**, and bears sole legal responsibility for the final submission.


