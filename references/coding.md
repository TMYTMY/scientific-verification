# Coding 驗證細則（references/coding.md）

適用：功能開發、Bugfix、重構、演算法／性能、API、UI、CLI、自動化腳本，以及混合任務（DAG／ETL／出數程式）嘅程式碼部分。
共通規則（三類 Claim、雙軸定級、四閘、Task Card、自癒熔斷、HITL）見 [SKILL.md](../SKILL.md)；本檔只講 Coding 具體做法。

## 五步檢查（按順序過，未過唔准宣稱完成）

### 1. 靜態閘（對應閘 1 嘅靜態路徑）

零容忍，0 error 先准過：

- **型別檢查**：`tsc --noEmit`、`pyright` / `mypy --strict`、`go vet`、`cargo check`
- **契約／Schema**：Zod、Pydantic、OpenAPI／JSON Schema validator
- **Lint ＋ Build**：專案既有 linter 與打包／編譯零錯誤

### 2. 可證偽與無侵入鎖定（閘 0）

- **Bugfix（Red → Green）**：重現測試先跑一次，保留 FAIL stdout，確認失敗原因同目標 Bug 描述一致（唔係 `ImportError`、路徑錯或語法 typo）；改完實作碼先變綠。
- **Mutation Check**：計費、權限、狀態機、核心演算法或關鍵邊界判斷，臨時改壞實作 1 行（例如 `>` 改 `>=`、反轉條件、提前 `return` 常數），測試必須即刻 Fail，確認後還原。Tier 1 必做，Tier 2 建議抽檢至少 1 處。
  - **還原驗證**：改壞前 `git hash-object <實作檔>` 記低 `PRE`，還原後再跑一次必須 == `PRE`（見 [SKILL.md](../SKILL.md) 閘 0）。
- **指紋鎖定**：寫好測試並確認證偽能力後，用 `git hash-object <測試檔...>`（或 Python SHA-256）記錄 `LOCK` 指紋（見 [SKILL.md](../SKILL.md) 閘 0），**唔好為鎖測試而製造失敗狀態嘅 WIP Git Commit**。

### 3. 不變量 ＋ 邊界矩陣（閘 2）

用 Property-Based Testing（`Hypothesis`、`fast-check`、`proptest`）或固定 `seed` 隨機生成樣本：Tier 2 `>= 100` 組，Tier 1 `>= 200` 組。

| 性質 | 適用場景 |
|---|---|
| **冪等** `f(f(x)) = f(x)` | Retry、Upsert、State Reducer、DB Migration、Formatter |
| **可逆** `decode(encode(x)) = x` | Parser、Serializer、Schema 轉換、加解密、壓縮 |
| **守恆** | 排序前後元素多重集不變；總金額 = 明細之和；分頁合併無漏無重 |
| **資源** `Δ = 0` | 執行前後 Memory、File Descriptor、DB Connection、Thread／Async Task 零洩漏 |
| **排列不變** | 無序輸入打亂次序後，聚合或去重結果完全一致 |
| **重構等價** | 凍結輸入集下 `f_new(x) = f_old(x)`，`diff = 0` |

**邊界矩陣**（按輸入型別揀適用項，逐項都要有 Case）：
`null/None`、`0`、負數、極值（整數上限、超長字串）、空字串／空陣列／空 dict、Unicode／Emoji／特殊字元、時區／跨日／閏年／DST、重複輸入、亂序到達、併發競爭。

### 4. 獨立驗證（閘 1 嘅動態路徑）

- **暴力 Oracle 對照**：複雜演算法或性能優化版，寫一個 5–10 行、肉眼一眼睇得出必定正確嘅極簡慢版本做 Oracle，餵入大量隨機輸入比對新舊輸出 100% 一致。
- **跨層真實狀態實證**：API／寫入／副作用任務唔准只 assert `200 OK` 或 Mock 回傳值——必須直接查真實測試 DB、檔案系統、Git 狀態或 Headless Browser DOM，確認副作用真實落地。

### 5. 回歸 ＋ 影響半徑（連未追蹤新檔一齊查）

- **既有回歸**：跑相關既有測試套件，確認冇整爛原有功能（寫明實際 `passed` 數量）。
- **影響半徑雙檢**（`git diff` 預設睇唔到未 `git add` 嘅新檔，所以兩條都要跑）：
  1. `git diff --stat <BASE>`（`BASE` = 開工前 `HEAD`）：確認已追蹤檔案嘅改動範圍只涵蓋當前任務。
  2. `git status --short`：確認工作區**冇殘留任何無關未追蹤檔案**（如臨時驗證 script、`.bak`、測試 dump）。一次性多步驗證腳本必須放喺 `.agents/scratch/`（已加入 `.git/info/exclude`，見 [SKILL.md](../SKILL.md) 閘 3），唔准留喺 Repo `scripts/`；Tier 1 驗證腳本屬刻意新增嘅正式資產，要喺報告列明。
- **零殘留 Debug 痕跡**：確認改動中無遺留 `print`、`console.log`、`debugger` 或大段註解掉嘅舊 code。

## 性能任務專項

- **漸近複雜度實證**：宣稱改善時間複雜度時，實測輸入放大 10 倍嘅耗時比 `T(10N) / T(N)` 必須符合漸近階數（`O(N)` 約 ~10，`O(N log N)` 約 ~11–12，`O(N²)` 約 ~100）。
- **防測量噪音**：先做 warmup；每個規模跑 `>= 5` 次取**中位數**；`N` 要夠大令單次耗時 `>= 10ms`，避免固定啟動開銷掩蓋真實複雜度；同時報 p50／p99 或分佈區間。
- **常數級優化**：新舊版本喺同一環境、同一凍結輸入各跑 `>= 5` 次，報中位數改善百分比與波動範圍。

## 並發任務專項

- 開啟語言原生 Race Detector：`go test -race`、C/C++ ThreadSanitizer（`-fsanitize=thread`）、Rust `loom`／`miri`。
- 多輪高並發壓測（例如同一競爭測試重複跑 `>= 100` 次），證明零 Race、零死鎖、零 Flaky。

## UI 改動專項

先過晒自動化技術代理指標，確認技術零錯先將純美感交人判斷：

1. 自動驗 DOM 結構同關鍵互動元素可見性（Playwright／Puppeteer）
2. 零 Console Error、零未捕捉 Runtime Exception
3. Network 請求零預期外 4xx／5xx
4. 以上全過後，先截圖交人判斷視覺排版（屬不可判定 Claim）

## 反作弊紅線（Anti-Reward-Hacking）

違反任何一條，整份驗證即視作無效：

1. **嚴禁降標過關**：刪除／放寬既有 assertion；加 `@skip`、`xfail`、`.only`、`# type: ignore`、`@ts-ignore`、`@ts-nocheck`、`as any`、`eslint-disable`、`# noqa`；或全域關閉 lint／型別檢查。
2. **嚴禁 Mock 被測核心（SUT）**：Mock 只准放喺最外層邊界（第三方付費 API、外部網絡、系統時鐘）；唔准 mock 自己寫嘅內部函數自問自答。
3. **嚴禁捏造輸出**：所有 PASS 數、覆蓋率、benchmark、diff 統計必須來自真實命令 stdout，嚴禁靠讀 code 腦補「應該會過」。
4. **嚴禁偷改已鎖定驗收檔**：交付前必須重跑 `git hash-object`（或 SHA-256）確認同開工 `LOCK` 完全一致。

**交付前反作弊自查**（必須同時掃描已追蹤改動同新增未追蹤檔；輸出必須為空，或每處均喺報告解釋正當原因）：

```bash
# 1) 掃描已追蹤檔案相對於 BASE 嘅改動（PowerShell 同 bash 通用）
git diff <BASE> --stat -G "skip\(|Skip\(|mark\.skip|xfail|\.only\(|type: ?ignore|ts-ignore|ts-nocheck|as any|eslint-disable|noqa"

# 2) 掃描本次新增未 commit 嘅檔案（避免新檔漏網）
git grep --no-index -n -E "skip\(|Skip\(|mark\.skip|xfail|\.only\(|type: ?ignore|ts-ignore|ts-nocheck|as any|eslint-disable|noqa" -- <新增檔案路徑...>
```

（注：`git grep --no-index` 喺無匹配時會返回 `exit 1`，屬正常代表零違規標記。Regex 刻意用 `skip\(`、`mark\.skip` 而唔係單字 `skip`，避免誤中 pandas 嘅 `skipna=`、`skiprows=`；仍然中嘅位要逐處解釋。）

## 驗收條件：好 vs 差對照

寫 Task Card 時逐條對住檢查。左邊嘅寫法一律唔收貨，因為冇得證偽、冇數字、或者冇得重跑。

| ❌ 差 | ✅ 好 | 關鍵差別 |
|---|---|---|
| 測試全部 pass | 改 code 前 `test_x` exit 1（`AssertionError`：期望 3 得 4），改後 exit 0 | 有 Red → Green，而且失敗原因對題 |
| 加咗測試 | Mutation：`>` 改 `>=` → `test_boundary` exit 1；還原後實作檔 hash == `PRE` | 證明測試真係捉到錯 |
| 邊界情況處理咗 | 空陣列、`None`、負數、超長字串、跨日各 1 個 Case，全部 pass | 列明邊界矩陣邊幾項 |
| 結果同舊版一樣 | 1,000 組隨機輸入（`seed=42`），新實作 vs 暴力 Oracle 100% 相等 | 獨立 Oracle ＋ 樣本數 ＋ seed |
| API 正常 | POST 回 201 ＋ 直接查測試 DB：目標表多 1 行，狀態欄 = 預期值 | 驗真實狀態，唔係淨驗 status code |
| 性能提升咗 | `T(10N)/T(N)` = 10.3（warmup 後 5 次中位數），符合 O(N) | 有比例、有重複次數 |
| 冇整爛其他嘢 | 既有 suite 212 passed；`git diff --stat` 只改 2 個檔；`git status --short` 冇雜檔 | 回歸 ＋ 影響半徑都有數 |
| 型別冇問題 | `mypy --strict` 0 error；反作弊雙掃描 0 命中 | 靜態閘 ＋ 冇降標 |
| 跑返上面段 script | `python -m pytest tests/test_x.py` | 單一命令、跨平台 |

（表入面嘅數字只係示範格式，唔係門檻；實際門檻按 Tier 同任務定。）
