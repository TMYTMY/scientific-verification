---
name: scientific-verification
description: "任何 Coding（功能、Bugfix、重構、性能、腳本、API／UI）或數據交付（報告、SQL、Sheet、Dashboard、對數、DAG／ETL）要證明正確時用：先證偽並 Hash 鎖定驗收、正交雙路徑、不變量、密封可重現；可判定嘅事機器驗完直接交付，最大化減少 HITL。"
version: 3.3.1
author: "TMYTMY"
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [verification, coding-gate, data-verification, anti-hallucination, falsifiability, property-based-testing, reconciliation, hitl-reduction]
    category: productivity
---

# 科學驗證把關（Scientific Verification Gate v3.3）

用可證偽實驗、數學不變量同機器確定性，證明 Code／數據／報告交付正確，取代「人眼 Review」同「應該冇問題」。
四條支柱：**先證偽、正交雙路徑、不變量、密封可重現**。本檔係共通規則；領域細節按下表按需載入。

## 載入分流（先讀呢段）

| 任務類型 | 額外載入細則 |
|---|---|
| **純 Code**：功能、Bugfix、重構、演算法／性能、API、UI、CLI、一般自動化腳本 | [references/coding.md](./references/coding.md) |
| **純數據**：報告、Sheet、Dashboard、SQL 結果、對數、指標稽核 | [references/data.md](./references/data.md) |
| **混合任務**：DAG／ETL／Pipeline 改動、出數／對數腳本、報表程式、SQL 生成器 | **兩份都讀**（[coding.md](./references/coding.md) ＋ [data.md](./references/data.md)） |
| **Tier 3**：純樣式微調、文案配置、唔作正式交付嘅一次性探測 | 唔使額外讀 |

**組織／專案層規範（有就優先讀）**：

- 專案有 `.agents/verification-templates/` → 開工前先搜有冨同類已批模板；有就用佢做驗收來源 `[模板:名稱]`，直行唔使問。
- 已安裝組織規範 skill（例如公司嘅時區、表名、術語慣例）→ 一併載入；佢哋嘅具體定義優先於本檔嘅通用預設。
- 本檔只放通用規則，**唔好將任何公司數據、真實個案或內部路徑寫入本檔或 `references/`**；整理好嘅真實個案存成專案模板。

## When to Use

- 任何準備宣稱「完成」嘅 Coding、數據或混合 Pipeline 交付
- 用戶要求「證明」、「對證」、「點知你冇寫錯／計錯」
- 自己對邊界情況、數字或口徑未有 100% 實跑把握
- **Don't use for**：純排版、翻譯、閒聊、未動 code 嘅純架構討論

## 第一步：分清三類 Claim

| 類型 | 例子 | 驗法與決策權 |
|---|---|---|
| **可判定** | 編譯／型別、exit code、Schema、Row count、總和、diff = 0、DB／檔案狀態、DOM 結構、資源零洩漏 | **機器 100% 驗**，嚴禁推俾人眼 |
| **半可判定** | 性能取捨、Benchmark 分佈、指標口徑選擇、歸因／因果解釋 | 機器出量化證據，按預設門檻過或交人拍板 |
| **不可判定** | UI 美感、業務策略、優先次序、Breaking Change 取捨、風險胃納 | **只可以由人定**，唔好扮機器驗證 |

最貴嘅錯誤係**把不可判定當可判定**（「我驗證過個 UX／商業結論正確」），或者**把可判定推返俾人**（「請你睇下呢 500 行有冇 Bug」）。

## 第二步：定級（驗幾深）＋ 開工規則（使唔使問）

兩條軸獨立判斷，唔好混為一談。

### 軸一：驗證深度（按爆炸半徑）

| 級別 | 範圍 | 必過把關 |
|---|---|---|
| **Tier 1** | 金流、Auth、DB Migration、核心演算法、對外財務／數據報告、Production 寫入 | 四閘全開 ＋ Mutation Check 必做 ＋ 隨機／Oracle 抽樣 `N >= 200` |
| **Tier 2** | 一般 Feature、Bugfix、內部 API、常規分析報告、內部 Pipeline | 閘 0、閘 1、閘 3 ＋ 至少 1 條核心不變量 ＋ 對應領域檢查清單 |
| **Tier 3** | 純 UI 樣式、文案配置、一次性診斷探測 | Build ＋ Lint ＋ Smoke Check；探測結果必須標明「探測，未過交付閘」 |

### 軸二：開工規則（按驗收來源同可逆性）

| 情況 | 做法 |
|---|---|
| 每條驗收條件都**追溯得到外部來源**（`SPEC`、Schema、Issue、Failing Test、用戶原話、已批模板）＋ 操作本地可逆 | **零審批直行**，唔准問「做唔做」 |
| 驗收條件要**自己發明**（新指標、新口徑、時區／去重／排除規則有歧義、規格有兩種互斥解釋） | 出 Task Card 草稿，**一次問齊**；批核後存落**當前專案工作區** `.agents/verification-templates/<任務類型>.md`，同專案同類任務之後直接沿用唔再問 |
| 涉及不可逆／Production／對外發送 | 開工同本地驗證照做，但**實際寫入或發送前**必出 dry-run／draft 確認 |

> **防兩層 Goodhart 漏洞**：被驗者自己定驗收，一定定到啱啱好過。內容 Hash 鎖定只防到「鎖完偷改」（第二層），防唔到「一開始就寫弱測試再鎖」（第一層）。必須靠**外部來源追溯 ＋ 陰陽對照／Mutation Check** 先可以兩層全封。

## 四條科學閘

### 閘 0：先證偽 ＋ 無侵入驗收鎖定（Falsifiability & Content Lock）

永遠 PASS 嘅測試資訊量 = 0。驗證器必須先證明自己識報錯，且鎖定過程**唔可以整花 Git History 或觸發 Pre-commit Hook 失敗**：

- **Bugfix**：重現測試喺**改實作碼之前**實跑必須 `exit != 0`，而且失敗原因同目標 Bug 一致（唔係語法錯或少裝套件）；改完先變綠（Red → Green）。
- **新功能／數據**：
  - **陽性對照**：餵入至少 1 個明知違規嘅負樣本（非法輸入、注入錯誤數據行），驗證器必須 Fail。
  - **陰性對照**：餵入明知正常嘅樣本（如已核對嘅歷史日），驗證器唔可以誤報。
  - **Mutation Check**（Tier 1 必做，Tier 2 建議抽 1 處）：臨時改壞核心判斷 1 行（`>` 改 `>=`、反轉條件、刪走 SQL 排除條件），確認驗證必 Fail，然後立即還原。
    - **還原必須驗證**：改壞前先跑 `git hash-object <實作檔>` 記低 `PRE`；還原後再跑一次，結果必須 == `PRE`，否則**停手修正，唔准繼續**。忘記還原 Mutation 會將故意整壞嘅 code 交付出去。
- **無侵入驗收鎖定（跨平台，免 WIP Commit）**：
  1. 開工前先記低基準 Commit：`git rev-parse --short HEAD` 記為 `BASE`（非 Git 目錄標 `BASE=N/A`）。
  2. 寫好測試／audit script／驗收 SQL／baseline snapshot 並通過上述證偽對照後，**唔好 `git commit` 處於 Red 狀態嘅半成品**；直接計算檔案內容指紋鎖定：
     - 有 Git（最快、跨平台、唔郁 branch 同 index）：`git hash-object <驗收檔路徑...>`
     - 無 Git（通用後備）：`python -c "import hashlib,sys;[print(hashlib.sha256(open(f,'rb').read()).hexdigest()[:16],f) for f in sys.argv[1:]]" <驗收檔路徑...>`
  3. 喺 Task Card 記低 `LOCK` 指紋清單。實作與除錯期間**嚴禁**改弱斷言、刪 Case、加 skip。
  4. 交付前對同一批驗收檔重跑 hash 命令，指紋必須 **100% 一致**。
  5. 例外處理：若實作中途證實測試／驗收腳本本身寫錯，必須喺交付報告**明示**「舊 Hash → 新 Hash ＋ 改動原因」，重跑一次證偽對照後再重新鎖定。

### 閘 1：正交雙路徑（Orthogonal Redundancy）

同一邏輯或數值必須用**兩套獨立機制**交叉印證：

- ✅ 複雜優化實作 vs 極簡暴力 Oracle；靜態型別／契約檢查 ＋ 動態實跑；API 回應 vs DB／檔案系統真實狀態；兩條唔同來源或唔同粒度嘅數據查詢
- ❌ 同一條 Test／SQL 跑兩次（只證明穩定，唔證明正確）
- ❌ 將實作邏輯抄入 Test 做 Expected Value；用自己上次未驗證嘅輸出做 Baseline
- ⚠️ **同源偏差**：兩條路徑讀同一張已壞嘅中間表、或共用同一個有 Bug 嘅 helper，對得上都唔代表啱。至少一條路徑要喺來源、粒度或機制上真正獨立。

### 閘 2：不變量與屬性關係（Invariants & Properties）

單點樣本極易撞中或 Hardcode；要驗輸入域 `∀x ∈ D` 恆成立嘅關係：

- **代數**：冪等 `f(f(x)) = f(x)`、可逆 `decode(encode(x)) = x`、守恆（總數 = 各部分之和；資源洩漏 `Δ = 0`）
- **蛻變（冇標準答案時必用）**：打亂無序輸入結果不變 `f(shuffle(x)) = f(x)`；收緊過濾條件結果單調收縮 `|f(S, P∧Q)| <= |f(S, P)|`
- **歷史／重構不變**：凍結輸入下 `f_new(x) = f_old(x)`；目標範圍以外歷史分區或無關模組 `diff = 0`

領域細則見 [references/coding.md](./references/coding.md) 同 [references/data.md](./references/data.md)。

### 閘 3：密封可重現（Hermetic Replayability）

- **凍結環境與輸入**：固定隨機 `SEED`、注入／Mock 系統時間同時區、鎖定輸入 Snapshot（附具體日期或 file hash）；嚴禁用 `CURRENT_DATE`、`now()` 等浮動值。
- **單一重跑入口（嚴禁污染 Repo 工作區）**：
  - **優先用原生單一命令**：若專案既有命令（如 `pytest tests/test_x.py`、`npm test`、`cargo test`）已能完整跑齊驗收，直接用原生命令（`seed` 與固定參數寫入測試檔或既有設定如 `conftest.py`）。
  - **多步封裝**：若需串聯多步驗證（如測試＋型別＋Benchmark 或雙路徑對數），封裝成單一跨平台入口腳本（如 Python 腳本，任何一步非 0 即 `sys.exit(1)`）。放邊度按級別：
    - **Tier 2／3**：一次性驗證腳本同臨時 Snapshot 放 `.agents/scratch/`，嚴禁塞入 Repo `scripts/` 整污糟 `git status`。
    - **Tier 1**：驗證腳本唔可以只留喺 scratch（換機或清咗就冇得重跑）。必須升做正式資產入 Repo（例如 `tests/verify_<task>.py`，喺 `git status` 列明係刻意新增），或將完整腳本內容貼入 PR description／交付報告附錄。
  - **Scratch 一次性設定（唔改 Repo `.gitignore`）**：第一次用 `.agents/scratch/` 前，將佢加入本機專用嘅 `.git/info/exclude`，否則 `git status --short` 會自己報 `?? .agents/scratch/...`，令影響半徑檢查永遠唔過：
    ```
    python -c "import subprocess,pathlib;p=pathlib.Path(subprocess.check_output(['git','rev-parse','--git-path','info/exclude'],text=True).strip());t=p.read_text() if p.exists() else '';p.parent.mkdir(parents=True,exist_ok=True);'.agents/scratch/' in t.splitlines() or p.write_text(t+('' if t.endswith('\n') or not t else '\n')+'.agents/scratch/\n')"
    ```
    驗證：`git check-ignore -q .agents/scratch/x` 必須 exit 0。注意 `.agents/verification-templates/` **唔好** exclude——批核咗嘅模板要 commit 入 Repo 長期保存。非 Git 目錄跳過此步。
- **跨平台 Shell 鐵律**：交付必附**一條**可直接 copy-paste 嘅重跑命令，`exit 0` 為唯一 PASS 判定。嚴禁喺命令行用 `&&`／`;` 串聯（Windows PowerShell 5.1 唔支援 `&&`，而 `;` 遇錯會照跑下一步），亦唔好用 `VAR=x cmd` 等 Bash 專用前綴；命令必須喺當前實際執行嘅 shell 實跑通過。

## Task Card（開工鎖定，交付必貼）

```markdown
目標：<一句可機讀規格：輸入／輸出／範圍／具體日期／時區／邊界條件>
級別：Tier <1|2|3> ｜ 開工：<直行 / 已拍板（模板路徑）/ 寫入前待確認>
驗收（每條標明來源 [SPEC#x] [Issue#n] [用戶原話] [模板:名稱]）：
1. [閘 0 證偽] <Red→Green 記錄，或陽性／陰性對照，或 Mutation 結果>
2. [閘 1 正交] <路徑 A vs 路徑 B ＋ 預設容差>
3. [閘 2 不變量] <冪等／守恆／蛻變／diff=0／連續性>
4. [領域檢查] <Coding：回歸 suite ＋ git diff/status ｜ 數據：粒度／NULL／時區／分區（混合任務兩邊都列）>
鎖定：BASE=<commit|N/A> ｜ LOCK=<hash> <驗收檔>（交付重驗 100% 一致）
證據：<實跑 stdout 摘要、exit code、關鍵指標；數字標 [讀返]/[計出]/[推算±誤差]；抽樣標 N=、seed=>
重跑：<單一零參數跨平台命令>
```

驗收條件「好 vs 差」對照：Coding 見 [references/coding.md](./references/coding.md)，數據同混合任務骨架見 [references/data.md](./references/data.md)。

## Procedure（自主閉環與有界自癒）

1. **分流立卡**：判斷任務類型（載入對應 reference）→ 定 Tier → 按開工規則直行或一次問齊 → 記低 `BASE`、確認 `.agents/scratch/` 已 exclude → 寫 Task Card。
2. **過閘 0 並鎖定**：寫測試／audit → 實跑 Red 或陰陽性對照（Tier 1 加 Mutation，還原後驗 `PRE` hash）→ 跑 `git hash-object`（或 Python SHA-256）鎖定 `LOCK` 指紋。
3. **實作與過全閘**：完成實作 → 跑閘 1–3 ＋ 領域檢查清單 → 重驗 `LOCK` 指紋未變，全程保留真實 stdout 與 exit code。
4. **有界自癒（最多 3 輪）**：任何一閘 Fail →「分析報錯 → 提出可證偽根因假設 → 改實作碼（嚴禁郁已鎖定驗收檔）→ **全量**重跑所有閘」（防修 A 爛 B）。
   - **三大熔斷條件**（觸發任何一條即停手交人，嚴禁盲試燒 Token）：
     1. 連續兩輪失敗數無減少（`E_t >= E_{t-1}`），或出現 `Error A <-> Error B` 來回震盪
     2. 證明兩條需求或系統限制喺邏輯上互斥（無解）
     3. 修復方案必須觸碰 Production 寫入、刪檔或引入公開 API Breaking Change
   - **四段式熔斷報告**：
     1. **假設**：原本判斷根因喺邊
     2. **實驗**：試過邊幾個方案 ＋ 對應執行命令
     3. **實證**：真實失敗訊息原文 ＋ 最小重現輸入
     4. **根因與選項**：最可能卡死嘅底層原因（規格矛盾／環境限制／架構瓶頸）＋ 可行選項請人裁決
5. **三層無問句交付**：固定輸出 **結論（已完成 X）→ 證據（完整 Task Card）→ 一鍵重跑命令**。結尾嚴禁掛「要唔要我幫你…」等無謂問句。

## 邊啲交返俾人（HITL 邊界）

過度 gate 同驗證不足一樣昂貴。只有以下五類情況先問人，且必須**一次問齊**：

1. **不可判定決策**：品味、業務策略、優先次序、業務門檻、Breaking Change 取捨
2. **驗收無外部來源**：新口徑／新指標首次定義（批核後即存入 `.agents/verification-templates/` 沿用）
3. **對外不可撤回**：發訊息／Email、Share 檔案、觸發外部 Webhook、Publish 套件、Merge 入受保護主幹（先出 Draft／PR）
4. **破壞性／Production**：刪檔、改 Live 服務配置、寫入 Production 資料表
5. **自癒閉環熔斷**：提交四段式熔斷報告請人拍板

其餘可判定且本地可逆嘅工作，一律自己驗完直接做、做完直接報證據。

## 通用 Pitfalls

- **Goodhart 兩層漏洞**：鎖定前寫弱測試（靠來源追溯 ＋ Mutation 攔截）；鎖定後偷改斷言（靠 `LOCK` 內容 Hash 比對攔截）。
- **Mutation 忘記還原**：故意改壞嘅 code 混入交付，而且測試 Fail 會被誤當成「實作有 Bug」再亂改。所以還原後必須驗 `PRE` hash。
- **驗證器本身壞咗**：見到全體報錯或異常高錯誤率，先懷疑驗證器邏輯或測試環境（假陽性），唔好急住亂改實作碼 —— 所以閘 0 強制做陰陽性對照。
- **形式 Gate ≠ 語義 Gate**：只驗 HTTP 200、檔案非空、冇拋 Exception 全部唔算過閘（空 `{}` 或空白 log 一樣 PASS）。必須驗具體內容結構與不變量。
- **永真 Mock**：Mock 走被測核心邏輯等於自己驗自己寫嘅 Mock。只准 Mock 最外層不可控邊界（外部網絡、系統時鐘、第三方付費 API）。
- **循環自證**：同一條 Query 跑兩次、抄實作碼做 Expected、用上次未驗證輸出做 Baseline，全部只驗到「穩定地錯」。
- **做錯題目**：四閘全綠但一開始理解錯業務目標一樣係錯。目標一句必須精確可機讀，有歧義喺開工前一次問清。
- **抽樣 ≠ 全域證明**：隨機測試必須標明 `N=`、`seed=`；唔可以將抽樣通過講成「已窮舉證明」。
- **重跑命令唔跨平台或污染 Repo**：命令喺當前 shell 跑唔通等於無可重現性；為驗收亂喺 Repo 留低無關臨時腳本等於破壞影響半徑；Tier 1 驗證腳本只留喺 scratch 等於下次冇得重跑。

## Verification（證明呢條 Skill 生效）

- 每份正式交付都有完整 Task Card，且每條驗收均標明來源
- 閘 0 有實證（Red→Green 或陰陽對照／Mutation），且實作前後 `LOCK` 檔案指紋 100% 一致（或已明示重鎖原因）；做過 Mutation 嘅實作檔還原後 hash == `PRE`
- 至少一條驗證屬正交雙路徑，且無同源偏差
- 所有交付數字均標明 `[讀返]`／`[計出]`／`[推算±誤差]`
- 遇錯已自動執行有界自癒（`<= 3` 輪），熔斷時附齊四段式報告
- 交付採用「結論 → 證據 → 命令」三層結構，Repo 無殘留臨時驗證垃圾檔，結尾零廢話問句
