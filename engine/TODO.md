# engine 待辦

## 地基

- [x] clock：事件佇列、時鐘、計時器
- [x] messages、匯流排：改成一個 Gateway
- [x] Instrument、fees
- [x] 歷史資料源：只收具體的合約

## 元件

- [x] 模擬 Gateway
- [ ] OMS、風控
- [ ] 條件單、策略帳戶
- [ ] MarketData、歷史 K

## 組裝與比對

- [ ] StrategyRunner、Client、run
- [ ] 跟 `backtest/` 逐筆比對
- [ ] 紀錄
- [ ] TX 逐月跑

## 資料

- [x] market_updater 照月份建 1 分 K
- [x] 1 分 K 改標收完的時刻
- [x] 結算日照 13:30 收盤切 K

## 之後

- [ ] 模擬 Gateway 部分成交：現在一律全部成交，改成照那一筆的量（跟 `backtest/` 比對一致之後）。K 棒拆出的量是平均分的，只能當近似
- [ ] 模擬 Gateway 保證金不夠就拒單（跟 `backtest/` 比對一致之後）
- [ ] 開盤前收單、預約單
- [ ] 沙盤
- [ ] 實盤 Gateway
- [ ] 網路傳送的橋
- [ ] 每日結算
