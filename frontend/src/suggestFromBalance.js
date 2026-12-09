/**
 * 「알아서 모드」 추천값 (프론트 전용).
 * 백엔드 balance_plan 과 같이 증권사 예수금·예비금(5%)을 기준으로 한다.
 * 구간별로 매수·매도 규칙·손절·익절·보유 수·1회 금액을 제안하고, 저장은 자동매매 설정 API가 한다.
 */

const RESERVE_RATIO = 0.05;

/**
 * 예수금 규모에 맞는 매수·매도 규칙·손절·익절.
 * 소액은 반등 매수+빠른 추세 매도로 방어, 중형은 RSI+이평, 고액은 추세 추종.
 */
function strategyForUsable(usable) {
  if (usable < 50_000) {
    return {
      buyRule: "rsi_reversal",
      sellRule: "ma_cross",
      stopLossPercent: "4",
      takeProfitPercent: "8",
      strategyLabel: "소액 방어형",
    };
  }
  if (usable < 300_000) {
    return {
      buyRule: "rsi_reversal",
      sellRule: "ma_cross",
      stopLossPercent: "5",
      takeProfitPercent: "10",
      strategyLabel: "안정 수익형",
    };
  }
  if (usable < 2_000_000) {
    return {
      buyRule: "rsi_reversal",
      sellRule: "ma_cross",
      stopLossPercent: "5",
      takeProfitPercent: "12",
      strategyLabel: "중형 균형형",
    };
  }
  return {
    buyRule: "ma_cross",
    sellRule: "ma_cross",
    stopLossPercent: "6",
    takeProfitPercent: "15",
    strategyLabel: "고액 추세형",
  };
}

/** 예수금·보유 수에 맞춰 알아서 모드 추천값을 만든다. 추천·잔고 맞춤과 같은 예수금 기준을 쓴다. */
export function suggestFromBalance({ cash, held, invested, isLive, maxInvestCap }) {
  const safeCash = Math.max(0, Math.floor(Number(cash) || 0));
  const heldCount = Math.max(0, Math.floor(Number(held) || 0));
  const investedAmt = Math.max(0, Math.floor(Number(invested) || 0));
  const usable = Math.floor(safeCash * (1 - RESERVE_RATIO));

  let maxHoldings;
  let maxDailyBuys;
  let pickCount;
  if (usable < 50_000) {
    maxHoldings = Math.max(heldCount + 1, 1);
    maxDailyBuys = 1;
    pickCount = 50;
  } else if (usable < 300_000) {
    maxHoldings = Math.min(Math.max(heldCount + 2, 2), 3);
    maxDailyBuys = 2;
    pickCount = 40;
  } else if (usable < 2_000_000) {
    maxHoldings = Math.min(Math.max(heldCount + 3, 3), 5);
    maxDailyBuys = 3;
    pickCount = 30;
  } else {
    maxHoldings = 5;
    maxDailyBuys = isLive ? 2 : 3;
    pickCount = 30;
  }
  // 이미 최대 보유에 닿아 있으면 자리 1개는 더 열어 새 매수가 가능하게 한다.
  maxHoldings = Math.max(maxHoldings, heldCount + 1);

  const freeSlots = Math.max(maxHoldings - heldCount, 0) || 1;
  let orderAmount = Math.max(Math.floor(usable / freeSlots), 0);
  if (orderAmount >= 100_000) {
    orderAmount = Math.floor(orderAmount / 10_000) * 10_000;
  } else if (orderAmount >= 10_000) {
    orderAmount = Math.floor(orderAmount / 1_000) * 1_000;
  }

  let maxInvest = investedAmt + usable;
  if (maxInvest < orderAmount) {
    maxInvest = orderAmount;
  }
  if (isLive && maxInvestCap) {
    maxInvest = Math.min(maxInvest, maxInvestCap);
  } else if (!isLive) {
    maxInvest = Math.max(maxInvest, Math.min(10_000_000, investedAmt + safeCash));
  }

  const strategy = strategyForUsable(usable);

  return {
    ...strategy,
    orderAmount,
    maxHoldings,
    maxDailyBuys,
    maxInvest,
    pickCount,
    usable,
    freeSlots,
    safeCash,
    heldCount,
  };
}
