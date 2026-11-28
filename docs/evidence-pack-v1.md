# Evidence Pack v1：标准、离线验包与包外锚

状态：v1（随 VeriResearch 0.2.6 发布，2026-11）。
实现：`scripts/evidence.py`；CLI：`vr evidence root|export|verify|anchor`。
本文件是格式契约。改动本节任何字段都要求升 `schema` 版本，旧验包器必须拒绝未知 schema。

## 1. 要解决的问题

一个 run 目录（`manifest.json` / `sources.jsonl` / `snapshots/` / `claims/` /
`outputs/`）已经包含证据，但它不是可交付物：

1. 它带本机绝对路径和 run 时间戳，无法原样外发；
2. 没有"整包指纹"，第三方无法判断拿到的目录/压缩包是否被改过；
3. 更关键的是**整包自洽重写**：把快照、`sources.jsonl`、`manifest.json` 三个
   地方一起改成互相一致，内部校验会全部通过（`sources_sha256` 对得上、
   `snapshot_hashes` 对得上、快照实际哈希也对得上）。只查"包内一致"的验包器
   无法发现这种攻击。

因此 v1 定义两件东西：

* **确定性证据包**：可交付子集的 zip + 逐文件哈希 + 规范化的 `pack_root`；
* **包外锚（external anchor）**：把 `pack_root`（以及 zip 全文件哈希
  `zip_sha256`）在导出当时记录到包外（git commit / 邮件 / 工单 / 判决书附件）。
  之后验证时要求"重算的根 == 当时记录的根"，整包自洽重写就会暴露。

包外锚回答的是：**我拿到的这份证据包，是否就是某个时间点被记录过的那一份。**
它不回答"证据内容本身是否真实"（见 §7 威胁模型）。

## 2. 包格式

### 2.1 包含哪些文件（可交付子集）

导出时按固定规则收集，存在的文件才收集：

| 路径 | 说明 |
|---|---|
| `manifest.json` | run 清单（必需；含 `snapshots_sha256`/`snapshot_hashes` 时参与锚定） |
| `sources.jsonl` | 来源账本（必需；每行一个来源 + 快照哈希） |
| `snapshots/**` | 运行时快照原文（`snapshots/` 下所有普通文件） |
| `claims/claims.jsonl` | 原始 claim 账本 |
| `claims/claims.verified.jsonl` | 核查后的 claim 账本（存在时 `pack_root` 优先用它） |
| `outputs/audit.md` | 审计报告（Markdown） |
| `outputs/audit.json` | 审计结果（必需；参与 `pack_root`） |
| `outputs/conflicts.json` | 口径冲突结果（可选；参与 `pack_root`） |
| `outputs/verification.json` | 逐条核查结果（可选） |
| `PACK.json` | 本包清单（格式见 2.2，由导出器生成） |

**不包含**：`report.md`（被审计的原始报告，属输入而非证据；其哈希已记录在
`outputs/audit.json.report_sha256`，但报告字节本身不在包内）、
`llm-verification/`、`self-check/`、`logs/`、`claims.audit.jsonl`、
`claims.llm-verified.jsonl` 等过程文件。理由：交付包只带"第三方为了独立复核
逐条结论所必需的最小集合"。

必需文件（`manifest.json`、`sources.jsonl`、至少一个 claims 账本、
`outputs/audit.json`）缺失时 `export` 直接报错（rc=2），不会导出一个注定验不过
的包。

### 2.2 `PACK.json`

```json
{
  "schema": "veriresearch.evidence-pack.v1",
  "files": [
    {"path": "claims/claims.jsonl", "sha256": "sha256:<hex>", "size": 815},
    {"path": "manifest.json", "sha256": "sha256:<hex>", "size": 1831}
  ],
  "pack_root": "sha256:<hex>",
  "created_by": "veriresearch 0.2.6"
}
```

规则：

* `files` 按 `path` 字典序排序；`path` 一律正斜杠、相对路径、不包含
  `..`/绝对路径/盘符；`PACK.json` 自身不列入 `files`。
* 整个 `PACK.json` **不含时间戳、不含绝对路径、不含 run_id**（run_id 不可信且
  无必要；包的身份由内容哈希决定）。键排序、UTF-8 编码、缩进固定。
* `pack_root` 是 2.3 定义的规范化根；`created_by` 仅用于诊断，不参与校验
  （校验器只要求字段是字符串）。

### 2.3 `pack_root`（规范化 JSON 的 sha256）

`pack_root = "sha256:" + sha256(canonical_json)`，其中 canonical JSON 是：

```json
{
  "schema": "veriresearch.pack-root.v1",
  "snapshots": {"s1": "sha256:<snapshot bytes>", "s2": null},
  "sources_sha256": "sha256:<manifest.json 里的 sources_sha256 值，缺失为 null>",
  "claims_sha256": "sha256:<claims.verified.jsonl 字节，缺失则 claims.jsonl，都没有为 null>",
  "audit_sha256": "sha256:<outputs/audit.json 字节，缺失为 null>",
  "conflicts_sha256": "sha256:<outputs/conflicts.json 字节，缺失为 null>"
}
```

* **键排序**（`sort_keys=True`）、紧凑分隔符（`(",", ":")`）、UTF-8；无时间戳、
  无绝对路径。同一 run 在任何机器上重算得到同一个根（只要字节不变）。
* `snapshots.{sid}` 是 `snapshots/<文件>` **实际字节**的 sha256（不是账本里抄来
  的字符串；账本值只用于一致性检查）。快照文件缺失或 `snapshot_path` 越界时为
  `null`。这正是"快照+账本+manifest 一起改"也会改变根的原因。
* `sources_sha256` 取自 `manifest.json` 的抓取时锚（缺失/null 表示这是未锚定的
  旧 run；此时账本字节由 `snapshots` 映射与 `claims/audit` 哈希间接约束）。
* 缺失文件写 `null`，不报错；**格式损坏**（非法 JSON）才报错（无法规范化）。

### 2.4 确定性 zip

* 条目按路径排序；文件 mtime 固定为 `1980-01-01 00:00:00`（DOS 纪元）；
  `create_system` 固定、权限位固定、`ZIP_DEFLATED` 压缩级别固定；不写目录条目。
* 同一 run、同一份内容状态导出两次，**zip 字节完全一致**，因此
  `zip_sha256` 可作为"整包交付字节"的锚（覆盖 `PACK.json` 与所有文件，
  包括 `pack_root` 未覆盖的 `outputs/audit.md`、`snapshots/` 下未登记的额外文件）。
* `export` 返回 `{"zip", "zip_sha256", "pack_root", "files", "bytes"}`；
  `bytes` 是包内有效载荷字节数（不含 zip 容器开销）。

## 3. 验证链

`verify` 对 zip 与 run 目录走同一条内部一致性链；zip 额外校验逐文件哈希与
包清单。

### 3.1 run 目录

| # | 检查 | 失败意味着什么（对应攻击） |
|---|---|---|
| 1 | `manifest.json`/`sources.jsonl` 存在、JSON 合法且账本非空 | 缺件、损坏、空账本，或攻击者把清单删了想让检查消失 |
| 2 | 至少一个 claims 账本存在，JSONL 合法，规范账本非空 | 账本被删/改坏/清空 |
| 3 | `outputs/audit.json` 存在且 JSON 合法 | 审计产物被删/改坏 |
| 4 | 每个来源：`snapshots/<path>` 实际 sha256 == `sources.jsonl.content_hash` | 快照被改（"证据变了但结论没变"）；错误里同时给出记录值与实际值及文件路径 |
| 5 | `snapshots/` 下没有未登记文件 | 删掉 `sources.jsonl` 一行，让包"变小"；或塞入来历不明的快照 |
| 6 | `sha256(sources.jsonl 字节)` == `manifest.sources_sha256` | 账本在抓取后被编辑（配合 #7 的双保险） |
| 7 | `manifest.snapshot_hashes[sid]` == `sources.jsonl.content_hash[sid]`，且 manifest 有的 sid 不得从账本消失 | 抓取后改账本；删来源行 |
| 8 | 重算 `pack_root`（无法规范化则记 `pack_root-uncomputable`） | 非法 JSON |
| 9 | 若给了 `--expect-root`：重算根 == 记录根 | **整包自洽重写 / 事后替换交付包**（见 §5） |

### 3.2 zip

在 3.1 全部检查之前/之外，再按 `PACK.json` 校验：

| # | 检查 | 失败意味着什么 |
|---|---|---|
| Z1 | zip 可读、条目数/解压总字节不超上限（10 万条 / 512 MiB）、JSON 嵌套过深被拒 | 畸形包、zip bomb、递归炸弹 |
| Z2 | 无重复条目、无目录条目、无越界路径 | 同名覆盖/路径穿越式伪造 |
| Z3 | `PACK.json` 存在、schema 为 `veriresearch.evidence-pack.v1`、`files` 结构合法且路径唯一 | 包清单缺失/伪造/降级 |
| Z4 | zip 条目集合 == `PACK.json.files` + `PACK.json` | 塞入额外文件（`pack-entry-unexpected`）、缺少文件（`pack-entry-missing`） |
| Z5 | 每个文件 sha256、size == `PACK.json.files` 记录 | 逐字节篡改任一交付文件 |
| Z6 | `PACK.json.pack_root` == 用包内内容重算的根 | 清单与内容不一致 |
| Z7 | 3.1 的 #1–#8 内部一致性链 | 包内自相矛盾 |
| Z8 | 若给了 `--expect-root` | 包外锚不一致 |

校验结果（JSON）：

```json
{
  "ok": true,
  "kind": "zip",
  "root": "sha256:...",
  "expected_root": "sha256:...",
  "checks": {"pack_json": true, "pack_file_hashes": true, "snapshots": {"s1": true}, "...": "..."},
  "errors": [],
  "anchor_ok": true,
  "zip_sha256": "sha256:..."
}
```

`checks` 里 `"not-recorded"` 表示旧 run 没有该字段（不判失败）；`"absent"` 表示
可选文件不存在。CLI 退出码：**0=通过，1=不一致，2=无法验证**
（目标不存在 / 不是 zip / 目录不像证据包 / zip 不可读）。

## 4. 包外锚协议

### 4.1 导出并记录

```bash
vr evidence export --run runs/20261124-223126-audit-bad-report --out /tmp/pack.zip
# 输出：
# {"zip": "...", "zip_sha256": "sha256:...", "pack_root": "sha256:...",
#  "files": 11, "bytes": 105790}
```

把**两行都记录到包外**（至少 `pack_root`；要覆盖全部交付字节就再加
`zip_sha256`）：

* git：`git commit -m "evidence: pack_root=sha256:... zip_sha256=sha256:..."`
  （或写进 tag message / `git notes`）；
* 工单/审计系统：把 `vr evidence anchor <zip>` 打印的一行贴进评论区；
* 邮件：把同一行抄进发给第三方/客户的邮件正文；
* 存档：把 `zip_sha256` 写进发布记录或纸质签收单。

`vr evidence anchor <zip|run>` 输出单行、无时间戳、无绝对路径、可直接粘贴：

```
VeriResearch evidence anchor: pack_root=sha256:<...> zip_sha256=sha256:<...> files=11
```

### 4.2 验证时对锚

```bash
vr evidence verify /tmp/received-pack.zip --expect-root sha256:<记录值>
# rc=0 -> 包与记录一致；rc=1 -> 不一致（看 errors）；rc=2 -> 无法验证
```

* `--expect-root` 接受 `sha256:<hex>`、裸 `<hex>`、大小写不敏感；内部统一成小写
  带前缀比较。
* 若只记录了 `zip_sha256`，先比对整包哈希（`sha256sum` / `Get-FileHash` /
  `certutil -hashfile`），再跑不带 `--expect-root` 的 `verify` 检查包内一致性；
  `verify` 结果里也返回 `zip_sha256` 方便比对。
* 只有 `pack_root` 没有 `zip_sha256` 时，`PACK.json` 之外的文件
  （`audit.md`、未登记的额外快照）不参与根：请优先同时记录 `zip_sha256`。

### 4.3 顺序很重要

锚必须在"导出后、外发前"记录，并且记录在攻击者不能一并改写的地方。
如果攻击者能在你记录之前（或记录的同时）整包替换，包外锚无法区分——它只能
证明"记录之后没变"，不能证明"记录时就是真的"（见 §7）。

## 5. 典型攻击与验证结果

| 攻击 | 结果 |
|---|---|
| 改 `snapshots/s1.md`（账本不动） | `verify` rc=1，报 `snapshot-hash-mismatch:s1`，给出记录/实际哈希与文件名；重算根也变化 |
| 改 `claims/claims.verified.jsonl` | 重算根变化；`--expect-root` rc=1（`anchor-mismatch`）；zip 场景另报 `pack-file-hash-mismatch` |
| 删 `sources.jsonl` 一行 | 报 `sources-sha256-mismatch`（有 manifest 锚）与 `snapshot-unreferenced`、`manifest-source-not-in-ledger`，rc=1 |
| 往 zip 塞额外文件 | `pack-entry-unexpected:<path>`，rc=1 |
| 从 zip 删文件 | `pack-entry-missing:<path>` + 内部 `snapshot-missing`，rc=1 |
| 改 zip 内某文件但保留旧 `PACK.json` | `pack-file-hash-mismatch:<path>` + `pack-root-mismatch`，rc=1 |
| 改 `PACK.json.pack_root` | `pack-root-mismatch`，rc=1 |
| **快照+账本+manifest 三处一起改成自洽** | 内部链 rc=0（这是关键：内部校验抓不到），但 `--expect-root` rc=1；`root` 已变 |

## 6. CLI 与审计使用示例

```bash
# 0) 计算根（不写文件）
vr evidence root --run runs/<run>
# sha256:dadf...

# 1) 导出
vr evidence export --run runs/<run> --out /tmp/pack.zip

# 2) 记录锚（粘贴到 git commit / 工单 / 邮件）
vr evidence anchor /tmp/pack.zip

# 3) 收包方离线验证
vr evidence verify /tmp/pack.zip --expect-root sha256:<记录值>
# 0=通过 1=不一致 2=无法验证

# 也可以直接验 run 目录（接收方拿到的是目录而非 zip 时）
vr evidence verify runs/<received-run> --expect-root sha256:<记录值>
```

CI 示例（把记录值放进仓库变量，构建时验证交付包未被替换）：

```yaml
- name: verify evidence pack against the externally recorded anchor
  run: |
    vr evidence verify dist/pack.zip --expect-root "${{ vars.EVIDENCE_PACK_ROOT }}"
```

PowerShell（无 `vr` 安装时直接跑源码）：

```powershell
python scripts/evidence.py verify dist/pack.zip --expect-root sha256:<记录值>
```

（验包器只用 Python 标准库，但需要 `scripts/evidence.py` 与 `scripts/util.py`
一起可用；接收方也可以自行按 §2.3 用任意 sha256 工具重算根后与记录值比对。）

## 7. 威胁模型

### 7.1 能证明什么

在"包外锚由可信方在导出后立即记录且之后未被改写"的前提下，`verify` 通过 +
`--expect-root` 通过证明：

1. 拿到的包**逐字节**等于当时导出的那个包（记录 `zip_sha256` 时；只记
   `pack_root` 时等于其规范化证据内容——快照实际哈希、账本/审计/冲突哈希）；
2. 包内证据链自洽：每一份快照的实际字节 == 账本记录哈希；账本文件 ==
   manifest 抓取时哈希；manifest 的快照锚 == 账本记录；
3. 包内没有未登记的额外快照、没有 `PACK.json` 之外的多余文件；
4. 自锚定之后，任何"改快照/改账本/改 manifest/加删文件"的行为都会被发现，
   包括三处一起改的自洽重写。

### 7.2 不能证明什么（v1 明确不做）

1. **锚记录之前的整包伪造**：如果攻击者在导出前就伪造了 run（假快照、假来源），
   或者在锚被记录之前替换了包，锚只能证明"记录之后没变"。锚的可信度取决于
   记录渠道（git 历史 / 工单 / 邮件）的可信度。
2. **宿主模型伪造判定**：`claims.verified.jsonl` / `outputs/audit.json` 里的
   `supported`/`V3` 是当时运行 VeriResearch 的进程（含宿主 LLM）写的。包能证明
   这些字节没变，不能证明写出结论的模型诚实或正确。V3 的语义复核仍是
   "产品级信任假设"，不是密码学证明。
3. **来源网站的真实性/抓取正确性**：快照哈希只能证明"交付的这份快照字节没变"，
   不能证明抓取时网站返回的就是它、也不能证明网站内容真实。要防"抓取时就被投毒"
   需要独立抓取/签名来源，v1 不做。
4. **报告正文完整性**：`report.md` 不在包内；`audit.json.report_sha256` 是
   run 内记录，第三方无法用它验证一份未随包交付的报告。需要报告本身时可另行
   交付并单独锚定。
5. **时间戳**：包内刻意不含任何导出时间/抓取时间之外的可变时间字段；`verify`
   不证明"证据产生于某时刻"，只证明"与包外记录一致"。时间由外部锚记录渠道给出。
6. **数字签名/身份**：v1 用哈希链而不是签名，没有密钥管理、没有签名者身份。
   能证明"与记录一致"，不能证明"是谁导出的"。
7. **拒绝服务之外的资源攻击**：zip 解压上限（10 万条目 / 512 MiB）防内存炸弹，
   但不做完整的恶意 ZIP 解析硬化。
8. **逐条 Merkle 证明**：v1 是整包根，不能在不交付整包的情况下证明单条 claim 的
   存在性（V2 候选）。

## 8. 兼容性与版本

* `schema` 字段是版本开关：
  * `veriresearch.pack-root.v1` — 根的规范化 JSON 结构；
  * `veriresearch.evidence-pack.v1` — `PACK.json` 结构。
  验包器遇到不认识的 schema 必须报错（rc=1），不得降级猜测。
* 旧 run（manifest 无 `sources_sha256` / `snapshot_hashes`）仍可导出与验证：
  `checks` 显示 `"not-recorded"`，包内链照常检查；此时锚的强度主要来自
  `snapshots` 实际哈希 + claims/audit 哈希。
* 字段变更（增删/改语义）必须升 v2；v1 验包器只接受 v1。
