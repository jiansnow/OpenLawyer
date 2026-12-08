# OpenLawyer MCP 接入指南（大白话版）

> 你不需要懂代码。只要把下面这段配置复制到客户端的 MCP 设置里，重启客户端，就能在对话框里直接说：
>
> **“先做 OpenLawyer 开工检查，再读这个案子的卷。”**

---

## 一、先准备什么

### 1. 安装 OpenLawyer

在项目根目录（有 `pyproject.toml` 的这一层）打开终端：

```bash
python3 -m pip install -e .
```

装完后，终端里应该能直接运行：

```bash
openlawyer-mcp --help
```

如果提示 `command not found`，说明 Python 的脚本目录不在 PATH，改用：

```bash
python3 -m openlawyer.mcp_server
```

效果一样。

### 2. 不需要准备密码

**不要**在 MCP 配置、聊天框或工具参数里写密码、身份证号、当事人真名。

首次启动时，OpenLawyer 会在本机自动生成：

```text
~/.openlawyer/.master_key
```

权限为 `0600`，只在本机；它不会上传，也不会出现在模型上下文里。

### 3. 本地必脱敏名单

在案件目录放一个文本文件：

```text
<案件目录>/本地必脱敏名单.txt
```

一行写一个姓名、绰号或公司名，例如：

```text
张三
小张
某某建筑有限公司
```

这个文件只在本机读取，不会作为 MCP 参数传给模型。你不需要在聊天里报真名。

---

## 二、四种客户端的接法

### A. Cherry Studio

1. 打开 Cherry Studio；
2. 找到「设置 → MCP 服务器」；
3. 新增一个服务器，把下面内容粘进去（或导入 `claude_desktop_and_cherry_studio.json`）；
4. 保存并重启。

```json
{
  "mcpServers": {
    "openlawyer": {
      "command": "openlawyer-mcp",
      "args": [],
      "env": {
        "OPENLAWYER_HOME": "~/.openlawyer"
      }
    }
  }
}
```

> 如果你还没有执行 `pip install -e .`，也可以临时用源码启动：
>
> ```json
> {
>   "mcpServers": {
>     "openlawyer": {
>       "command": "python3",
>       "args": ["-m", "openlawyer.mcp_server"],
>       "env": {
>         "PYTHONPATH": "<把这里换成 repo/src 的绝对路径>",
>         "OPENLAWYER_HOME": "~/.openlawyer"
>       }
>     }
>   }
> }
> ```

### B. Claude Desktop

1. 打开 Claude Desktop；
2. 设置 → Developer → Edit Config；
3. 在 `claude_desktop_config.json` 的 `mcpServers` 里加入：

```json
{
  "mcpServers": {
    "openlawyer": {
      "command": "openlawyer-mcp",
      "args": [],
      "env": {
        "OPENLAWYER_HOME": "~/.openlawyer"
      }
    }
  }
}
```

4. 完全退出 Claude Desktop（不是只关窗口），再重新打开；
5. 在对话框里输入 `/mcp`，应能看到 `openlawyer` 的 10 个工具。

### C. Cursor

1. 打开 Cursor → Settings → MCP；
2. 新增服务器，粘贴 `hermes_and_cursor_mcp.json` 中的内容；
3. 保存后重启 Cursor；
4. 在 Cursor 的 Agent 模式里说：“列出 openlawyer 的工具”。

### D. Hermes

Hermes 的 MCP 服务器通常写在 `~/.hermes/config.yaml` 的 `mcp_servers` 段。二选一：

**写法 1：命令行启动（推荐先验证）**

```yaml
mcp_servers:
  openlawyer:
    command: openlawyer-mcp
    args: []
    env:
      OPENLAWYER_HOME: ~/.openlawyer
```

**写法 2：源码启动**

```yaml
mcp_servers:
  openlawyer:
    command: python3
    args:
      - -m
      - openlawyer.mcp_server
    env:
      PYTHONPATH: <repo/src 的绝对路径>
      OPENLAWYER_HOME: ~/.openlawyer
```

改完配置后重启网关，或在当前会话执行 `/reload-mcp`。如果 Hermes 当前会话看不到新工具，开一个新会话即可。

> Hermes 的 MCP 工具名通常会显示成 `mcp__openlawyer__openlawyer_init_case` 这种形式；不同版本前缀可能不同，以客户端实际显示为准。

---

## 三、第一次使用：按这个顺序说

挂载成功后，不要一上来就说“把卷宗读一下”。按下面三步走：

### 第 1 步：开工检查

对 AI 说：

> **“先做 OpenLawyer 开工检查，案件目录是 `/path/to/case`。”**

AI 应该调用 `openlawyer_init_case`，把《重要隐私风险告知与免责声明》和开工 8 问原样给你看。

你确认后，再对它说：

> **“我确认免责声明，使用模式 A（零原图上云），案件类型刑事。请写入开工记录。”**

AI 才会调用 `openlawyer_init_case` 并传：

```json
{
  "case_dir": "/path/to/case",
  "acknowledge_disclaimer": true,
  "visual_privacy_mode": "MODE_A_ZERO_CLOUD_IMAGE",
  "case_type": "criminal"
}
```

### 第 2 步：读卷

把 PDF 放进：

```text
/path/to/case/source/
```

然后说：

> **“开始读卷，先做预扫、拆分卷归组、OCR、脱敏和 L2，暂时不要总结。”**

AI 会调用 `openlawyer_ingest_volumes`。

返回给你的应该只有：

- 脱敏后的卷册名，例如 `【人7K3M2Q】民间借贷案_卷一.pdf`；
- 页数；
- `DIRECT` / `CHUNKED`；
- L2 切片索引；
- RED 页数量。

**不会**返回真实姓名、身份证号、门牌号或未脱敏正文。

### 第 3 步：分批读和做账

对 AI 说：

> **“按 batch 0、1、2……逐批读 L2，每批不超过 8000 字；先不要一次把全部卷宗塞进上下文。”**

AI 会调用 `openlawyer_read_l2_chunks`；找前文漏项/电子数据时用 `openlawyer_search_evidence`（单次≤3000字）。

每读完一批，让它把 L1 条目交给 `openlawyer_validate_and_reconcile_ledgers`。  
L0 必须包含两张独立时间线：

- 《案件事实时间线》
- 《诉讼/办案程序时间线》

不要让它把两张表合并。

---

## 四、法源和计算

### 法源

如果宿主已经挂了元典 MCP，优先让宿主用元典查，再把条文通过 `openlawyer_legal_research`（`research_type="law"`）的 `text` 字段登记进来：

```json
{
  "case_dir": "/path/to/case",
  "research_type": "law",
  "law": "中华人民共和国民法典",
  "article": 667,
  "text": "……条文全文……",
  "source_tier": "T1_PRO_MCP",
  "purpose": "借款合同定义"
}
```

行政诉讼要同时传 `conduct_date`，登记行为时法与现行法两个版本。

### 计算

直接说：

> **“按砍头息和先息后本算本息，合同本金 100000，2024-01-01 到 2024-02-01，年利率 5%。”**

AI 会调用 `openlawyer_calculate`，结果落盘 `calc_sheet.json`，不靠模型心算。

---

## 五、交付

对 AI 说：

> **“把台账、起诉状、证据目录和大白话两件套交付到本地，交付后跑三重门禁。”**

AI 先调用 `openlawyer_deliver_package`，再调用 `openlawyer_verify_delivery`。交付件一律为 `YYYYMMDD 文书名_Vn.docx/.xlsx`；《案件提纲》无条件出，补材料后 V2 的第一节必须写清与前版差异。视觉页必须由你逐页确认后才可调用 `openlawyer_inspect_visual_pages`。

交付目录：

```text
<案件目录>/03_deliverables_restored/
```

里面只会有 `.xlsx` 和 `.docx`，不会给你裸 `.md`。  
工具返回给 AI 的 JSON 只有状态摘要，不会包含还原后的真名正文。

---

## 六、常见问题

### 1. 客户端显示 “MCP server failed to start”

先在本机终端手动跑：

```bash
openlawyer-mcp
```

如果它立刻退出但没有报错，这是正常的：stdio MCP 在等客户端发 JSON-RPC，不是给你看的命令行工具。

真正要验证，用：

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}' | openlawyer-mcp
```

应输出一行合法 JSON。

### 2. 工具列表里没有 10 个工具

- 确认客户端真的重载了 MCP；
- Hermes 要 `/reload-mcp` 或开新会话；
- Claude Desktop 要完全退出再打开；
- 检查配置里没有把 `command` 写成 `python` 但环境里没有 `python`（macOS 通常只有 `python3`）。

### 3. 读卷时报 “未找到 intake.json”

说明你还没有确认免责声明。先让 AI 调 `openlawyer_init_case` 展示声明，确认后传 `acknowledge_disclaimer=true`。

### 4. 读卷时报 “没有找到 PDF”

把 PDF 放到：

```text
<案件目录>/source/
```

或者调用 `openlawyer_ingest_volumes` 时显式传 `source_dir`。

### 5. 扫描件读不出来

本机需要至少一个 OCR 后端：

- macOS：系统自带 Vision，通常可用；
- Windows/Linux：安装 RapidOCR：

```bash
python3 -m pip install pymupdf rapidocr-onnxruntime -i https://pypi.tuna.tsinghua.edu.cn/simple
```

也可以用项目自带的安装脚本：

- Windows：`scripts/install_ocr_cn.bat`
- macOS/Linux：`bash scripts/install_ocr_cn.command`

### 6. 为什么返回的姓名是 `【人XXXXXX】`

这是脱敏代号。真实姓名只在本机映射库 `.case_secret.lawmap` 里，模型不应该看到。  
最终 `.docx` / `.xlsx` 会在本机还原真名，但工具返回给模型的 JSON 不会回传真名正文。

### 7. 能不能把 `.master_key` 拷到另一台电脑

不建议。它是本机主密钥；换机器后旧案件映射库可能打不开。  
正确做法是重新在新机器上生成密钥，并从原始案卷重新建库；或者只迁移已还原的最终 `.docx` / `.xlsx`。

---

## 七、安全红线（请务必遵守）

1. **不要把 `本地必脱敏名单.txt` 的内容粘贴到聊天框**；
2. **不要把 `.master_key`、`.case_secret.lawmap` 上传网盘或 Git**；
3. **模式 A 下不要调用任何云端视觉模型看原图**；
4. **不要把真实案卷放进公开仓库的 `examples/`**；
5. 交付前一定让 AI 跑 `openlawyer_verify_delivery`，看到三个门禁都通过再使用。
