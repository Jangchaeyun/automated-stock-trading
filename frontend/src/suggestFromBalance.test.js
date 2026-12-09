import assert from "node:assert/strict";
import test from "node:test";
import { suggestFromBalance } from "./suggestFromBalance.js";

test("소액 실전 예수금에 맞춰 종목당 금액·보유 수·방어형 전략을 맞춘다", () => {
  const s = suggestFromBalance({ cash: 25_340, held: 1, invested: 11_660, isLive: true, maxInvestCap: 1_000_000 });
  assert.equal(s.safeCash, 25_340);
  assert.equal(s.usable, 24_073);
  assert.equal(s.maxHoldings, 2);
  assert.equal(s.freeSlots, 1);
  assert.equal(s.orderAmount, 24_000);
  assert.equal(s.maxDailyBuys, 1);
  assert.equal(s.maxInvest, 35_733);
  assert.equal(s.buyRule, "rsi_reversal");
  assert.equal(s.sellRule, "ma_cross");
  assert.equal(s.stopLossPercent, "4");
  assert.equal(s.takeProfitPercent, "8");
  assert.equal(s.strategyLabel, "소액 방어형");
  assert.ok(s.orderAmount <= s.usable);
});

test("중형 예수금은 안정 수익형 RSI+이평·5/10 손익절", () => {
  const s = suggestFromBalance({ cash: 200_000, held: 0, invested: 0, isLive: true, maxInvestCap: 1_000_000 });
  assert.equal(s.buyRule, "rsi_reversal");
  assert.equal(s.sellRule, "ma_cross");
  assert.equal(s.stopLossPercent, "5");
  assert.equal(s.takeProfitPercent, "10");
  assert.equal(s.strategyLabel, "안정 수익형");
  assert.ok(s.maxHoldings >= 2);
});

test("고액은 추세형 이평 교차·여유 손익절로 바꾼다", () => {
  const s = suggestFromBalance({ cash: 8_703_891, held: 5, invested: 1_353_950, isLive: false });
  assert.equal(s.maxHoldings, 6);
  assert.equal(s.freeSlots, 1);
  assert.equal(s.buyRule, "ma_cross");
  assert.equal(s.sellRule, "ma_cross");
  assert.equal(s.stopLossPercent, "6");
  assert.equal(s.takeProfitPercent, "15");
  assert.equal(s.strategyLabel, "고액 추세형");
  assert.ok(s.orderAmount > 0);
  assert.ok(s.orderAmount <= s.usable);
});

test("예수금이 늘면 종목당 금액도 함께 늘어난다", () => {
  const small = suggestFromBalance({ cash: 24_000, held: 0, invested: 0, isLive: true, maxInvestCap: 1_000_000 });
  const mid = suggestFromBalance({ cash: 200_000, held: 0, invested: 0, isLive: true, maxInvestCap: 1_000_000 });
  assert.ok(mid.orderAmount > small.orderAmount);
  assert.ok(mid.maxHoldings >= small.maxHoldings);
});
