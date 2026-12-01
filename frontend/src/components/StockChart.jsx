import { useEffect, useRef, useState } from "react";
import { createChart } from "lightweight-charts";

const UP = "#0f6b4c";
const DOWN = "#9a4d12";
const BASE_OPTIONS = {
  layout: { background: { color: "#ffffff" }, textColor: "#5c564e" },
  grid: { vertLines: { color: "#f3efe9" }, horzLines: { color: "#f3efe9" } },
  rightPriceScale: { borderColor: "#e4ddd3", minimumWidth: 80 },
  timeScale: { borderColor: "#e4ddd3" },
};
const TOGGLES = [
  ["ma", "이동평균"],
  ["bb", "볼린저 밴드"],
  ["volume", "거래량"],
  ["markers", "매매 표시"],
  ["rsi", "RSI"],
  ["macd", "MACD"],
];

function seoulDay(value) {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(value));
}

function tickDay(day) {
  return `${day.slice(0, 4)}-${day.slice(4, 6)}-${day.slice(6, 8)}`;
}

function line(bars, key) {
  return bars.map((bar) => (bar[key] === null || bar[key] === undefined ? { time: bar.time } : { time: bar.time, value: bar[key] }));
}

function format(value, digits = 0) {
  if (value === null || value === undefined) {
    return "-";
  }
  return new Intl.NumberFormat("ko-KR", { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(value);
}

function toMarkers(markers, days) {
  return markers
    .map((item) => ({ ...item, time: seoulDay(item.timestamp) }))
    .filter((item) => days.has(item.time))
    .map((item) => {
      const buy = item.side === "buy";
      if (item.kind === "signal") {
        return { time: item.time, position: buy ? "belowBar" : "aboveBar", color: buy ? "#2b6cb0" : "#b7791f", shape: "circle", text: buy ? "매수 신호" : "매도 신호" };
      }
      return {
        time: item.time,
        position: buy ? "belowBar" : "aboveBar",
        color: buy ? UP : DOWN,
        shape: buy ? "arrowUp" : "arrowDown",
        text: item.text,
      };
    })
    .sort((left, right) => (left.time < right.time ? -1 : left.time > right.time ? 1 : 0));
}

export default function StockChart({ chart, tick }) {
  const mainRef = useRef(null);
  const rsiRef = useRef(null);
  const macdRef = useRef(null);
  const seriesRef = useRef(null);
  const [show, setShow] = useState({ ma: true, bb: true, volume: true, markers: true, rsi: true, macd: true });

  const bars = chart.bars.map((bar) => ({ ...bar, time: seoulDay(bar.timestamp) }));
  const latest = bars[bars.length - 1];
  const params = chart.params;

  useEffect(() => {
    const rows = chart.bars.map((bar) => ({ ...bar, time: seoulDay(bar.timestamp) }));
    if (!mainRef.current || rows.length === 0) {
      return undefined;
    }
    const charts = [];
    const main = createChart(mainRef.current, { ...BASE_OPTIONS, width: mainRef.current.clientWidth || 320, height: 360 });
    charts.push([main, mainRef.current]);
    const candle = main.addCandlestickSeries({
      upColor: UP,
      downColor: DOWN,
      borderUpColor: UP,
      borderDownColor: DOWN,
      wickUpColor: UP,
      wickDownColor: DOWN,
    });
    candle.setData(rows.map(({ time, open, high, low, close }) => ({ time, open, high, low, close })));
    let volume = null;
    if (show.volume) {
      volume = main.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "volume", lastValueVisible: false, priceLineVisible: false });
      main.priceScale("volume").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
      volume.setData(rows.map((bar) => ({ time: bar.time, value: bar.volume, color: bar.close >= bar.open ? "#b9d8cb" : "#e8cdb8" })));
    }
    if (show.ma) {
      main.addLineSeries({ color: "#2b6cb0", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(line(rows, "ma_short"));
      main.addLineSeries({ color: "#b7791f", lineWidth: 1, priceLineVisible: false, lastValueVisible: false }).setData(line(rows, "ma_long"));
    }
    if (show.bb) {
      for (const key of ["bb_upper", "bb_middle", "bb_lower"]) {
        main
          .addLineSeries({ color: "#8a8178", lineWidth: 1, lineStyle: key === "bb_middle" ? 0 : 2, priceLineVisible: false, lastValueVisible: false })
          .setData(line(rows, key));
      }
    }
    if (show.markers) {
      candle.setMarkers(toMarkers(chart.markers, new Set(rows.map((bar) => bar.time))));
    }
    if (show.rsi && rsiRef.current) {
      const rsiChart = createChart(rsiRef.current, { ...BASE_OPTIONS, width: rsiRef.current.clientWidth || 320, height: 130 });
      charts.push([rsiChart, rsiRef.current]);
      const rsi = rsiChart.addLineSeries({ color: "#6b46c1", lineWidth: 1, priceLineVisible: false });
      rsi.setData(line(rows, "rsi"));
      rsi.createPriceLine({ price: 70, color: "#c53030", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "" });
      rsi.createPriceLine({ price: 30, color: "#2b6cb0", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "" });
    }
    if (show.macd && macdRef.current) {
      const macdChart = createChart(macdRef.current, { ...BASE_OPTIONS, width: macdRef.current.clientWidth || 320, height: 150 });
      charts.push([macdChart, macdRef.current]);
      macdChart
        .addHistogramSeries({ priceLineVisible: false, lastValueVisible: false })
        .setData(
          rows.map((bar) =>
            bar.macd_histogram === null ? { time: bar.time } : { time: bar.time, value: bar.macd_histogram, color: bar.macd_histogram >= 0 ? "#b9d8cb" : "#e8cdb8" },
          ),
        );
      macdChart.addLineSeries({ color: "#2b6cb0", lineWidth: 1, priceLineVisible: false }).setData(line(rows, "macd"));
      macdChart.addLineSeries({ color: "#b7791f", lineWidth: 1, priceLineVisible: false }).setData(line(rows, "macd_signal"));
    }

    const [first, ...others] = charts.map(([item]) => item);
    first.timeScale().fitContent();
    const sync = (range) => {
      if (range) {
        others.forEach((item) => item.timeScale().setVisibleLogicalRange(range));
      }
    };
    first.timeScale().subscribeVisibleLogicalRangeChange(sync);
    sync(first.timeScale().getVisibleLogicalRange());
    const observer = new ResizeObserver(() => {
      charts.forEach(([item, host]) => item.applyOptions({ width: host.clientWidth }));
    });
    charts.forEach(([, host]) => observer.observe(host));
    const last = rows[rows.length - 1];
    seriesRef.current = { candle, volume, last: { time: last.time, open: last.open, high: last.high, low: last.low, close: last.close } };
    return () => {
      seriesRef.current = null;
      observer.disconnect();
      first.timeScale().unsubscribeVisibleLogicalRangeChange(sync);
      charts.forEach(([item]) => item.remove());
    };
  }, [chart, show]);

  useEffect(() => {
    const current = seriesRef.current;
    if (!current || !tick || tick.code !== chart.code || !tick.day) {
      return;
    }
    const time = tickDay(tick.day);
    if (time < current.last.time) {
      return;
    }
    const bar = { time, open: tick.open || tick.price, high: tick.high || tick.price, low: tick.low || tick.price, close: tick.price };
    current.candle.update(bar);
    if (current.volume) {
      current.volume.update({ time, value: tick.acc_volume, color: bar.close >= bar.open ? "#b9d8cb" : "#e8cdb8" });
    }
    current.last = bar;
  }, [tick, chart.code]);

  return (
    <div className="stock-chart">
      <div className="actions chart-toggles">
        {TOGGLES.map(([key, label]) => (
          <label key={key} className="check">
            <input type="checkbox" checked={show[key]} onChange={() => setShow((current) => ({ ...current, [key]: !current[key] }))} />
            {label}
          </label>
        ))}
      </div>
      <p className="note chart-legend">
        {show.ma ? (
          <>
            <span className="legend-ma-short">이동평균 {params.ma_short}일 {format(latest?.ma_short)}</span>
            <span className="legend-ma-long">이동평균 {params.ma_long}일 {format(latest?.ma_long)}</span>
          </>
        ) : null}
        {show.bb ? (
          <span className="legend-bb">
            볼린저 {params.bb_period}일·{params.bb_std}배 {format(latest?.bb_lower)}~{format(latest?.bb_upper)}
          </span>
        ) : null}
        {show.markers ? <span>▲▼ 체결 · ● 전략 신호 ({chart.markers.length}건)</span> : null}
      </p>
      <div className="chart chart-main" ref={mainRef} />
      {show.rsi ? (
        <>
          <p className="note chart-caption">
            RSI {params.rsi_period}일 {format(latest?.rsi, 1)} (70 위 과매수, 30 아래 과매도)
          </p>
          <div className="chart chart-sub" ref={rsiRef} />
        </>
      ) : null}
      {show.macd ? (
        <>
          <p className="note chart-caption">
            MACD({params.macd_fast},{params.macd_slow},{params.macd_signal}) {format(latest?.macd, 1)} · 시그널 {format(latest?.macd_signal, 1)} · 히스토그램{" "}
            {format(latest?.macd_histogram, 1)}
          </p>
          <div className="chart chart-sub" ref={macdRef} />
        </>
      ) : null}
    </div>
  );
}
