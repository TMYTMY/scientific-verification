# scientific-verification — 科學驗證把關

以**可證偽實驗、數學不變量、機器確定性**證明 Coding 與數據交付正確，取代「人眼 Review」同「應該冇問題」。

> A verification gate for coding and data deliverables: falsify first, two independent paths, invariants, sealed reproducibility.

## 四條支柱

1. **先證偽** — 假設交付係錯，先寫出會失敗的測試／查詢，再用 Hash 鎖定驗收條件
2. **正交雙路徑** — 用兩個來源、演算法或工具算同一件事，結果必須一致
3. **不變量** — 總和、row count、diff = 0、Schema、資源零洩漏等恆等式守住邊界
4. **密封可重現** — 同一輸入、同一環境、同一版本，任何人重跑都得出同一個 hash

## 三類 Claim（最貴的錯誤係混淆）

| 類型 | 例子 | 驗法與決策權 |
|---|---|---|
| 可判定 | 編譯、exit code、Schema、row count、diff = 0 | 機器 100% 驗，嚴禁推俾人眼 |
| 半可判定 | 性能取捨、benchmark 分佈、指標口徑 | 機器出量化證據，按門檻過或交人拍板 |
| 不可判定 | UI 美感、業務策略、優先次序 | 只可以由人定，唔好扮機器驗證 |

## 驗證深度（按爆炸半徑）

- **Tier 1** — 金流、Auth、DB migration、核心演算法、對外財務／數據報告：四閘全開 ＋ Mutation Check ＋ 隨機／Oracle 抽樣 `N >= 200`
- **Tier 2** — 一般 feature、bugfix、內部 API、常規分析報告：閘 0、1、3 ＋ 至少一條核心不變量
- **Tier 3** — 純樣式微調、文案配置：唔使額外流程

## 檔案結構

```
SKILL.md                共通規則：Claim 分類、Tier 分級、四閘、Hash 鎖定驗收
references/coding.md    純 Code 任務：功能、Bugfix、重構、性能、API／UI、CLI、腳本
references/data.md      純數據任務：報告、Sheet、Dashboard、SQL、對數、指標稽核
```

混合任務（DAG／ETL／Pipeline、出數腳本、報表程式）兩份都讀。

## 用法

**Hermes Agent** — 放入 profile 的 skills 目錄：

```bash
git clone https://github.com/TMYTMY/scientific-verification.git \
  ~/.hermes/skills/productivity/scientific-verification
```

載入後在交付前問一句就會觸發：這件事點樣證明係對？

**其他 agent（Claude Code / Codex / Cursor 等）** — 將 `SKILL.md` 當作規則檔，`references/` 按任務類型附加。

## 設計原則

- 只放通用規則：不寫入任何公司數據、真實個案或內部路徑
- 可判定的事交機器，不可判定的事不要扮驗
- 每個結論要附實跑證據（輸出、row 數、log、HTTP code、hash）；沒有證據就寫「未驗證」

## License

MIT
