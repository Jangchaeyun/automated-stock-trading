import { useEffect, useRef } from "react";
import { createChart } from "lightweight-charts";

function seoulDay(value) {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(value));
}

function toSeries(candles) {
  const byDay = new Map();
  for (const item of candles) {
    byDay.set(seoulDay(item.timestamp), {
      time: seoulDay(item.timestamp),
      open: item.open,
      high: item.high,
      low: item.low,
      close: item.close,
    });
  }
  return [...byDay.values()].sort((left, right) => (left.time < right.time ? -1 : 1));
}

export default function CandleChart({ candles }) {
  const hostRef = useRef(null);

  useEffect(() => {
    const host = hostRef.current;
    const rows = toSeries(candles);
    if (!host || rows.length === 0) {
      return undefined;
    }
    const chart = createChart(host, {
      width: host.clientWidth || 320,
      height: 320,
      layout: { background: { color: "#ffffff" }, textColor: "#5c564e" },
      grid: { vertLines: { color: "#f3efe9" }, horzLines: { color: "#f3efe9" } },
      rightPriceScale: { borderColor: "#e4ddd3" },
      timeScale: { borderColor: "#e4ddd3" },
    });
    const series = chart.addCandlestickSeries({
      upColor: "#0f6b4c",
      downColor: "#9a4d12",
      borderUpColor: "#0f6b4c",
      borderDownColor: "#9a4d12",
      wickUpColor: "#0f6b4c",
      wickDownColor: "#9a4d12",
    });
    series.setData(rows);
    chart.timeScale().fitContent();
    const observer = new ResizeObserver(() => {
      chart.applyOptions({ width: host.clientWidth });
    });
    observer.observe(host);
    return () => {
      observer.disconnect();
      chart.remove();
    };
  }, [candles]);

  return <div className="chart" ref={hostRef} />;
}
