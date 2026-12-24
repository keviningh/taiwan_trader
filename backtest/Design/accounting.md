# 記帳與費用

成交回報由引擎交給 `Account.apply_fill(dt, price, qty, notional_price=, tag=, order_id=)`：成交價記帳、計費基礎價算費用、
FIFO 配對批次。總覽與決策索引見 [README.md](README.md)。

## #5 `Account` 三條不變式

```
cash     = initial_capital + realized - fee
position = 所有未平倉批次的帶號口數總和
equity   = cash + unrealized(現價)
```

## #6 `Account` 不認識 Bar

成交價由執行端決定好才告訴 `Account`。所以改執行假設（滑價、延遲、限價、條件單）時 `account.py` 不用動；它也不知道
復權這回事 —— 只被告知「記帳用這個價、算費用用那個價」（#16）。

## #8 記帳用 FIFO

不用加權平均成本：與券商對帳單一致、稅務認列邏輯一致、持倉時間有明確定義。

## #9 契約規格不寫死

乘數（`Instrument.spec.multiplier`）、跳動（`Instrument.ticks`）、稅（`Instrument.tax`）都來自 `products.json`（TX：乘數 200、
跳動 1、稅率 0.00002 雙邊）；手續費是 `Account` 的 `Commission`，由 `fee_plans.json` 照收費方案讀（`TW_RETAIL`：TX 40 元/口）。
`Account(initial_capital, multiplier=, tax=, commission=)` 三個都由呼叫端明確給。寫死會跟
來源不同步而且不會報錯。兩份是費用的唯一真相，WT 吃的格式由 `backtest_wt/wt_config.py` 產生（[reconciliation.md](reconciliation.md)）。

- **手續費屬於帳戶，不屬於商品**：稅是法律定的，同一個商品每個人都一樣；手續費是券商給帳戶的條件（折扣、最低收費、
  換券商）。所以稅跟著商品（`Instrument.tax`），手續費跟著帳戶（`Commission`）。

## #16 手續費與交易稅分開記

兩者性質不同：手續費是券商收的、可能按口也可能按金額；稅是政府收的、一定按金額、而且**買賣不對稱**。混成一個
`fee` 就再也拆不開，所以從 `TaxRates` / `Commission` 一路到 `Lot` / `Trade` 全程分開記。

| 欄位 | 意義 |
|---|---|
| `multiplier` | 每點價值（TX = 200） |
| `TaxRates.buy` / `TaxRates.sell` | 稅率，按成交金額 `price × multiplier × |qty|` |
| `TaxRates.sell_daytrade` | 當沖賣出稅率；沒有當沖優惠的，讀檔時補成等於 `sell` |
| `Commission.amount` | 手續費，**買賣同價** |
| `Commission.by_volume` | `True` = 每口固定額；`False` = 按成交金額的比率 |

- **手續費不分開倉平倉**：台指期與台股都是買賣同價，分成兩個欄位只是多一個永遠相等的值。不對稱的是稅，所以只有稅
  分方向。
- **稅率用那一筆成交的方向查**，不是開倉 / 平倉：平多是賣、平空是買，而台股證交稅只在賣出課。台指期兩邊稅率相同，
  看不出差別，股票會。
- **`Lot` 與 `Trade` 各帶 `commission` 與 `tax`**，`fee` 是唯讀的兩者之和。部分平倉時兩個各自按比例攤分 —— 只攤總和
  就分不出哪部分是稅。
- ⚠️ **當沖判定只認得「當天開、當天平」**（批次的開倉日 = 這一筆的日期）。先賣後買的當沖要退稅機制才能表達，還沒做；
  台指期兩個稅率相同，目前不影響。

**計費基礎價與成交價分開**：稅按**真實合約金額**課，但成交價是復權過的。損益必須留在 HOT 座標系，否則跨換月會冒出假
跳空（那正是復權存在的理由）。

| 用途 | 用哪個價 |
|---|---|
| 記帳、損益、評價 | HOT（`Lot.entry_price` / `Trade.exit_price`） |
| 手續費、稅的計費基礎 | RAW = HOT ÷ 復權係數（`Report.notional_price`） |

換算在交易所撮合時做（成交回報帶 `notional_price = 成交價 / 係數`，係數用**撮合那根**的交易日查），引擎原樣交給
`apply_fill`。按金額計的手續費（股票）有同樣的問題，同一個參數修掉兩處。

⚠️ 計費接線是單元測試容易漏的：「忘了除回 RAW」「乘反了」「用下單那根的係數」只會讓 verify 的數字變，不是斷言 ——
測試綁的是 `notional == fill / factor` 這個**關係**，不是寫死的數字。
