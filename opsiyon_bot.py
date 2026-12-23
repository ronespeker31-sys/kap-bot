import io
import os
import numpy as np
import requests
import yfinance as yf
import matplotlib.pyplot as plt

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

TICKERS = ["NVDA"]
MIN_DTE = 5
MAX_DTE = 30
MAX_SPREAD_PCT = 8.0
MIN_OI = 500
INTERVAL = "15m"
PERIOD = "5d"


def compute_indicators(df: "pd.DataFrame"):
    close = df["Close"]
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal

    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    bb_upper = sma20 + 2 * std20
    bb_lower = sma20 - 2 * std20

    tr = np.maximum(
        df["High"] - df["Low"],
        np.maximum(
            (df["High"] - close.shift(1)).abs(),
            (df["Low"] - close.shift(1)).abs(),
        ),
    )
    atr14 = tr.rolling(14).mean()

    out = df.copy()
    out["MACD"] = macd
    out["Signal"] = signal
    out["Hist"] = hist
    out["BB_UPPER"] = bb_upper
    out["BB_LOWER"] = bb_lower
    out["ATR14"] = atr14
    return out


def score_direction(df):
    last = df.iloc[-1]
    prev = df.iloc[-2]
    score = 0
    reasons = []

    if last["MACD"] > last["Signal"] and prev["MACD"] <= prev["Signal"]:
        score += 2
        reasons.append("MACD ↑ kesişim")
    elif last["Hist"] > 0:
        score += 1
        reasons.append("MACD hist +")

    if last["MACD"] < last["Signal"] and prev["MACD"] >= prev["Signal"]:
        score -= 2
        reasons.append("MACD ↓ kesişim")
    elif last["Hist"] < 0:
        score -= 1
        reasons.append("MACD hist -")

    high_20 = float(df["High"].iloc[-21:-1].max())
    low_20 = float(df["Low"].iloc[-21:-1].min())

    if last["Close"] > high_20:
        score += 2
        reasons.append(f"Kırılım >{high_20:.2f}")
    elif last["Close"] < low_20:
        score -= 2
        reasons.append(f"Kırılım <{low_20:.2f}")

    if score >= 2:
        bias = "CALL"
    elif score <= -2:
        bias = "PUT"
    else:
        bias = "BEKLE"

    return bias, score, reasons, high_20, low_20


def pick_options(ticker_obj, spot: float, bias: str):
    if bias == "BEKLE":
        return []

    today = np.datetime64("today", "D")
    expirations = []
    for exp in ticker_obj.options:
        dte = (np.datetime64(exp, "D") - today).astype("timedelta64[D]").astype(int)
        if MIN_DTE <= dte <= MAX_DTE:
            expirations.append((exp, dte))

    candidates = []
    for exp, dte in expirations[:4]:
        chain = ticker_obj.option_chain(exp)
        df = chain.calls if bias == "CALL" else chain.puts
        if df.empty:
            continue

        for _, row in df.iterrows():
            bid = float(row.get("bid") or 0)
            ask = float(row.get("ask") or 0)
            if bid <= 0 or ask <= 0 or ask < bid:
                continue
            mid = (bid + ask) / 2.0
            spread_pct = ((ask - bid) / mid) * 100.0
            oi = int(row.get("openInterest") or 0)
            vol = int(row.get("volume") or 0)
            iv = float(row.get("impliedVolatility") or 0) * 100.0
            strike = float(row["strike"])

            moneyness = (strike - spot) / spot if bias == "CALL" else (spot - strike) / spot
            if not (-0.02 <= moneyness <= 0.06):
                continue
            if spread_pct > MAX_SPREAD_PCT or oi < MIN_OI:
                continue

            iv_penalty = max(0.0, iv - 75.0) * 0.6
            quality = (100.0 - spread_pct * 4.0) + np.log1p(vol) * 5.0 + np.log1p(oi) * 2.0 - iv_penalty
            candidates.append({
                "exp": exp,
                "dte": dte,
                "strike": strike,
                "bid": bid,
                "ask": ask,
                "spread_pct": spread_pct,
                "vol": vol,
                "oi": oi,
                "iv": iv,
                "score": quality,
            })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:3]


def make_option_card(ticker, df, high_20, low_20, bias, score, reasons, picks):
    plt.style.use("dark_background")
    sub = df.tail(80)
    spot = float(df["Close"].iloc[-1])
    atr = float(df["ATR14"].iloc[-1])
    x = np.arange(len(sub))

    fig = plt.figure(figsize=(12.5, 6.8), dpi=150, facecolor="#0e1117")
    gs = fig.add_gridspec(2, 2, width_ratios=[2.35, 1.25], height_ratios=[3.1, 1.15], wspace=0.14, hspace=0.22)

    ax_price = fig.add_subplot(gs[0, 0], facecolor="#131722")
    ax_macd = fig.add_subplot(gs[1, 0], sharex=ax_price, facecolor="#131722")
    ax_panel = fig.add_subplot(gs[:, 1], facecolor="#131722")

    bias_color = "#22c55e" if bias == "CALL" else ("#ef4444" if bias == "PUT" else "#eab308")

    # Fiyat & Bollinger & Kırılım
    ax_price.plot(x, sub["Close"].values, color="#e2e8f0", linewidth=2.0, label="Close")
    ax_price.plot(x, sub["BB_UPPER"].values, "--", color="#38bdf8", linewidth=1.0, label="BB Upper")
    ax_price.plot(x, sub["BB_LOWER"].values, "--", color="#a78bfa", linewidth=1.0, label="BB Lower")
    ax_price.axhline(high_20, ":", color="#22c55e", linewidth=1.3, label=f"Breakout {high_20:.2f}")
    ax_price.axhline(low_20, ":", color="#ef4444", linewidth=1.3, label=f"Breakdown {low_20:.2f}")

    ax_price.set_title(
        f"{ticker}  |  ${spot:.2f}  |  {bias} (Skor {score})  |  ATR ${atr:.2f}",
        color=bias_color,
        fontsize=12.5,
        fontweight="bold",
        loc="left",
        pad=10,
    )
    ax_price.legend(loc="upper left", fontsize=8, frameon=True, facecolor="#0e1117", edgecolor="#2a3142")
    ax_price.grid(alpha=0.18, color="#64748b")
    ax_price.tick_params(colors="#94a3b8", labelsize=8)

    # MACD Histogram
    hist_vals = sub["Hist"].values
    colors = ["#22c55e" if v >= 0 else "#ef4444" for v in hist_vals]
    ax_macd.bar(x, hist_vals, color=colors, width=0.72)
    ax_macd.axhline(0, color="#64748b", linewidth=0.9)
    ax_macd.set_ylabel("MACD Hist", color="#94a3b8", fontsize=8.5)
    ax_macd.grid(alpha=0.18, color="#64748b")
    ax_macd.tick_params(colors="#94a3b8", labelsize=8)

    # X ekseni etiketleri
    step = max(1, len(sub) // 6)
    ticks = list(range(0, len(sub), step))
    labels = [sub.index[i].strftime("%m-%d %H:%M") for i in ticks]
    ax_macd.set_xticks(ticks)
    ax_macd.set_xticklabels(labels, rotation=15, ha="right", color="#94a3b8", fontsize=8)

    # Sağ panel: Özet & Opsiyon Adayları
    ax_panel.axis("off")
    summary_text = (
        f"REJİM: {bias}\n"
        f"VADE FİLTRE: {MIN_DTE}-{MAX_DTE} DTE\n"
        f"SİNYAL: {', '.join(reasons) if reasons else 'Zayıf'}\n"
        f"KIRILIM: ↑ {high_20:.2f} / ↓ {low_20:.2f}"
    )
    ax_panel.text(
        0.04, 0.96, summary_text,
        transform=ax_panel.transAxes,
        va="top", ha="left",
        fontsize=9, color="#e2e8f0",
        bbox=dict(boxstyle="round,pad=0.5", facecolor="#0e1117", edgecolor="#2a3142")
    )

    if picks:
        rows = [
            [
                f"{c['dte']}d {c['strike']:.0f}",
                f"{c['bid']:.2f}/{c['ask']:.2f}",
                f"{c['spread_pct']:.1f}%",
                f"{c['iv']:.0f}%",
            ]
            for c in picks[:3]
        ]
        tbl = ax_panel.table(
            cellText=rows,
            colLabels=["Vade/K", "Bid/Ask", "Spr", "IV"],
            cellLoc="center",
            colLoc="center",
            bbox=[0.04, 0.14, 0.92, 0.52],
        )
        tbl.auto_set_font_size(False)
        tbl.set_fontsize(8.5)
        for (r, c), cell in tbl.get_celld().items():
            cell.set_edgecolor("#2a3142")
            if r == 0:
                cell.set_facecolor("#1e293b")
                cell.set_text_props(color="#f8fafc", fontweight="bold")
            else:
                cell.set_facecolor("#0e1117")
                cell.set_text_props(color="#cbd5e1")
    else:
        ax_panel.text(
            0.5, 0.42,
            "Filtreye giren kontrat yok\n(veya yön BEKLE)",
            transform=ax_panel.transAxes,
            ha="center", va="center",
            fontsize=10, color="#94a3b8"
        )

    ax_panel.text(
        0.04, 0.03,
        "Not: Otomatik tarama, yatırım tavsiyesi değildir.",
        transform=ax_panel.transAxes,
        fontsize=7.5, color="#64748b"
    )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


def send_telegram_photo(buf: io.BytesIO, caption: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    resp = requests.post(
        url,
        data={"chat_id": CHAT_ID, "caption": caption[:1024], "parse_mode": "HTML"},
        files={"photo": ("option_card.png", buf, "image/png")},
        timeout=25,
    )
    resp.raise_for_status()


def run():
    for symbol in TICKERS:
        t = yf.Ticker(symbol)
        df = t.history(period=PERIOD, interval=INTERVAL)
        if df.empty or len(df) < 30:
            continue

        df = compute_indicators(df)
        spot = float(df["Close"].iloc[-1])
        bias, score, reasons, high_20, low_20 = score_direction(df)
        picks = pick_options(t, spot, bias)

        lines = [
            f"<b>{symbol}</b> | Spot: <b>${spot:.2f}</b> | Yön: <b>{bias}</b> (Skor {score})",
            f"Kırılım: ↑ <b>{high_20:.2f}</b> | ↓ <b>{low_20:.2f}</b>",
        ]
        if picks:
            top = picks[0]
            iv_warn = " ⚠️ Yüksek IV" if top["iv"] >= 80 else ""
            lines.append(
                f"En iyi aday: <b>{top['exp']} ({top['dte']}d) {top['strike']:.0f}</b> "
                f"| {top['bid']:.2f}/{top['ask']:.2f} (sp {top['spread_pct']:.1f}%, IV {top['iv']:.0f}%){iv_warn}"
            )
        else:
            lines.append("Uygun kontrat yok (veya yön BEKLE).")

        card = make_option_card(symbol, df, high_20, low_20, bias, score, reasons, picks)
        send_telegram_photo(card, "\n".join(lines))


if __name__ == "__main__":
    run()
