#!/usr/bin/env python3
"""Atlas mobile read-only futures dashboard for Android/Termux."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from decimal import Decimal, InvalidOperation
from datetime import datetime, UTC
import json, re, time, threading, subprocess, ipaddress, math, os, hmac, tempfile, base64, urllib.request, urllib.error, hashlib, secrets as py_secrets, datetime as dt, socket
from pathlib import Path

def load_local_env():
    env_path = Path(__file__).resolve().parent / ".env"
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "\'"):
                value = value[1:-1]
            if re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", key):
                os.environ.setdefault(key, value)
    except FileNotFoundError:
        pass

load_local_env()

def _read_env_values():
    values = {}
    env_path = Path(__file__).resolve().parent / ".env"
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return values

def _write_env_values(updates):
    env_path = Path(__file__).resolve().parent / ".env"
    existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    pending, output = dict(updates), []
    for line in existing:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                output.append(f"{key}={pending.pop(key)}")
                continue
        output.append(line)
    if output and output[-1].strip():
        output.append("")
    output.extend(f"{key}={value}" for key, value in pending.items())
    content = "\n".join(output).rstrip() + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=".env.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, env_path)
        os.chmod(env_path, 0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def resolve_bind_host() -> str:
    """Bind only to the private Android hotspot interface; never all interfaces."""
    # Allow an explicitly configured private IPv4 address when Termux API is slow.
    override = os.environ.get("ATLAS_BIND_HOST", "").strip()
    if override:
        try:
            address = ipaddress.ip_address(override)
            if address.version == 4 and address.is_private and not address.is_unspecified and not address.is_loopback and not address.is_link_local:
                return str(address)
        except ValueError:
            pass
    try:
        # Android restricts netlink and /sys access for ordinary Termux apps.
        # Termux:API exposes the Wi-Fi interface IPv4 address through this command.
        try:
            wifi = subprocess.run(
                ["termux-wifi-connectioninfo"], check=False,
                capture_output=True, text=True, timeout=3,
            )
            if getattr(wifi, 'returncode', 0) == 0 and wifi.stdout.strip():
                info = json.loads(wifi.stdout)
                candidate = ipaddress.ip_address(str(info.get("ip", "")))
                if (candidate.version == 4 and candidate.is_private
                        and not candidate.is_unspecified and not candidate.is_loopback
                        and not candidate.is_link_local):
                    return str(candidate)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, json.JSONDecodeError):
            pass
        outputs = []
        for command in (
            ["ip", "-4", "-o", "addr", "show", "dev", "swlan0"],
            ["ip", "-4", "-o", "addr", "show", "dev", "wlan0"],
            ["ifconfig"],
        ):
            try:
                result = subprocess.run(
                    command, check=False, capture_output=True, text=True, timeout=2,
                )
                outputs.append(result.stdout)
            except OSError:
                continue
        for output in outputs:
            # `ip -o` prints: `3: wlan0 inet 192.168.1.101/24 ...`.
            match = re.search(
                r"\b(?:swlan0|wlan0)\s+inet\s+(\d{1,3}(?:\.\d{1,3}){3})(?:/\d+)?",
                output,
            )
            if not match:
                # `ifconfig` prints an interface header followed by its inet line.
                hotspot = re.search(r"(?:swlan0|wlan0):[\s\S]*?(?=\n[^\s]|\Z)", output)
                if hotspot:
                    match = re.search(
                        r"\binet\s+(?:addr:)?(\d{1,3}(?:\.\d{1,3}){3})(?:/\d+)?",
                        hotspot.group(0),
                    )
            if not match:
                continue
            address = ipaddress.ip_address(match.group(1))
            if (address.version == 4 and address.is_private and not address.is_unspecified
                    and not address.is_loopback and not address.is_link_local):
                return str(address)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    # Fail closed: without the hotspot interface, local-only access is safer.
    return "127.0.0.1"

HOST, PORT = resolve_bind_host(), 8765
CACHE_TTL = 30
_cache = {}
_lock = threading.Lock()

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#08111e"><title>Atlas Trading AI v6.0</title><style>
*{box-sizing:border-box}body{margin:0;background:#08111e;color:#e7eef8;font:14px -apple-system,BlinkMacSystemFont,system-ui,sans-serif}header{padding:12px 12px 8px;background:linear-gradient(125deg,#102a43,#123c48);border-bottom:1px solid #29465c;position:sticky;top:0;z-index:30;box-shadow:0 6px 20px #0005}header .tabs{display:flex;gap:6px;margin:10px 0 0;padding:0 0 4px;overflow-x:auto;overflow-y:hidden;white-space:nowrap;scrollbar-width:thin;overscroll-behavior-x:contain}header .tab{flex:0 0 auto;white-space:nowrap;padding:9px 11px;font-size:13px}header .row{align-items:center}h1{font-size:21px;margin:0 0 5px}.sub,.muted{color:#91a9bf;font-size:12px}.wrap{max-width:900px;margin:auto;padding:13px;padding-bottom:38px}.row{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.tabs{display:flex;gap:7px;margin:13px 0;overflow:auto}.tab,button{border:1px solid #34536b;border-radius:10px;padding:10px 13px;background:#14283b;color:#e7eef8;font-weight:650}.tab.active,button.primary{background:#087eae;border-color:#1598c7}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.card{background:#111f30;border:1px solid #263e54;border-radius:13px;padding:13px;min-width:0}.wide{grid-column:1/-1}.label{color:#91a9bf;font-size:11px;letter-spacing:.04em}.value{font-size:19px;font-weight:700;margin-top:7px;overflow-wrap:anywhere}.good{color:#56d6a1}.warn{color:#ffc36b}.bad{color:#ff7777}input,select{width:100%;background:#081725;color:#f1f6fb;border:1px solid #34536b;border-radius:10px;padding:12px;font-size:16px;min-width:0}button{cursor:pointer}button:disabled{opacity:.55}.field{flex:1;min-width:130px}table{width:100%;border-collapse:collapse;font-size:12px}td,th{text-align:right;padding:10px 5px;border-bottom:1px solid #26394c;white-space:nowrap}td:first-child,th:first-child{text-align:left}th{color:#91a9bf;font-weight:600}.scroll{overflow:auto}.status{font:11px ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;color:#9bb2c7}.hidden{display:none}.pill{border:1px solid #34536b;border-radius:20px;padding:4px 8px;color:#9fb8cc;font-size:11px}.positive{color:#55d6a0}.negative{color:#ff8585}.footer{text-align:center;color:#718aa0;font-size:11px;padding:20px}.metric-note{font-size:11px;color:#91a9bf;margin-top:5px}body[dir="rtl"]{direction:rtl}body[dir="rtl"] .row{direction:rtl}body[dir="rtl"] td,body[dir="rtl"] th{text-align:right}body[dir="rtl"] .status{direction:ltr;text-align:left}body[dir="rtl"] input,body[dir="rtl"] select{text-align:right}#language{width:auto;padding:7px 10px;font-size:13px} @media(min-width:650px){.grid{grid-template-columns:repeat(4,minmax(0,1fr))}}
</style></head><body><header><div class="row" style="justify-content:space-between"><div><h1>ATLAS TRADING AI <span class="pill">v6.0 MOBILE</span></h1><div class="sub" data-en="USDT Perpetual · Public market data · Read-only" data-fa="قرارداد دائمی USDT · داده عمومی بازار · فقط خواندنی">USDT Perpetual · Public market data · Read-only</div><div id="fxRate" class="sub warn">FX rate loading…</div><div id="fxSources" class="sub">—</div></div><div class="row"><select id="language" aria-label="Language" onchange="setLanguage(this.value)"><option value="en">EN</option><option value="fa">FA</option></select><label class="sub" for="currencyMode" data-en="Display currency" data-fa="واحد نمایش">Display currency</label><select id="currencyMode" aria-label="Currency display" onchange="setCurrencyMode(this.value)" style="width:auto;padding:7px 9px;font-size:13px"><option value="USD">USD</option><option value="TOMAN" data-en="Toman" data-fa="تومان">Toman</option><option value="IRR" data-en="IRR" data-fa="ریال">IRR</option></select><span class="pill good" data-en="DRY RUN · ON" data-fa="اجرای آزمایشی · فعال">DRY RUN · ON</span></div><nav class="tabs"><button class="tab active" data-tab="market" data-en="Market" data-fa="بازار">Market</button><button class="tab" data-tab="treasury" data-en="Treasury" data-fa="خزانه">Treasury</button><button class="tab" data-tab="scanner" data-en="Scanner" data-fa="اسکنر">Scanner</button><button class="tab" data-tab="risk" data-en="Risk Lab" data-fa="آزمایشگاه ریسک">Risk Lab</button><button class="tab" data-tab="journal" data-en="Journal" data-fa="ژورنال">Journal</button><button class="tab" data-tab="system" data-en="System" data-fa="سیستم">System</button></nav></div></header><main class="wrap"><div class="row" style="justify-content:space-between"><span id="connection" class="good">Connecting…</span><span id="updated" class="muted">—</span></div>
<section id="treasury" class="hidden">
<div class="card wide"><div class="row" style="justify-content:space-between"><div><b data-en="Shared Account · Real Money Treasury" data-fa="حساب مشترک · خزانه پول واقعی">Shared Account · Real Money Treasury</b><div class="metric-note" data-en="Read-only exchange account snapshot. Paper results are never shown as real funds." data-fa="تصویر فقط‌خواندنی حساب صرافی؛ نتایج آزمایشی هرگز پول واقعی نمایش داده نمی‌شوند.">Read-only exchange account snapshot. Paper results are never shown as real funds.</div></div><button class="primary" onclick="loadTreasury()" data-en="Refresh treasury" data-fa="به‌روزرسانی خزانه">Refresh treasury</button></div><div id="trStatus" class="status warn" style="margin-top:9px">Checking read-only account connection…</div></div>
<div class="grid" style="margin-top:10px">
<div class="card"><div class="label" data-en="ACCOUNT EQUITY" data-fa="ارزش خالص حساب">ACCOUNT EQUITY</div><div class="value" id="trEquity">—</div></div>
<div class="card"><div class="label" data-en="WALLET BALANCE" data-fa="موجودی کیف پول">WALLET BALANCE</div><div class="value" id="trWallet">—</div></div>
<div class="card"><div class="label" data-en="AVAILABLE BALANCE" data-fa="موجودی آزاد">AVAILABLE BALANCE</div><div class="value" id="trAvailable">—</div></div>
<div class="card"><div class="label" data-en="USED MARGIN" data-fa="مارجین مصرف‌شده">USED MARGIN</div><div class="value" id="trMargin">—</div></div>
<div class="card"><div class="label" data-en="UNREALIZED P&L" data-fa="سود و زیان شناور">UNREALIZED P&L</div><div class="value" id="trUnrealized">—</div></div>
<div class="card"><div class="label" data-en="REALIZED P&L" data-fa="سود و زیان محقق‌شده">REALIZED P&L</div><div class="value" id="trRealized">—</div></div>
<div class="card"><div class="label" data-en="WITHDRAWABLE" data-fa="قابل برداشت">WITHDRAWABLE</div><div class="value" id="trWithdrawable">—</div></div>
<div class="card"><div class="label" data-en="BOT ALLOCATIONS" data-fa="سرمایه تخصیص‌یافته به ربات‌ها">BOT ALLOCATIONS</div><div class="value" id="trAllocated">—</div></div><div class="card"><div class="label">FEES PAID</div><div class="value" id="trFees">—</div></div><div class="card"><div class="label">FUNDING NET</div><div class="value" id="trFunding">—</div></div>
</div>
<div class="card wide" style="margin-top:10px"><b data-en="Exchange Wallet · Per-Asset Balances" data-fa="کیف پول صرافی · موجودی به تفکیک دارایی">Exchange Wallet · Per-Asset Balances</b><div class="metric-note" data-en="Native asset units from the authenticated Ramzinex wallet API. Available = total − in-orders. Values are not summed across different coins or converted without a verified valuation feed." data-fa="مقادیر بومی هر دارایی از API احراز هویت‌شده رمزینکس. موجودی آزاد = کل منهای مقدار در سفارش‌ها. دارایی‌های متفاوت بدون نرخ ارزش‌گذاری معتبر با هم جمع یا تبدیل نمی‌شوند.">Native asset units from the authenticated Ramzinex wallet API. Available = total − in-orders.</div><div class="scroll"><table><thead><tr><th>Asset</th><th>Total</th><th>Available</th><th>Locked in orders</th></tr></thead><tbody id="trAssetRows"><tr><td colspan="4">Wallet not connected</td></tr></tbody></table></div></div>
<div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Paper Bot Treasury · Virtual Capital & Performance" data-fa="خزانه ربات‌های آزمایشی · سرمایه مجازی و عملکرد">Paper Bot Treasury · Virtual Capital & Performance</b><span id="paperFleetStatus" class="pill warn">Loading paper fleet…</span></div><div class="metric-note" data-en="Strictly separate from the real exchange wallet. Capital and P&L are virtual USDT ledger values; no wallet balance is inferred. Stale/missing marks are flagged." data-fa="کاملاً جدا از کیف پول واقعی صرافی است. سرمایه و سودوزیان، مقادیر مجازی دفترکل USDT هستند؛ هیچ موجودی واقعی از آن استنباط نمی‌شود. قیمت‌های قدیمی یا مفقود علامت‌گذاری می‌شوند.">Strictly separate from the real exchange wallet. Capital and P&L are virtual USDT ledger values; no wallet balance is inferred.</div><div class="grid" style="margin-top:10px">
<div class="card"><div class="label" data-en="ALLOCATED PAPER CAPITAL" data-fa="سرمایه مجازی تخصیص‌یافته">ALLOCATED PAPER CAPITAL</div><div class="value" id="paperTotalCapital">—</div></div>
<div class="card"><div class="label" data-en="REALIZED NET P&L" data-fa="سود خالص محقق‌شده">REALIZED NET P&L</div><div class="value" id="paperRealizedNet">—</div></div>
<div class="card"><div class="label" data-en="OPEN MTM NET" data-fa="سود خالص شناور">OPEN MTM NET</div><div class="value" id="paperOpenMtm">—</div></div>
<div class="card"><div class="label" data-en="COMBINED P&L¹" data-fa="سود و زیان ترکیبی¹">COMBINED P&L¹</div><div class="value" id="paperCombinedPnl">—</div></div>
<div class="card"><div class="label" data-en="WIN RATE" data-fa="نرخ برد">WIN RATE</div><div class="value" id="paperWinRate">—</div></div>
<div class="card"><div class="label" data-en="PROFIT FACTOR" data-fa="ضریب سود">PROFIT FACTOR</div><div class="value" id="paperProfitFactor">—</div></div>
<div class="card"><div class="label" data-en="EXPECTANCY / TRADE" data-fa="امید ریاضی هر معامله">EXPECTANCY / TRADE</div><div class="value" id="paperExpectancy">—</div></div>
<div class="card"><div class="label" data-en="MAX CLOSED-EQUITY DD" data-fa="حداکثر افت سرمایه محقق‌شده">MAX CLOSED-EQUITY DD</div><div class="value" id="paperMaxDd">—</div></div>
<div class="card wide"><div class="label" data-en="FEES / FUNDING · PERFORMANCE VALIDATION" data-fa="کارمزد / فاندینگ · اعتبارسنجی عملکرد">FEES / FUNDING · PERFORMANCE VALIDATION</div><div class="value" id="paperFeesFunding">—</div><div id="paperPerformanceStatus" class="metric-note warn">NOT VALIDATED</div></div>
<div class="card wide"><div class="label" data-en="ADAPTIVE PAPER CAPITAL ADVISOR" data-fa="مشاور تطبیقی سرمایه مجازی">ADAPTIVE PAPER CAPITAL ADVISOR</div><div class="value" id="paperCapitalAdvisorStatus">BLOCKED · EVIDENCE REQUIRED</div><div id="paperCapitalAdvisorNote" class="metric-note warn">Read-only recommendations. No capital policy is changed.</div></div>
<div class="card wide"><div class="row" style="justify-content:space-between"><b data-en="Futures Cost Evidence · Coverage Audit" data-fa="شواهد هزینه فیوچرز · ممیزی پوشش">Futures Cost Evidence · Coverage Audit</b><button onclick="loadCostEvidence()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div><div id="costEvidenceStatus" class="metric-note warn">Waiting for source-isolated Futures evidence audit…</div><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="L2 snapshots · continuous / scan window" data-fa="اسنپ‌شات L2 · پیوسته / پنجره اسکن">L2 snapshots · continuous / scan window</th><th data-en="Hours" data-fa="ساعت">Hours</th><th data-en="Density" data-fa="تراکم">Density</th><th data-en="Max gap" data-fa="بیشترین شکاف">Max gap</th><th data-en="Latest age" data-fa="سن آخرین داده">Latest age</th><th data-en="Funding in window / archive" data-fa="فاندینگ در بازه / آرشیو">Funding in window / archive</th><th data-en="Gate / reasons" data-fa="وضعیت / دلایل">Gate / reasons</th></tr></thead><tbody id="costEvidenceRows"><tr><td colspan="8">Not checked</td></tr></tbody></table></div><div id="costEvidenceNote" class="metric-note">Coverage evidence only; it is not a costed OOS result or execution permission.</div></div><div class="card wide"><div class="row" style="justify-content:space-between"><b data-en="Historical Backfill · Last 168 Hours" data-fa="بازیابی تاریخچه · ۱۶۸ ساعت گذشته">Historical Backfill · Last 168 Hours</b><button onclick="loadHistoricalBackfill()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div><div id="historicalBackfillStatus" class="metric-note warn">Checking source-isolated 168h candle archive…</div><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Timeframe" data-fa="تایم‌فریم">Timeframe</th><th data-en="Source" data-fa="منبع">Source</th><th data-en="Closed bars / expected" data-fa="کندل بسته / مورد انتظار">Closed bars / expected</th><th data-en="Coverage" data-fa="پوشش">Coverage</th><th data-en="Missing intervals" data-fa="بازه‌های مفقود">Missing intervals</th><th data-en="Quarantined conflicts" data-fa="تعارض‌های قرنطینه‌شده">Quarantined conflicts</th><th data-en="Latest age" data-fa="سن آخرین داده">Latest age</th><th data-en="History / freshness" data-fa="تاریخچه / تازگی">History / freshness</th></tr></thead><tbody id="historicalBackfillRows"><tr><td colspan="9">Not checked</td></tr></tbody></table></div><div id="historicalBackfillNote" class="metric-note">Historical candle coverage is separate from L2, Mark Price, Funding and execution authorization.</div></div><div class="card wide"><div class="row" style="justify-content:space-between"><b data-en="L2 Depth Impact · Characterization Only" data-fa="اثر عمق دفتر سفارش · صرفاً توصیفی">L2 Depth Impact · Characterization Only</b><button onclick="loadDepthImpact()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div><div id="depthImpactStatus" class="metric-note warn">No depth impact characterization loaded.</div><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Valid samples · span / density" data-fa="نمونه معتبر · بازه / تراکم">Valid samples</th><th data-en="$100 Buy / Sell P95" data-fa="P95 خرید / فروش ۱۰۰ دلار">$100 Buy / Sell P95</th><th data-en="$500 Buy / Sell P95" data-fa="P95 خرید / فروش ۵۰۰ دلار">$500 Buy / Sell P95</th><th data-en="$1k Fill Buy / Sell" data-fa="درصد تکمیل ۱۰۰۰ دلار">$1k Fill Buy / Sell</th><th data-en="$2.5k Fill Buy / Sell" data-fa="درصد تکمیل ۲۵۰۰ دلار">$2.5k Fill Buy / Sell</th></tr></thead><tbody id="depthImpactRows"><tr><td colspan="6">Not checked</td></tr></tbody></table></div><div id="depthImpactNote" class="metric-note">Visible-book immediate impact only. No actual execution fills, latency, adverse selection, fees or funding are included. Not a calibrated slippage parameter.</div></div><div class="card wide"><div class="row" style="justify-content:space-between"><b data-en="Trade-Level Costed Walk-Forward · Research Only" data-fa="بازپخش گام‌به‌گام با هزینه معامله · فقط پژوهشی">Trade-Level Costed Walk-Forward · Research Only</b><div class="row"><select id="costedReplaySymbol" style="width:auto;padding:7px"><option>BTCUSDT</option><option>ETHUSDT</option><option>SOLUSDT</option><option>XRPUSDT</option><option>DOGEUSDT</option></select><button onclick="loadCostedReplay()" data-en="Run replay" data-fa="اجرای بازپخش">Run replay</button></div></div><div id="costedReplayStatus" class="metric-note warn">No costed replay has been requested.</div><div id="costedReplaySummary" class="metric-note">Uses timestamped executable Bid/Ask, top-book capacity, explicit fees/slippage and same-venue Mark Price at observed funding settlements.</div><div class="scroll"><table><thead><tr><th data-en="OOS Window" data-fa="پنجره OOS">OOS Window</th><th data-en="Trades" data-fa="معاملات">Trades</th><th data-en="Partial gross" data-fa="ناخالص ناقص">Partial gross</th><th data-en="Partial fees" data-fa="کارمزد ناقص">Partial fees</th><th data-en="Partial funding" data-fa="فاندینگ ناقص">Partial funding</th><th data-en="Partial net" data-fa="خالص ناقص">Partial net</th><th data-en="Max quote gap" data-fa="بیشترین شکاف Quote">Max quote gap</th><th data-en="Gate" data-fa="وضعیت">Gate</th></tr></thead><tbody id="costedReplayRows"><tr><td colspan="8">Not run</td></tr></tbody></table></div><div id="costedReplayNote" class="metric-note">No strategy is promoted. This report never authorizes paper dispatch or live execution.</div></div><div class="card wide"><div class="row" style="justify-content:space-between"><b data-en="Point-in-Time Data Readiness · Research Only" data-fa="آمادگی داده نقطه‌ای · فقط پژوهشی">Point-in-Time Data Readiness · Research Only</b><button onclick="loadStrategyReadiness()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div><div id="strategyReadinessStatus" class="metric-note warn">Checking closed candles, source isolation and data freshness…</div><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Timeframe" data-fa="تایم‌فریم">Timeframe</th><th data-en="Source" data-fa="منبع">Source</th><th data-en="Closed bars" data-fa="کندل بسته">Closed bars</th><th data-en="Age" data-fa="سن داده">Age</th><th data-en="Gate" data-fa="دروازه">Gate</th></tr></thead><tbody id="strategyReadinessRows"><tr><td colspan="6">Not checked</td></tr></tbody></table></div><div id="strategyReadinessNote" class="metric-note">Readiness is not a profitability test or permission to register/enable a bot.</div></div>
</div>
<div class="metric-note" data-en="* Infinite PF means no losing closed trades in this sample; it is not evidence of low risk. Sharpe/Sortino are unavailable until a timestamped return series is built." data-fa="* ضریب سود بی‌نهایت یعنی در نمونه فعلی معامله زیان‌ده بسته‌شده وجود ندارد؛ این نشانه ریسک پایین نیست. شارپ/سورتینو تا زمان ساخت سری زمانی بازده قابل محاسبه نیستند.">* Infinite PF means no losing closed trades in this sample; it is not evidence of low risk. Sharpe/Sortino are unavailable until a timestamped return series is built.</div>
<div class="metric-note" data-en="¹ Combined = realized net + open MTM. Realized P&L includes fees, funding and adverse slippage embedded in fills. Open MTM deducts entry fee and accrued funding, but excludes estimated exit fees/slippage; stale marks suppress open and combined P&L. This is paper accounting, not proof of profitability." data-fa="¹ ترکیبی = خالص محقق‌شده + ارزش‌گذاری شناور. سود محقق‌شده شامل کارمزد، فاندینگ و لغزش نامطلوبِ لحاظ‌شده در قیمت اجراست. MTM باز، کارمزد ورود و فاندینگ را کسر می‌کند اما هزینه تخمینی خروج را نه؛ قیمت کهنه، MTM و سود ترکیبی را نامعتبر می‌کند. این حسابداری آزمایشی اثبات سودآوری نیست.">¹ Combined = realized net + open MTM. Realized P&L includes fees, funding and adverse slippage embedded in fills. Open MTM deducts entry fee and accrued funding, but excludes estimated exit fees/slippage; stale marks suppress open and combined P&L. This is paper accounting, not proof of profitability.</div>
<div class="scroll"><table><thead><tr><th data-en="Bot" data-fa="ربات">Bot</th><th data-en="Strategy Version" data-fa="نسخه استراتژی">Strategy Version</th><th data-en="Virtual Capital" data-fa="سرمایه مجازی">Virtual Capital</th><th data-en="Realized Net" data-fa="خالص محقق‌شده">Realized Net</th><th data-en="Floating Net" data-fa="خالص شناور">Floating Net</th><th data-en="Paper Equity" data-fa="ارزش مجازی">Paper Equity</th><th data-en="Max DD" data-fa="حداکثر افت">Max DD</th><th data-en="Marks" data-fa="قیمت‌ها">Marks</th></tr></thead><tbody id="trPaperBots"><tr><td colspan="8">No registered paper bots</td></tr></tbody></table></div><div id="paperFleetNote" class="status" style="margin-top:8px">Paper fleet inventory is read-only.</div></div>
<div class="card wide" style="margin-top:10px"><b data-en="Bot-level net P&L" data-fa="سود و زیان خالص هر ربات">Bot-level net P&L</b><div class="scroll"><table><thead><tr><th>Bot</th><th>Allocated</th><th>Realized Net</th><th>Floating Net</th><th>Net P&L</th><th>Fees</th><th>Funding</th><th>Equity</th><th>Free*</th></tr></thead><tbody id="trBots"><tr><td colspan="9">No verified exchange data</td></tr></tbody></table></div><div class="metric-note" data-en="*Virtual availability is an internal allocation estimate, not a separately withdrawable exchange balance." data-fa="*موجودی آزاد مجازی برآورد تخصیص داخلی است و موجودی قابل برداشت جداگانه صرافی نیست.">*Virtual availability is an internal allocation estimate, not a separately withdrawable exchange balance.</div></div>
<div class="card wide" style="margin-top:10px"><b data-en="Reconciliation & audit" data-fa="تطبیق و ممیزی">Reconciliation & audit</b><div id="trAudit" class="status">No account snapshot received.</div></div>
</section>
<section id="market"><div class="card wide"><div class="row"><div class="field"><div class="label" data-en="SEARCH CONTRACT" data-fa="جستجوی نماد">SEARCH CONTRACT</div><input id="symbolSearch" placeholder="Search BTC, ETH, SOL…" data-placeholder-en="Search BTC, ETH, SOL…" data-placeholder-fa="جستجوی BTC، ETH، SOL…" autocomplete="off" oninput="filterSymbols()"></div><div class="field"><div class="label" data-en="SELECT USDT PERPETUAL" data-fa="انتخاب قرارداد دائمی USDT">SELECT USDT PERPETUAL</div><select id="symbol" onchange="loadSnapshot()"><option value="BTCUSDT">BTCUSDT</option></select></div><button class="primary" onclick="loadSnapshot()" data-en="Load" data-fa="بارگذاری">Load</button></div><div class="row" style="margin-top:9px"><span class="pill" id="provider">Provider: —</span><span class="pill" id="marketTime">Exchange time: —</span></div></div><div class="grid" style="margin-top:10px"><div class="card"><div class="label" data-en="MARK PRICE" data-fa="قیمت مارک">MARK PRICE</div><div class="value" id="mark">—</div></div><div class="card"><div class="label" data-en="LAST PRICE" data-fa="آخرین قیمت">LAST PRICE</div><div class="value" id="last">—</div></div><div class="card"><div class="label" data-en="INDEX PRICE" data-fa="قیمت شاخص">INDEX PRICE</div><div class="value" id="index">—</div></div><div class="card"><div class="label" data-en="24H CHANGE" data-fa="تغییرات ۲۴ ساعته">24H CHANGE</div><div class="value" id="change">—</div></div><div class="card"><div class="label" data-en="FUNDING RATE" data-fa="نرخ فاندینگ">FUNDING RATE</div><div class="value" id="funding">—</div><div class="metric-note" data-en="Current ticker rate" data-fa="نرخ فعلی تیکر">Current ticker rate</div></div><div class="card"><div class="label" data-en="OPEN INTEREST" data-fa="موقعیت‌های باز">OPEN INTEREST</div><div class="value" id="oi">—</div><div class="metric-note" id="oiDelta">Delta: —</div></div><div class="card"><div class="label" data-en="24H TURNOVER" data-fa="گردش معاملات ۲۴ ساعته">24H TURNOVER</div><div class="value" id="turnover">—</div></div><div class="card"><div class="label" data-en="NEXT FUNDING" data-fa="فاندینگ بعدی">NEXT FUNDING</div><div class="value" id="nextFunding">—</div></div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Price Action Chart" data-fa="نمودار حرکت قیمت">Price Action Chart</b><div class="row"><select id="tf" onchange="loadChart()" style="width:auto;padding:7px"><option>5m</option><option selected>15m</option><option>1h</option><option>4h</option><option>1d</option></select><button onclick="loadChart()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div></div><div id="chart" data-en="Loading candles…" data-fa="در حال دریافت کندل‌ها…" style="height:220px;margin-top:10px;display:flex;align-items:center;justify-content:center;color:#91a9bf">Loading candles…</div><div class="metric-note" data-en="Exchange OHLCV · last 100 candles · not investment advice" data-fa="داده کندل صرافی · ۱۰۰ کندل اخیر · فاقد توصیه معاملاتی">Exchange OHLCV · last 100 candles · not investment advice</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Order Book / Liquidity" data-fa="دفتر سفارش / نقدینگی">Order Book / Liquidity</b><button onclick="loadBook()" data-en="Refresh" data-fa="به‌روزرسانی">Refresh</button></div><div class="grid" style="margin-top:8px"><div class="card"><div class="label" data-en="BID DEPTH" data-fa="عمق سفارش خرید">BID DEPTH</div><div class="value" id="bidDepth">—</div></div><div class="card"><div class="label" data-en="ASK DEPTH" data-fa="عمق سفارش فروش">ASK DEPTH</div><div class="value" id="askDepth">—</div></div><div class="card"><div class="label" data-en="IMBALANCE" data-fa="عدم تعادل سفارش‌ها">IMBALANCE</div><div class="value" id="bookImbalance">—</div></div><div class="card"><div class="label" data-en="SPREAD" data-fa="اختلاف قیمت (Spread)">SPREAD</div><div class="value" id="bookSpread">—</div></div></div><div class="metric-note" id="bookNote" data-en="Aggregated top-25 levels; not full exchange liquidity." data-fa="تجمیع ۲۵ سطح برتر؛ نمایش‌دهنده کل نقدینگی صرافی نیست.">Aggregated top-25 levels; not full exchange liquidity.</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Technical Analysis" data-fa="تحلیل تکنیکال">Technical Analysis</b><button onclick="loadAnalysis()" data-en="Analyze MTF" data-fa="تحلیل چندتایم‌فریمی">Analyze MTF</button></div><div class="grid" id="taGrid" style="margin-top:10px"><div class="card"><div class="label" data-en="RSI 14" data-fa="شاخص RSI ۱۴">RSI 14</div><div class="value" id="rsi">—</div></div><div class="card"><div class="label" data-en="MACD" data-fa="مکدی (MACD)">MACD</div><div class="value" id="macd">—</div></div><div class="card"><div class="label" data-en="EMA 20 / 50" data-fa="میانگین نمایی ۲۰ / ۵۰">EMA 20 / 50</div><div class="value" id="ema">—</div></div><div class="card"><div class="label" data-en="ATR 14 %" data-fa="درصد ATR ۱۴">ATR 14 %</div><div class="value" id="atr">—</div></div><div class="card wide"><div class="label" data-en="MULTI-TIMEFRAME BIAS" data-fa="جهت‌گیری چندتایم‌فریمی">MULTI-TIMEFRAME BIAS</div><div class="value" id="mtf">—</div><div class="metric-note" id="taNote">Descriptive indicators only; no guaranteed signal.</div></div></div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Multi-Timeframe Confirmation" data-fa="تأیید چندتایم‌فریمی">Multi-Timeframe Confirmation</b><button onclick="loadMTF()" data-en="Confirm 15m / 1h / 4h" data-fa="تأیید ۱۵دقیقه / ۱ساعت / ۴ساعت">Confirm 15m / 1h / 4h</button></div><div class="metric-note" data-en="Entry: 15m · Trend: 1h · Macro: 4h. Missing or conflicting data fails closed to WAIT." data-fa="ورود: ۱۵دقیقه · روند: ۱ساعت · جهت اصلی: ۴ساعت. داده ناقص یا متناقض به WAIT ختم می‌شود.">Entry: 15m · Trend: 1h · Macro: 4h. Missing or conflicting data fails closed to WAIT.</div><div id="mtfGate" class="status">—</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Predictive Signal Center" data-fa="مرکز سیگنال پیش‌بینی">Predictive Signal Center</b><button class="primary" onclick="loadPrediction()" data-en="Generate prediction" data-fa="تولید پیش‌بینی">Generate prediction</button></div><div class="metric-note" data-en="Rule-based direction score from OHLCV; no live orders. Score is not a win probability." data-fa="امتیاز جهت بر پایه OHLCV؛ بدون سفارش واقعی. امتیاز احتمال برد نیست.">Rule-based direction score from OHLCV; no live orders. Score is not a win probability.</div><div class="grid" style="margin-top:8px"><div class="card"><div class="label" data-en="DIRECTION" data-fa="جهت">DIRECTION</div><div class="value" id="predDirection">—</div></div><div class="card"><div class="label" data-en="SCORE" data-fa="امتیاز">SCORE</div><div class="value" id="predConfidence">—</div></div><div class="card"><div class="label" data-en="ENTRY REFERENCE" data-fa="قیمت مرجع ورود">ENTRY REFERENCE</div><div class="value" id="predEntry">—</div></div><div class="card"><div class="label" data-en="STOP LOSS" data-fa="حد ضرر">STOP LOSS</div><div class="value" id="predStop">—</div></div><div class="card"><div class="label" data-en="TAKE PROFIT" data-fa="حد سود">TAKE PROFIT</div><div class="value" id="predTarget">—</div></div><div class="card"><div class="label" data-en="LONG / SHORT SCORE" data-fa="امتیاز خرید / فروش">LONG / SHORT SCORE</div><div class="value" id="predScores">—</div></div><div class="card wide"><div class="label" data-en="REASONS / DATA SOURCE" data-fa="دلایل / منبع داده">REASONS / DATA SOURCE</div><div id="predReasons" class="status">Select a contract then generate.</div></div></div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="15-Specialist Trade Research Engine" data-fa="موتور پژوهش معاملاتی ۱۵ متخصص">15-Specialist Trade Research Engine</b><button class="primary" onclick="loadAgentEngine()" data-en="Run 15 agents" data-fa="اجرای ۱۵ متخصص">Run 15 agents</button></div><div class="metric-note" data-en="Auditable research packet. A LONG/SHORT bias is not an order; any failed data/risk/strategy gate forces HOLD." data-fa="خروجی پژوهشی قابل ممیزی است. جهت LONG/SHORT سفارش نیست؛ شکست هر دروازه داده/ریسک/استراتژی نتیجه را HOLD می‌کند.">Auditable research packet. A LONG/SHORT bias is not an order; any failed data/risk/strategy gate forces HOLD.</div><div class="grid" style="margin-top:9px"><div class="card"><div class="label" data-en="RESEARCH BIAS" data-fa="جهت پژوهش">RESEARCH BIAS</div><div class="value" id="agentBias">—</div></div><div class="card"><div class="label" data-en="TRADE CANDIDATE" data-fa="نامزد معامله">TRADE CANDIDATE</div><div class="value warn" id="agentCandidate">HOLD</div></div><div class="card"><div class="label" data-en="DATA QUALITY" data-fa="کیفیت داده">DATA QUALITY</div><div class="value" id="agentDataQuality">—</div></div><div class="card"><div class="label" data-en="READINESS SCORE" data-fa="امتیاز آمادگی">READINESS SCORE</div><div class="value" id="agentReadiness">—</div></div></div><div class="card wide" style="margin-top:10px"><div class="label" data-en="VWAP MARKET CONTEXT · RESEARCH ONLY" data-fa="زمینه بازار VWAP · صرفاً پژوهشی">VWAP MARKET CONTEXT · RESEARCH ONLY</div><div id="agentVwap" class="status">Run the specialist engine to load VWAP diagnostics.</div><div class="metric-note" data-en="Window-anchored VWAP; anchor is the first candle in the engine input. Reclaim/rejection uses completed closes only. Not a trade signal." data-fa="VWAP لنگر‌شده به پنجره؛ لنگر اولین کندل ورودی موتور است. بازپس‌گیری/رد فقط با قیمت بسته‌شدن کندل انجام می‌شود؛ سیگنال معامله نیست.">Window-anchored VWAP; anchor is the first candle in the engine input. Reclaim/rejection uses completed closes only. Not a trade signal.</div></div><div id="agentAdjudicator" class="status" style="margin-top:10px">Run the specialist engine to inspect its decision packet.</div><div class="grid" id="intelligenceMatrix" style="margin-top:10px"><div class="card"><div class="label">DATA GATE</div><div class="value warn" id="imEvidence">NOT RUN</div></div><div class="card"><div class="label">DIRECTIONAL CONFLICT</div><div class="value warn" id="imConflict">NOT RUN</div></div><div class="card"><div class="label">RISK VETO</div><div class="value warn" id="imRisk">NOT RUN</div></div><div class="card"><div class="label">AGENT COVERAGE</div><div class="value" id="imCoverage">—</div></div><div class="card wide"><div class="label">COMMANDER EVIDENCE TRACE</div><div id="imTrace" class="status">No decision trace yet.</div></div></div><div class="scroll" style="margin-top:8px"><table><thead><tr><th>Specialist</th><th>Side</th><th>Score</th><th>Eligible</th><th>Veto</th><th>Evidence family</th><th>Chief feedback</th><th>Consensus role</th><th>Adjudicator</th><th>ms</th></tr></thead><tbody id="agentRows"><tr><td colspan="10">No run yet</td></tr></tbody></table></div><div id="agentPlan" class="status" style="margin-top:8px">Scenario plans: —</div><div id="agentReasons" class="status" style="margin-top:8px">—</div><div id="agentAudit" class="status" style="margin-top:8px">Audit: —</div></div><b data-en="Multi-Symbol Predictive Scanner" data-fa="اسکن پیش‌بینی چندنمادی">Multi-Symbol Predictive Scanner</b><button class="primary" onclick="loadPredictiveScanner()" data-en="Scan futures" data-fa="اسکن قراردادها">Scan futures</button></div><div class="row"><div class="field"><div class="label" data-en="SCAN TIMEFRAME" data-fa="تایم‌فریم اسکن">SCAN TIMEFRAME</div><select id="scanTf"><option>5m</option><option selected>15m</option><option>1h</option><option>4h</option><option>1d</option></select></div><div class="field"><div class="label" data-en="SYMBOL CAP (max 12)" data-fa="حد نماد (حداکثر ۱۲)">SYMBOL CAP (max 12)</div><select id="scanLimit"><option>4</option><option selected>8</option><option>12</option></select></div></div><div id="predictScanStatus" class="metric-note" data-en="Limited deterministic watchlist; not liquidity-ranked." data-fa="فهرست محدود و ترتیبی؛ بر اساس نقدینگی رتبه‌بندی نشده است.">Limited deterministic watchlist; not liquidity-ranked.</div><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Side" data-fa="جهت">Side</th><th data-en="Score" data-fa="امتیاز">Score</th><th data-en="Entry ref" data-fa="ورود مرجع">Entry ref</th><th data-en="Stop" data-fa="حد ضرر">Stop</th><th data-en="Target" data-fa="هدف">Target</th><th>Quality</th><th>Regime</th></tr></thead><tbody id="predictScanRows"><tr><td colspan="6">—</td></tr></tbody></table></div><div id="predictScanReasons" class="status">No scan run yet.</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Signal History & Outcome Lab" data-fa="تاریخچه سیگنال و آزمایش نتایج">Signal History & Outcome Lab</b><div class="row"><button onclick="loadSignalHistory()" data-en="Refresh history" data-fa="به‌روزرسانی تاریخچه">Refresh history</button><button onclick="evaluateSignals()" data-en="Evaluate open" data-fa="ارزیابی موارد باز">Evaluate open</button></div></div><div class="grid"><div class="card"><div class="label" data-en="RESOLVED SIGNALS" data-fa="سیگنال‌های تعیین‌تکلیف‌شده">RESOLVED SIGNALS</div><div class="value" id="sigCount">—</div></div><div class="card"><div class="label" data-en="WIN RATE (W/L only)" data-fa="نرخ برد (فقط برد/باخت)">WIN RATE (W/L only)</div><div class="value" id="sigWin">—</div></div><div class="card"><div class="label" data-en="EXPECTANCY (R)" data-fa="امید ریاضی (R)">EXPECTANCY (R)</div><div class="value" id="sigExp">—</div></div><div class="card"><div class="label" data-en="PROFIT FACTOR (gross R)" data-fa="Profit Factor (ناخالص R)">PROFIT FACTOR (gross R)</div><div class="value" id="sigPF">—</div></div></div><div class="scroll"><table><thead><tr><th>Symbol</th><th>Side</th><th>State</th><th>Outcome</th><th>R</th></tr></thead><tbody id="sigRows"><tr><td colspan="5">No history loaded</td></tr></tbody></table></div><div class="metric-note">OHLC simulation only; fees, funding, slippage and fills excluded. Same-candle stop/target collisions are not scored.</div><div id="sigNote" class="status">—</div></div><div class="card wide" style="margin-top:10px"><div class="label" data-en="DATA QUALITY / DETAILS" data-fa="کیفیت داده / جزئیات">DATA QUALITY / DETAILS</div><div id="details" class="status">Choose a contract and load snapshot.</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="Cross-Exchange Mark Price Validation" data-fa="اعتبارسنجی قیمت مارک بین صرافی‌ها">Cross-Exchange Mark Price Validation</b><button onclick="loadPriceValidation()" data-en="Compare prices" data-fa="مقایسه قیمت‌ها">Compare prices</button></div><div class="metric-note" data-en="Checks independent public mark prices. At least two providers are required to assess dispersion; this is not an arbitrage signal." data-fa="قیمت مارک عمومی صرافی‌ها را مقایسه می‌کند. برای سنجش اختلاف حداقل دو منبع لازم است؛ این سیگنال آربیتراژ نیست.">Checks independent public mark prices. At least two providers are required to assess dispersion; this is not an arbitrage signal.</div><div id="priceValidation" class="status" style="margin-top:8px">—</div></div></section>
<section id="journal" class="hidden">
<div class="card wide">
<div class="row" style="justify-content:space-between"><div><b data-en="Research & Decision Journal" data-fa="ژورنال تصمیمات و پژوهش">Research & Decision Journal</b><div class="metric-note" data-en="Read-only audit of saved signals, outcomes, historical datasets and AI decision integrity." data-fa="گزارش فقط‌خواندنی از سیگنال‌ها، نتایج، داده تاریخی و سلامت ثبت تصمیمات AI.">Read-only audit of saved signals, outcomes, historical datasets and AI decision integrity.</div></div><button class="primary" onclick="loadJournalOverview();loadAgentScorecard()" data-en="Refresh journal" data-fa="به‌روزرسانی ژورنال">Refresh journal</button></div>
<div class="grid" style="margin-top:10px">
<div class="card"><div class="label" data-en="SIGNALS SAVED" data-fa="سیگنال ثبت‌شده">SIGNALS SAVED</div><div class="value" id="jrSignals">—</div></div>
<div class="card"><div class="label" data-en="OPEN / UNRESOLVED" data-fa="باز / تعیین‌تکلیف‌نشده">OPEN / UNRESOLVED</div><div class="value" id="jrOpen">—</div></div>
<div class="card"><div class="label" data-en="DECISIONS ARCHIVED" data-fa="تصمیمات آرشیوشده">DECISIONS ARCHIVED</div><div class="value" id="jrDecisions">—</div></div>
<div class="card"><div class="label" data-en="HISTORICAL CANDLES" data-fa="کندل تاریخی">HISTORICAL CANDLES</div><div class="value" id="jrCandles">—</div></div>
<div class="card"><div class="label" data-en="FX HISTORY POINTS" data-fa="نقاط تاریخچه ارز">FX HISTORY POINTS</div><div class="value" id="jrFx">—</div></div>
<div class="card"><div class="label" data-en="JOURNAL INTEGRITY" data-fa="سلامت ژورنال">JOURNAL INTEGRITY</div><div class="value" id="jrIntegrity">—</div></div><div class="card"><div class="label" data-en="DECISION DATA QUALITY" data-fa="کیفیت داده تصمیمات">DECISION DATA QUALITY</div><div class="value warn" id="jrQuality">—</div></div>
</div>
<div class="card wide" style="margin-top:10px"><b data-en="Outcome Statistics" data-fa="آمار نتایج">Outcome Statistics</b><div id="jrStats" class="status" style="margin-top:8px">—</div></div>
<div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="AI Agent Reliability Scorecard" data-fa="ارزیابی اعتبار Agentهای هوش مصنوعی">AI Agent Reliability Scorecard</b><button onclick="loadAgentScorecard()" data-en="Refresh scorecard" data-fa="به‌روزرسانی امتیازها">Refresh scorecard</button></div><div id="agentScoreNote" class="status" style="margin-top:8px">Scorecard has not been loaded.</div><div class="scroll"><table><thead><tr><th data-en="Horizon" data-fa="افق">Horizon</th><th data-en="Agent" data-fa="عامل">Agent</th><th data-en="Samples" data-fa="نمونه">N</th><th data-en="UTC day blocks" data-fa="بلوک روزانه UTC">UTC day blocks</th><th data-en="Block Acc." data-fa="دقت بلوکی">Block Acc.</th><th data-en="Accuracy" data-fa="دقت">Accuracy</th><th data-en="Brier" data-fa="خطای Brier">Brier</th><th data-en="Confidence" data-fa="اعتماد">Conf.</th><th data-en="95% LCB (Wilson)" data-fa="حد پایین ۹۵٪ (ویلسون)">95% LCB (Wilson)</th><th data-en="MBB 95% CI" data-fa="بازه اطمینان MBB ۹۵٪">MBB 95% CI</th><th data-en="P(Acc. &gt; 50%)" data-fa="احتمال دقت بالای ۵۰٪">P(Acc. &gt; 50%)</th><th data-en="Bootstrap" data-fa="وضعیت بوت‌استرپ">Bootstrap</th><th data-en="Rank" data-fa="رتبه">Rank</th></tr></thead><tbody id="agentScoreRows"><tr><td colspan="13">—</td></tr></tbody></table></div><div class="metric-note" data-en="Advisory only. Requires 100 resolved forecasts and 30 distinct UTC day blocks per agent/horizon. Wilson bounds use day blocks. Moving-block bootstrap (3 contiguous UTC days) reports an exploratory interval; missing days are never bridged. Bootstrap does not affect ranking or execution." data-fa="صرفاً پژوهشی. برای هر عامل/افق، ۱۰۰ پیش‌بینی حل‌شده و ۳۰ بلوک روزانه UTC لازم است. بازه Bootstrap از بلوک‌های ۳روزه متوالی محاسبه می‌شود و روزهای مفقود را به هم وصل نمی‌کند؛ در رتبه‌بندی یا اجرای معامله دخالت ندارد.">Advisory only. Requires 100 resolved forecasts and 30 distinct UTC day blocks per agent/horizon. Wilson bounds use day blocks. Moving-block bootstrap (3 contiguous UTC days) reports an exploratory interval; missing days are never bridged. Bootstrap does not affect ranking or execution.</div></div>
<div class="card wide" style="margin-top:10px"><b data-en="Historical Data Inventory" data-fa="فهرست داده‌های تاریخی">Historical Data Inventory</b><div id="jrDataset" class="status" style="margin-top:8px">—</div></div>
<div class="card wide" style="margin-top:10px"><b data-en="Recent Signals" data-fa="سیگنال‌های اخیر">Recent Signals</b><div class="scroll"><table><thead><tr><th>Symbol</th><th>Timeframe</th><th>Side</th><th>Status</th><th>Outcome</th><th>R</th></tr></thead><tbody id="jrRows"><tr><td colspan="6">No journal loaded</td></tr></tbody></table></div><div id="jrNote" class="status">Journal has not been loaded.</div></div>
<div class="metric-note" data-en="Historical statistics are research diagnostics, not a guarantee. Outcomes may omit exchange fees, slippage, funding, liquidity, latency and partial fills." data-fa="آمار تاریخی صرفاً ابزار پژوهش است؛ ممکن است کارمزد، لغزش، فاندینگ، نقدینگی، تأخیر و اجرای ناقص را پوشش ندهد.">Historical statistics are research diagnostics, not a guarantee. Outcomes may omit exchange fees, slippage, funding, liquidity, latency and partial fills.</div>
</section>
<section id="scanner" class="hidden"><div class="card wide"><div class="row" style="justify-content:space-between"><div><b data-en="USDT Perpetual Scanner" data-fa="اسکنر قراردادهای دائمی USDT">USDT Perpetual Scanner</b><div class="muted" data-en="Ranked contracts · live public exchange feed" data-fa="رتبه‌بندی قراردادها · خوراک عمومی صرافی">Ranked contracts · live public exchange feed</div></div><button class="primary" onclick="loadScanner()" data-en="Refresh scanner" data-fa="به‌روزرسانی اسکنر">Refresh scanner</button></div></div><div class="card wide" style="margin-top:10px"><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Last" data-fa="آخرین">Last</th><th data-en="24h %" data-fa="تغییر ۲۴ساعته٪">24h %</th><th data-en="Turnover" data-fa="گردش معاملات">Turnover</th><th data-en="Open Interest USD" data-fa="ارزش موقعیت باز">Open Interest USD</th><th data-en="Spread" data-fa="اسپرد">Spread</th><th data-en="Funding" data-fa="فاندینگ">Funding</th><th data-en="Quality" data-fa="کیفیت بازار">Quality</th><th data-en="Risk" data-fa="ریسک">Risk</th><th data-en="Level" data-fa="سطح">Level</th><th data-en="Research Gate" data-fa="دروازه پژوهش">Research Gate</th></tr></thead><tbody id="scanRows"><tr><td colspan="11" data-en="Press Refresh scanner" data-fa="برای به‌روزرسانی اسکنر را اجرا کنید">Press Refresh scanner</td></tr></tbody></table></div><div id="scannerCoverage" class="metric-note" data-en="Scores are heuristics, not predictions. Bitget OI USD is estimated from holdings × last price. Coverage depends on API availability." data-fa="امتیازها ابتکاری‌اند، نه پیش‌بینی. ارزش دلاری OI در Bitget از مقدار قرارداد × قیمت آخر تخمین زده می‌شود. پوشش به دسترسی API وابسته است.">Scores are transparent heuristics, not predictions. Coverage depends on exchange API availability.</div></div><div class="grid" style="margin-top:10px"><div class="card wide"><b data-en="Higher market-quality / liquidity candidates" data-fa="ارزهای با کیفیت بازار و نقدشوندگی بالاتر">Higher market-quality / liquidity candidates</b><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Quality score" data-fa="امتیاز کیفیت بازار">Quality score</th><th data-en="Turnover" data-fa="گردش">Turnover</th><th data-en="24h change" data-fa="تغییر ۲۴ساعته">24h change</th></tr></thead><tbody id="valuableRows"><tr><td colspan="4">—</td></tr></tbody></table></div></div><div class="card wide"><b data-en="Highest-risk contracts" data-fa="قراردادهای پرریسک‌تر">Highest-risk contracts</b><div class="scroll"><table><thead><tr><th data-en="Symbol" data-fa="نماد">Symbol</th><th data-en="Risk score" data-fa="امتیاز ریسک">Risk score</th><th data-en="Risk factors" data-fa="عوامل ریسک">Risk factors</th><th data-en="Funding" data-fa="فاندینگ">Funding</th></tr></thead><tbody id="riskRows"><tr><td colspan="4">—</td></tr></tbody></table></div></div></div></section>
<section id="risk" class="hidden"><div class="card wide"><b data-en="Hypothetical Position Risk Calculator" data-fa="محاسبه‌گر فرضی ریسک پوزیشن">Hypothetical Position Risk Calculator</b><div class="metric-note" id="riskSymbol">Symbol: —</div><div class="muted" data-en="Educational estimate only · no orders · no liquidation guarantee" data-fa="صرفاً برآورد آموزشی · بدون ارسال سفارش · بدون تضمین قیمت لیکوییدیشن">Educational estimate only · no orders · no liquidation guarantee</div><div class="row" style="margin-top:8px"><button onclick="loadRiskTiers(document.getElementById('symbol').value)" data-en="Load exchange risk tiers" data-fa="دریافت سطوح ریسک صرافی">Load exchange risk tiers</button></div><div class="metric-note" id="riskTierInfo">Exchange risk tiers not loaded. Manual MMR is illustrative only.</div></div><div class="grid" style="margin-top:10px"><div class="card"><div class="label" data-en="SIDE" data-fa="جهت پوزیشن">SIDE</div><select id="side"><option value="long" data-en="Long" data-fa="خرید (Long)">Long</option><option value="short" data-en="Short" data-fa="فروش (Short)">Short</option></select></div><div class="card"><div class="label" data-en="LEVERAGE (X)" data-fa="اهرم (X)">LEVERAGE (X)</div><input id="lev" type="number" oninput="selectRiskTier()" min="1" max="150" step="1" value="5"></div><div class="card"><div class="label" data-en="ENTRY PRICE" data-fa="قیمت ورود">ENTRY PRICE</div><input id="entry" type="number" oninput="selectRiskTier()" min="0" step="any" placeholder="Entry" data-placeholder-en="Entry" data-placeholder-fa="قیمت ورود"></div><div class="card"><div class="label" data-en="MARK PRICE" data-fa="قیمت مارک">MARK PRICE</div><input id="markInput" type="number" oninput="selectRiskTier()" min="0" step="any" placeholder="Mark" data-placeholder-en="Mark" data-placeholder-fa="قیمت مارک"></div><div class="card"><div class="label" data-en="POSITION SIZE (USDT)" data-fa="اندازه پوزیشن (USDT)">POSITION SIZE (USDT)</div><input id="notional" type="number" min="0" step="any" value="1000" oninput="selectRiskTier()"></div><div class="card"><div class="label" data-en="MAINTENANCE MARGIN %" data-fa="مارجین نگهداری٪">MAINTENANCE MARGIN %</div><input id="mmr" type="number" min="0.1" max="20" step="0.1" value="0.5"></div></div><button class="primary" style="width:100%;margin-top:10px" onclick="calcRisk()" data-en="Calculate risk" data-fa="محاسبه ریسک">Calculate risk</button><div class="grid" style="margin-top:10px"><div class="card"><div class="label" data-en="UNREALIZED PNL (EST.)" data-fa="سود و زیان تحقق‌نیافته (تخمینی)">UNREALIZED PNL (EST.)</div><div class="value" id="pnl">—</div></div><div class="card"><div class="label" data-en="DISTANCE TO EST. LIQUIDATION" data-fa="فاصله تا لیکوییدیشن تخمینی">DISTANCE TO EST. LIQUIDATION</div><div class="value" id="liqdist">—</div></div><div class="card wide"><div class="label" data-en="RISK NOTE" data-fa="توضیحات ریسک">RISK NOTE</div><div id="risknote" class="status" data-en="Enter position assumptions. Actual liquidation depends on exchange risk tier, fees, funding, margin mode and account equity." data-fa="فرضیات پوزیشن را وارد کنید. لیکوییدیشن واقعی به سطح ریسک صرافی، کارمزد، فاندینگ، حالت مارجین و موجودی حساب وابسته است.">Enter position assumptions. Actual liquidation depends on exchange risk tier, fees, funding, margin mode and account equity.</div></div></div></section>
<section id="system" class="hidden"><div class="card wide" style="margin-bottom:10px;border-color:#8b5a36"><div class="row" style="justify-content:space-between"><div><b data-en="Paper Safety · Emergency Stop" data-fa="ایمنی معاملات آزمایشی · توقف اضطراری">Paper Safety · Emergency Stop</b><div class="metric-note" data-en="Default: PAPER enabled, emergency stop released. Turning it ON blocks new paper entries; existing paper positions remain monitored. Live orders are never enabled." data-fa="پیش‌فرض: اجرای آزمایشی فعال و توقف اضطراری آزاد است. با روشن‌کردن توقف، ورودهای آزمایشی جدید مسدود می‌شوند؛ پوزیشن‌های موجود همچنان پایش می‌شوند. سفارش واقعی هرگز فعال نمی‌شود.">Default: PAPER enabled, emergency stop released. Turning it ON blocks new paper entries; existing paper positions remain monitored. Live orders are never enabled.</div></div><span id="paperKillBadge" class="pill warn">Loading safety state…</span></div><div class="row" style="margin-top:10px"><button id="paperKillButton" class="primary" onclick="togglePaperKillSwitch()" data-en="Engage emergency stop" data-fa="فعال‌کردن توقف اضطراری">Engage emergency stop</button><button onclick="loadPaperSafety()" data-en="Refresh status" data-fa="به‌روزرسانی وضعیت">Refresh status</button></div><div id="paperKillDetail" class="status" style="margin-top:8px">Paper safety state not loaded.</div></div><div class="grid"><div class="card"><div class="label" data-en="SERVER" data-fa="سرور">SERVER</div><div class="value good" id="sysStatus">—</div></div><div class="card"><div class="label" data-en="LIVE TRADING" data-fa="معاملات واقعی">LIVE TRADING</div><div class="value bad" data-en="DISABLED" data-fa="غیرفعال">DISABLED</div></div><div class="card"><div class="label" data-en="RUNTIME" data-fa="محیط اجرا">RUNTIME</div><div class="value" id="runtime">Android</div></div><div class="card"><div class="label" data-en="CACHE TTL" data-fa="مدت اعتبار کش">CACHE TTL</div><div class="value" data-en="30 sec" data-fa="۳۰ ثانیه">30 sec</div></div><div class="card"><div class="label" data-en="STORAGE" data-fa="فضای ذخیره‌سازی">STORAGE</div><div class="value warn" id="storageStatus">Checking…</div><div class="metric-note" id="storageFree">—</div></div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="AI API CONFIGURATION · GEMINI / OPENAI / CLAUDE" data-fa="تنظیمات API هوش مصنوعی · Gemini / OpenAI / Claude">AI API CONFIGURATION · GEMINI</b><span id="apiConfigState" class="pill warn">Not configured</span></div><div class="metric-note" data-en="Provider keys are encrypted using a device-local key and are never returned to the browser. Connection testing checks the provider model catalogue. AI remains disabled after saving." data-fa="کلید ارائه‌دهنده در مخزن محلی مشترک رمزگذاری می‌شود و هرگز به مرورگر بازگردانده نمی‌شود. آزمایش اتصال، فهرست مدل‌های حساب را بررسی می‌کند. پس از ذخیره، AI غیرفعال می‌ماند.">AI API keys are encrypted in the shared local vault and never returned to the browser. AI remains disabled after saving.</div><div class="grid" style="margin-top:10px"><div class="field"><div class="label" data-en="AI API PROVIDER" data-fa="ارائه‌دهنده API هوش مصنوعی">AI API PROVIDER</div><select id="aiApiProvider"><option value="gemini">Google Gemini</option><option value="openai">OpenAI</option><option value="anthropic">Anthropic Claude</option><option value="none">Disabled · no AI calls</option></select></div><div class="field"><div class="label" data-en="FUTURES DATA API PRIORITY" data-fa="اولویت API داده فیوچرز">FUTURES DATA API PRIORITY</div><select id="futuresApiPreference"><option value="auto">Auto failover · Bitget → OKX → Bybit</option><option value="bitget">Bitget first</option><option value="okx">OKX first</option><option value="bybit">Bybit first</option></select></div><div class="field wide"><div class="label" data-en="SELECTED PROVIDER API KEY" data-fa="کلید API ارائه‌دهنده انتخاب‌شده">SELECTED PROVIDER API KEY</div><input id="aiApiKey" type="password" autocomplete="new-password" placeholder="Paste API key here" data-placeholder-en="Paste API key here" data-placeholder-fa="کلید API را اینجا وارد کنید"></div><div class="field"><div class="label" data-en="MODEL ID" data-fa="شناسه مدل">MODEL ID</div><input id="aiModel" type="text" list="aiModelOptions" autocomplete="off" placeholder="Enter a model ID"><datalist id="aiModelOptions"></datalist></div></div><div class="row" style="margin-top:10px"><button id="testApiConnection" onclick="testApiConnection()" data-en="Test connection" data-fa="آزمایش اتصال">Test connection</button><button class="primary" id="saveApiSettings" onclick="saveApiSettings()" data-en="Encrypt & save API" data-fa="رمزگذاری و ذخیره API">Encrypt & save API</button><button id="migrateLegacyAiKeys" onclick="migrateLegacyAiKeys()" data-en="Migrate legacy .env keys" data-fa="انتقال کلیدهای قدیمی .env">Migrate legacy .env keys</button><button onclick="refreshApiSettings()" data-en="Refresh status" data-fa="به‌روزرسانی وضعیت">Refresh status</button></div><div id="apiConfigNote" class="status" style="margin-top:9px">Settings are protected by LAN authentication and same-device access controls. Vault encryption key is managed locally on this Android device.</div><div class="metric-note warn" data-en="Open this dashboard on the same Android device running Atlas before changing API credentials. Never enter exchange keys with trading or withdrawal permissions. AI execution remains disabled." data-fa="برای تغییر کلیدها داشبورد را روی همان دستگاه اندرویدی اجراکننده Atlas باز کنید. کلید صرافی با مجوز معامله یا برداشت وارد نکنید. اجرای AI همچنان غیرفعال است.">Open settings on the Android host itself. Never grant exchange keys trading or withdrawal permissions. AI execution remains disabled.</div></div><div class="card wide" style="margin-top:10px"><div class="row" style="justify-content:space-between"><b data-en="EXCHANGE API CREDENTIALS" data-fa="کلیدهای API صرافی‌ها">EXCHANGE API CREDENTIALS</b><span id="exchangeConfigState" class="pill warn">Not configured</span></div><div class="metric-note" data-en="Credentials are encrypted at rest using a private key stored locally on this Android device. Use API keys with READ-ONLY permissions; disable trading and withdrawals/IP whitelist where available. No orders, transfers or withdrawals are performed by this panel." data-fa="اعتبارنامه‌ها در یک مخزن جداگانه رمزگذاری می‌شوند. فقط کلید با مجوز READ-ONLY بسازید؛ معامله و برداشت را غیرفعال و محدودیت IP را فعال کنید. این بخش هیچ سفارش، انتقال یا برداشتی انجام نمی‌دهد.">Credentials are encrypted at rest using a private key stored locally on this Android device. Use READ-ONLY API keys only.</div><div class="grid" style="margin-top:10px"><div class="field"><div class="label" data-en="EXCHANGE" data-fa="صرافی">EXCHANGE</div><select id="exchangeCredentialProvider" onchange="onExchangeProviderChange()"><option value="bitget">Bitget USDT Futures</option><option value="okx">OKX</option><option value="bybit">Bybit</option><option value="nobitex">Nobitex</option><option value="ramzinex">Ramzinex</option></select></div><div class="field"><div class="label" data-en="API KEY / TOKEN" data-fa="API Key / Token">API KEY / TOKEN</div><input id="exchangeApiKey" type="password" autocomplete="new-password" placeholder="Exchange API key"></div><div class="field"><div class="label" data-en="API SECRET" data-fa="API Secret">API SECRET</div><input id="exchangeApiSecret" type="password" autocomplete="new-password" placeholder="Exchange API secret"></div><div class="field" id="exchangePassphraseField"><div class="label" data-en="API PASSPHRASE" data-fa="عبارت عبور API">API PASSPHRASE</div><input id="exchangeApiPassphrase" type="password" autocomplete="new-password" placeholder="Required by Bitget / OKX"></div></div><div class="row" style="margin-top:10px"><button id="testExchangeConnection" onclick="testExchangeConnection()" data-en="Test read-only access" data-fa="آزمایش دسترسی فقط‌خواندنی">Test read-only access</button><button class="primary" id="saveExchangeCredentials" onclick="saveExchangeCredentials()" data-en="Encrypt & save" data-fa="رمزگذاری و ذخیره">Encrypt & save</button><button id="deleteExchangeCredentials" onclick="deleteExchangeCredentials()" data-en="Delete saved key" data-fa="حذف کلید ذخیره‌شده">Delete saved key</button><button onclick="refreshExchangeStatus()" data-en="Refresh status" data-fa="به‌روزرسانی وضعیت">Refresh status</button></div><div id="exchangeConfigNote" class="status" style="margin-top:9px">No exchange credentials loaded.</div><div class="metric-note warn" data-en="Important: Bitget / OKX / Bybit can be checked with read-only account endpoints. Nobitex remains storage-only until its authenticated account contract is verified; Ramzinex supports read-only account verification and wallet balances. Keys are not connected to agent execution or order placement." data-fa="مهم: دسترسی Bitget / OKX / Bybit با endpoint حساب فقط‌خواندنی بررسی می‌شود. Nobitex تا تأیید قرارداد حساب فقط ذخیره می‌شود؛ اتصال حساب و موجودی فقط‌خواندنی Ramzinex فعال است. کلیدها به اجرای Agent یا ثبت سفارش متصل نیستند.">Read-only verification is supported for selected exchanges only; no order endpoints are exposed.</div></div><div class="card wide" style="margin-top:10px"><div class="label" data-en="SYSTEM DIAGNOSTICS" data-fa="عیب‌یابی سیستم">SYSTEM DIAGNOSTICS</div><div id="diagnostics" class="status">Loading…</div></div></section><div class="footer" data-en="Atlas Android · Encrypted API vault · No order routes · Paper / read-only mode" data-fa="Atlas اندروید · مخزن رمزگذاری‌شده API · بدون مسیر سفارش · حالت آزمایشی و فقط‌خواندنی">Atlas Android · No API keys · No order routes · Paper / read-only mode</div></main><script>
const $=id=>document.getElementById(id);let atlasLanguage='en';let displayCurrency='USD';function setCurrencyMode(mode){displayCurrency=['USD','TOMAN','IRR'].includes(mode)?mode:'USD';try{localStorage.setItem('atlas-currency',displayCurrency)}catch(e){}$('currencyMode').value=displayCurrency;refreshDisplayedCurrency()}function refreshDisplayedCurrency(){if(current){const p=current.price||{},m=current.metrics||{};$('mark').textContent=fmtQuote(p.mark_price);$('last').textContent=fmtQuote(p.last_price);$('index').textContent=fmtQuote(p.index_price);$('turnover').textContent=fmtQuote(m.turnover_24h,0)}if(typeof scannerData!=='undefined'&&scannerData)renderScanner();if(window.scannedPredictive)loadPredictiveScanner();if(document.querySelector('[data-tab=treasury].active'))loadTreasury();if($('pnl'))calcRisk();if(typeof loadPrediction==='function'&&current)loadPrediction();if(typeof loadBook==='function'&&current)loadBook();}function setLanguage(lang){atlasLanguage=lang==='fa'?'fa':'en';document.documentElement.lang=atlasLanguage;document.body.dir=atlasLanguage==='fa'?'rtl':'ltr';document.querySelectorAll('[data-en][data-fa]').forEach(el=>{el.textContent=el.dataset[atlasLanguage]});document.querySelectorAll('option[data-en][data-fa]').forEach(el=>{el.textContent=el.dataset[atlasLanguage]});if(typeof scannerData!=='undefined'&&scannerData)renderScanner();document.querySelectorAll('[data-placeholder-en]').forEach(el=>{el.placeholder=el.dataset['placeholder'+(atlasLanguage==='fa'?'Fa':'En')]});$('language').value=atlasLanguage;try{localStorage.setItem('atlas-language',atlasLanguage)}catch(e){}if(typeof updateFxRate==='function')updateFxRate();refreshDisplayedCurrency()}
let current=null;
async function updateFxRate(){try{const fx=await api('/api/fx-rate');tomanRate=Number(fx.rate_toman);if(!Number.isFinite(tomanRate)||tomanRate<=0)tomanRate=null;const fxbox=$('fxRate');if(fxbox){const status=fx.status||'unknown';const statusLabels={multi_source:atlasLanguage==='fa'?'چندمنبعی (زمان بازار تأییدنشده)': 'Multi-source (market time unverified)',two_sources:atlasLanguage==='fa'?'دو منبع · محدود':'Two sources · degraded',single_source:atlasLanguage==='fa'?'تک‌منبع · هشدار':'Single source · caution',unavailable:atlasLanguage==='fa'?'ناموجود':'Unavailable'};fxbox.textContent=(atlasLanguage==='fa'?'نرخ تبدیل USDT: ':'USDT conversion: ')+(tomanRate?tomanRate.toLocaleString(atlasLanguage==='fa'?'fa-IR':'en-US')+(atlasLanguage==='fa'?' تومان':' Toman'):'Unavailable')+' · '+(fx.source_count||0)+' '+(atlasLanguage==='fa'?'منبع':'sources')+' · '+(statusLabels[status]||status);fxbox.className='sub '+(status==='multi_source'?'good':status==='unavailable'?'bad':'warn');if(!tomanRate)fxbox.textContent+=' · '+(atlasLanguage==='fa'?'نمایش مبالغ به USDT بازگشته است':'Amounts remain in USDT until FX is available');if(fx.divergence_pct!=null&&fx.divergence_pct>0.75)fxbox.textContent+=' · '+(atlasLanguage==='fa'?'اختلاف منابع ':'source spread ')+Number(fx.divergence_pct).toFixed(2)+'%';const detail=$('fxSources');if(detail){detail.textContent=((fx.sources||fx.active_sources||[]).map(q=>q.provider+': '+Number(q.rate_toman).toLocaleString(atlasLanguage==='fa'?'fa-IR':'en-US')+(atlasLanguage==='fa'?' تومان':' Toman')).join(' · ')||((atlasLanguage==='fa'?'منبع فعال وجود ندارد':'No active source')))+' · '+(atlasLanguage==='fa'?'زمان منبع مشخص ':'source timestamp known ')+(fx.source_time_known_count||0)+'/'+((fx.sources||fx.active_sources||[]).length)+(Object.keys(fx.errors||{}).length?' · '+Object.keys(fx.errors).join(', '):'');}}return fx}catch(e){tomanRate=null;const fxbox=$('fxRate');if(fxbox){fxbox.textContent=atlasLanguage==='fa'?'نرخ تتر در دسترس نیست':'USDT rate unavailable';fxbox.className='sub bad'}return null}}document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>{document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x===b));['market','treasury','scanner','risk','journal','system'].forEach(x=>$(x).classList.toggle('hidden',x!==b.dataset.tab));if(b.dataset.tab==='treasury')loadTreasury();if(b.dataset.tab==='scanner'&&!window.scanned)loadScanner();if(b.dataset.tab==='journal'){loadJournalOverview();loadAgentScorecard();loadSignalHistory();}if(b.dataset.tab==='system'){refreshApiSettings();refreshExchangeStatus()}}));
async function api(path){let r=await fetch(path,{cache:'no-store'});let d=await r.json();if(!r.ok)throw Error(d.error||'HTTP '+r.status);return d}
async function loadPaperFleetTreasury(){
 const status=$('paperFleetStatus'),rows=$('trPaperBots'),note=$('paperFleetNote');
 try{
  const d=await api('/api/bot-fleet');
  const bots=Array.isArray(d.bots)?d.bots:[];
  const perf=d.performance_summary||{};
  $('paperTotalCapital').textContent=perf.allocated_capital==null?'N/A':fmtQuote(perf.allocated_capital,2);
  $('paperRealizedNet').textContent=perf.realized_net_pnl==null?'N/A':fmtQuote(perf.realized_net_pnl,2);
  $('paperOpenMtm').textContent=perf.open_mtm_net_pnl==null?'N/A':fmtQuote(perf.open_mtm_net_pnl,2);
  $('paperCombinedPnl').textContent=perf.combined_pnl_before_open_exit_costs==null?'N/A':fmtQuote(perf.combined_pnl_before_open_exit_costs,2);
  $('paperWinRate').textContent=perf.win_rate==null?'N/A':(Number(perf.win_rate)*100).toFixed(2)+'%';
  $('paperProfitFactor').textContent=perf.profit_factor==null?(perf.profit_factor_status==='NO_LOSSES_IN_SAMPLE'?'∞*':'N/A'):Number(perf.profit_factor).toFixed(3);
  $('paperExpectancy').textContent=perf.expectancy_per_trade==null?'N/A':fmtQuote(perf.expectancy_per_trade,3);
  $('paperMaxDd').textContent=perf.max_drawdown_abs==null?'N/A':fmtQuote(perf.max_drawdown_abs,2)+' · '+(perf.max_drawdown_pct_of_peak==null?'N/A':(Number(perf.max_drawdown_pct_of_peak)*100).toFixed(2)+'%');
  $('paperFeesFunding').textContent=perf.fees_paid==null||perf.funding_paid_net==null?'N/A':fmtQuote(perf.fees_paid,2)+' / '+fmtQuote(perf.funding_paid_net,2);
  $('paperPerformanceStatus').textContent=(perf.status||'UNKNOWN')+' · '+(perf.closed_trades==null?'N/A':perf.closed_trades)+' closed · '+(perf.open_positions??'N/A')+' open · Profitability: '+(perf.profitability_validation||'NOT_VALIDATED')+' · '+(perf.open_mtm_cost_basis||'');
  $('paperPerformanceStatus').className='metric-note '+(perf.status==='AVAILABLE_NOT_VALIDATED'?'warn':'bad');
  const advisor=d.adaptive_capital_advisor||{};
  const advisorRows=Array.isArray(advisor.recommendations)?advisor.recommendations:[];
  const blockedReasons=[...new Set(advisorRows.flatMap(x=>Array.isArray(x.reasons)?x.reasons:[]))].slice(0,6);
  $('paperCapitalAdvisorStatus').textContent=atlasLanguage==='fa'?((advisor.status==='BLOCKED_NO_ELIGIBLE_BOTS'?'مسدود · ':'وضعیت · ')+(advisor.eligible_bot_count||0)+'/'+(advisor.bot_count||0)+' واجد شرایط'):((advisor.status||'UNKNOWN')+' · '+(advisor.eligible_bot_count||0)+'/'+(advisor.bot_count||0)+' eligible');
  $('paperCapitalAdvisorStatus').className='value '+(advisor.eligible_bot_count>0?'warn':'bad');
  $('paperCapitalAdvisorNote').textContent=(atlasLanguage==='fa'?'پیشنهاد فقط‌خواندنی؛ سرمایه فعلی تغییر نمی‌کند. حداقل معاملات بسته: ':'Read-only recommendation; configured capital is never changed. Minimum closed trades: ')+(advisor.minimum_closed_trades??'N/A')+' · '+(blockedReasons.join(', ')||'No eligible bot evidence')+' · '+(advisor.persisted===false?'NOT PERSISTED':'PERSISTENCE UNKNOWN');
  if(!bots.length){
   rows.innerHTML='<tr><td colspan="8">'+(atlasLanguage==='fa'?'هنوز رباتی در Registry ثبت نشده است':'No paper bots registered')+'</td></tr>';
  }else{
   rows.innerHTML=bots.map(b=>{
    const policy=b.allocation_policy||{},perf=b.performance||{},mtm=b.mark_to_market||{};
    const capital=Number(policy.capital_quote),realized=Number(perf.net_pnl||0),floating=Number(mtm.unrealized_net_pnl||0);
    const capitalKnown=Number.isFinite(capital)&&capital>0;
    const pnlKnown=!!b.performance;
    const equity=capitalKnown&&pnlKnown?capital+realized+floating:null;
    const dd=Number(perf.max_drawdown_abs);
    const marks=mtm.open_count?((mtm.marks_fresh===true?'FRESH':'STALE '+(mtm.stale_mark_count??'?'))):'N/A';
    return '<tr><td>'+escapeText(b.bot_id)+'</td><td>'+ (capitalKnown?fmtQuote(capital,2):'—')+'</td><td>'+(pnlKnown?fmtQuote(realized,2):'—')+'</td><td>'+(b.mark_to_market?fmtQuote(floating,2):'—')+'</td><td>'+(equity===null?'—':fmtQuote(equity,2))+'</td><td>'+(Number.isFinite(dd)?fmtQuote(dd,2):'—')+'</td><td>'+escapeText(marks)+'</td></tr>';
   }).join('');
  }
  const ready=d.fleet_configuration_ready===true;
  status.textContent=(d.bot_count||0)+' '+(atlasLanguage==='fa'?'ربات · ':'bot(s) · ')+(ready?'CONFIGURED':'NOT CONFIGURED');
  status.className='pill '+(ready?'good':'warn');
  const roleNote=bots.length?'':(atlasLanguage==='fa'?'۱۵ متخصص تحلیل و پیش‌بینی، ربات مستقل معامله‌گر نیستند؛ تا زمان تعریف Bot Profile، تخصیص سرمایه و Paper Ledger، سودوزیان ربات‌ها قابل محاسبه نیست.':'The 15 analysis/forecast specialists are not independent trading bots. Bot PnL stays N/A until versioned bot profiles, capital allocations and a paper ledger are configured.');
  note.textContent='Mode: '+(d.mode||'PAPER_ONLY')+' · Registry: '+(d.registry_configured?'present':'missing')+' · Allocation policy: '+(d.allocation_policy_status||'missing')+' · Ledger: '+(d.ledger_configured?'present':'not initialized')+' · Dispatch: '+(d.dispatch_enabled?'enabled':'disabled')+' · Performance: '+(perf.status||'UNKNOWN')+' · '+roleNote+' · '+(d.note||'');
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'در دسترس نیست':'UNAVAILABLE';status.className='pill bad';
  rows.innerHTML='<tr><td colspan="8">'+escapeText(e.message)+'</td></tr>';
  note.textContent='Paper fleet inventory could not be verified.';
 }
}
async function loadHistoricalBackfill(){
 const status=$('historicalBackfillStatus'),rows=$('historicalBackfillRows'),note=$('historicalBackfillNote');
 if(!status||!rows||!note)return;
 status.textContent=atlasLanguage==='fa'?'در حال بررسی پوشش ۱۶۸ ساعت گذشته…':'Checking the last 168 hours of source-isolated candles…';
 try{
  const d=await api('/api/historical-backfill-status');
  const items=Array.isArray(d.reports)?d.reports:[];
  status.textContent=(atlasLanguage==='fa'?'کامل: ':'Complete: ')+(d.complete_count??0)+'/'+items.length+' · '+(atlasLanguage==='fa'?'ناقص: ':'Partial: ')+(d.partial_count??0)+' · '+(atlasLanguage==='fa'?'مفقود: ':'Missing: ')+(d.missing_count??0)+' · '+(atlasLanguage==='fa'?'منبع: ':'Source: ')+(d.source||'—')+' · '+(atlasLanguage==='fa'?'تعارض قرنطینه: ':'Quarantined: ')+(d.conflict_count??0)+' · '+(atlasLanguage==='fa'?'مجوز اجرا: خیر':'Execution: NOT AUTHORIZED');
  status.className='metric-note '+((d.complete_count||0)===items.length&&items.length?'warn':'bad');
  rows.innerHTML=items.map(x=>{
   const age=x.age_seconds==null?'—':(Number(x.age_seconds)<60?Number(x.age_seconds).toFixed(0)+'s':(Number(x.age_seconds)/60).toFixed(1)+'m');
   const history=atlasLanguage==='fa'?({COMPLETE:'کامل',PARTIAL:'ناقص',MISSING:'مفقود'}[x.history_status]||x.history_status):x.history_status;
   const fresh=atlasLanguage==='fa'?({FRESH:'تازه',STALE:'کهنه',UNAVAILABLE:'ناموجود'}[x.freshness]||x.freshness):x.freshness;
   return '<tr><td>'+escapeText(x.symbol||'—')+'</td><td>'+escapeText(x.timeframe||'—')+'</td><td>'+escapeText(x.source||'—')+'</td><td>'+(x.observed_closed_bars??0)+' / '+(x.expected_bars??'—')+'</td><td>'+Number(x.coverage_pct||0).toFixed(2)+'%</td><td>'+(x.missing_intervals??'—')+'</td><td>'+(x.conflict_count??0)+'</td><td>'+age+'</td><td>'+escapeText(history+' / '+fresh)+'</td></tr>';
  }).join('')||'<tr><td colspan="9">No historical candle data</td></tr>';
  note.textContent=(atlasLanguage==='fa'?'پنجره: ':'Window: ')+(d.requested_hours||168)+'h · '+(d.as_of||'')+' · '+(atlasLanguage==='fa'?'این گزارش فقط OHLCV هم‌منبع را می‌سنجد؛ کندل‌های متعارض قرنطینه و حذف می‌شوند. L2، Mark، Funding و مجوز اجرا مستقل هستند.':'This report measures same-source OHLCV only; quarantined revisions are excluded. L2, Mark, Funding and execution authorization are independent gates.')+' · Dispatch disabled.';
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'وضعیت تاریخچه در دسترس نیست':'HISTORICAL COVERAGE UNAVAILABLE';status.className='metric-note bad';
  rows.innerHTML='<tr><td colspan="9">'+escapeText(e.message)+'</td></tr>';
  note.textContent=atlasLanguage==='fa'?'کندل‌های متعارض قرنطینه و از پژوهش حذف می‌شوند؛ داده ناموجود به معنی پوشش کامل نیست.':'Conflicting candles are quarantined and excluded from research; unavailable data is never treated as complete.';
 }
}
async function loadStrategyReadiness(){
 const status=$('strategyReadinessStatus'),rows=$('strategyReadinessRows'),note=$('strategyReadinessNote');
 if(!status||!rows||!note)return;
 status.textContent=atlasLanguage==='fa'?'در حال بررسی منشأ، بسته‌بودن و تازگی کندل‌ها…':'Checking provenance, candle closure and freshness…';
 try{
  const d=await api('/api/strategy-readiness');
  const items=Array.isArray(d.candidates)?d.candidates:[];
  const ready=items.filter(x=>x.status==='READY_RESEARCH_ONLY').length;
  status.textContent=(atlasLanguage==='fa'?'آماده پژوهش: ':'Research-ready: ')+ready+'/'+items.length+' · '+(atlasLanguage==='fa'?'مجوز اجرا: خیر':'Execution: NOT AUTHORIZED');
  status.className='metric-note '+(ready?'warn':'bad');
  rows.innerHTML=items.map(x=>{
   const age=Number.isFinite(Number(x.data_age_seconds))?(Number(x.data_age_seconds)<60?Number(x.data_age_seconds).toFixed(0)+'s':(Number(x.data_age_seconds)/60).toFixed(1)+'m'):'—';
   const gate=x.status==='READY_RESEARCH_ONLY'?(atlasLanguage==='fa'?'فقط پژوهشی':'RESEARCH ONLY'):(x.status||'BLOCKED');
   const title=x.reason||x.status||'—';
   return '<tr><td>'+escapeText(x.symbol||'—')+'</td><td>'+escapeText(x.timeframe||'—')+'</td><td>'+escapeText(x.source||'—')+'</td><td>'+(x.closed_candles??'—')+'</td><td>'+age+'</td><td title="'+escapeText(title)+'">'+escapeText(gate)+'</td></tr>';
  }).join('')||'<tr><td colspan="6">No research candles found</td></tr>';
  note.textContent=(d.note||'')+' · '+(d.generated_at||'');
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'اعتبارسنجی در دسترس نیست':'READINESS UNAVAILABLE';status.className='metric-note bad';
  rows.innerHTML='<tr><td colspan="6">'+escapeText(e.message)+'</td></tr>';
  note.textContent=atlasLanguage==='fa'?'هیچ مجوزی از نبود داده استنباط نمی‌شود.':'Missing readiness data never grants authorization.';
 }
}
async function loadCostEvidence(){
 const status=$('costEvidenceStatus'),rows=$('costEvidenceRows'),note=$('costEvidenceNote');
 if(!status||!rows||!note)return;
 status.textContent=atlasLanguage==='fa'?'در حال ممیزی شواهد Futures و تفکیک منابع…':'Auditing Futures evidence and source isolation…';
 try{
  const d=await api('/api/cost-evidence');
  const items=Array.isArray(d.symbols)?d.symbols:[];
  const ready=items.filter(x=>!Array.isArray(x.reasons)||x.reasons.length===0).length;
  status.textContent=(atlasLanguage==='fa'?'وضعیت: ':'Status: ')+(d.status||'BLOCKED')+' · '+(atlasLanguage==='fa'?'آماده پوشش: ':'Coverage clear: ')+ready+'/'+items.length+' · '+(atlasLanguage==='fa'?'مجوز OOS/اجرا: خیر':'Costed OOS / execution: NOT AUTHORIZED');
  status.className='metric-note '+(ready===items.length&&items.length?'warn':'bad');
  rows.innerHTML=items.map(x=>{
   const c=x.l2_coverage||{},fund=x.funding||{},mark=x.mark_price||{},reasons=Array.isArray(x.reasons)?x.reasons:[];
   const labels=atlasLanguage==='fa'?{
    INSUFFICIENT_FORWARD_L2_DURATION:'پوشش L2 کمتر از ۱۶۸ ساعت',
    EXCESSIVE_L2_COLLECTION_GAP:'شکاف جمع‌آوری بیش از ۳۰ ثانیه',
    LOW_L2_OBSERVATION_DENSITY:'تراکم مشاهدات پایین',
    L2_CAPTURE_STALE:'داده L2 قدیمی است',
    FEE_TIER_NOT_VERIFIED:'سطح کارمزد تأیید نشده',
    SLIPPAGE_MODEL_NOT_CALIBRATED:'مدل لغزش کالیبره نشده',
    NO_AUTHORIZED_CONTIGUOUS_FUTURES_L2:'داده L2 معتبر Futures موجود نیست',
    INCOMPLETE_DEPTH_IN_L2_SAMPLE:'عمق کامل در نمونه‌های L2 تأیید نشد',
    NO_FRESH_SAME_VENUE_MARK_PRICE_IN_L2_WINDOW:'Mark Price هم‌صرافی معتبر در بازه موجود نیست',
    LOW_MARK_PRICE_OBSERVATION_DENSITY:'تراکم مشاهدات Mark Price پایین است',
    MARK_PRICE_STALE:'Mark Price کهنه است',
    REJECTED_OR_UNAUTHORIZED_L2_SNAPSHOTS:'Snapshotهای L2 نامعتبر یا غیرمجاز رد شدند',
    INSUFFICIENT_REALIZED_FUNDING_SETTLEMENT_COVERAGE:'پوشش تسویه‌های واقعی Funding ناکافی است',
    NO_DEPTH_SAMPLES_AVAILABLE:'نمونه عمق L2 موجود نیست',
    INSUFFICIENT_REALIZED_FUNDING_SETTLEMENT_COVERAGE:'پوشش تسویه‌های واقعی Funding ناکافی است',
    REJECTED_OR_UNAUTHORIZED_L2_SNAPSHOTS:'بخشی از Snapshotها رد شده‌اند',
    NO_MATCHING_VENUE_OHLCV_IN_L2_WINDOW:'کندل هم‌منبع در بازه L2 موجود نیست',
    OHLCV_GAPS_IN_CAPTURE_WINDOW:'شکاف در کندل‌ها',
    NO_REALIZED_FUNDING_HISTORY_FOR_SOURCE:'تاریخچه Funding واقعی موجود نیست'
   }:{};
   const gate=reasons.map(r=>labels[r]||r).join(' · ')||'COVERAGE_READY_RESEARCH_ONLY';
   const depthLabel=(c.depth_valid_sample_count??'—')+'/'+(c.depth_sample_count??'—');
   const snapshotLabel=(c.snapshot_count??'—')+' / '+(c.archive_snapshot_count??'—')+' · D '+depthLabel;
   const gapTitle=(atlasLanguage==='fa'?'بیشترین شکاف آرشیو: ':'Archive max gap: ')+(c.archive_max_gap_seconds==null?'—':Number(c.archive_max_gap_seconds).toFixed(1)+'s')+' · '+(atlasLanguage==='fa'?'وقفه‌های تاریخی: ':'Historical breaks: ')+(c.historical_gap_count??0);
   return '<tr><td>'+escapeText(x.symbol||'—')+'</td><td title="'+escapeText(gapTitle)+'">'+snapshotLabel+'</td><td>'+(Number.isFinite(Number(c.duration_hours))?Number(c.duration_hours).toFixed(2):'—')+'</td><td>'+(Number.isFinite(Number(c.observation_density))?(Number(c.observation_density)*100).toFixed(1)+'%':'—')+'</td><td>'+(c.max_gap_seconds===null||c.max_gap_seconds===undefined?'—':Number(c.max_gap_seconds).toFixed(1)+'s')+'</td><td>'+'L2 '+(c.latest_age_seconds===null||c.latest_age_seconds===undefined?'—':Number(c.latest_age_seconds).toFixed(1)+'s')+' · M '+(mark.latest_age_seconds===null||mark.latest_age_seconds===undefined?'—':Number(mark.latest_age_seconds).toFixed(1)+'s')+'</td><td>'+(fund.settlements_in_l2_window??'—')+' / '+(fund.realized_settlement_count??'—')+' · '+(Number.isFinite(Number(fund.window_coverage_ratio))?(Number(fund.window_coverage_ratio)*100).toFixed(0)+'%':'—')+'</td><td title="'+escapeText(gate)+'">'+escapeText(reasons.length?gate:(atlasLanguage==='fa'?'آماده پوشش پژوهشی':'COVERAGE READY'))+'</td></tr>';
  }).join('')||'<tr><td colspan="8">No Futures evidence rows found</td></tr>';
  const policy=d.policy||{};
  note.textContent=(atlasLanguage==='fa'?'منبع L2: ':'L2 source: ')+(policy.l2_source||'—')+' · '+(atlasLanguage==='fa'?'حداقل پوشش: ':'Minimum uninterrupted coverage: ')+(policy.minimum_l2_duration_hours??'—')+'h · '+(atlasLanguage==='fa'?'ساعت/تراکم/شکاف مربوط به آخرین قطعه پیوسته در پنجره اسکن محدود است؛ شمار آرشیو فقط همین پنجره را پوشش می‌دهد. عمق با نمونه‌برداری یک‌دقیقه‌ای و آخرین Snapshot بررسی می‌شود.':'Hours/density/gap describe the latest uninterrupted segment inside a bounded scan window; archive counts cover that window only. Depth is sampled every minute plus the latest snapshot.')+' · '+(atlasLanguage==='fa'?'هزینه کارمزد/لغزش هنوز تأیید و کالیبره نشده است.':'Fee tier and slippage model are not yet verified/calibrated.')+' · Fingerprint: '+(d.manifest_fingerprint||'—')+' · Execution disabled.';
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'ممیزی شواهد در دسترس نیست':'COST EVIDENCE AUDIT UNAVAILABLE';status.className='metric-note bad';
  rows.innerHTML='<tr><td colspan="8">'+escapeText(e.message)+'</td></tr>';
  note.textContent=atlasLanguage==='fa'?'در نبود شواهد، هیچ مجوزی صادر نمی‌شود.':'Missing evidence never grants authorization.';
 }
}
async function loadDepthImpact(){
 const status=$('depthImpactStatus'),rows=$('depthImpactRows'),note=$('depthImpactNote');
 if(!status||!rows||!note)return;
 status.textContent=atlasLanguage==='fa'?'در حال نمونه‌برداری عمق L2 و محاسبه اثر فوری بازار…':'Sampling L2 depth and computing immediate book impact…';
 status.className='metric-note warn';
 try{
  const d=await api('/api/depth-impact');
  const items=Array.isArray(d.symbols)?d.symbols:[];
  status.textContent=(atlasLanguage==='fa'?'وضعیت: توصیف عمق، نه کالیبراسیون لغزش':'Status: DEPTH CHARACTERIZATION, NOT SLIPPAGE CALIBRATION')+' · '+items.length+' symbols · '+(d.manifest_fingerprint||'').slice(0,16)+' · '+(atlasLanguage==='fa'?'مجوز اجرا: خیر':'Execution: DISABLED');
  status.className='metric-note warn';
  const fmt=(v)=>v===null||v===undefined?'—':Number.isFinite(Number(v))?Number(v).toFixed(3)+' bps':'—';
  const rate=(v)=>v===null||v===undefined?'—':(Number(v)*100).toFixed(1)+'%';
  rows.innerHTML=items.map(x=>{
   const n=x.notional_impact||[],a=n.find(z=>Number(z.notional_usdt)===100)||{},b=n.find(z=>Number(z.notional_usdt)===500)||{},c=n.find(z=>Number(z.notional_usdt)===1000)||{},e=n.find(z=>Number(z.notional_usdt)===2500)||{};
   return '<tr><td>'+escapeText(x.symbol||'—')+'</td><td>'+x.accepted_sample_count+'/'+x.candidate_sample_count+' · '+(Number(x.sample_span_hours||0).toFixed(1)+'h · '+(Number(x.sample_density||0)*100).toFixed(0)+'%')+'</td><td>'+fmt(a.buy_p95_impact_bps)+' / '+fmt(a.sell_p95_impact_bps)+'</td><td>'+fmt(b.buy_p95_impact_bps)+' / '+fmt(b.sell_p95_impact_bps)+'</td><td>'+rate(c.buy_fill_rate)+' / '+rate(c.sell_fill_rate)+'</td><td>'+rate(e.buy_fill_rate)+' / '+rate(e.sell_fill_rate)+'</td></tr>';
  }).join('')||'<tr><td colspan="6">No valid L2 samples</td></tr>';
  note.textContent=(atlasLanguage==='fa'?'سقف مشارکت هر سطح: ':'Per-level participation cap: ')+(d.parameters?.per_level_participation_cap??0.1)+' · '+(atlasLanguage==='fa'?'اثر قیمت از VWAP عمق قابل مشاهده نسبت به Mid محاسبه شده؛ لغزش واقعی، تأخیر، صف سفارش، هزینه و فاندینگ لحاظ نشده‌اند.':'Impact is visible-depth VWAP versus mid. Realized fills, latency, queue position, fees and funding are excluded.')+' · '+(atlasLanguage==='fa'?'برای کالیبراسیون واقعی به Fillهای واقعی و تطبیق‌شده نیاز است.':'Actual matched execution fills are required for realized slippage calibration.')+' · Read-only.';
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'توصیف اثر عمق در دسترس نیست':'DEPTH IMPACT REPORT UNAVAILABLE';status.className='metric-note bad';
  rows.innerHTML='<tr><td colspan="6">'+escapeText(e.message)+'</td></tr>';
  note.textContent='Missing depth evidence never grants authorization.';
 }
}
async function loadCostedReplay(){
 const status=$('costedReplayStatus'),summary=$('costedReplaySummary'),rows=$('costedReplayRows'),note=$('costedReplayNote');
 if(!status||!summary||!rows||!note)return;
 const symbol=$('costedReplaySymbol')?.value||'BTCUSDT';
 status.textContent=atlasLanguage==='fa'?'در حال اجرای بازپخش با Quoteهای قابل اجرا…':'Running quote-executable OOS replay…';
 status.className='metric-note warn';
 try{
  const d=await api('/api/costed-walk-forward?symbol='+encodeURIComponent(symbol));
  const reasons=Array.isArray(d.reasons)?d.reasons:[];
  status.textContent=(atlasLanguage==='fa'?'وضعیت: ':'Status: ')+(d.status||'BLOCKED')+' · '+(atlasLanguage==='fa'?'پنجره‌ها: ':'Windows: ')+(d.window_count??0)+' · '+(atlasLanguage==='fa'?'معاملات: ':'Trades: ')+(d.trade_count??0)+' · '+(atlasLanguage==='fa'?'گیت Edge: مسدود':'Edge Gate: BLOCKED');
  status.className='metric-note '+(d.status==='RESEARCH_ONLY_COMPLETE'?'warn':'bad');
  const fmt=(v)=>v===null||v===undefined?'—':Number.isFinite(Number(v))?Number(v).toFixed(4):'—';
  const partial=d.partial_closed_trade_totals||{};
  summary.textContent=(atlasLanguage==='fa'?'خالص معاملات بسته‌شده ناقص: ':'Partial closed-trade net: ')+fmt(partial.net_pnl)+' USDT · '+(atlasLanguage==='fa'?'کارمزد: ':'Fees: ')+fmt(partial.fees)+' · '+(atlasLanguage==='fa'?'فاندینگ: ':'Funding: ')+fmt(partial.funding)+' · '+(atlasLanguage==='fa'?'خالص معتبر کل: خیر':'Complete net result: NO')+' · '+(atlasLanguage==='fa'?'منابع: ':'Sources: ')+Object.values(d.source_identity||{}).join(' / ');
  const labels=atlasLanguage==='fa'?{
   QUOTE_COVERAGE_GAP:'شکاف پوشش Quote',
   TOP_OF_BOOK_ENTRY_CAPACITY_INSUFFICIENT:'عمق سمت ورود کافی نیست',
   TOP_OF_BOOK_EXIT_CAPACITY_INSUFFICIENT:'عمق سمت خروج کافی نیست',
   FUNDING_MARK_PRICE_MISSING:'Mark Price هنگام تسویه موجود نیست',
   FUNDING_MARK_PRICE_STALE:'Mark Price هنگام تسویه کهنه است',
   UNRESOLVED_POSITION_AT_WINDOW_END:'پوزیشن در پایان پنجره بسته نشد',
   SIGNAL_BRACKET_MISSING:'حد ضرر/سود سیگنال ناقص است',
   INSUFFICIENT_INDEPENDENT_OOS_WINDOWS:'تعداد پنجره‌های مستقل OOS کافی نیست',
   FEE_TIER_NOT_VERIFIED:'سطح کارمزد تأیید نشده',
   SLIPPAGE_MODEL_NOT_CALIBRATED:'مدل لغزش کالیبره نشده',
   FUNDING_COVERAGE_NOT_VERIFIED:'کامل‌بودن پوشش Funding تأیید نشده',
   ONE_OR_MORE_OOS_WINDOWS_INVALID:'حداقل یک پنجره OOS نامعتبر است',
   OOS_WINDOWS_WITHOUT_TRADES:'پنجره OOS بدون معامله وجود دارد'
  }:{};
  rows.innerHTML=(d.windows||[]).map(w=>{
   const gate=(w.reasons||[]).map(r=>labels[r]||r).join(' · ')||'WINDOW_RESEARCH_ONLY';
   return '<tr><td>'+escapeText(String(w.test_start||'').slice(0,16))+'<br>'+escapeText(String(w.test_end||'').slice(0,16))+'</td><td>'+w.trade_count+'</td><td>'+fmt(w.gross_pnl)+'</td><td>'+fmt(w.fees)+'</td><td>'+fmt(w.funding)+'</td><td>'+fmt(w.net_pnl===null?w.partial_closed_trade_net_pnl:w.net_pnl)+'</td><td>'+(w.coverage_gap_seconds==null?'—':fmt(w.coverage_gap_seconds)+'s')+'</td><td title="'+escapeText(gate)+'">'+escapeText(gate||'—')+'</td></tr>';
  }).join('')||'<tr><td colspan="8">No complete OOS windows</td></tr>';
  const counts=d.input_counts||{},cost=d.cost_model||{};
  note.textContent=(atlasLanguage==='fa'?'دلایل مسدودی: ':'Blocking reasons: ')+reasons.map(r=>labels[r]||r).join(' · ')+' · '+(atlasLanguage==='fa'?'ورودی‌ها: کندل ':'Inputs: candles ')+(counts.candles??'—')+', L2 '+(counts.authorized_l2_quotes??'—')+', Funding '+(counts.realized_funding_records??'—')+', Mark '+(counts.fresh_mark_records??'—')+' · '+(atlasLanguage==='fa'?'فرض هزینه: کارمزد ':'Cost assumptions: fee ')+(cost.fee_bps_per_side??'—')+' bps/side, slippage '+(cost.slippage_bps_per_side??'—')+' bps/side · '+(atlasLanguage==='fa'?'مقادیر ناقص فقط معاملات بسته‌شده را نشان می‌دهند و معیار سودآوری نیستند.':'Partial figures include closed trades only and are not performance evidence.')+' · '+(atlasLanguage==='fa'?'مجوز اجرا صادر نمی‌شود.':'No execution permission is issued.')+' · Fingerprint: '+(d.result_fingerprint||'—');
 }catch(e){
  status.textContent=atlasLanguage==='fa'?'بازپخش هزینه‌دار قابل اجرا نیست':'COSTED REPLAY UNAVAILABLE';status.className='metric-note bad';
  summary.textContent=escapeText(e.message);rows.innerHTML='<tr><td colspan="8">No verified replay output</td></tr>';
  note.textContent=atlasLanguage==='fa'?'نبود داده معتبر به‌معنای مجوز نیست.':'Missing evidence never grants authorization.';
 }
}
async function loadTreasury(){
 loadPaperFleetTreasury();
 loadStrategyReadiness();
 loadCostEvidence();
 loadDepthImpact();
 loadCostedReplay();
 const note=$('trStatus');note.textContent=atlasLanguage==='fa'?'در حال دریافت داده حساب واقعی…':'Loading verified exchange account data…';
 try{
  const d=await api('/api/treasury');
  const connected=d.connected===true;
  const moneyValue=(v)=>v===null||v===undefined?'—':fmtQuote(v,4);
  if(Array.isArray(d.wallet_assets)){
   const assets=d.wallet_assets;
   const native=(v)=>{const raw=String(v??'').trim();if(!/^\d+(?:\.\d+)?$/.test(raw))return '—';const parts=raw.split('.');let whole=parts[0].replace(/\B(?=(\d{3})+(?!\d))/g,atlasLanguage==='fa'?'٬':',');let result=whole+(parts[1]?(atlasLanguage==='fa'?'٫':'.')+parts[1]:'');if(atlasLanguage==='fa')result=result.replace(/\d/g,d=>'۰۱۲۳۴۵۶۷۸۹'[Number(d)]);return result};
   $('trEquity').textContent=atlasLanguage==='fa'?'در API موجود نیست':'Not exposed by API';
   // Never sum unlike assets. When the wallet has one asset, surface its
   // actual native-unit total/free balance in the headline metrics as well
   // as the detailed table; multi-asset accounts remain per-asset only.
   if(assets.length===1){
    const asset=assets[0];
    $('trWallet').textContent=native(asset.total)+' '+String(asset.symbol||'');
    $('trAvailable').textContent=native(asset.available)+' '+String(asset.symbol||'');
   }else{
    $('trWallet').textContent=assets.length+' '+(atlasLanguage==='fa'?'دارایی':'assets');
    $('trAvailable').textContent=atlasLanguage==='fa'?'تفکیک‌شده در جدول':'Per-asset below';
   }
   $('trMargin').textContent='N/A · '+(atlasLanguage==='fa'?'کیف پول اسپات':'spot wallet');
   $('trUnrealized').textContent='N/A';$('trRealized').textContent='N/A';
   $('trWithdrawable').textContent='N/A';$('trAllocated').textContent='N/A';$('trFees').textContent='N/A';$('trFunding').textContent='N/A';
   $('trAssetRows').innerHTML=assets.map(a=>'<tr><td>'+escapeText(a.symbol)+' · '+escapeText(a.name||'')+'</td><td>'+native(a.total)+'</td><td>'+native(a.available)+'</td><td>'+native(a.locked)+'</td></tr>').join('')||'<tr><td colspan="4">No non-zero balances returned</td></tr>';
   $('trBots').innerHTML='<tr><td colspan="9">Bot P&L is not exposed by the Ramzinex wallet summary</td></tr>';
   $('trAudit').textContent=JSON.stringify({exchange:d.exchange,source:d.source,snapshot_time:d.timestamp,status:d.status,reconciliation:d.reconciliation_status,mode:d.mode,nonzero_asset_count:d.nonzero_asset_count,warnings:d.warnings,read_only:d.read_only,dry_run:d.dry_run,live_trading_enabled:d.live_trading_enabled},null,2);
   note.textContent=(atlasLanguage==='fa'?'کیف پول متصل · ':'Wallet connected · ')+d.exchange+' · '+assets.length+(atlasLanguage==='fa'?' دارایی دارای موجودی':' non-zero assets')+' · '+d.reconciliation_status;
   note.className='status good';
   return;
  }
  $('trAssetRows').innerHTML='<tr><td colspan="4">No multi-asset wallet snapshot</td></tr>';
  $('trEquity').textContent=moneyValue(d.equity);$('trWallet').textContent=moneyValue(d.wallet_balance);
  $('trAvailable').textContent=moneyValue(d.available_balance);$('trMargin').textContent=moneyValue(d.used_margin);
  $('trUnrealized').textContent=moneyValue(d.unrealized_pnl);$('trRealized').textContent=moneyValue(d.realized_pnl);
  $('trWithdrawable').textContent=moneyValue(d.withdrawable_balance);$('trAllocated').textContent=moneyValue(d.allocated_capital);$('trFees').textContent=moneyValue(d.fees_paid);$('trFunding').textContent=moneyValue(d.funding_paid);
  $('trBots').innerHTML=(d.bots||[]).map(b=>'<tr><td>'+escapeText(b.bot_id)+'</td><td>'+fmtQuote(b.allocated_capital,2)+'</td><td>'+fmtQuote(b.realized_net_pnl,2)+'</td><td>'+fmtQuote(b.unrealized_net_pnl,2)+'</td><td>'+fmtQuote(b.net_pnl,2)+'</td><td>'+fmtQuote(b.fees_paid_and_estimated,2)+'</td><td>'+fmtQuote(b.funding_paid_net,2)+'</td><td>'+fmtQuote(b.equity,2)+'</td><td>'+fmtQuote(b.virtual_available,2)+'</td></tr>').join('')||'<tr><td colspan="9">No attributed bots / verified exchange data</td></tr>';
  const flags=(d.warnings||[]).join(', ')||'none';
  $('trAudit').textContent=JSON.stringify({exchange:d.exchange||null,account_id:d.account_id||null,snapshot_time:d.timestamp||null,status:d.status,reconciliation:d.reconciliation_status,account_equity_delta:d.account_equity_delta,position_pnl_delta:d.position_pnl_delta,unallocated_wallet:d.unallocated_wallet,unassigned_positions:d.unassigned_positions,warnings:flags,dry_run:d.dry_run,live_trading_enabled:d.live_trading_enabled},null,2);
  note.textContent=connected?'Connected · '+d.exchange+' · '+d.reconciliation_status:'NOT CONNECTED · '+((d.warnings||[]).join(', ')||'Read-only account adapter is not configured');
  note.className='status '+(connected&&d.reconciliation_status==='RECONCILED'?'good':'warn');
 }catch(e){note.textContent='Treasury unavailable: '+e.message;note.className='status bad';$('trAudit').textContent='No verified account snapshot.';}
}
function selectedExchange(){return $('exchangeCredentialProvider').value;}
function onExchangeProviderChange(){const ex=selectedExchange();$('exchangePassphraseField').classList.toggle('hidden',!['bitget','okx'].includes(ex));$('exchangeApiPassphrase').disabled=!['bitget','okx'].includes(ex);$('exchangeApiSecret').disabled=ex==='nobitex';$('exchangeApiSecret').placeholder=ex==='nobitex'?'Not required for token-based API':'Exchange API secret';}
async function refreshExchangeStatus(){const note=$('exchangeConfigNote');try{const d=await api('/api/settings/status');const items=d.exchange_credentials||{};const configured=Object.values(items).filter(x=>x.configured).length;$('exchangeConfigState').textContent=configured+' exchange key(s) encrypted';$('exchangeConfigState').className='pill '+(configured?'good':'warn');const selected=items[selectedExchange()];note.textContent=selected&&selected.configured?selected.exchange+' · encrypted vault · saved '+(selected.updated_at||'')+' · '+(selected.verification||'not tested'):'No saved key for '+selectedExchange()+'. '+configured+' exchange(s) configured.';}catch(e){note.textContent='Exchange settings status unavailable: '+e.message;}}
async function exchangePost(action){const ex=selectedExchange(),note=$('exchangeConfigNote');const body={action,exchange:ex};if(action!=='delete'){body.api_key=$('exchangeApiKey').value.trim();body.api_secret=$('exchangeApiSecret').value.trim();body.api_passphrase=$('exchangeApiPassphrase').value;}const path=action==='test'?'/api/settings/exchanges/test':'/api/settings/exchanges';const buttons=['testExchangeConnection','saveExchangeCredentials','deleteExchangeCredentials'];buttons.forEach(id=>$(id).disabled=true);note.textContent=action==='test'?'Testing authenticated read-only endpoint…':action==='delete'?'Deleting encrypted credentials…':'Encrypting and saving credentials…';try{const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await response.json();if(!response.ok)throw Error(d.error||'HTTP '+response.status);note.textContent=d.message||'Operation completed.';note.className='status '+(d.ok===false?'warn':'good');if(action!=='test'){$('exchangeApiKey').value='';$('exchangeApiSecret').value='';$('exchangeApiPassphrase').value='';await refreshExchangeStatus();}}catch(e){note.textContent='Exchange API operation failed: '+e.message;note.className='status bad';}finally{buttons.forEach(id=>$(id).disabled=false);}}
function testExchangeConnection(){return exchangePost('test')}
function saveExchangeCredentials(){return exchangePost('save')}
function deleteExchangeCredentials(){return exchangePost('delete')}
$('exchangeCredentialProvider').addEventListener('change',onExchangeProviderChange);onExchangeProviderChange();
function selectedAiProvider(){return $('aiApiProvider').value;}
function onAiProviderChange(){const provider=selectedAiProvider(),labels={gemini:'Google Gemini API key',openai:'OpenAI API key',anthropic:'Anthropic API key',none:'API key not required'},models={gemini:['gemini-2.5-flash','gemini-2.5-pro'],openai:['gpt-4.1-mini','gpt-4.1','o4-mini'],anthropic:['claude-sonnet-4-5','claude-haiku-4-5','claude-opus-4-5'],none:[]};$('aiApiKey').placeholder=labels[provider]||'API key';if(!$('aiModel').value||$('aiModel').dataset.provider!==provider)$('aiModel').value=models[provider][0]||'';$('aiModel').dataset.provider=provider;$('aiModelOptions').replaceChildren(...models[provider].map(name=>{const option=document.createElement('option');option.value=name;return option;}));$('aiApiKey').disabled=provider==='none';$('aiModel').disabled=provider==='none';$('testApiConnection').disabled=provider==='none';}
async function refreshApiSettings(){const state=$('apiConfigState'),note=$('apiConfigNote');try{const d=await api('/api/settings/status');const provider=d.ai_api_preference||'gemini';$('aiApiProvider').value=provider;$('aiModel').value=d.model||'';$('aiModel').dataset.provider=provider;$('futuresApiPreference').value=d.futures_api_preference||'auto';onAiProviderChange();state.textContent=d.configured?(provider+' key saved'):'Not configured';state.className='pill '+(d.configured?'good':'warn');$('migrateLegacyAiKeys').disabled=!d.legacy_plaintext_configured;note.textContent=(d.legacy_plaintext_configured?'LEGACY PLAINTEXT KEY DETECTED · migrate it now. ':'')+'Provider: '+provider+' · Key: '+(d.configured?'configured':'missing')+' · Model: '+(d.model||'—')+' · AI enabled: '+(d.ai_enabled?'yes':'no')+' · Futures priority: '+(d.futures_api_preference||'auto');$('saveApiSettings').disabled=false;}catch(e){state.textContent='Unavailable';state.className='pill bad';note.textContent='Settings status unavailable: '+e.message;$('saveApiSettings').disabled=true;}}
async function testApiConnection(){const provider=selectedAiProvider(),key=$('aiApiKey').value.trim(),model=$('aiModel').value.trim(),note=$('apiConfigNote');if(provider==='none'||!key||!model){note.textContent='Select a provider and enter its API key and model ID.';return;}const btn=$('testApiConnection');btn.disabled=true;note.textContent='Checking credentials and model availability…';try{const response=await fetch('/api/settings/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider,api_key:key,model})});const d=await response.json();if(!response.ok)throw Error(d.error||'HTTP '+response.status);note.textContent=d.message;note.className='status '+(d.ok?'good':'warn');}catch(e){note.textContent='Connection test failed: '+e.message;note.className='status bad';}finally{btn.disabled=false;}}
async function saveApiSettings(){const key=$('aiApiKey').value.trim(),model=$('aiModel').value.trim(),provider=selectedAiProvider(),note=$('apiConfigNote');if(provider!=='none'&&(!key||!model)){note.textContent='Enter the selected provider API key and model ID.';return;}const btn=$('saveApiSettings');btn.disabled=true;note.textContent='Saving API preferences…';try{const response=await fetch('/api/settings/gemini',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({api_key:key,model:model,ai_provider:provider,futures_api_preference:$('futuresApiPreference').value})});const d=await response.json();if(!response.ok)throw Error(d.error||'HTTP '+response.status);$('aiApiKey').value='';note.textContent=d.message||'Provider settings saved. AI execution remains disabled.';note.className='status good';await refreshApiSettings();}catch(e){note.textContent='Save failed: '+e.message;note.className='status bad';}finally{btn.disabled=false;}}
async function migrateLegacyAiKeys(){const note=$('apiConfigNote'),btn=$('migrateLegacyAiKeys');btn.disabled=true;note.textContent='Encrypting legacy .env keys and removing plaintext copies…';try{const response=await fetch('/api/settings/gemini',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'migrate'})});const d=await response.json();if(!response.ok)throw Error(d.error||'HTTP '+response.status);note.textContent=d.message+' Providers: '+(d.migrated||[]).join(', ');note.className='status good';await refreshApiSettings();}catch(e){note.textContent='Migration failed: '+e.message;note.className='status bad';}finally{btn.disabled=false;}}
function fmt(v,n=6){if(v===null||v===undefined||v==='')return 'N/A';let x=Number(v);return Number.isFinite(x)?x.toLocaleString(undefined,{maximumFractionDigits:n}):String(v)}
let tomanRate=null;
let riskTierState={symbol:null,tiers:[],loaded:false,selected:null,provider:null,markPriceProvider:null};
async function loadRiskTiers(symbol){
 const normalized=String(symbol||'').trim().toUpperCase();
 const box=$('riskTierInfo');
 riskTierState={symbol:normalized,tiers:[],loaded:false,selected:null,provider:null,markPriceProvider:null};
 if(box)box.textContent=(atlasLanguage==='fa'?'در حال دریافت سطوح ریسک هم‌منبع ':'Fetching same-venue risk tiers for ')+normalized+'…';
 $('mmr').value='';$('mmr').disabled=true;$('lev').max='150';
 try{
  const data=await api('/api/risk-tiers?symbol='+encodeURIComponent(normalized));
  if($('symbol').value!==normalized)return;
  if(data.status!=='available'||!Array.isArray(data.tiers)||!data.tiers.length)throw new Error(data.error||'No exchange risk tiers returned');
  riskTierState={symbol:normalized,tiers:data.tiers,loaded:true,selected:null,provider:data.provider,markPriceProvider:data.mark_price_provider};
  selectRiskTier();
 }catch(error){
  if($('symbol').value!==normalized)return;
  riskTierState={symbol:normalized,tiers:[],loaded:false,selected:null,provider:null,markPriceProvider:null};
  $('mmr').value='';$('mmr').disabled=false;$('lev').max='150';
  if(box)box.textContent=(atlasLanguage==='fa'?'سطوح ریسک هم‌منبع در دسترس نیست؛ برای محاسبه دستی باید MMR را دوباره وارد کنید: ':'Same-venue tiers unavailable; re-enter MMR manually for an illustrative estimate: ')+error.message;
 }
}
function selectRiskTier(){
 const box=$('riskTierInfo');
 if(!riskTierState.loaded||riskTierState.symbol!==$('symbol').value)return;
 const entry=Number($('entry').value),mark=Number($('markInput').value),notional=Number($('notional').value);
 const qty=notional/entry,positionValue=qty*mark;
 if(![entry,mark,notional,qty,positionValue].every(Number.isFinite)||entry<=0||mark<=0||notional<=0){
  riskTierState.selected=null;$('mmr').disabled=true;
  if(box)box.textContent=atlasLanguage==='fa'?'ورودی اندازه پوزیشن/قیمت معتبر نیست.':'Position size/price inputs are invalid.';
  return;
 }
 const tier=riskTierState.tiers.find(x=>positionValue>=Number(x.min_notional)&&positionValue<=Number(x.max_notional));
 riskTierState.selected=tier||null;
 $('mmr').disabled=true;
 if(!tier){$('lev').max='150';
  if(box)box.textContent=(atlasLanguage==='fa'?'ارزش پوزیشن ':'Position notional ')+fmt(positionValue,2)+' USDT · '+(atlasLanguage==='fa'?'خارج از محدوده سطوح منتشرشده صرافی؛ ارزیابی مسدود است.':'outside published exchange tiers; risk estimate blocked.');
  return;
 }
 $('mmr').value=(Number(tier.maintenance_margin_rate)*100).toString();$('lev').max=String(tier.max_leverage);
 const lev=Number($('lev').value);
 const levWarning=Number.isFinite(lev)&&lev>Number(tier.max_leverage);
 const venue=(riskTierState.provider||'Exchange')+(riskTierState.markPriceProvider?' · Mark: '+riskTierState.markPriceProvider:'');const deductionNote=tier.maintenance_margin_deduction_verified===false?(atlasLanguage==='fa'?' · کسورات MMR در API عمومی منتشر نشده':' · MMR deduction not published by public API'):' · MM deduction '+fmt(Number(tier.maintenance_margin_deduction||0),4)+' USDT';
 if(box)box.textContent=venue+' · '+(atlasLanguage==='fa'?'سطح ':'Tier ')+tier.tier+' · MMR '+fmt(Number(tier.maintenance_margin_rate)*100,4)+'% · '+(atlasLanguage==='fa'?'حداکثر اهرم ':'Max leverage ')+fmt(tier.max_leverage,2)+'x'+deductionNote+(levWarning?' · '+(atlasLanguage==='fa'?'اهرم واردشده بیش از حد مجاز است':'requested leverage exceeds tier maximum'):'');
}
function fmtQuote(v,n=2){if(v===null||v===undefined||v==='')return '—';const x=Number(v);if(!Number.isFinite(x))return String(v);if(displayCurrency==='USD'||!tomanRate)return fmt(x,n)+' USDT';const factor=displayCurrency==='IRR'?10:1;const unit=displayCurrency==='IRR'?(atlasLanguage==='fa'?' ریال':' IRR'):(atlasLanguage==='fa'?' تومان':' Toman');const locale=atlasLanguage==='fa'?'fa-IR':'en-US';return (x*tomanRate*factor).toLocaleString(locale,{maximumFractionDigits:displayCurrency==='IRR'?0:n})+unit;}function fmtToman(v,n=0){return fmtQuote(v,n);}
let allSymbols=[];async function loadSymbols(){try{let d=await api('/api/symbols');allSymbols=[...new Set((d.symbols||[]).filter(s=>/^[A-Z0-9]{1,25}USDT$/.test(s)))].sort();$('provider').textContent='Universe: '+d.provider;$('symbol').innerHTML=allSymbols.map(s=>`<option value="${s}">${s}</option>`).join('');$('symbol').value='BTCUSDT';$('connection').textContent=atlasLanguage==='fa'?`آنلاین · ${d.count} قرارداد`:`Online · ${d.count} contracts`; }catch(e){$('connection').textContent=atlasLanguage==='fa'?'آنلاین · فهرست نمادها در دسترس نیست':'Online · symbol list unavailable'}}function filterSymbols(){let q=$('symbolSearch').value.trim().toUpperCase();let matches=allSymbols.filter(s=>s.includes(q));$('symbol').innerHTML=matches.map(s=>`<option value="${s}">${s}</option>`).join('');if(matches.length){$('symbol').value=matches.includes(q+'USDT')?q+'USDT':matches[0]} }
async function loadPriceValidation(){const sym=$('symbol').value;const box=$('priceValidation');box.textContent=atlasLanguage==='fa'?'در حال مقایسه قیمت مارک صرافی‌ها…':'Comparing exchange mark prices…';try{const d=await api('/api/price-validation?symbol='+encodeURIComponent(sym));const labels={consistent:atlasLanguage==='fa'?'قیمت‌ها همگرا':'Prices consistent',divergent:atlasLanguage==='fa'?'اختلاف غیرعادی قیمت':'Price divergence',insufficient_sources:atlasLanguage==='fa'?'منابع کافی نیست':'Insufficient sources'};const status=labels[d.status]||d.status;const quoteLines=(d.quotes||[]).map(q=>escapeText(q.source)+' · '+fmt(q.mark_price,8)+(q.timestamp?' · '+escapeText(q.timestamp):'')).join('<br>');const errors=(d.errors||{});const errLines=Object.keys(errors).map(k=>escapeText(k)+': '+escapeText(errors[k])).join('<br>');box.innerHTML='<b>'+escapeText(status)+'</b><br>'+ (atlasLanguage==='fa'?'تعداد منابع: ':'Sources: ')+fmt(d.source_count,0)+' · '+(atlasLanguage==='fa'?'پراکندگی: ':'Dispersion: ')+(d.dispersion_pct===null?'N/A':fmt(d.dispersion_pct,4)+'%')+' · '+(atlasLanguage==='fa'?'آستانه: ':'Threshold: ')+fmt(d.threshold_pct,2)+'%<hr>'+quoteLines+(errLines?'<hr><span class="muted">'+errLines+'</span>':'');}catch(e){box.textContent=(atlasLanguage==='fa'?'مقایسه ناموفق: ':'Comparison failed: ')+e.message}}
async function loadSnapshot(){let s=$('symbol').value.trim().toUpperCase().replace(/[^A-Z0-9]/g,'');if(!/^[A-Z0-9]{5,30}$/.test(s))return $('details').textContent=atlasLanguage==='fa'?'نماد نامعتبر است':'Invalid symbol';$('details').textContent=atlasLanguage==='fa'?'در حال دریافت داده عمومی بازار…':'Fetching public market data…';try{let d=await api('/api/snapshot?symbol='+encodeURIComponent(s));current=d;let p=d.price||{},m=d.metrics||{};$('mark').textContent=fmtToman(p.mark_price);$('last').textContent=fmtToman(p.last_price);$('index').textContent=fmtToman(p.index_price);$('change').textContent=m.price_change_24h_pct==null?'N/A':fmt(m.price_change_24h_pct,2)+'%';$('change').className='value '+(Number(m.price_change_24h_pct)>=0?'positive':'negative');$('funding').textContent=m.funding_rate==null?'N/A':(Number(m.funding_rate)*100).toFixed(5)+'%';$('oi').textContent=fmt(m.open_interest,2);$('oiDelta').textContent=atlasLanguage==='fa'?'تغییر یک‌ساعته: در حال دریافت…':'Delta 1h: loading…';loadOiDelta(s);$('turnover').textContent=fmtToman(m.turnover_24h,0);$('nextFunding').textContent=m.next_funding_time||'N/A';$('provider').textContent=(atlasLanguage==='fa'?'منبع داده: ':'Provider: ')+d.provider;$('marketTime').textContent=(atlasLanguage==='fa'?'زمان صرافی: ':'Exchange: ')+(p.timestamp||m.timestamp||'—');$('updated').textContent=(atlasLanguage==='fa'?'به‌روزرسانی ':'Updated ')+new Date().toLocaleTimeString(atlasLanguage==='fa'?'fa-IR':'en-US');$('details').textContent=JSON.stringify({symbol:d.symbol,provider:d.provider,metrics_status:d.metrics_status,source:p.source,exchange_timestamp:p.timestamp,cache:d.cached||false},null,2);if(p.mark_price){$('markInput').value=p.mark_price;$('entry').value=p.mark_price;$('riskSymbol').textContent=(atlasLanguage==='fa'?'نماد محاسبه ریسک: ':'Risk symbol: ')+s;$('pnl').textContent='—';$('liqdist').textContent='—';$('risknote').textContent=atlasLanguage==='fa'?'قیمت ورود و مارک با نماد انتخاب‌شده همگام شد. برای محاسبه مجدد اقدام کنید.':'Entry and mark synced to selected symbol. Recalculate risk.'}resetPrediction(s);loadRiskTiers(s);loadChart();loadAnalysis();loadBook();loadPrediction();loadMTF();loadAgentEngine()}catch(e){$('details').textContent='Market data error: '+e.message}}
async function loadOiDelta(sym){try{let d=await api('/api/oi-delta?symbol='+encodeURIComponent(sym));$('oiDelta').textContent=(atlasLanguage==='fa'?'تغییر ۱ساعته ':'1h Δ ')+fmt(d.delta_pct,2)+'%'}catch(e){$('oiDelta').textContent=atlasLanguage==='fa'?'تغییر OI در دسترس نیست':'1h Δ unavailable'}}async function loadBook(){try{let d=await api('/api/orderbook?symbol='+encodeURIComponent($('symbol').value));$('bidDepth').textContent=fmtQuote(d.bid_notional,0);$('askDepth').textContent=fmtQuote(d.ask_notional,0);$('bookImbalance').textContent=fmt(d.imbalance_pct,2)+'%';$('bookSpread').textContent=fmt(d.spread_bps,2)+' bps';$('bookNote').textContent=(atlasLanguage==='fa'?'':'Top ')+d.levels+(atlasLanguage==='fa'?' سطح برتر · ':' levels · ')+d.provider+' · '+(d.cached?(atlasLanguage==='fa'?'ذخیره‌شده':'cached'):(atlasLanguage==='fa'?'داده لحظه‌ای':'live snapshot'))}catch(e){$('bookNote').textContent=(atlasLanguage==='fa'?'دفتر سفارش در دسترس نیست: ':'Order book unavailable: ')+e.message}}async function loadAnalysis(){let sym=$('symbol').value;try{let d=await api('/api/analysis?symbol='+encodeURIComponent(sym));$('rsi').textContent=fmt(d.indicators.rsi14,2);$('macd').textContent=fmt(d.indicators.macd,5);$('ema').textContent=fmt(d.indicators.ema20,5)+' / '+fmt(d.indicators.ema50,5);$('atr').textContent=fmt(d.indicators.atr14_pct,2)+'%';$('mtf').textContent=d.bias;$('taNote').textContent=(atlasLanguage==='fa'?'EMA/RSI/MACD/ATR شاخص‌های توصیفی و با تأخیر هستند، نه دستور معامله. ':'EMA/RSI/MACD/ATR are lagging descriptive measures, not trade instructions. ')+' · '+d.timeframes.map(x=>x.timeframe+': '+x.bias).join(' | ')}catch(e){$('taNote').textContent=(atlasLanguage==='fa'?'تحلیل در دسترس نیست: ':'Analysis unavailable: ')+e.message}}function resetPrediction(symbol){$('predDirection').textContent='—';$('predConfidence').textContent='—';$('predEntry').textContent=$('predStop').textContent=$('predTarget').textContent=$('predScores').textContent='—';$('predReasons').textContent=(atlasLanguage==='fa'?'در انتظار پیش‌بینی نماد ':'Waiting for prediction for ')+symbol;}
let agentEngineBusy=false;
async function loadAgentEngine(){
 if(agentEngineBusy)return;agentEngineBusy=true;
 const sym=$('symbol').value,tf=$('tf').value,rows=$('agentRows');
 $('agentBias').textContent='…';$('agentCandidate').textContent='HOLD';
 rows.innerHTML='<tr><td colspan="8">Running 15 specialists…</td></tr>';
 try{
  const d=await api('/api/agent-engine?symbol='+encodeURIComponent(sym)+'&timeframe='+encodeURIComponent(tf));
  if($('symbol').value!==sym||$('tf').value!==tf)return;
  const fa=atlasLanguage==='fa',a=d.adjudicator||{},q=d.data_quality||{},r=d.research_readiness||{};
  const fg=d.futures_risk_gate||{},pe=d.paper_execution||{},chief=d.chief_intelligence||{};
  $('agentBias').textContent=d.research_bias||'HOLD';
  $('agentCandidate').textContent=d.trade_candidate||'HOLD';
  $('agentCandidate').className='value '+(d.paper_review_ready?'good':'warn');
  $('agentDataQuality').textContent=(q.allowed?'PASS':'BLOCK')+' · '+(q.decision||'HOLD');
  $('agentDataQuality').className='value '+(q.allowed?'good':'bad');
  $('agentReadiness').textContent=(r.intelligence_score??0)+'/100';
  const vc=d.market_context||{},vwapBox=$('agentVwap');
  if(vc.window_vwap_valid===true){
   const labels=fa?{above:'بالای VWAP',below:'پایین VWAP',at:'هم‌سطح VWAP',rising:'صعودی',falling:'نزولی',flat:'خنثی',reclaim:'بازپس‌گیری VWAP',rejection:'رد VWAP',none:'بدون تقاطع',unavailable:'ناموجود'}:{above:'Above VWAP',below:'Below VWAP',at:'At VWAP',rising:'Rising',falling:'Falling',flat:'Flat',reclaim:'VWAP reclaim',rejection:'VWAP rejection',none:'No cross',unavailable:'Unavailable'};
   vwapBox.textContent=(fa?'VWAP: ':'VWAP: ')+fmtQuote(vc.window_vwap,6)+' · '+(labels[vc.window_vwap_position]||'—')+' · '+(fa?'فاصله: ':'Distance: ')+fmt(vc.window_vwap_distance_pct,3)+'%\n'+(fa?'شیب: ':'Slope: ')+(labels[vc.window_vwap_slope_direction]||'—')+' ('+fmt(vc.window_vwap_slope_pct,4)+'%) · '+(labels[vc.window_vwap_cross]||'—')+' · '+(fa?'تأیید حجم: ':'Volume confirmed: ')+(vc.window_vwap_volume_confirmed?'YES':'NO')+'\n'+(fa?'لنگر: ':'Anchor: ')+(vc.window_vwap_anchor_timestamp||'—');
   vwapBox.className='status '+(vc.window_vwap_cross==='reclaim'||vc.window_vwap_cross==='rejection'?'warn':'');
  }else{
   vwapBox.textContent=fa?'VWAP معتبر نیست؛ حجم/تاریخچه کافی وجود ندارد.':'VWAP unavailable: insufficient valid volume/history.';
   vwapBox.className='status warn';
  }
  $('agentAdjudicator').textContent='Final adjudicator: '+(a.side||'HOLD')+' · '+(a.status||'UNKNOWN')+' · score '+fmt(a.confidence_score,3)+'\\nConsensus: '+(d.consensus?.side||'HOLD')+' · '+fmt(d.consensus?.score,3)+' · veto='+Boolean(d.consensus?.veto)+'\\nAlignment: '+(r.alignment_status||'—')+' · Risk: '+(r.risk_status||'—')+' · Strategy: '+(r.strategy_status||'—')+' · Entry authorization: '+(r.entry_authorization||'WAIT')+'\\n'+(a.reasoning||[]).join(' | ');
  const sf=d.sentiment_feed||{},lf=d.liquidation_feed||{};
  $('agentAdjudicator').textContent += '\nCHIEF INTELLIGENCE: '+(chief.recommendation||'NO_TRADE')+' · '+(chief.status||'NOT_EVALUATED')+' · evidence '+fmt(chief.evidence_strength_score,3)+' · authorization '+(chief.execution_authorization||'NONE')+'\nChief risk snapshot: '+(chief.risk_report_status||'UNAVAILABLE')+' · verified mark '+Boolean(chief.mark_snapshot_verified)+'\nChief blockers: '+((chief.blockers||[]).join(' | ')||'none')+'\nFutures Mark/Tier gate: '+(fg.status||'UNKNOWN')+' · '+(fg.provider||'—')+' · tiers '+(fg.risk_tier_count??0)+'\nSentiment: '+(sf.status||'UNKNOWN')+' · '+(sf.scope||'—')+' · '+(sf.classification||'—')+'\nLiquidations: '+(lf.status||'UNKNOWN')+' · '+(lf.event_count??0)+' events / '+(lf.window_seconds??0)+'s · '+(lf.reason||'')+'\nPaper lifecycle: '+(pe.status||'UNKNOWN')+' · '+(pe.action||'NO_ACTION')+' · open '+(pe.open_position_count??0)+'\n'+(pe.reason||'')+'\nFleet manager: '+((d.fleet_management||{}).status||'UNKNOWN')+' · eligible '+((d.fleet_management||{}).eligible_bot_count??0)+' · '+((d.fleet_management||{}).reason||'');
  $('agentAdjudicator').textContent += '\nSnapshot provenance: '+(fg.contract_id||sym)+' · Mark '+fmt(fg.mark_price,6)+' · age '+(fg.mark_age_seconds==null?'—':fmt(fg.mark_age_seconds,2)+'s')+' · Index '+fmt(fg.index_price,6)+' · tiers '+(fg.risk_tier_count??0)+' · '+(fg.risk_tier_source||[]).join(', ')+'\nTier deductions: '+(fg.risk_tier_deduction_verified===false?(fa?'کسورات MMR منتشرنشده؛ مقدار صفر صرفاً فرض محافظه‌کارانه است':'MMR deduction unpublished; zero is a conservative assumption'):(fa?'کسورات تأییدشده':'MMR deductions verified'))+'\nSnapshot failover: '+((fg.snapshot_failover_attempts||[]).join(' | ')||'none');
  const audit=d.audit||{}, specialists=d.specialists||[], longVotes=Number(r.long_votes||0), shortVotes=Number(r.short_votes||0), holdVotes=Number(r.hold_votes||0);
  const failed=(audit.failed_specialists||[]).length, total=Number(audit.specialist_count||specialists.length);
  $('imEvidence').textContent=q.allowed?'DATA CHECK PASS':'DATA BLOCKED'; $('imEvidence').className='value '+(q.allowed?'good':'bad');
  $('imConflict').textContent=longVotes+' LONG / '+shortVotes+' SHORT / '+holdVotes+' HOLD'; $('imConflict').className='value '+(longVotes&&shortVotes?'bad':(longVotes+shortVotes<2?'warn':'good'));
  $('imRisk').textContent=(r.risk_status||'UNKNOWN')+' · vetoes '+(r.veto_agents||[]).length; $('imRisk').className='value '+((r.risk_status||'').toUpperCase().includes('PASS')?'good':'warn');
  $('imCoverage').textContent=specialists.length+' received · '+failed+' failed · '+(total||'—')+' roster · bridge '+((d.agent_bridge||{}).linked_reports||0)+'/15 '+((d.agent_bridge||{}).status||'INCOMPLETE');
  const feedbackCounts=d.chief_feedback_counts||{};
  $('imTrace').textContent='Chief: '+(chief.recommendation||'NO_TRADE')+' / '+(chief.status||'NOT_EVALUATED')+'\nChief supporting: '+((chief.supporting_evidence||[]).join(' | ')||'none')+'\nChief conflicting: '+((chief.conflicting_evidence||[]).join(' | ')||'none')+'\nChief blockers: '+((chief.blockers||[]).join(' | ')||'none')+'\nAgent bridge: '+JSON.stringify(d.agent_bridge||{})+'\nAgent feedback: accepted '+(feedbackCounts.ACCEPTED_BY_CHIEF||0)+' · aligned/blocked '+(feedbackCounts.ALIGNED_BUT_CHIEF_BLOCKED||0)+' · conflicts '+(feedbackCounts.CONFLICTS_WITH_ADJUDICATOR||0)+' · veto '+(feedbackCounts.VETO||0)+' · missing '+(feedbackCounts.MISSING||0)+'\nAdjudicator evidence for: '+((a.evidence_for||[]).join(' | ')||'none reported')+'\nEvidence against: '+((a.evidence_against||[]).join(' | ')||'none reported')+'\nReasoning: '+((a.reasoning||[]).join(' | ')||'none reported')+'\nBlockers: '+((r.blockers||[]).join(' | ')||'none')+'\nScore components: '+JSON.stringify(r.score_components||{});
  const familyLabels=fa?{trend:'روند',momentum:'مومنتوم',structure:'ساختار',flow:'جریان سفارش',derivatives:'مشتقات',sentiment:'احساسات',risk:'ریسک'}:{trend:'Trend',momentum:'Momentum',structure:'Structure',flow:'Volume/Flow',derivatives:'Derivatives',sentiment:'Sentiment',risk:'Risk'};
  const feedbackLabels=fa?{ACCEPTED_BY_CHIEF:'پذیرفته‌شده',ALIGNED_BUT_CHIEF_BLOCKED:'هم‌جهت؛ تصمیم مسدود',CONFLICTS_WITH_ADJUDICATOR:'مخالف داور',CONTRIBUTING_NO_FINAL_DIRECTION:'مشارکت؛ بدون جهت نهایی',INELIGIBLE:'غیرمجاز',VETO:'وتو',MISSING:'گزارش مفقود'}:{ACCEPTED_BY_CHIEF:'Accepted',ALIGNED_BUT_CHIEF_BLOCKED:'Aligned / blocked',CONFLICTS_WITH_ADJUDICATOR:'Conflicts',CONTRIBUTING_NO_FINAL_DIRECTION:'No final direction',INELIGIBLE:'Ineligible',VETO:'VETO',MISSING:'Missing'};
  rows.innerHTML=(d.specialists||[]).map(x=>'<tr><td>'+escapeText(x.name)+'</td><td>'+escapeText(x.side)+'</td><td>'+fmt(x.score,3)+'</td><td>'+Boolean(x.eligible)+'</td><td class="'+(x.veto?'bad':'good')+'">'+Boolean(x.veto)+'</td><td>'+escapeText(familyLabels[x.evidence_family]||x.evidence_family||'—')+'</td><td>'+escapeText(feedbackLabels[x.chief_feedback]||x.chief_feedback||'—')+'</td><td>'+escapeText(x.consensus_role||'—')+' · '+fmt(x.weighted_influence,3)+'</td><td>'+escapeText(x.adjudicator_role||'—')+'</td><td>'+fmt(x.execution_ms,2)+'</td></tr>').join('')||'<tr><td colspan="10">No specialist reports</td></tr>';
  const plans=d.scenario_plans;
  $('agentPlan').textContent=plans?'Scenario only · '+plans.setup_status+' · '+plans.setup_name+'\\nLONG: entry '+fmt(plans.long.entry,6)+' / SL '+fmt(plans.long.stop_loss,6)+' / TP1 '+fmt(plans.long.take_profit_1,6)+' / TP2 '+fmt(plans.long.take_profit_2,6)+' / R:R '+fmt(plans.long.reward_risk,2)+' / qty '+fmt(plans.long.quantity,6)+' / risk '+fmt(plans.long.risk_quote,4)+' USDT\\nSHORT: entry '+fmt(plans.short.entry,6)+' / SL '+fmt(plans.short.stop_loss,6)+' / TP1 '+fmt(plans.short.take_profit_1,6)+' / TP2 '+fmt(plans.short.take_profit_2,6)+' / R:R '+fmt(plans.short.reward_risk,2)+' / qty '+fmt(plans.short.quantity,6)+' / risk '+fmt(plans.short.risk_quote,4)+' USDT\\nCost model: '+plans.cost_model+' · '+plans.authorization:'No scenario plan: data/risk gate or minimum history blocked.';
  $('agentReasons').textContent=(d.specialists||[]).map(x=>x.name+': '+(x.reasons||[]).join('; ')).join('\\n')+'\\nBlockers: '+(r.blockers||[]).join(' | ')+'\\nData: '+(q.reasons||[]).join(' | ');
  $('agentAudit').textContent='Run: '+(audit.run_id||'—')+' · Engine: '+(audit.engine_version||'—')+' · '+(audit.specialist_count||0)+' specialists · Failed: '+((audit.failed_specialists||[]).join(', ')||'none')+'\\nInput SHA-256: '+(audit.input_sha256||'—')+'\\nOutput SHA-256: '+(audit.output_sha256||'—')+'\\nHistory ID: '+(d.decision_history_id??'—')+' · '+(d.provider||'—')+' · '+(d.symbol||sym)+' '+(d.timeframe||tf);
 }catch(e){
  $('agentBias').textContent='HOLD';$('agentCandidate').textContent='HOLD';
  $('agentDataQuality').textContent='UNAVAILABLE';$('agentReadiness').textContent='0/100';
  rows.innerHTML='<tr><td colspan="10">Unavailable</td></tr>';
  $('agentAdjudicator').textContent='Engine unavailable: '+e.message;
  $('agentReasons').textContent='Fail-closed: no trade candidate.';
  $('agentAudit').textContent='No audit record generated.';
 }finally{agentEngineBusy=false;}
}
async function loadPrediction(){const sym=$('symbol').value;const tf=$('tf').value;const box=$('predReasons');$('predDirection').textContent='…';try{const d=await api('/api/predict?symbol='+encodeURIComponent(sym)+'&timeframe='+encodeURIComponent(tf));if($('symbol').value!==sym)return;const fa=atlasLanguage==='fa';const dirs={LONG:fa?'خرید (LONG)':'LONG',SHORT:fa?'فروش (SHORT)':'SHORT',WAIT:fa?'انتظار':'WAIT',BLOCKED:fa?'مسدود':'BLOCKED'};$('predDirection').textContent=dirs[d.direction]||d.direction;$('predConfidence').textContent=d.confidence_score?d.confidence_score+' / 85':(fa?'بدون امتیاز':'N/A');$('predEntry').textContent=fmtToman(d.entry_reference,0);$('predStop').textContent=d.stop_loss==null?'—':fmtToman(d.stop_loss,0);$('predTarget').textContent=d.take_profit==null?'—':fmtToman(d.take_profit,0);$('predScores').textContent=fmt(d.score_long,2)+' / '+fmt(d.score_short,2);box.textContent=(d.reasons||[]).join(' · ')+'\n'+(fa?'تایم‌فریم: ':'Timeframe: ')+d.timeframe+' · '+(fa?'منبع: ':'Provider: ')+(d.provider||'—')+' · '+(d.model_type||d.disclaimer||'')}catch(e){$('predDirection').textContent=atlasLanguage==='fa'?'داده ناموجود':'Unavailable';$('predConfidence').textContent='—';$('predEntry').textContent=$('predStop').textContent=$('predTarget').textContent=$('predScores').textContent='—';box.textContent=(atlasLanguage==='fa'?'خطا/داده ناموجود: ':'Unavailable: ')+e.message}}
async function loadMTF(){const sym=$('symbol').value;const out=$('mtfGate');out.textContent=atlasLanguage==='fa'?'در حال بررسی سه تایم‌فریم…':'Evaluating 15m/1h/4h…';try{const d=await api('/api/predict-mtf?symbol='+encodeURIComponent(sym));if($('symbol').value!==sym)return;const g=d.confirmation;const dirs=g.directions||{};out.textContent=g.status+' · '+g.direction+' · '+Object.entries(dirs).map(([tf,side])=>tf+': '+side).join(' / ')+' · '+g.reason+(Object.keys(d.errors||{}).length?' · errors: '+Object.keys(d.errors).join(', '):'');}catch(e){out.textContent='MTF unavailable: '+e.message;}}
async function loadAgentScorecard(){const note=$('agentScoreNote'),body=$('agentScoreRows');note.textContent=atlasLanguage==='fa'?'در حال ارزیابی پیش‌بینی‌های تکمیل‌شده…':'Loading resolved forecast diagnostics…';body.innerHTML='<tr><td colspan="13">Loading…</td></tr>';try{const d=await api('/api/ai-agent-scorecard?minimum_samples=100'),sc=d.scorecard||{},reports=sc.reports||[],scores=[];for(const report of reports){const horizon=report.horizon_bars,items=(report.scorecard||{}).scores||[];for(const item of items)scores.push({horizon,agent:item.agent,samples:item.samples,clusters:item.time_blocks,clusterAccuracy:item.block_accuracy,accuracy:item.accuracy,brier:item.brier,confidence:item.mean_confidence,lower:item.lower_95,mbbLow:item.bootstrap_lower_95,mbbHigh:item.bootstrap_upper_95,probAbove:item.bootstrap_probability_above_50,bootstrapStatus:item.bootstrap_status,rank:item.rank})}body.innerHTML=scores.map(x=>'<tr><td>'+escapeText(x.horizon)+'</td><td>'+escapeText(x.agent)+'</td><td>'+escapeText(x.samples)+'</td><td>'+escapeText(x.clusters)+'</td><td>'+fmt(x.clusterAccuracy,3)+'</td><td>'+fmt(x.accuracy,3)+'</td><td>'+fmt(x.brier,3)+'</td><td>'+fmt(x.confidence,3)+'</td><td>'+fmt(x.lower,3)+'</td><td>'+(x.mbbLow==null?'—':fmt(x.mbbLow,3)+'–'+fmt(x.mbbHigh,3))+'</td><td>'+fmt(x.probAbove,3)+'</td><td>'+escapeText(x.bootstrapStatus||'—')+'</td><td>'+escapeText(x.rank??'—')+'</td></tr>').join('')||'<tr><td colspan="13">No resolved directional predictions yet</td></tr>';const eligible=scores.filter(x=>x.rank!==null&&x.rank!==undefined).length;note.textContent=(atlasLanguage==='fa'?'تکمیل‌شده: ':'Resolved: ')+(sc.resolved_directional_samples??0)+' · '+(atlasLanguage==='fa'?'در انتظار: ':'Pending: ')+(d.pending_count??0)+' · '+(atlasLanguage==='fa'?'رتبه‌پذیر: ':'Rank-eligible: ')+eligible+'/'+scores.length+' · '+(atlasLanguage==='fa'?'حداقل بلوک روزانه: ':'Minimum UTC day blocks: ')+(d.minimum_time_blocks??30)+' · '+(d.read_only?'Read-only':'')}catch(e){body.innerHTML='<tr><td colspan="13">Unavailable</td></tr>';note.textContent=(atlasLanguage==='fa'?'امتیازها در دسترس نیست: ':'Scorecard unavailable: ')+e.message}}
async function loadJournalOverview(){const note=$('jrNote');note.textContent=atlasLanguage==='fa'?'در حال خواندن آرشیو…':'Reading journal archive…';try{const d=await api('/api/journal-overview');const sig=d.signals||{},dec=d.decisions||{},ds=d.datasets||{};$('jrSignals').textContent=sig.total??0;$('jrOpen').textContent=sig.open??0;$('jrDecisions').textContent=dec.count??0;$('jrCandles').textContent=ds.candles??0;$('jrFx').textContent=d.fx_observations??0;const integ=dec.integrity||{},quality=dec.quality||{};$('jrIntegrity').textContent=integ.valid===true?'VALID':integ.valid===false?'BROKEN':integ.reason||'UNKNOWN';$('jrIntegrity').className='value '+(integ.valid===true?'good':integ.valid===false?'bad':'warn');$('jrQuality').textContent=quality.status||'UNKNOWN';$('jrQuality').className='value '+(quality.status==='HEALTHY'?'good':quality.status==='SUSPECT'?'warn':'bad');$('jrStats').textContent=JSON.stringify(sig.stats||{},null,2);$('jrDataset').textContent=JSON.stringify({databases:ds.databases||[],candle_count:ds.candles||0,latest_candle:ds.latest||null,decision_archive:dec.archive||null,decision_quality:quality,background_workers:workers},null,2);const rows=sig.recent||[];$('jrRows').innerHTML=rows.map(x=>'<tr><td>'+escapeText(x.symbol)+'</td><td>'+escapeText(x.timeframe)+'</td><td>'+escapeText(x.side)+'</td><td>'+escapeText(x.status)+'</td><td>'+escapeText(x.outcome||'—')+'</td><td>'+fmt(x.result_r,2)+'</td></tr>').join('')||'<tr><td colspan="6">Empty journal</td></tr>';const workers=d.workers||{},workerNames={outcome:atlasLanguage==='fa'?'ارزیاب نتایج':'Outcome worker',forecast_capture:atlasLanguage==='fa'?'ثبت پیش‌بینی':'Forecast capture'};const workerLine=Object.entries(workers).map(([key,w])=>workerNames[key]+' '+(w.status||'UNKNOWN')+(w.age_seconds==null?'':' '+w.age_seconds+'s')+(w.resolved==null?'':' · resolved '+w.resolved)+(w.fetch_error_count?' · fetch errors '+w.fetch_error_count:'')+(w.failed_provider_markets?' · provider failures '+w.failed_provider_markets:'')).join(' | ');note.textContent=(atlasLanguage==='fa'?'آخرین به‌روزرسانی: ':'Updated: ')+new Date().toLocaleString(atlasLanguage==='fa'?'fa-IR':'en-US')+' · '+(d.read_only?'Read-only':'')+(workerLine?' · '+workerLine:'');}catch(e){note.textContent=(atlasLanguage==='fa'?'خواندن ژورنال ناموفق: ':'Journal load failed: ')+e.message}}async function loadSignalHistory(){const note=$('sigNote');note.textContent='Loading signal journal…';try{const h=await api('/api/signal-history?limit=100'),st=await api('/api/signal-stats');$('sigCount').textContent=st.resolved_count??0;$('sigWin').textContent=st.win_rate_pct==null?'—':st.win_rate_pct+'%';$('sigExp').textContent=st.expectancy_r==null?'—':st.expectancy_r+' R';$('sigPF').textContent=st.profit_factor==null?'—':st.profit_factor;const rows=h.signals||[];$('sigRows').innerHTML=rows.map(x=>'<tr><td>'+escapeText(x.symbol)+'</td><td>'+x.side+'</td><td>'+x.status+'</td><td>'+escapeText(x.outcome||'—')+'</td><td>'+fmt(x.result_r,2)+'</td></tr>').join('')||'<tr><td colspan="5">Empty journal</td></tr>';note.textContent='Journal records: '+rows.length+' · unresolved and ambiguous outcomes are not counted as wins.'}catch(e){note.textContent='History unavailable: '+e.message}}
async function evaluateSignals(){const note=$('sigNote');note.textContent='Evaluating future candles…';try{const d=await api('/api/signal-evaluate');note.textContent='Updated: '+(d.updated||[]).length+' · errors: '+Object.keys(d.errors||{}).length+' · '+JSON.stringify(d.stats);await loadSignalHistory()}catch(e){note.textContent='Evaluation unavailable: '+e.message}}
async function loadPredictiveScanner(){window.scannedPredictive=true;const box=$('predictScanRows'),status=$('predictScanStatus'),reasons=$('predictScanReasons');box.innerHTML='<tr><td colspan="8">'+(atlasLanguage==='fa'?'در حال اسکن محدود نمادها…':'Scanning capped symbol set…')+'</td></tr>';status.textContent=atlasLanguage==='fa'?'اسکن ترتیبی؛ رتبه‌بندی نقدینگی نیست':'Deterministic symbol order; not liquidity-ranked';try{const d=await api('/api/predict-scanner?timeframe='+encodeURIComponent($('scanTf').value)+'&limit='+encodeURIComponent($('scanLimit').value));const rows=d.signals||[];box.innerHTML=rows.map(x=>'<tr><td>'+escapeText(x.symbol)+'</td><td class="'+(x.direction==='LONG'?'positive':'negative')+'">'+x.direction+'</td><td>'+fmt(x.confidence_score,1)+'</td><td>'+fmtToman(x.entry_reference,0)+'</td><td>'+fmtToman(x.stop_loss,0)+'</td><td>'+fmtToman(x.take_profit,0)+' </td><td>'+escapeText(x.quality_grade||'F')+' ('+fmt(x.quality_score,0)+')</td><td>'+escapeText(x.market_regime||'—')+'</td></tr>').join('')||'<tr><td colspan="6">'+(atlasLanguage==='fa'?'سیگنال واجد شرایطی یافت نشد':'No qualifying signals')+'</td></tr>';status.textContent=(atlasLanguage==='fa'?'بررسی‌شده: ':'Scanned: ')+d.scanned+' · '+(atlasLanguage==='fa'?'محاسبه‌شده: ':'Computed: ')+d.computed+' · '+(atlasLanguage==='fa'?'سیگنال: ':'Signals: ')+rows.length+' · '+(d.cached?'cached':'fresh')+' · '+d.universe_source+' · '+d.rank_method;const details=[...rows,...(d.wait||[])].map(x=>x.symbol+' '+x.direction+' score='+x.confidence_score+' reasons='+((x.reasons||[]).join('; '))).concat(Object.entries(d.errors||{}).map(([k,v])=>k+' unavailable: '+v));reasons.textContent=details.join('\n')||'No results';}catch(e){status.textContent=(atlasLanguage==='fa'?'اسکن ناموفق: ':'Scan unavailable: ')+e.message;box.innerHTML='<tr><td colspan="6">Unavailable</td></tr>';reasons.textContent='';}}
async function loadChart(){let sym=$('symbol').value;try{let d=await api('/api/ohlcv?symbol='+encodeURIComponent(sym)+'&timeframe='+encodeURIComponent($('tf').value));let rows=d.candles;if(!rows.length)throw Error('No candles');let vals=rows.flatMap(x=>[Number(x.high),Number(x.low)]);let min=Math.min(...vals),max=Math.max(...vals),span=max-min||1;let y=v=>94-((v-min)/span)*88;let step=100/rows.length,w=Math.max(.35,step*.52);let candles=rows.map((c,i)=>{let x=(i+.5)*step,up=Number(c.close)>=Number(c.open),color=up?'#42c99a':'#ff7777';let top=Math.min(y(Number(c.open)),y(Number(c.close))),h=Math.max(.45,Math.abs(y(Number(c.open))-y(Number(c.close))));return `<line x1="${x}" y1="${y(Number(c.high))}" x2="${x}" y2="${y(Number(c.low))}" stroke="${color}" stroke-width=".45"/><rect x="${x-w/2}" y="${top}" width="${w}" height="${h}" fill="${color}"/>`}).join('');$('chart').innerHTML=`<svg viewBox="0 0 100 100" preserveAspectRatio="none" style="width:100%;height:100%;overflow:visible">${candles}<line x1="0" y1="94" x2="100" y2="94" stroke="#34536b" stroke-width=".4"/></svg>`}catch(e){$('chart').textContent=(atlasLanguage==='fa'?'نمودار در دسترس نیست: ':'Chart unavailable: ')+e.message}}let scannerData=null;
function escapeText(value){return String(value===null||value===undefined?'':value).replace(/[&<>"']/g,function(ch){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]})}
function renderScanner(){
 if(!scannerData)return;
 const d=scannerData,fa=atlasLanguage==='fa';
 const factors={wide_24h_range:fa?'دامنه نوسان ۲۴ساعته وسیع':'Wide 24h high-low range',large_24h_move:fa?'نوسان شدید ۲۴ساعته':'Large 24h move',elevated_funding:fa?'فاندینگ غیرعادی':'Elevated funding',low_relative_turnover:fa?'گردش نسبی پایین':'Low relative turnover',baseline_market_risk:fa?'ریسک پایه بازار':'Baseline market risk'};
 const levels={LOW:fa?'پایین':'LOW',MODERATE:fa?'متوسط':'MODERATE',HIGH:fa?'زیاد':'HIGH',EXTREME:fa?'بسیار زیاد':'EXTREME'};
 const rowHtml=function(x){const gate=x.scan_eligible?(fa?'واجد شرایط':'ELIGIBLE'):(fa?'رد شده':'BLOCKED');return '<tr onclick="pickSymbol(\''+escapeText(x.symbol)+'\')"><td>'+escapeText(x.symbol)+'</td><td>'+fmtToman(x.last_price,0)+'</td><td class="'+(Number(x.change_24h_pct)>=0?'positive':'negative')+'">'+fmt(x.change_24h_pct,2)+'%</td><td>'+fmt(x.turnover_24h,0)+' USDT</td><td>'+(x.open_interest_value_usd==null?'—':fmtQuote(x.open_interest_value_usd,0))+'</td><td>'+(x.spread_bps==null?'—':fmt(x.spread_bps,1)+' bps')+'</td><td>'+(Number(x.funding_rate)*100).toFixed(4)+'%</td><td>'+fmt(x.value_score,1)+'</td><td>'+fmt(x.risk_score,1)+'</td><td>'+(levels[x.risk_level]||escapeText(x.risk_level))+'</td><td class="'+(x.scan_eligible?'positive':'warn')+'">'+gate+'</td></tr>'};
 $('scanRows').innerHTML=(d.rows||[]).map(rowHtml).join('')||'<tr><td colspan="11">'+(fa?'داده‌ای برای نمایش وجود ندارد':'No rows available')+'</td></tr>';
 $('valuableRows').innerHTML=(d.valuable||[]).map(function(x){return '<tr onclick="pickSymbol(\''+escapeText(x.symbol)+'\')"><td>'+escapeText(x.symbol)+'</td><td>'+fmt(x.value_score,1)+'</td><td>'+fmtToman(x.turnover_24h,0)+'</td><td>'+fmt(x.change_24h_pct,2)+'%</td></tr>'}).join('')||'<tr><td colspan="4">—</td></tr>';
 $('riskRows').innerHTML=(d.risky||[]).map(function(x){return '<tr onclick="pickSymbol(\''+escapeText(x.symbol)+'\')"><td>'+escapeText(x.symbol)+'</td><td>'+fmt(x.risk_score,1)+'</td><td>'+(x.risk_factors||[]).map(function(f){return factors[f]||escapeText(f)}).join(fa?'، ':', ')+'</td><td>'+(Number(x.funding_rate)*100).toFixed(4)+'%</td></tr>'}).join('')||'<tr><td colspan="4">—</td></tr>';
 const source=escapeText(d.provider||'Unknown');
 const coverage={full_bulk_ticker_universe:fa?'خوراک کامل تیکرهای بازار':'Full bulk ticker feed',fallback_provider_universe:fa?'فهرست کامل منبع جایگزین':'Fallback provider universe',bounded_watchlist_partial:fa?'فهرست محدود؛ پوشش ناقص':'Bounded watchlist; partial coverage',ticker_universe_catalogue_unverified:fa?'تطبیق کاتالوگ تأیید نشد':'Catalogue match unverified',crypto_catalogue_unverified_no_rows:fa?'کاتالوگ رمزارز تأیید نشد؛ داده‌ای نمایش داده نمی‌شود':'Crypto catalogue unverified; rows withheld',unexpectedly_small_bulk_response:fa?'پاسخ ناقص یا غیرمنتظره':'Unexpectedly small bulk response',crypto_catalogue_verified_bitget:fa?'فهرست رمزارز با کاتالوگ Bitget تأیید شد':'Crypto catalogue verified by Bitget',crypto_catalogue_verified_bybit:fa?'فهرست رمزارز با کاتالوگ Bybit تأیید شد':'Crypto catalogue verified by Bybit',crypto_catalogue_verified_fallback:fa?'فهرست رمزارز با کاتالوگ جایگزین تأیید شد':'Crypto catalogue verified by fallback'};
 const time=d.exchange_timestamp_ms?new Date(Number(d.exchange_timestamp_ms)).toLocaleString(fa?'fa-IR':'en-US',{timeZone:'UTC'}):(fa?'ناموجود':'not supplied');
 const freshness=d.exchange_freshness||{status:'unknown'};const freshnessLabel={fresh:fa?'تازه':'fresh',stale:fa?'کهنه':'stale',clock_skew:fa?'اختلاف ساعت':'clock skew',unknown:fa?'نامشخص':'unknown'};
 $('scannerCoverage').textContent=(fa?'منبع: ':'Source: ')+source+' · '+(fa?'قراردادهای معتبر اسکن‌شده: ':'Active contracts scanned: ')+d.count+' · '+(fa?'واجد شرایط پژوهش: ':'Research eligible: ')+(d.eligible_count??0)+' · '+(coverage[d.coverage]||escapeText(d.coverage))+' · '+(fa?'زمان صرافی (UTC): ':'Exchange time (UTC): ')+time+' · '+(fa?'تازگی داده: ':'Data freshness: ')+(freshnessLabel[freshness.status]||escapeText(freshness.status))+' · '+(fa?'امتیازها ابتکاری‌اند؛ دروازه پژوهش مجوز معامله نیست':'Scores are heuristic; research gate is not trade authorization');
}
async function loadScanner(){
 $('scanRows').innerHTML='<tr><td colspan="11">'+(atlasLanguage==='fa'?'در حال دریافت داده بازار…':'Loading live market data…')+'</td></tr>';
 try{scannerData=await api('/api/scanner?limit=30');renderScanner();window.scanned=true}
 catch(e){$('scanRows').innerHTML='<tr><td colspan="11">'+(atlasLanguage==='fa'?'خطای اسکنر: ':'Scanner error: ')+escapeText(e.message)+'</td></tr>'}
}
function pickSymbol(s){$('symbol').value=s;document.querySelector('[data-tab="market"]').click();loadSnapshot()}
function calcRisk(){
 const displayRiskPrice=(value)=>(typeof fmtQuote==='function'?fmtQuote(value,2):fmt(value,6)+' USDT');
 const side=$('side').value;
 const lev=Number($('lev').value),entry=Number($('entry').value),mark=Number($('markInput').value),notional=Number($('notional').value);
 const tierLoaded=typeof riskTierState!=='undefined'&&riskTierState.loaded&&riskTierState.symbol===$('symbol').value;
 const tier=tierLoaded?riskTierState.selected:null;
 const mmr=tier?Number(tier.maintenance_margin_rate):Number($('mmr').value)/100;
 const deduction=tier?Number(tier.maintenance_margin_deduction||0):0;
 const invalid=(message)=>{
  $('pnl').textContent='—';$('pnl').className='value';$('liqdist').textContent='—';
  $('risknote').textContent=message||(atlasLanguage==='fa'?'ورودی نامعتبر است؛ اهرم، قیمت‌ها، ارزش پوزیشن و مارجین نگهداری را بررسی کنید.':'Invalid inputs. Check leverage, prices, notional and maintenance margin.');
 };
 if(tierLoaded&&!tier)return invalid(atlasLanguage==='fa'?'برای این ارزش پوزیشن سطح ریسک معتبر صرافی یافت نشد؛ محاسبه متوقف شد.':'No matching exchange risk tier for this position notional; calculation blocked.');
 if(![lev,entry,mark,notional,mmr,deduction].every(Number.isFinite)||!(lev>=1&&lev<=150&&entry>0&&mark>0&&notional>0&&mmr>=0&&mmr<1&&deduction>=0))return invalid();
 if(tier&&lev>Number(tier.max_leverage))return invalid((atlasLanguage==='fa'?'اهرم از حداکثر مجاز سطح ریسک بیشتر است: ':'Leverage exceeds the selected exchange tier maximum: ')+tier.max_leverage+'x');
 const qty=notional/entry;
 if(!Number.isFinite(qty)||qty<=0)return invalid();
 const pnl=(mark-entry)*qty*(side==='long'?1:-1);
 const positionValue=entry*qty;
 const numerator=side==='long'?(positionValue-positionValue/lev-deduction):(positionValue+positionValue/lev+deduction);
 const denominator=side==='long'?qty*(1-mmr):qty*(1+mmr);
 let liq=numerator/denominator,dist;
 if(side==='long'&&liq<=0){liq=0;dist=100;}
 else if(side==='long'){if(liq>=mark)return invalid('LONG liquidation threshold is not below mark price.');dist=(mark-liq)/mark*100;}
 else {if(liq<=mark)return invalid('SHORT liquidation threshold is not above mark price.');dist=(liq-mark)/mark*100;}
 if(![pnl,liq,dist].every(Number.isFinite)||denominator<=0)return invalid();
 $('pnl').textContent=(pnl>=0?'+':'')+displayRiskPrice(pnl);$('pnl').className='value '+(pnl>=0?'positive':'negative');
 $('liqdist').textContent=fmt(dist,2)+'% · '+displayRiskPrice(liq);
 const venueLabel=tier?(tier.source&&tier.source.startsWith('bitget')?'Bitget':tier.source&&tier.source.startsWith('okx')?'OKX':'Bybit'):'manual MMR';
 const source=tier?(venueLabel+' exchange tier '+tier.tier+' ('+tier.source+')'):'manual MMR (not exchange-verified)';
 const deductionMissing=Boolean(tier&&tier.maintenance_margin_deduction_verified===false);
 $('risknote').textContent=(atlasLanguage==='fa'?'قیمت لیکوییدیشن تخمینی با فرمول مارجین ایزوله خطی محاسبه شد. منبع: ':'Estimated isolated linear liquidation using tier-aware formula. Source: ')+source+'. '+(deductionMissing?(atlasLanguage==='fa'?'API عمومی کسورات MMR را منتشر نکرده؛ مقدار صفر صرفاً فرض محاسباتی است و برآورد ممکن است خوش‌بینانه باشد. ':'Public API does not publish MMR deduction; zero is a modeling assumption and the estimate may be optimistic. '):'')+(atlasLanguage==='fa'?'کارمزد بستن، فاندینگ، مارجین افزوده، کراس‌مارجین و موجودی کیف پول لحاظ نشده‌اند. این قیمت رسمی صرافی نیست.':'Closing fees, funding, added margin, cross margin and wallet equity are not modeled. This is not an official exchange liquidation price.');
}
async function loadPaperSafety(){const badge=$('paperKillBadge'),button=$('paperKillButton'),detail=$('paperKillDetail');try{const d=await api('/api/paper-overview');const k=d.kill_switch||{};const tripped=k.tripped===true;badge.textContent=tripped?(atlasLanguage==='fa'?'توقف اضطراری فعال':'EMERGENCY STOP ACTIVE'):(atlasLanguage==='fa'?'اجرای آزمایشی مجاز':'PAPER ENABLED');badge.className='pill '+(tripped?'bad':'good');button.textContent=tripped?(atlasLanguage==='fa'?'بازنشانی توقف (فقط Paper)':'Reset stop (Paper only)'):(atlasLanguage==='fa'?'فعال‌کردن توقف اضطراری':'Engage emergency stop');button.dataset.action=tripped?'reset':'trip';detail.textContent=JSON.stringify({mode:tripped?'HALTED':'PAPER_ONLY',reason:k.reason||null,changed_at:k.changed_at||null,live_trading_enabled:false,exchange_order_routes:false},null,2)}catch(e){badge.textContent=atlasLanguage==='fa'?'وضعیت نامشخص':'STATE UNKNOWN';badge.className='pill bad';button.disabled=true;detail.textContent=e.message+' · Fail closed: no new paper entry should be authorized.'}}
async function togglePaperKillSwitch(){const button=$('paperKillButton'),action=button.dataset.action;if(!action)return;let payload;if(action==='trip'){payload={action:'trip',reason:'Emergency stop engaged from Atlas dashboard'}}else{const phrase=window.prompt(atlasLanguage==='fa'?'برای بازنشانی دقیقاً عبارت RESET EMERGENCY STOP را وارد کنید:':'Type exactly RESET EMERGENCY STOP to release the paper stop:');if(phrase!=='RESET EMERGENCY STOP')return;payload={action:'reset',confirmation:phrase}}button.disabled=true;try{const response=await fetch('/api/paper/kill-switch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),cache:'no-store'});const data=await response.json();if(!response.ok)throw Error(data.error||'HTTP '+response.status);await loadPaperSafety()}catch(e){$('paperKillDetail').textContent=(atlasLanguage==='fa'?'تغییر وضعیت ناموفق: ':'Safety transition failed: ')+e.message}finally{button.disabled=false}}
async function loadStorageHealth(){try{const sh=await api('/api/storage-health');$('storageStatus').textContent=atlasLanguage==='fa'?({HEALTHY:'سالم',WARNING:'هشدار',CRITICAL:'بحرانی'}[sh.status]||'نامشخص'):sh.status;$('storageStatus').className='value '+(sh.status==='HEALTHY'?'good':sh.status==='WARNING'?'warn':'bad');$('storageFree').textContent=(atlasLanguage==='fa'?'فضای آزاد: ':'Free: ')+(Number(sh.mount_free_bytes)/1024**3).toFixed(2)+' GB · '+(atlasLanguage==='fa'?'دیتابیس: ':'DB: ')+(Number(sh.database_bytes)/1024**3).toFixed(2)+' GB';return sh;}catch(e){$('storageStatus').textContent='UNKNOWN';$('storageStatus').className='value bad';$('storageFree').textContent=String(e).slice(0,100);return {status:'UNKNOWN',research_writes_allowed:false};}}
async function init(){try{await updateFxRate();}catch(e){tomanRate=null;}let savedCurrency='USD';try{savedCurrency=localStorage.getItem('atlas-currency')||'USD'}catch(e){}setCurrencyMode(savedCurrency);let saved='en';try{saved=localStorage.getItem('atlas-language')||'en'}catch(e){}setLanguage(saved);try{let h=await api('/api/health');$('sysStatus').textContent=h.status;$('connection').textContent=atlasLanguage==='fa'?'آنلاین · فقط خواندنی':'Online · read-only';let sh=await loadStorageHealth();$('diagnostics').textContent=JSON.stringify({health:h,storage:sh},null,2);setInterval(()=>{if(document.visibilityState==='visible')loadStorageHealth()},30000);}catch(e){$('connection').textContent=atlasLanguage==='fa'?'سرور در دسترس نیست':'Server unavailable';if($('storageStatus'))$('storageStatus').textContent='UNKNOWN'}await loadSymbols();await loadSnapshot();loadHistoricalBackfill();await loadPaperSafety();setInterval(loadPaperSafety,15000);setInterval(updateFxRate,15000);setInterval(()=>{if(document.visibilityState==='visible')loadSnapshot()},60000);setInterval(()=>{if(document.visibilityState==='visible'&&document.querySelector('[data-tab=treasury].active'))loadTreasury()},30000)}init();
</script></body></html>'''

def classify_exchange_freshness(timestamp_ms, now_ms=None, max_age_seconds=90):
    """Classify exchange timestamps without treating local fetch time as exchange time."""
    if timestamp_ms in (None, ""):
        return {"status": "unknown", "age_seconds": None, "threshold_seconds": max_age_seconds}
    try:
        timestamp = float(timestamp_ms)
        now = float(time.time() * 1000 if now_ms is None else now_ms)
        if not math.isfinite(timestamp) or not math.isfinite(now) or timestamp <= 0:
            raise ValueError("invalid timestamp")
        age = (now - timestamp) / 1000
        if age < -30:
            status = "clock_skew"
        elif age > max_age_seconds:
            status = "stale"
        else:
            status = "fresh"
        return {"status": status, "age_seconds": max(0.0, round(age, 2)),
                "threshold_seconds": max_age_seconds}
    except (ValueError, TypeError, OverflowError):
        return {"status": "unknown", "age_seconds": None, "threshold_seconds": max_age_seconds}


def compare_exchange_prices(quotes, threshold_pct=0.5):
    """Compare positive finite mark prices; report dispersion and possible outliers."""
    valid=[]
    rejected=[]
    for quote in quotes:
        source=str(quote.get("source", "unknown"))
        try:
            price=float(quote.get("mark_price"))
            if not math.isfinite(price) or price <= 0:
                raise ValueError("invalid price")
            valid.append({"source":source,"mark_price":price,"timestamp":quote.get("timestamp")})
        except (TypeError,ValueError,OverflowError):
            rejected.append(source)
    if len(valid)<2:
        return {"status":"insufficient_sources","source_count":len(valid),"quotes":valid,"rejected_sources":rejected,"dispersion_pct":None,"threshold_pct":threshold_pct,"outliers":[]}
    prices=sorted(x["mark_price"] for x in valid)
    mid=len(prices)//2
    median=prices[mid] if len(prices)%2 else (prices[mid-1]+prices[mid])/2
    deviations=[abs(x["mark_price"]-median)/median*100 for x in valid]
    outliers=[x["source"] for x,d in zip(valid,deviations) if d>threshold_pct]
    dispersion=(max(prices)-min(prices))/median*100
    status="divergent" if dispersion>threshold_pct else "consistent"
    return {"status":status,"source_count":len(valid),"median_price":median,"dispersion_pct":round(dispersion,6),"threshold_pct":threshold_pct,"quotes":valid,"rejected_sources":rejected,"outliers":outliers}

def compute_oi_delta(previous, latest, *, interval, provider):
    """Calculate observed OI change; reject non-finite or non-positive inputs."""
    previous=float(previous); latest=float(latest)
    if not math.isfinite(previous) or not math.isfinite(latest) or previous<=0 or latest<=0:
        raise ValueError("open-interest observations must be finite and positive")
    delta=latest-previous
    return {"previous":previous,"latest":latest,"delta":delta,"delta_pct":delta/previous*100,"interval":interval,"provider":provider,"source_status":"observed"}

def cached(key, fn):
    now=time.time()
    with _lock:
        item=_cache.get(key)
        if item and now-item[0] < CACHE_TTL: return item[1], True
    value=fn()
    with _lock: _cache[key]=(now,value)
    return value, False

_paper_engine_instance = None
_paper_engine_lock = threading.RLock()


def get_paper_engine():
    """Return one persistent, paper-only engine/ledger per Android process."""
    global _paper_engine_instance
    with _paper_engine_lock:
        if _paper_engine_instance is None:
            from atlas.execution.paper import PaperTradingEngine
            from atlas.trading.ledger import PaperLedger
            ledger = PaperLedger(database='runtime/paper_ledger.sqlite3')
            _paper_engine_instance = (PaperTradingEngine(ledger), ledger)
        return _paper_engine_instance


PAPER_MONITOR_STATE = {'last_check': None, 'last_error': None, 'positions_seen': 0, 'positions_closed': 0, 'interval_seconds': 15}


def paper_position_monitor_worker(interval_seconds: int = 15):
    """Monitor existing paper brackets using fresh public Mark Price only."""
    while True:
        try:
            engine, ledger = get_paper_engine()
            with _paper_engine_lock:
                positions = ledger.open_positions()
            closed = 0
            errors = []
            if positions:
                provider = bybit()
                for position in positions:
                    try:
                        mark = provider.fetch_mark_price(position.symbol)
                        if mark.get('symbol') != position.symbol or mark.get('source') != 'bybit':
                            raise ValueError('paper monitor Mark Price provenance mismatch')
                        mark_time = datetime.fromisoformat(str(mark['timestamp']))
                        candle_kwargs = {}
                        try:
                            recent = provider.fetch_ohlcv(position.symbol, '1m', 2)
                            if recent:
                                candle = recent[-1]
                                candle_kwargs = {
                                    'candle_open': float(candle.open),
                                    'candle_high': float(candle.high),
                                    'candle_low': float(candle.low),
                                    'candle_timestamp': candle.timestamp,
                                }
                        except Exception:
                            # Mark Price monitoring remains available if the
                            # supplemental one-minute range cannot be fetched.
                            candle_kwargs = {}
                        with _paper_engine_lock:
                            outcome = engine.monitor_position(position.symbol, mark_price=float(mark['mark_price']), mark_fetched_at=mark_time, max_mark_age_seconds=30, **candle_kwargs)
                        if outcome.closed_trade_id is not None:
                            closed += 1
                    except Exception as position_exc:
                        errors.append(f'{position.symbol}: {type(position_exc).__name__}: {str(position_exc)[:120]}')
            PAPER_MONITOR_STATE.update({'last_check': datetime.now(UTC).isoformat(), 'last_error': '; '.join(errors)[:400] if errors else None, 'positions_seen': len(positions), 'positions_closed': int(PAPER_MONITOR_STATE.get('positions_closed', 0)) + closed, 'interval_seconds': interval_seconds})
        except Exception as exc:
            PAPER_MONITOR_STATE.update({'last_check': datetime.now(UTC).isoformat(), 'last_error': f'{type(exc).__name__}: {str(exc)[:240]}'})
        time.sleep(interval_seconds)


def bybit():
    from atlas.market_data.bybit import BybitMarketDataProvider
    return BybitMarketDataProvider(market_type='linear', timeout_seconds=8)

def fetch_available_futures_symbols():
    """Return verified active USDT perpetual symbols with bounded persistent cache."""
    cache_path = Path(__file__).resolve().parent / "runtime" / "state" / "futures_symbols.json"
    now = time.time()
    disk_cache = None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        symbols = payload.get("symbols", [])
        fetched_at = float(payload.get("fetched_at", 0))
        provider = str(payload.get("provider", ""))
        valid_symbols = sorted({str(x).upper() for x in symbols
            if re.fullmatch(r"[A-Z0-9]{2,25}USDT", str(x).upper())})
        if valid_symbols and fetched_at > 0 and now >= fetched_at:
            disk_cache = (valid_symbols, provider, now - fetched_at)
            # Avoid waiting for the exchange on a fresh startup cache hit.
            if disk_cache[2] <= 6 * 3600:
                return valid_symbols, provider + " (persistent cache)"
    except (OSError, ValueError, TypeError, AttributeError):
        pass

    errors = {}
    def save_cache(symbols, provider):
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            data = {"symbols": sorted(set(symbols)), "provider": provider, "fetched_at": time.time()}
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cache_path)
        except OSError:
            pass

    # Reachability on this Android network favors Bitget; Bybit previously returned 403.
    try:
        from atlas.market_data.bitget import BitgetMarketDataProvider
        symbols = BitgetMarketDataProvider(timeout_seconds=5).fetch_available_symbols()
        if symbols:
            save_cache(symbols, "Bitget crypto USDT Futures primary")
            return symbols, "Bitget crypto USDT Futures primary"
        raise RuntimeError("Bitget returned no active crypto USDT perpetuals")
    except Exception as exc:
        errors["bitget"] = str(exc)
    try:
        from atlas.market_data.okx import OKXMarketDataProvider
        symbols = OKXMarketDataProvider(timeout_seconds=5).fetch_available_symbols()
        if symbols:
            save_cache(symbols, "OKX crypto Linear fallback")
            return symbols, "OKX crypto Linear fallback"
        raise RuntimeError("OKX returned no active crypto USDT perpetuals")
    except Exception as exc:
        errors["okx"] = str(exc)
    try:
        symbols = bybit().fetch_available_symbols()
        if symbols:
            save_cache(symbols, "Bybit Linear last-resort fallback")
            return symbols, "Bybit Linear last-resort fallback"
        raise RuntimeError("Bybit returned no active crypto USDT perpetuals")
    except Exception as exc:
        errors["bybit"] = str(exc)

    # A verified cache may be used for outages, but never indefinitely.
    if disk_cache and disk_cache[2] <= 48 * 3600:
        return disk_cache[0], disk_cache[1] + " (stale cache; exchange refresh failed)"
    raise RuntimeError(json.dumps(errors, ensure_ascii=False))


def get_snapshot(sym):
    """Prefer the verified reachable exchange; fallback remains futures-only."""
    errors={}
    try:
        from atlas.market_data.bitget import BitgetMarketDataProvider
        provider=BitgetMarketDataProvider(timeout_seconds=5)
        price=provider.fetch_mark_price(sym)
        metrics=provider.fetch_current_derivatives_metrics(sym)
        ticker=provider.fetch_ticker(sym)
        raw=ticker.get('nextFundingTime')
        if raw not in (None,''):
            metrics['next_funding_time']=raw
        return {'symbol':sym,'provider':'Bitget crypto USDT Futures','price':price,
                'metrics':metrics,'metrics_status':'available','mode':'read-only'}
    except Exception as exc: errors['bitget']=str(exc)
    try:
        from atlas.market_data.okx import OKXMarketDataProvider
        o=OKXMarketDataProvider(timeout_seconds=7)
        price=o.fetch_mark_price(sym); metrics=o.fetch_derivatives_metrics(sym)
        return {'symbol':sym,'provider':'OKX Linear fallback','price':price,'metrics':metrics,
                'metrics_status':'available','fallback_reason':errors,'mode':'read-only'}
    except Exception as exc: errors['okx']=str(exc)
    try:
        b=bybit(); price=b.fetch_mark_price(sym); metrics=b.fetch_current_derivatives_metrics(sym)
        ticker=b._get_json('/v5/market/tickers',{'category':'linear','symbol':sym}).get('result',{}).get('list',[{}])[0]
        for source,target in [('price24hPcnt','price_change_24h_pct'),('turnover24h','turnover_24h'),('nextFundingTime','next_funding_time')]:
            raw=ticker.get(source)
            if raw not in (None,''):
                metrics[target]=raw if target=='next_funding_time' else float(raw)*(100 if target=='price_change_24h_pct' else 1)
        return {'symbol':sym,'provider':'Bybit Linear last-resort fallback','price':price,
                'metrics':metrics,'metrics_status':'available','fallback_reason':errors,'mode':'read-only'}
    except Exception as exc: errors['bybit']=str(exc)
    raise RuntimeError(json.dumps(errors,ensure_ascii=False))

_EXCHANGE_CREDENTIALS = {
    "bitget": {"label": "Bitget", "passphrase": True, "secret": True, "testable": True},
    "okx": {"label": "OKX", "passphrase": True, "secret": True, "testable": True},
    "bybit": {"label": "Bybit", "passphrase": False, "secret": True, "testable": True},
    "nobitex": {"label": "Nobitex", "passphrase": False, "secret": False, "testable": False},
    "ramzinex": {"label": "Ramzinex", "passphrase": False, "secret": True, "testable": True},
}


def _exchange_vault_paths():
    root = Path(__file__).resolve().parent / "runtime" / "secrets"
    return root / "exchange-vault.json.enc", root / "exchange-vault-meta.json"


def _atomic_private_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temp_name = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
        os.chmod(path, 0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _local_vault_secret() -> str:
    """Return a device-local random vault key stored with private permissions."""
    root = Path(__file__).resolve().parent / "runtime" / "secrets"
    key_path = root / "exchange-vault.key"
    if key_path.exists():
        if key_path.stat().st_size != 32:
            raise RuntimeError("Local vault key is damaged; credentials were not changed")
        return key_path.read_bytes().hex()
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    key = py_secrets.token_bytes(32)
    _atomic_private_write(key_path, key)
    return key.hex()


def _derive_exchange_vault_keys(password: str, salt: bytes) -> tuple[bytes, bytes]:
    if len(password) < 16 or len(password) > 256:
        raise ValueError("Vault password must contain 16 to 256 characters")
    try:
        import pyaes  # noqa: F401 - explicit dependency check before touching vault
    except ImportError as exc:
        raise RuntimeError("Install pyaes before using the encrypted exchange vault") from exc
    material = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600_000, dklen=64)
    return material[:32], material[32:]


def _aes_cbc_encrypt(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    import pyaes
    padding = 16 - (len(plaintext) % 16)
    padded = plaintext + bytes([padding]) * padding
    cipher = pyaes.AESModeOfOperationCBC(key, iv=iv)
    return b"".join(cipher.encrypt(padded[offset:offset + 16])
                    for offset in range(0, len(padded), 16))


def _aes_cbc_decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    import pyaes
    if not ciphertext or len(ciphertext) % 16:
        raise ValueError("Invalid encrypted vault ciphertext")
    cipher = pyaes.AESModeOfOperationCBC(key, iv=iv)
    padded = b"".join(cipher.decrypt(ciphertext[offset:offset + 16])
                    for offset in range(0, len(ciphertext), 16))
    padding = padded[-1]
    if not 1 <= padding <= 16 or not hmac.compare_digest(padded[-padding:], bytes([padding]) * padding):
        raise ValueError("Invalid encrypted vault padding")
    return padded[:-padding]

def _load_exchange_vault(password: str, *, create: bool = False) -> tuple[dict, bytes]:
    vault_path, _ = _exchange_vault_paths()
    if not vault_path.exists():
        if not create:
            raise ValueError("No encrypted exchange vault exists")
        return {}, py_secrets.token_bytes(16)
    if vault_path.stat().st_size > 256_000:
        raise ValueError("Encrypted exchange vault exceeds size limit")
    try:
        payload = json.loads(vault_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Encrypted exchange vault is malformed")
        if (payload.get("version") != 1
                or payload.get("kdf") != "PBKDF2-HMAC-SHA256"
                or payload.get("iterations") != 600_000
                or payload.get("cipher") != "AES-256-CBC-HMAC-SHA256-ETM"):
            raise ValueError("Unsupported exchange vault format")
        salt = base64.b64decode(payload["salt"], validate=True)
        iv = base64.b64decode(payload["iv"], validate=True)
        ciphertext = base64.b64decode(payload["ciphertext"], validate=True)
        tag = base64.b64decode(payload["tag"], validate=True)
        if len(salt) != 16 or len(iv) != 16 or len(tag) != 32:
            raise ValueError("Invalid exchange vault metadata")
        encryption_key, authentication_key = _derive_exchange_vault_keys(password, salt)
        authenticated = b"AtlasExchangeVaultV1" + salt + iv + ciphertext
        expected_tag = hmac.new(authentication_key, authenticated, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise ValueError("Vault password is incorrect or encrypted vault is damaged")
        plaintext = _aes_cbc_decrypt(encryption_key, iv, ciphertext)
        credentials = json.loads(plaintext.decode("utf-8"))
        if not isinstance(credentials, dict):
            raise ValueError("Invalid exchange vault contents")
        return credentials, salt
    except (KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Encrypted exchange vault is malformed") from None


def _save_exchange_vault(credentials: dict, password: str, salt: bytes) -> None:
    vault_path, _ = _exchange_vault_paths()
    encryption_key, authentication_key = _derive_exchange_vault_keys(password, salt)
    iv = py_secrets.token_bytes(16)
    plaintext = json.dumps(credentials, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ciphertext = _aes_cbc_encrypt(encryption_key, iv, plaintext)
    authenticated = b"AtlasExchangeVaultV1" + salt + iv + ciphertext
    tag = hmac.new(authentication_key, authenticated, hashlib.sha256).digest()
    payload = {"version": 1, "kdf": "PBKDF2-HMAC-SHA256", "iterations": 600_000,
               "cipher": "AES-256-CBC-HMAC-SHA256-ETM",
               "salt": base64.b64encode(salt).decode("ascii"),
               "iv": base64.b64encode(iv).decode("ascii"),
               "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
               "tag": base64.b64encode(tag).decode("ascii")}
    _atomic_private_write(vault_path, json.dumps(payload, separators=(",", ":")).encode("utf-8"))

def _read_exchange_metadata() -> dict:
    _, meta_path = _exchange_vault_paths()
    if not meta_path.exists() or meta_path.stat().st_size > 64_000:
        return {}
    try:
        value = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return {}
        return {key: item for key, item in value.items() if key in _EXCHANGE_CREDENTIALS and isinstance(item, dict)}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _write_exchange_metadata(metadata: dict) -> None:
    _, meta_path = _exchange_vault_paths()
    _atomic_private_write(meta_path, json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _ai_vault_metadata_path() -> Path:
    return Path(__file__).resolve().parent / "runtime" / "secrets" / "ai-vault-meta.json"


def _read_ai_vault_metadata() -> dict:
    path = _ai_vault_metadata_path()
    if not path.exists() or path.stat().st_size > 32_000: return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict): return {}
        return {key: item for key, item in value.items() if key in _AI_PROVIDER_CONFIG and isinstance(item, dict)}
    except (OSError, ValueError, json.JSONDecodeError): return {}


def _write_ai_vault_metadata(metadata: dict) -> None:
    _atomic_private_write(_ai_vault_metadata_path(), json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _remove_env_keys(keys: set[str]) -> None:
    """Remove legacy plaintext secrets without disturbing unrelated .env settings."""
    env_path = Path(__file__).resolve().parent / ".env"
    existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    output = []
    for line in existing:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped and stripped.split("=", 1)[0].strip() in keys:
            continue
        output.append(line)
    content = "\n".join(output).rstrip() + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=".env.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content); stream.flush(); os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600); os.replace(temp_name, env_path); os.chmod(env_path, 0o600)
    finally:
        try: os.unlink(temp_name)
        except FileNotFoundError: pass
    for name in keys: os.environ.pop(name, None)


def _exchange_readonly_test(exchange: str, api_key: str, api_secret: str, api_passphrase: str = "", timeout: float = 8.0) -> dict:
    """Authenticate against an account-read endpoint; never fetch or return balances."""
    config = _EXCHANGE_CREDENTIALS.get(exchange)
    if not config:
        raise ValueError("Unsupported exchange")
    if not config["testable"]:
        return {"ok": False, "exchange": exchange,
                "message": "Credentials can be encrypted and stored, but authenticated API verification is disabled until the official read-only endpoint contract is verified."}
    if (not 8 <= len(api_key) <= 160 or not 16 <= len(api_secret) <= 256
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in api_key + api_secret)):
        raise ValueError("API key or secret format is invalid")
    if config["passphrase"] and (not 8 <= len(api_passphrase) <= 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in api_passphrase)):
        raise ValueError("API passphrase is required and must be 8 to 128 safe characters")
    if exchange == "ramzinex":
        # Private Ramzinex account reads use a short-lived bearer token obtained
        # with api_key+secret. Only summaryDesktop and public currency metadata
        # are read; no order, transfer, withdrawal or account-control route exists.
        from atlas.treasury.ramzinex_wallet import fetch_wallet_snapshot
        report = fetch_wallet_snapshot(api_key, api_secret, timeout=timeout)
        return {"ok": True, "exchange": exchange,
                "message": "Ramzinex authenticated read-only wallet endpoint verified.",
                "wallet_asset_count": report["wallet_asset_count"],
                "read_only": True}
    method = "GET"
    if exchange == "bybit":
        timestamp = str(int(time.time() * 1000))
        recv_window = "5000"
        query = "accountType=UNIFIED"
        signature = hmac.new(api_secret.encode(), (timestamp + api_key + recv_window + query).encode(), hashlib.sha256).hexdigest()
        url = "https://api.bybit.com/v5/account/wallet-balance?" + query
        headers = {"X-BAPI-API-KEY": api_key, "X-BAPI-SIGN": signature,
                   "X-BAPI-SIGN-TYPE": "2", "X-BAPI-TIMESTAMP": timestamp,
                   "X-BAPI-RECV-WINDOW": recv_window, "Accept": "application/json"}
    elif exchange == "bitget":
        timestamp = str(int(time.time() * 1000))
        request_path = "/api/v2/mix/account/accounts?productType=USDT-FUTURES"
        prehash = timestamp + method + request_path
        signature = base64.b64encode(hmac.new(api_secret.encode(), prehash.encode(), hashlib.sha256).digest()).decode()
        url = "https://api.bitget.com" + request_path
        headers = {"ACCESS-KEY": api_key, "ACCESS-SIGN": signature,
                   "ACCESS-TIMESTAMP": timestamp, "ACCESS-PASSPHRASE": api_passphrase,
                   "locale": "en-US", "Accept": "application/json"}
    else:  # OKX
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        request_path = "/api/v5/account/balance"
        prehash = timestamp + method + request_path
        signature = base64.b64encode(hmac.new(api_secret.encode(), prehash.encode(), hashlib.sha256).digest()).decode()
        url = "https://www.okx.com" + request_path
        headers = {"OK-ACCESS-KEY": api_key, "OK-ACCESS-SIGN": signature,
                   "OK-ACCESS-TIMESTAMP": timestamp, "OK-ACCESS-PASSPHRASE": api_passphrase,
                   "Accept": "application/json"}
    request = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ValueError(f"Exchange returned HTTP {response.status}")
            payload = json.loads(response.read(256_001).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ValueError(f"Exchange rejected the key or permission (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Exchange API connection failed or returned invalid JSON") from None
    if exchange == "bybit":
        ok = isinstance(payload, dict) and payload.get("retCode") == 0
    elif exchange == "bitget":
        ok = isinstance(payload, dict) and payload.get("code") == "00000"
    else:
        ok = isinstance(payload, dict) and payload.get("code") == "0"
    if not ok:
        # Do not expose exchange response body or account information.
        raise ValueError("Exchange authentication failed, permission is insufficient, or account endpoint rejected the request")
    return {"ok": True, "exchange": exchange,
            "message": "Authenticated read-only account endpoint verified. No balance data was retained; no order endpoint was called."}


def _handle_exchange_credentials(path: str, payload: dict) -> dict:
    exchange = str(payload.get("exchange", "")).strip().lower()
    action = "test" if path.endswith("/test") else str(payload.get("action", "")).strip().lower()
    if exchange not in _EXCHANGE_CREDENTIALS:
        raise ValueError("Unsupported exchange")
    api_key = str(payload.get("api_key", "")).strip()
    api_secret = str(payload.get("api_secret", "")).strip()
    api_passphrase = str(payload.get("api_passphrase", "")).strip()
    if action == "test":
        result = _exchange_readonly_test(exchange, api_key, api_secret, api_passphrase)
        if result.get("ok") is True:
            metadata = _read_exchange_metadata()
            verification = metadata.get(exchange, {"configured": True})
            verification["configured"] = True
            verification["verification"] = "read_only_verified"
            verification["verified_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            metadata[exchange] = verification
            _write_exchange_metadata(metadata)
        return result
    if action not in {"save", "delete"}:
        raise ValueError("Unsupported exchange credential action")
    vault_password = _local_vault_secret()
    credentials, salt = _load_exchange_vault(vault_password, create=(action == "save"))
    metadata = _read_exchange_metadata()
    if action == "delete":
        credentials.pop(exchange, None)
        metadata.pop(exchange, None)
        vault_path, _ = _exchange_vault_paths()
        if credentials:
            _save_exchange_vault(credentials, vault_password, salt)
        else:
            try:
                vault_path.unlink()
            except FileNotFoundError:
                pass
        _write_exchange_metadata(metadata)
        return {"ok": True, "exchange": exchange, "message": "Saved exchange credentials deleted from encrypted vault."}
    config = _EXCHANGE_CREDENTIALS[exchange]
    if (not 8 <= len(api_key) <= 160
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in api_key)):
        raise ValueError("API key or token must be 8 to 160 safe characters")
    if config["secret"] and (not 16 <= len(api_secret) <= 256
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in api_secret)):
        raise ValueError("API secret must be 16 to 256 safe characters")
    if not config["secret"] and api_secret:
        raise ValueError("This exchange credential form does not accept a secret field")
    if config["passphrase"] and (not 8 <= len(api_passphrase) <= 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in api_passphrase)):
        raise ValueError("API passphrase is required for this exchange")
    if not config["passphrase"] and api_passphrase:
        raise ValueError("Passphrase is not configured for this exchange")
    credentials[exchange] = {"api_key": api_key, "api_secret": api_secret,
                             "api_passphrase": api_passphrase,
                             "saved_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    _save_exchange_vault(credentials, vault_password, salt)
    metadata[exchange] = {"configured": True,
                          "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                          "verification": "not tested"}
    _write_exchange_metadata(metadata)
    return {"ok": True, "exchange": exchange,
            "message": "Exchange credentials encrypted and saved locally. They are not connected to agent execution or trading."}


_AI_PROVIDER_CONFIG = {
    "gemini": ("GEMINI_API_KEY", "GEMINI_MODEL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_MODEL"),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
}


def _handle_ai_settings(payload: dict) -> dict:
    """Store AI credentials in the encrypted vault; keep execution disabled."""
    action = str(payload.get("action", "save")).strip().lower()
    vault_password = _local_vault_secret()
    if action not in {"save", "migrate"}: raise ValueError("Unsupported AI credential action")
    if action == "migrate":
        legacy = _read_env_values(); pending = {}
        for provider, (key_name, model_name) in _AI_PROVIDER_CONFIG.items():
            key = legacy.get(key_name) or os.environ.get(key_name, "")
            if key:
                model = legacy.get(model_name) or os.environ.get(model_name, "")
                if not 20 <= len(key) <= 500 or any(ch.isspace() for ch in key):
                    raise ValueError(f"Legacy {provider} key has invalid format; nothing was removed")
                pending[provider] = {"api_key": key, "model": model, "saved_at": dt.datetime.now(dt.timezone.utc).isoformat()}
        if not pending: raise ValueError("No legacy plaintext AI API keys were found in .env")
        credentials, salt = _load_exchange_vault(vault_password, create=True)
        metadata = _read_ai_vault_metadata()
        for provider, item in pending.items():
            credentials[f"ai:{provider}"] = item
            metadata[provider] = {"configured": True, "model": item["model"], "updated_at": item["saved_at"], "source": "migrated"}
        _save_exchange_vault(credentials, vault_password, salt)
        _write_ai_vault_metadata(metadata)
        _remove_env_keys({name for name, _ in _AI_PROVIDER_CONFIG.values()})
        updates = {"AI_PROVIDER": "none", "AI_ENABLED": "false"}
        _write_env_values(updates); os.environ.update(updates)
        return {"saved": True, "migrated": sorted(pending), "ai_enabled": False,
                "message": "Legacy AI keys encrypted in the shared vault and removed from .env. AI execution remains disabled."}

    provider = str(payload.get("ai_provider", "gemini")).strip().lower()
    futures = str(payload.get("futures_api_preference", "auto")).strip().lower()
    if provider not in {*_AI_PROVIDER_CONFIG, "none"}: raise ValueError("Unsupported AI API provider")
    if futures not in {"auto", "bitget", "okx", "bybit"}: raise ValueError("Unsupported futures data API preference")
    updates = {"AI_PROVIDER": "none", "AI_ENABLED": "false", "ATLAS_AI_API_PREFERENCE": provider,
               "ATLAS_FUTURES_API_PREFERENCE": futures}
    if provider == "none":
        _write_env_values(updates); os.environ.update(updates)
        return {"saved": True, "configured": False, "ai_enabled": False, "ai_api_preference": provider}
    key = str(payload.get("api_key", "")).strip(); model = str(payload.get("model", "")).strip()
    if not 20 <= len(key) <= 500 or any(ch.isspace() for ch in key): raise ValueError("Selected provider API key format is invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", model): raise ValueError("Model ID format is invalid")
    credentials, salt = _load_exchange_vault(vault_password, create=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    credentials[f"ai:{provider}"] = {"api_key": key, "model": model, "saved_at": now}
    _save_exchange_vault(credentials, vault_password, salt)
    metadata = _read_ai_vault_metadata()
    metadata[provider] = {"configured": True, "model": model, "updated_at": now, "source": "dashboard"}
    _write_ai_vault_metadata(metadata)
    key_name, model_name = _AI_PROVIDER_CONFIG[provider]
    _remove_env_keys({key_name}); updates[model_name] = model
    _write_env_values(updates); os.environ.update(updates)
    return {"saved": True, "configured": True, "ai_enabled": False, "model": model,
            "ai_api_preference": provider, "futures_api_preference": futures,
            "message": "AI API key encrypted in the shared vault. AI execution remains disabled."}


def _test_ai_provider_connection(provider: str, api_key: str, model: str, timeout: float = 8.0) -> dict:
    """Verify credentials and model visibility using a bounded read-only models API."""
    if provider not in _AI_PROVIDER_CONFIG:
        raise ValueError("Unsupported AI provider")
    if not 20 <= len(api_key) <= 500 or any(ch.isspace() for ch in api_key):
        raise ValueError("API key format is invalid")
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", model):
        raise ValueError("Model ID format is invalid")
    if provider == "gemini":
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers = {"x-goog-api-key": api_key}
    elif provider == "openai":
        url = "https://api.openai.com/v1/models"
        headers = {"Authorization": f"Bearer {api_key}"}
    else:
        url = "https://api.anthropic.com/v1/models"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ValueError(f"Provider returned HTTP {response.status}")
            payload = json.loads(response.read(1_000_001).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Never return or log provider response bodies; they can echo request data.
        raise ValueError(f"Provider rejected credentials or request (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Provider connection failed or returned invalid JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data", payload.get("models")), list):
        raise ValueError("Provider returned an unexpected model-list response")
    rows = payload.get("data", payload.get("models"))
    available = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("id") or row.get("name")
        if isinstance(name, str):
            available.add(name.removeprefix("models/"))
    if model not in available:
        return {"ok": False, "provider": provider, "model": model,
                "message": "Credentials accepted, but the selected model was not listed for this account"}
    return {"ok": True, "provider": provider, "model": model,
            "message": "API credentials and model availability verified"}


def _ordered_futures_provider_names(preference=None):
    """Return a validated primary-first order with complete public failover."""
    preference = (preference if preference is not None else os.environ.get("ATLAS_FUTURES_API_PREFERENCE", "auto"))
    preference = str(preference).strip().lower()
    order = ["bitget", "okx", "bybit"]
    return ([preference] + [name for name in order if name != preference]
            if preference in order else order)


def fetch_futures_ohlcv(sym, timeframe, limit):
    """Fetch validated, completed linear-futures candles through the shared router.

    This is intentionally a single-provider batch: no cross-exchange candle
    stitching, Spot fallback, or unvalidated direct-provider bypass.
    """
    from atlas.market_data.bitget import BitgetMarketDataProvider
    from atlas.market_data.bybit import BybitMarketDataProvider
    from atlas.market_data.okx import OKXMarketDataProvider
    from atlas.market_data.router import FuturesOHLCVRouter

    normalized_symbol = str(sym).strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{5,24}USDT", normalized_symbol):
        raise ValueError("Only USDT linear-perpetual symbols are supported")
    if timeframe not in {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "1w"}:
        raise ValueError("Unsupported futures timeframe")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be an integer between 1 and 1000")

    providers = []
    errors = {}
    constructors = {
        "bitget": lambda: BitgetMarketDataProvider(timeout_seconds=5),
        "okx": lambda: OKXMarketDataProvider(timeout_seconds=7),
        "bybit": lambda: BybitMarketDataProvider(market_type="linear", timeout_seconds=5),
    }
    for name in _ordered_futures_provider_names():
        try:
            providers.append(constructors[name]())
        except Exception as exc:
            errors[f"{name}_init"] = f"{type(exc).__name__}: {exc}"

    if not providers:
        raise RuntimeError(json.dumps(errors or {"providers": "none initialized"}, ensure_ascii=False))

    min_candles = min(limit, 55 if timeframe in {"15m", "1h", "4h"} else 2)
    router = FuturesOHLCVRouter(providers, max_age_seconds=120)
    try:
        routed = router.fetch_futures_ohlcv(
            normalized_symbol, timeframe, limit, min_candles=min_candles
        )
    except Exception as exc:
        errors["routing"] = f"{type(exc).__name__}: {exc}"
        raise RuntimeError(json.dumps(errors, ensure_ascii=False)) from exc

    display_names = {
        "bitget": "Bitget USDT Futures",
        "okx": "OKX Linear",
        "bybit": "Bybit Linear",
    }
    return list(routed.candles), display_names.get(routed.provider, routed.provider)


def ema(values, period):
    if len(values) < period: return None
    alpha=2/(period+1); value=sum(values[:period])/period
    for x in values[period:]: value=alpha*x+(1-alpha)*value
    return value

def analyze_candles(rows):
    if len(rows) < 55:
        raise ValueError("At least 55 candles are required")
    closes, highs, lows = [], [], []
    for index, candle in enumerate(rows):
        try:
            open_price = float(candle["open"])
            high = float(candle["high"])
            low = float(candle["low"])
            close = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid OHLC values at candle {index}") from exc
        if not all(math.isfinite(value) and value > 0 for value in (open_price, high, low, close)):
            raise ValueError(f"OHLC values must be finite and positive at candle {index}")
        if high < max(open_price, close, low) or low > min(open_price, close, high):
            raise ValueError(f"Inconsistent OHLC range at candle {index}")
        closes.append(close)
        highs.append(high)
        lows.append(low)
    changes=[closes[i]-closes[i-1] for i in range(1,len(closes))]
    gains=[max(x,0) for x in changes[-14:]]; losses=[max(-x,0) for x in changes[-14:]]
    avg_gain=sum(gains)/14; avg_loss=sum(losses)/14
    if avg_gain == 0 and avg_loss == 0: rsi=50.0
    elif avg_loss == 0: rsi=100.0
    else: rsi=100-(100/(1+avg_gain/avg_loss))
    e12=ema(closes,12); e26=ema(closes,26); macd=e12-e26
    trs=[]
    for i in range(1,len(closes)): trs.append(max(highs[i]-lows[i],abs(highs[i]-closes[i-1]),abs(lows[i]-closes[i-1])))
    atr=sum(trs[-14:])/14
    e20=ema(closes,20); e50=ema(closes,50); last=closes[-1]
    bias="Bullish" if last>e20>e50 else "Bearish" if last<e20<e50 else "Mixed"
    return {"rsi14":rsi,"macd":macd,"ema20":e20,"ema50":e50,"atr14_pct":atr/last*100,"bias":bias}

def filter_crypto_ticker_rows(rows, active_crypto_symbols):
    """Fail-closed intersection: only symbols in a verified crypto contract catalogue."""
    allowed = set(active_crypto_symbols)
    return [
        row for row in rows
        if str(row.get("symbol", "")).upper() in allowed
    ]


def score_market_universe(rows):
    """Score verified crypto perps; eligibility requires executable liquidity evidence.

    Thresholds are research filters, not trade permissions. Missing OI/spread data
    is deliberately ineligible rather than silently treated as zero risk.
    """
    min_turnover_usd = 10_000_000.0
    min_open_interest_usd = 5_000_000.0
    max_spread_bps = 15.0
    clean = []
    for item in rows:
        try:
            symbol = str(item["symbol"]).upper()
            turnover = float(item.get("turnover_24h", 0) or 0)
            change = float(item.get("change_24h_pct", 0) or 0)
            funding = float(item.get("funding_rate", 0) or 0)
            range_pct = float(item.get("range_24h_pct", 0) or 0)
            price_raw = item.get("last_price")
            price = None if price_raw in (None, "") else float(price_raw)
            oi_raw = item.get("open_interest_value_usd")
            oi_value = None if oi_raw in (None, "") else float(oi_raw)
            spread_raw = item.get("spread_bps")
            spread = None if spread_raw in (None, "") else float(spread_raw)
            finite = [turnover, change, funding, range_pct]
            finite.extend(v for v in (price, oi_value, spread) if v is not None)
            if (not re.fullmatch(r"[A-Z0-9]{1,25}USDT", symbol)
                    or not all(math.isfinite(v) for v in finite)
                    or (price is not None and price <= 0)
                    or (oi_value is not None and oi_value < 0)
                    or (spread is not None and spread < 0)
                    or turnover < 0 or range_pct < 0):
                continue
            clean.append({**item, "symbol": symbol, "turnover_24h": turnover,
                          "change_24h_pct": change, "funding_rate": funding,
                          "range_24h_pct": range_pct,
                          "open_interest_value_usd": oi_value,
                          "spread_bps": spread,
                          **({"last_price": price} if price is not None else {})})
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not clean:
        return []

    turnovers = sorted(x["turnover_24h"] for x in clean)
    oi_values = sorted(x["open_interest_value_usd"] for x in clean
                       if x["open_interest_value_usd"] is not None)

    def percentile(values, value):
        if not values:
            return 0.0
        if len(values) == 1:
            return 50.0
        return (sum(v <= value for v in values) - 1) / (len(values) - 1) * 100

    for item in clean:
        liquidity = percentile(turnovers, item["turnover_24h"])
        oi_value = item["open_interest_value_usd"]
        oi_percentile = percentile(oi_values, oi_value) if oi_value is not None else 0.0
        spread = item["spread_bps"]
        spread_quality = (max(0.0, 100.0 - spread * 5.0) if spread is not None else 0.0)
        change_risk = min(abs(item["change_24h_pct"]) * 1.5, 35.0)
        funding_risk = min(abs(item["funding_rate"]) * 10000 * 0.8, 25.0)
        range_risk = min(item["range_24h_pct"] * 0.7, 25.0)
        spread_risk = min((spread or 0.0) * 1.5, 20.0) if spread is not None else 20.0
        oi_risk = 0.0 if oi_value is not None and oi_value >= min_open_interest_usd else 15.0
        risk = round(min(100.0, 10.0 + change_risk + funding_risk + range_risk
                         + spread_risk + oi_risk + (100.0 - liquidity) * 0.15), 1)
        stability = 100.0 - min(abs(item["change_24h_pct"]) * 3.0, 100.0)
        funding_quality = 100.0 - min(abs(item["funding_rate"]) * 10000, 100.0)
        range_quality = 100.0 - min(item["range_24h_pct"] * 2.0, 100.0)
        oi_quality = oi_percentile if oi_value is not None else 0.0
        value = round(0.35 * liquidity + 0.20 * oi_quality + 0.20 * spread_quality
                      + 0.15 * stability + 0.05 * funding_quality
                      + 0.05 * range_quality, 1)
        tier = "EXTREME" if risk >= 75 else "HIGH" if risk >= 55 else "MODERATE" if risk >= 35 else "LOW"
        factors = []
        if abs(item["change_24h_pct"]) >= 10: factors.append("large_24h_move")
        if abs(item["funding_rate"]) >= 0.001: factors.append("elevated_funding")
        if item["range_24h_pct"] >= 15: factors.append("wide_24h_range")
        if liquidity < 25: factors.append("low_relative_turnover")
        if oi_value is None: factors.append("open_interest_value_unavailable")
        elif oi_value < min_open_interest_usd: factors.append("low_open_interest_value")
        if spread is None: factors.append("spread_unavailable")
        elif spread > max_spread_bps: factors.append("wide_spread")
        blockers = []
        if item["turnover_24h"] < min_turnover_usd: blockers.append("turnover_below_10m_usd")
        if oi_value is None: blockers.append("open_interest_value_missing")
        elif oi_value < min_open_interest_usd: blockers.append("open_interest_below_5m_usd")
        if spread is None: blockers.append("spread_missing")
        elif spread > max_spread_bps: blockers.append("spread_above_15_bps")
        item.update({"liquidity_percentile": round(liquidity, 1),
                     "open_interest_percentile": round(oi_percentile, 1),
                     "spread_quality_score": round(spread_quality, 1),
                     "value_score": value, "risk_score": risk,
                     "risk_level": tier, "risk_factors": factors or ["baseline_market_risk"],
                     "scan_eligible": not blockers, "scan_blockers": blockers,
                     "scan_thresholds": {"min_turnover_usd": min_turnover_usd,
                         "min_open_interest_value_usd": min_open_interest_usd,
                         "max_spread_bps": max_spread_bps}})
    return clean


class Handler(BaseHTTPRequestHandler):
    def _lan_access_required(self):
        try:
            bound = ipaddress.ip_address(str(self.server.server_address[0]))
            return not bound.is_loopback
        except (ValueError, AttributeError, IndexError):
            return True

    def _is_local_device_request(self):
        """Accept only loopback or an address assigned to this Android host."""
        try:
            peer = ipaddress.ip_address(str(self.client_address[0]).split("%", 1)[0])
            if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
                peer = peer.ipv4_mapped
            if peer.is_loopback:
                return True

            local_addresses = set()
            try:
                bound = ipaddress.ip_address(str(self.server.server_address[0]).split("%", 1)[0])
                if isinstance(bound, ipaddress.IPv6Address) and bound.ipv4_mapped:
                    bound = bound.ipv4_mapped
                if not bound.is_unspecified:
                    local_addresses.add(bound)
            except (ValueError, AttributeError, IndexError):
                pass

            # Enumerate every IPv4 address assigned to this Android host. The
            # source address can differ from the bind address on Wi-Fi/VPN/mobile
            # interfaces, so comparing only against server.server_address is too strict.
            try:
                import fcntl, struct
                for interface in os.listdir("/sys/class/net"):
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    try:
                        packed = struct.pack("256s", interface.encode()[:15])
                        raw = fcntl.ioctl(sock.fileno(), 0x8915, packed)
                        local_addresses.add(ipaddress.ip_address(socket.inet_ntoa(raw[20:24])))
                    except OSError:
                        continue
                    finally:
                        sock.close()
            except (ImportError, OSError, AttributeError):
                pass

            try:
                hostname = socket.gethostname()
                for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                    local_addresses.add(ipaddress.ip_address(info[4][0]))
            except OSError:
                pass

            return peer in local_addresses
        except (ValueError, AttributeError, IndexError, OSError):
            return False

    def _authorize_lan_request(self):
        if not self._lan_access_required():
            return True
        username = os.environ.get("ATLAS_LAN_USERNAME", "")
        password = os.environ.get("ATLAS_LAN_PASSWORD", "")
        if len(username) < 3 or len(password) < 20:
            self.send_response(503)
            self.send_header("Cache-Control", "no-store")
            self.send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(b'{"error":"LAN authentication is not configured; access denied"}')
            return False
        supplied = self.headers.get("Authorization", "")
        expected = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        if not hmac.compare_digest(supplied, expected):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Atlas Trading AI", charset="UTF-8"')
            self.send_header("Cache-Control", "no-store")
            self.send_security_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def send_security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )

    def write_response(self, code, content_type, body):
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_security_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not getattr(self, "_head_only", False):
                self.wfile.write(body)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Browsers may close requests while market data is still loading.
            # A disconnected client must not generate a server traceback.
            return False

    def send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False, default=str).encode()
        return self.write_response(code, "application/json; charset=utf-8", data)
    def do_HEAD(self):
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def do_POST(self):
        if not self._authorize_lan_request():
            return
        u = urlparse(self.path)
        if u.path == "/api/paper/kill-switch":
            if not self._is_local_device_request():
                self.send_json(403, {"error": "Paper safety controls are restricted to the Android host"})
                return
            origin, host = self.headers.get("Origin", ""), self.headers.get("Host", "")
            if not origin or not host or origin not in (f"http://{host}", f"https://{host}"):
                self.send_json(403, {"error": "Same-origin request required"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size < 1 or size > 2048:
                    raise ValueError("Invalid request size")
                payload = json.loads(self.rfile.read(size).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("JSON body must be an object")
                action = str(payload.get("action", "")).strip().lower()
                engine, _ledger = get_paper_engine()
                with _paper_engine_lock:
                    if action == "trip":
                        reason = str(payload.get("reason", "Manual dashboard emergency stop")).strip()
                        state = engine.kill_switch.trip(reason)
                    elif action == "reset":
                        from atlas.execution_state_store import RESET_PHRASE
                        if payload.get("confirmation") != RESET_PHRASE:
                            raise PermissionError("Exact emergency-stop reset confirmation is required")
                        state = engine.kill_switch.reset(confirmed=True)
                    else:
                        raise ValueError("action must be trip or reset")
                self.send_json(200, {"status": "ok", "kill_switch": {
                    "tripped": state.tripped, "reason": state.reason,
                    "changed_at": state.changed_at.isoformat() if state.changed_at else None,
                    "mode": "HALTED" if state.tripped else "PAPER_ONLY",
                    "live_trading_enabled": False, "order_execution": False,
                }})
            except PermissionError as exc:
                self.send_json(403, {"error": str(exc)[:160]})
            except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self.send_json(400, {"error": str(exc)[:160]})
            except Exception as exc:
                self.send_json(503, {"error": str(exc)[:180]})
            return
        if u.path not in {"/api/settings/gemini", "/api/settings/test", "/api/settings/exchanges", "/api/settings/exchanges/test"}:
            self.send_json(404, {"error": "Not found"})
            return
        if not self._is_local_device_request():
            self.send_json(403, {"error": "Sensitive API credentials can only be changed from the Android device running Atlas"})
            return
        origin, host = self.headers.get("Origin", ""), self.headers.get("Host", "")
        if not origin or not host or origin not in (f"http://{host}", f"https://{host}"):
            self.send_json(403, {"error": "Same-origin request required"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 8192:
                raise ValueError("Invalid request size")
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be an object")
            if u.path in {"/api/settings/exchanges", "/api/settings/exchanges/test"}:
                result = _handle_exchange_credentials(u.path, payload)
                self.send_json(200, result)
                return
            api_key, model = str(payload.get("api_key", "")).strip(), str(payload.get("model", "")).strip()
            if u.path == "/api/settings/test":
                provider = str(payload.get("provider", "")).strip().lower()
                result = _test_ai_provider_connection(provider, api_key, model)
                self.send_json(200, result)
                return
            result = _handle_ai_settings(payload)
            self.send_json(200, result)
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)[:160]})
        except RuntimeError as exc:
            self.send_json(503, {"error": str(exc)[:160]})
        except OSError:
            self.send_json(500, {"error": "Local settings file could not be written"})

    def do_GET(self):
        u=urlparse(self.path); q=parse_qs(u.query)
        # Health is intentionally minimal and public for startup monitoring.
        # All dashboard content and data APIs require Basic Auth on LAN binds.
        if u.path != "/api/health" and not self._authorize_lan_request():
            return
        if u.path == "/api/storage-health":
            try:
                from atlas.operations.storage_health import storage_health
                root = Path(__file__).resolve().parent
                self.send_json(200, storage_health(root))
            except Exception as exc:
                self.send_json(503, {"status": "UNKNOWN", "error": type(exc).__name__,
                                     "research_writes_allowed": False, "read_only": True})
            return
        if u.path == "/api/treasury":
            try:
                from atlas.treasury import AccountSnapshot, PositionSnapshot, BotAllocation, build_shared_treasury, disconnected_report
                metadata = _read_exchange_metadata()
                if metadata.get("ramzinex", {}).get("configured") is True:
                    vault_password = _local_vault_secret()
                    credentials, _ = _load_exchange_vault(vault_password)
                    ramzinex_credentials = credentials.get("ramzinex", {})
                    from atlas.treasury.ramzinex_wallet import fetch_wallet_snapshot
                    report = fetch_wallet_snapshot(
                        str(ramzinex_credentials.get("api_key", "")),
                        str(ramzinex_credentials.get("api_secret", "")),
                        timeout=8,
                    )
                    verification = metadata.get("ramzinex", {"configured": True})
                    verification["configured"] = True
                    verification["verification"] = "read_only_verified"
                    verification["verified_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                    metadata["ramzinex"] = verification
                    _write_exchange_metadata(metadata)
                    self.send_json(200, report)
                    return
                snapshot_path = Path(__file__).resolve().parent / "runtime" / "state" / "treasury_snapshot.json"
                if not snapshot_path.is_file():
                    self.send_json(200, disconnected_report())
                    return
                if snapshot_path.stat().st_size > 2_000_000:
                    raise ValueError("treasury snapshot exceeds size limit")
                payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or payload.get("schema_version") != 1:
                    raise ValueError("unsupported treasury snapshot schema")
                account = AccountSnapshot.from_mapping(payload.get("account", {}))
                raw_positions = payload.get("positions", [])
                raw_allocations = payload.get("allocations", [])
                if not isinstance(raw_positions, list) or not isinstance(raw_allocations, list):
                    raise ValueError("positions and allocations must be arrays")
                positions = [PositionSnapshot.from_mapping(x) for x in raw_positions]
                allocations = [BotAllocation.from_mapping(x) for x in raw_allocations]
                realized = payload.get("realized_net_by_bot", {})
                if not isinstance(realized, dict):
                    raise ValueError("realized_net_by_bot must be an object")
                report = build_shared_treasury(account, positions, allocations, realized)
                report["source"] = "local_read_only_exchange_snapshot"
                self.send_json(200, report)
            except FileNotFoundError:
                from atlas.treasury import disconnected_report
                self.send_json(200, disconnected_report())
            except Exception as exc:
                from atlas.treasury import disconnected_report
                result = disconnected_report("exchange_wallet_snapshot_invalid_or_unavailable")
                result["detail"] = f"{type(exc).__name__}: read-only account snapshot could not be verified"
                self.send_json(503, result)
            return
        if u.path == "/api/settings/status":
            values = _read_env_values()
            ai_provider = values.get("ATLAS_AI_API_PREFERENCE", os.environ.get("ATLAS_AI_API_PREFERENCE", "gemini"))
            key_name, model_name = _AI_PROVIDER_CONFIG.get(ai_provider, ("", ""))
            ai_metadata = _read_ai_vault_metadata()
            ai_entry = ai_metadata.get(ai_provider, {}) if ai_provider in _AI_PROVIDER_CONFIG else {}
            legacy_plaintext_providers = [provider for provider, (legacy_key, _) in _AI_PROVIDER_CONFIG.items()
                if values.get(legacy_key) or os.environ.get(legacy_key, "")]
            legacy_plaintext = bool((values.get(key_name) or os.environ.get(key_name, "")) if key_name else False)
            configured = bool(ai_entry.get("configured") or legacy_plaintext)
            model = ai_entry.get("model") or (values.get(model_name) or os.environ.get(model_name, "") if model_name else "")
            enabled = (values.get("AI_ENABLED") or os.environ.get("AI_ENABLED", "false")).lower() in ("true", "1", "yes")
            self.send_json(200, {"configured": configured, "model": model, "ai_enabled": enabled,
                                 "ai_api_preference": ai_provider,
                                 "legacy_plaintext_configured": bool(legacy_plaintext_providers),
                                 "legacy_plaintext_providers": legacy_plaintext_providers,
                                 "ai_vault_providers": {name: {"configured": bool(item.get("configured")), "model": item.get("model", ""), "updated_at": item.get("updated_at", "")} for name, item in ai_metadata.items()},
                                 "futures_api_preference": values.get("ATLAS_FUTURES_API_PREFERENCE", os.environ.get("ATLAS_FUTURES_API_PREFERENCE", "auto")),
                                 "exchange_credentials": _read_exchange_metadata(),
                                 "read_only": True})
            return
        if u.path=='/':
            self.write_response(200, "text/html; charset=utf-8", PAGE.encode())
            return
        if u.path == '/api/paper-overview':
            try:
                engine, ledger = get_paper_engine()
                with _paper_engine_lock:
                    positions = ledger.open_positions()
                    history = ledger.history(30)
                    summary = ledger.summary()
                    kill_state = engine.kill_switch.state()
                self.send_json(200, {
                    'mode': 'PAPER_ONLY', 'live_trading_enabled': False,
                    'open_positions': [
                        {'id': item.position_id, 'symbol': item.symbol, 'timeframe': item.timeframe,
                         'direction': item.direction.value, 'quantity': item.quantity,
                         'entry_price': item.entry_price, 'stop_loss': item.stop_loss,
                         'take_profit': item.take_profit, 'opened_at': item.opened_at.isoformat()}
                        for item in positions
                    ],
                    'history': history, 'attribution_history': ledger.attribution_history(30), 'summary': summary,
                    'kill_switch': {'tripped': kill_state.tripped, 'reason': kill_state.reason,
                                    'changed_at': kill_state.changed_at.isoformat() if kill_state.changed_at else None},
                    'monitor': dict(PAPER_MONITOR_STATE), 'read_only': True,
                })
            except Exception as exc:
                self.send_json(503, {'status': 'unavailable', 'error': str(exc)[:220], 'read_only': True})
            return
        if u.path == "/api/historical-backfill-status":
            # Read-only 168h archive coverage; this is not execution permission.
            try:
                from atlas.research.historical_backfill_status import build_historical_backfill_status
                database = Path(__file__).resolve().parent / "runtime" / "state" / "research_90d_clean.sqlite3"
                report = build_historical_backfill_status(
                    database, ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"),
                    timeframes=("1m", "15m"), source="bitget", now=datetime.now(UTC), hours=168,
                )
                self.send_json(200, report)
            except Exception as exc:
                self.send_json(503, {"status": "unavailable", "reason": type(exc).__name__,
                                     "execution_authorized": False, "dispatch_enabled": False,
                                     "reports": []})
            return
        if u.path == "/api/strategy-readiness":
            # Read-only point-in-time feature provenance. This endpoint never
            # registers bots, persists signals, or authorizes execution.
            try:
                from atlas.research.ohlcv_store import OHLCVDatasetStore
                from atlas.research.strategy_readiness import build_strategy_readiness_report
                database = Path(__file__).resolve().parent / "runtime" / "state" / "research_90d_clean.sqlite3"
                if not database.is_file():
                    self.send_json(503, {"status": "unavailable", "reason": "research dataset is missing",
                                         "execution_authorized": False, "candidates": []})
                    return
                report = build_strategy_readiness_report(
                    OHLCVDatasetStore(database), now=datetime.now(UTC)
                )
                self.send_json(200, report)
            except Exception:
                self.send_json(503, {"status": "unavailable", "reason": "strategy data readiness could not be verified",
                                     "execution_authorized": False, "dispatch_enabled": False, "candidates": []})
            return
        if u.path == "/api/cost-evidence":
            # Read-only, source-isolated Futures evidence coverage. This report
            # never creates OOS evaluations or authorizes strategy execution.
            try:
                from atlas.research.cost_evidence_manifest import build_cost_evidence_manifest
                root = Path(__file__).resolve().parent
                database = root / "runtime" / "state" / "research_90d_clean.sqlite3"
                if not database.is_file():
                    self.send_json(503, {"status": "unavailable", "reason": "research dataset is missing",
                                         "eligible_for_costed_oos": False, "execution_authorized": False})
                    return
                report = build_cost_evidence_manifest(
                    database, ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"),
                    venue_id="bitget", candle_source="bitget", funding_source="bitget",
                    l2_source="bitget_linear_ws", mark_source="bitget", timeframe="1m", now=datetime.now(UTC),
                )
                self.send_json(200, report)
            except Exception:
                self.send_json(503, {"status": "unavailable", "reason": "Futures cost evidence could not be verified",
                                     "eligible_for_costed_oos": False, "edge_gate_compatible": False,
                                     "execution_authorized": False, "dispatch_enabled": False})
            return
        if u.path == "/api/depth-impact":
            # Read-only visible-book impact characterization. This is not a
            # realized-slippage calibration and never authorizes execution.
            try:
                from atlas.research.slippage_calibration import build_depth_impact_report
                root = Path(__file__).resolve().parent
                database = root / "runtime" / "state" / "research_90d_clean.sqlite3"
                if not database.is_file():
                    self.send_json(503, {"status": "unavailable", "reason": "research dataset is missing",
                                         "realized_slippage_calibrated": False, "execution_authorized": False})
                    return
                report = build_depth_impact_report(
                    database, ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"),
                    venue_id="bitget", l2_source="bitget_linear_ws", now=datetime.now(UTC),
                    lookback_hours=24, sample_interval_seconds=60, max_samples_per_symbol=2000,
                    minimum_depth_levels=10, notionals_usdt=(100, 250, 500, 1000, 2500),
                    per_level_participation=0.10, max_snapshot_age_seconds=10,
                    max_receive_delay_seconds=5, minimum_samples_for_characterization=100,
                )
                self.send_json(200, report)
            except Exception as exc:
                self.send_json(503, {"status": "unavailable", "reason": "L2 depth impact could not be verified",
                                     "detail": type(exc).__name__, "realized_slippage_calibrated": False,
                                     "execution_authorized": False, "dispatch_enabled": False})
            return
        if u.path == "/api/costed-walk-forward":
            # Research-only replay. Loads one exact venue/source tuple and never
            # writes to a ledger, registers a bot, or exposes order methods.
            try:
                from atlas.backtesting.costed_execution import (
                    CostedReplayConfig, load_costed_market_data, run_costed_walk_forward,
                )
                root = Path(__file__).resolve().parent
                database = root / "runtime" / "state" / "research_90d_clean.sqlite3"
                if not database.is_file():
                    self.send_json(503, {"status": "unavailable", "reason": "research dataset is missing",
                                         "eligible_for_paper_edge_gate": False, "execution_authorized": False})
                    return
                query = parse_qs(u.query)
                symbol = (query.get("symbol", ["BTCUSDT"])[0] or "BTCUSDT").upper()
                if symbol not in {"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"}:
                    self.send_json(400, {"status": "rejected", "reason": "unsupported research symbol",
                                         "execution_authorized": False})
                    return
                data = load_costed_market_data(
                    database, symbol, timeframe="1m", candle_source="bitget",
                    quote_source="bitget_linear_ws", funding_source="bitget", mark_source="bitget",
                )
                report = run_costed_walk_forward(
                    data["candles"], data["quotes"], data["funding"], data["marks"],
                    candle_source=data["candle_source"], quote_source=data["quote_source"],
                    funding_source=data["funding_source"], mark_source=data["mark_source"],
                    config=CostedReplayConfig(), funding_coverage_verified=data["funding_coverage_verified"],
                )
                report["generated_at"] = datetime.now(UTC).isoformat()
                report["source_selection_explicit"] = data["source_selection_explicit"]
                report["input_counts"] = {
                    "candles": len(data["candles"]), "authorized_l2_quotes": len(data["quotes"]),
                    "realized_funding_records": len(data["funding"]), "fresh_mark_records": len(data["marks"]),
                }
                self.send_json(200, report)
            except Exception as exc:
                self.send_json(503, {"status": "unavailable",
                                     "reason": f"costed replay failed closed: {type(exc).__name__}",
                                     "eligible_for_paper_edge_gate": False,
                                     "execution_authorized": False, "dispatch_enabled": False,
                                     "live_trading_enabled": False})
            return
        if u.path == "/api/bot-fleet":
            # Read-only inventory endpoint. Bot enable/disable and dispatch are
            # intentionally not exposed until a separate guarded control API exists.
            try:
                from atlas.agents.bot_registry import BotRegistry
                from atlas.trading.bot_ledger import BotLedger
                root = Path(__file__).resolve().parent
                registry_path = root / "runtime" / "bot_registry.json"
                allocation_path = root / "runtime" / "bot_allocations.json"
                ledger_path = root / "runtime" / "bot_ledger.sqlite3"
                registry = BotRegistry(registry_path)
                profiles = registry.all()
                allocation_policy_status = "missing"
                allocation_policy_count = 0
                allocation_policy_bot_ids = set()
                allocation_policy_rows = {}
                allocation_quote_asset = "USDT"
                if allocation_path.is_file():
                    try:
                        from atlas.agents.fleet_allocation import FleetAllocationBook
                        allocation_book = FleetAllocationBook.load(allocation_path)
                        allocation_policy_status = "valid"
                        allocation_policy_count = len(allocation_book.policies)
                        allocation_policy_bot_ids = {policy.bot_id for policy in allocation_book.policies}
                        allocation_quote_asset = allocation_book.quote_asset
                        allocation_policy_rows = {
                            policy.bot_id: {
                                "allocation_weight": policy.allocation_weight,
                                "capital_quote": policy.capital_quote,
                                "max_notional_quote": policy.max_notional_quote,
                                "max_risk_quote": policy.max_risk_quote,
                                "quote_asset": allocation_book.quote_asset,
                            }
                            for policy in allocation_book.policies
                        }
                    except Exception:
                        allocation_policy_status = "invalid"
                ledger = BotLedger(ledger_path) if ledger_path.is_file() else None
                bots = []
                try:
                    for profile in profiles:
                        summary = ledger.summary(profile.bot_id) if ledger else None
                        positions = ledger.open_positions(profile.bot_id) if ledger else []
                        mtm = ledger.mark_to_market(profile.bot_id) if ledger and positions else None
                        bots.append({
                            "bot_id": profile.bot_id,
                            "strategy": profile.strategy,
                            "strategy_id": profile.strategy,
                            "strategy_version": profile.strategy_version,
                            "symbols": list(profile.symbols),
                            "timeframes": list(profile.timeframes),
                            "enabled_in_registry": profile.enabled,
                            "allocation_policy": allocation_policy_rows.get(profile.bot_id),
                            "allowed_directions": [direction.value for direction in profile.allowed_directions],
                            "open_positions": len(positions),
                            "positions": [{
                                "symbol": row["symbol"],
                                "timeframe": row["timeframe"],
                                "direction": row["direction"],
                                "quantity": row["quantity"],
                                "entry_price": row["entry_price"],
                                "mark_price": row["mark_price"],
                                "mark_updated_at": row["mark_updated_at"],
                                "stop_price": row["stop_price"],
                                "take_profit": row["take_profit"],
                                "opened_at": row["opened_at"],
                            } for row in positions],
                            "performance": ({
                                "trades": summary["trades"],
                                "wins": summary["wins"],
                                "losses": summary["losses"],
                                "net_pnl": summary["net_pnl"],
                                "win_rate": summary["win_rate"],
                                "max_drawdown_abs": summary["max_drawdown_abs"],
                                "fees": summary["fees"],
                                "funding_paid_net": summary["funding_paid_net"],
                            } if summary else None),
                            "mark_to_market": mtm,
                        })
                    fleet_summary = None
                    if ledger is not None:
                        registered_ids = {profile.bot_id for profile in profiles}
                        ledger_ids = {
                            row[0] for row in ledger.db.execute(
                                "SELECT DISTINCT bot_id FROM bot_positions"
                            ).fetchall()
                        }
                        fleet_summary = ledger.summary()
                        if not ledger_ids.issubset(registered_ids):
                            fleet_summary["integrity_status"] = "UNREGISTERED_BOT_IDS"
                    from atlas.ui.paper_performance import build_paper_performance_summary
                    from atlas.agents.adaptive_paper_capital import advise_adaptive_paper_capital
                    performance_summary = build_paper_performance_summary(bots, fleet_summary=fleet_summary)
                    adaptive_capital_advisor = advise_adaptive_paper_capital(
                        bots, edge_reports={},
                        ledger_integrity=(fleet_summary or {}).get("integrity_status", "OK"),
                        minimum_closed_trades=30,
                    )
                    self.send_json(200, {
                        "status": "ready" if profiles else "not_configured",
                        "mode": "PAPER_ONLY",
                        "live_trading_enabled": False,
                        "exchange_order_routes": False,
                        "brain_bridge_module": "atlas.agents.chief_fleet_bridge",
                        "brain_bridge_available": True,
                        "dispatch_enabled": False,
                        "control_api_enabled": False,
                        "registry_configured": registry_path.is_file(),
                        "allocation_policy_configured": allocation_path.is_file(),
                        "allocation_policy_status": allocation_policy_status,
                        "allocation_policy_count": allocation_policy_count,
                        "allocation_quote_asset": allocation_quote_asset,
                        "allocation_policy_unmatched_bot_ids": sorted(allocation_policy_bot_ids - {p.bot_id for p in profiles}),
                        "allocation_policy_missing_bot_ids": sorted({p.bot_id for p in profiles} - allocation_policy_bot_ids),
                        "fleet_configuration_ready": bool(profiles) and allocation_policy_status == "valid" and allocation_policy_bot_ids == {p.bot_id for p in profiles},
                        "ledger_configured": ledger_path.is_file(),
                        "bot_count": len(bots),
                        "enabled_registry_count": sum(1 for bot in bots if bot["enabled_in_registry"]),
                        "open_position_count": sum(bot["open_positions"] for bot in bots),
                        "bots": bots,
                        "performance_summary": performance_summary,
                        "adaptive_capital_advisor": adaptive_capital_advisor,
                        "read_only": True,
                        "note": "Inventory only. Registry enabled flags do not authorize dispatch; Chief-to-fleet routing remains disabled until guarded control and allocation configuration are validated.",
                    })
                finally:
                    if ledger is not None:
                        ledger.close()
            except Exception:
                self.send_json(503, {
                    "status": "unavailable",
                    "error": "Bot fleet inventory could not be verified",
                    "read_only": True,
                    "dispatch_enabled": False,
                    "live_trading_enabled": False,
                })
            return
        if u.path=='/api/health': self.send_json(200,{'status':'online','runtime':'android-termux','dry_run':True,'live_trading_enabled':False,'mode':'read-only/paper','provider':'Provider-specific futures routing (Bybit/Bitget/OKX); risk snapshots require same-venue Mark/Index/Funding/OI/risk tiers and fail closed','cache_ttl_seconds':CACHE_TTL,'order_execution_routes':False,'paper_simulation':True,'api_authentication':('basic authentication required for dashboard and data APIs' if self._lan_access_required() else 'not required; loopback-only binding'),'lan_auth_configured':(len(os.environ.get('ATLAS_LAN_USERNAME',''))>=3 and len(os.environ.get('ATLAS_LAN_PASSWORD',''))>=20),'bind_host':HOST,'port':PORT,'timestamp':int(time.time())}); return
        if u.path=='/api/risk-tiers':
            sym=str(q.get('symbol',['BTCUSDT'])[0]).strip().upper().replace('/','')
            if not re.fullmatch(r'[A-Z0-9]{2,25}USDT',sym):
                self.send_json(400,{'status':'invalid','error':'Only USDT linear futures symbols are supported','read_only':True}); return
            try:
                # The risk-tier venue must match the venue supplying Mark Price.
                # Cross-exchange MMR substitution can materially misstate liquidation.
                snapshot,_=cached('snapshot:'+sym,lambda:get_snapshot(sym))
                venue=str(snapshot.get('provider',''))
                if venue.startswith('Bitget'):
                    from atlas.market_data.bitget import BitgetMarketDataProvider
                    provider=BitgetMarketDataProvider(timeout_seconds=7)
                    tier_provider='Bitget USDT Futures'
                    loader=lambda:provider.fetch_position_tiers(sym)
                elif venue.startswith('OKX'):
                    from atlas.market_data.okx import OKXMarketDataProvider
                    provider=OKXMarketDataProvider(timeout_seconds=7)
                    tier_provider='OKX Linear'
                    loader=lambda:provider.fetch_position_tiers(sym,td_mode='isolated')
                elif venue.startswith('Bybit'):
                    provider=bybit()
                    tier_provider='Bybit Linear'
                    loader=lambda:provider.fetch_position_tiers(sym)
                else:
                    raise RuntimeError('Mark-price venue is unknown; cross-venue risk tiers are blocked')
                tiers,hit=cached('risk-tiers:'+tier_provider+':'+sym,loader)
                self.send_json(200,{'status':'available','symbol':sym,'provider':tier_provider,
                    'mark_price_provider':venue,'tiers':tiers,'fetched_at':datetime.now(UTC).isoformat(),
                    'cached':hit,'read_only':True})
            except Exception as exc:
                self.send_json(503,{'status':'unavailable','symbol':sym,'provider':'same-venue-required',
                    'tiers':[],'error':str(exc)[:220],'read_only':True})
            return
        if u.path=='/api/market-context':
            # Market identity is validated independently from display currency.
            # This endpoint describes capabilities only; it does not fetch data
            # or enable trading for a market whose data routes are not integrated.
            try:
                from atlas.market_data.market_context import MarketContext
                mode=str(q.get('mode',['FUTURES_USDT'])[0]).strip().upper()
                default_symbol='BTCIRT' if mode=='SPOT_IRT' else 'BTCUSDT'
                symbol=str(q.get('symbol',[default_symbol])[0])
                context=MarketContext.create(mode,symbol)
                payload=context.as_dict()
                payload.update({'status':'validated','read_only':True,
                    'data_route_status': 'futures_integrated' if mode=='FUTURES_USDT' else 'spot_route_not_integrated',
                    'trading_enabled':False})
                self.send_json(200,payload)
            except ValueError as exc:
                self.send_json(400,{'status':'invalid','error':str(exc),'read_only':True,'trading_enabled':False})
            except Exception as exc:
                self.send_json(500,{'status':'error','error':type(exc).__name__,'read_only':True,'trading_enabled':False})
            return
        if u.path=='/api/fx-rate':
            try:
                from atlas.market_data.iran_fx import fetch_iran_fx
                result,hit=cached('iran-fx-usdt-toman',fetch_iran_fx)
                result=dict(result);result['cached']=hit
                result['cache_ttl_seconds']=CACHE_TTL
                self.send_json(200,result)
            except Exception as exc:
                self.send_json(200,{'status':'unavailable','pair':'USDT/TOMAN','rate_toman':None,
                    'provider':None,'source_count':0,'sources':[],'stale':True,
                    'error':str(exc)[:180],'timestamp':int(time.time())})
            return
        if u.path=='/api/symbols':
            try:
                universe,hit=cached('symbols',fetch_available_futures_symbols)
                symbols,provider=universe
                self.send_json(200,{'provider':provider,'count':len(symbols),'symbols':symbols,'cached':hit,
                    'market_type':'linear_usdt_perpetual','coverage':'active_crypto_usdt_perpetuals_only_excludes_rwa'})
            except Exception as exc: self.send_json(502,{'error':'Could not load active USDT perpetual symbols','detail':str(exc)})
            return
        if u.path=='/api/price-validation':
            sym=str(q.get('symbol',['BTCUSDT'])[0]).strip().upper()
            if not re.fullmatch(r'[A-Z0-9]{2,25}USDT',sym):
                self.send_json(400,{'error':'Invalid USDT perpetual symbol'}); return
            def validate_prices():
                quotes=[]; errors={}
                try:
                    quotes.append(bybit().fetch_mark_price(sym))
                except Exception as exc: errors['Bybit Linear']=str(exc)
                try:
                    from atlas.market_data.bitget import BitgetMarketDataProvider
                    quotes.append(BitgetMarketDataProvider(timeout_seconds=7).fetch_mark_price(sym))
                except Exception as exc: errors['Bitget USDT Futures']=str(exc)
                try:
                    from atlas.market_data.okx import OKXMarketDataProvider
                    quotes.append(OKXMarketDataProvider(timeout_seconds=6).fetch_mark_price(sym))
                except Exception as exc: errors['OKX Linear']=str(exc)
                result=compare_exchange_prices(quotes)
                result.update({'symbol':sym,'errors':errors,'timestamp':int(time.time()),'note':'Cross-exchange mark-price comparison; price differences can reflect basis, liquidity, timestamps and market conditions. Not a trading signal.'})
                return result
            try:
                data,hit=cached('price-validation:'+sym,validate_prices); data=dict(data); data['cached']=hit; self.send_json(200,data)
            except Exception as exc: self.send_json(502,{'error':'Cross-exchange validation failed','detail':str(exc)})
            return
        if u.path=='/api/snapshot':
            sym=q.get('symbol',['BTCUSDT'])[0].upper()
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym): self.send_json(400,{'error':'invalid symbol'}); return
            try:
                data,hit=cached('snapshot:'+sym,lambda:get_snapshot(sym)); data=dict(data); data['cached']=hit; data['timestamp']=int(time.time()); self.send_json(200,data)
            except Exception as exc: self.send_json(502,{'error':'Market data unavailable for '+sym,'detail':str(exc),'symbol':sym,'mode':'read-only'})
            return
        if u.path=='/api/ohlcv':
            sym=q.get('symbol',['BTCUSDT'])[0].upper(); tf=q.get('timeframe',['15m'])[0]
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym) or tf not in {'1m','3m','5m','15m','30m','1h','2h','4h','6h','12h','1d','1w','1M'}: self.send_json(400,{'error':'invalid symbol or timeframe'}); return
            try:
                def candles():
                    values, source = fetch_futures_ohlcv(sym,tf,100)
                    return {'candles':[{'time':c.timestamp.isoformat(),'open':float(c.open),'high':float(c.high),'low':float(c.low),'close':float(c.close),'volume':float(c.volume)} for c in values],
                            'provider':source}
                result,hit=cached(f'ohlcv:{sym}:{tf}',candles)
                self.send_json(200,{'symbol':sym,'timeframe':tf,'candles':result['candles'],'cached':hit,'provider':result['provider']})
            except Exception as exc: self.send_json(502,{'error':'OHLCV unavailable','detail':str(exc)})
            return
        if u.path=='/api/oi-delta':
            sym=q.get('symbol',['BTCUSDT'])[0].upper()
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym): self.send_json(400,{'error':'invalid symbol'}); return
            try:
                def fetch_oi():
                    errors={}
                    try:
                        payload=bybit()._get_json('/v5/market/open-interest',{'category':'linear','symbol':sym,'intervalTime':'1h','limit':'2'})
                        rows=payload.get('result',{}).get('list',[])
                        if len(rows)<2: raise ValueError('Not enough Bybit open-interest history')
                        ordered=sorted(rows,key=lambda x:int(x.get('timestamp',0)))
                        result=compute_oi_delta(ordered[-2]['openInterest'],ordered[-1]['openInterest'],interval='1h',provider='Bybit Linear')
                        result['symbol']=sym; return result
                    except Exception as exc: errors['Bybit Linear']=str(exc)
                    try:
                        from atlas.market_data.okx import OKXMarketDataProvider
                        provider=OKXMarketDataProvider(timeout_seconds=7)
                        rows=provider.fetch_historical_open_interest(sym,period='1H',limit=2)
                        if len(rows)<2: raise ValueError('Not enough OKX open-interest history')
                        result=compute_oi_delta(rows[-2]['open_interest'],rows[-1]['open_interest'],interval='1h',provider='OKX Linear')
                        result['symbol']=sym; result['fallback_reason']=errors; return result
                    except Exception as exc: errors['OKX Linear']=str(exc)
                    raise RuntimeError(json.dumps(errors,ensure_ascii=False))
                data,hit=cached('oi-delta:'+sym,fetch_oi); data=dict(data); data['cached']=hit; self.send_json(200,data)
            except Exception as exc: self.send_json(503,{'error':'Open interest delta history unavailable from current providers','status':'unavailable','detail':str(exc),'note':'Only observed exchange history is used; no synthetic delta is generated.'})
            return
        if u.path=='/api/orderbook':
            sym=q.get('symbol',['BTCUSDT'])[0].upper()
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym): self.send_json(400,{'error':'invalid symbol'}); return
            try:
                def fetch_book():
                    errors={}
                    try:
                        payload=bybit()._get_json('/v5/market/orderbook',{'category':'linear','symbol':sym,'limit':'50'})
                        result=payload.get('result',{}); bids=result.get('b',[]); asks=result.get('a',[]); source='Bybit Linear'
                    except Exception as exc:
                        errors['bybit']=str(exc)
                        try:
                            from atlas.market_data.bitget import BitgetMarketDataProvider
                            result=BitgetMarketDataProvider(timeout_seconds=8).fetch_order_book(sym,50)
                            bids=result.get('bids',[]); asks=result.get('asks',[]); source='Bitget crypto USDT Futures'
                        except Exception as fallback_exc:
                            errors['bitget']=str(fallback_exc)
                            raise RuntimeError(json.dumps(errors,ensure_ascii=False))
                    bid=sum(float(x[0])*float(x[1]) for x in bids[:25]); ask=sum(float(x[0])*float(x[1]) for x in asks[:25])
                    best_bid=float(bids[0][0]) if bids else 0; best_ask=float(asks[0][0]) if asks else 0
                    total=bid+ask; imbalance=(bid-ask)/total*100 if total else 0
                    mid=(best_bid+best_ask)/2 if best_bid and best_ask else 0
                    spread=(best_ask-best_bid)/mid*10000 if mid else None
                    return {'symbol':sym,'bid_notional':bid,'ask_notional':ask,'imbalance_pct':imbalance,'spread_bps':spread,'levels':min(25,len(bids),len(asks)),'provider':source,'note':'Snapshot depth only; not a liquidation heatmap.'}
                data,hit=cached('book:'+sym,fetch_book); data=dict(data); data['cached']=hit; self.send_json(200,data)
            except Exception as exc: self.send_json(502,{'error':'Order book unavailable','detail':str(exc)})
            return
        if u.path=='/api/predict':
            sym=q.get('symbol',['BTCUSDT'])[0].upper(); tf=q.get('timeframe',['15m'])[0]
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym) or tf not in {'5m','15m','1h','4h','1d'}:
                self.send_json(400,{'error':'invalid symbol or timeframe'}); return
            try:
                def build_prediction():
                    from atlas.trading.mobile_predictor import predict_ohlcv
                    candles,source=fetch_futures_ohlcv(sym,tf,120)
                    prediction=predict_ohlcv(candles)
                    prediction.update({'provider':source,'generated_at':int(time.time()),'status':'computed','disclaimer':'Heuristic score, not calibrated probability or financial advice.'})
                    return prediction
                result,hit=cached('predict:'+sym+':'+tf,build_prediction)
                result=dict(result); result['cached']=hit; self.send_json(200,result)
            except Exception as exc:
                self.send_json(503,{'symbol':sym,'timeframe':tf,'status':'unavailable','direction':'BLOCKED','error':str(exc),'read_only':True})
            return
        if u.path=='/api/analysis':
            sym=q.get('symbol',['BTCUSDT'])[0].upper()
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym): self.send_json(400,{'error':'invalid symbol'}); return
            try:
                def build_analysis():
                    from atlas.market_data.bitget import BitgetMarketDataProvider
                    from atlas.market_data.okx import OKXMarketDataProvider
                    from atlas.market_data.bybit import BybitMarketDataProvider
                    from atlas.market_data.router import FuturesOHLCVRouter
                    router = FuturesOHLCVRouter([
                        BitgetMarketDataProvider(timeout_seconds=8),
                        OKXMarketDataProvider(timeout_seconds=8),
                        BybitMarketDataProvider(market_type='linear', timeout_seconds=5),
                    ], max_age_seconds=120)
                    routed = router.fetch_multi_timeframe(
                        sym, ('15m', '1h', '4h'), 100, min_candles=55
                    )
                    results=[]; provenance={}
                    by_tf = routed.by_timeframe()
                    for tf in ('15m','1h','4h'):
                        candles = by_tf[tf]
                        rows=[{'open':float(c.open),'high':float(c.high),'low':float(c.low),'close':float(c.close)} for c in candles]
                        results.append({'timeframe':tf,**analyze_candles(rows)})
                        last = candles[-1]
                        interval = {'15m':900,'1h':3600,'4h':14400}[tf]
                        age = max(0.0, (routed.checked_at - last.timestamp).total_seconds() - interval)
                        provenance[tf] = {
                            'provider': routed.provider,
                            'last_candle_timestamp': last.timestamp.isoformat(),
                            'received_at': routed.checked_at.isoformat(),
                            'completed_candle_count': len(candles),
                            'data_age_seconds': round(age, 3),
                        }
                    votes=sum(1 if x['bias']=='Bullish' else -1 if x['bias']=='Bearish' else 0 for x in results)
                    overall='Bullish alignment' if votes>=2 else 'Bearish alignment' if votes<=-2 else 'Mixed / no alignment'
                    return {
                        'symbol':sym,
                        'indicators':results[0],
                        'timeframes':results,
                        'provider_by_timeframe':{tf:routed.provider for tf in ('15m','1h','4h')},
                        'provider':routed.provider,
                        'provider_attempts':list(routed.attempts)+[routed.provider+': selected for complete MTF bundle'],
                        'source_diversity':'SINGLE_PROVIDER',
                        'provider_count':1,
                        'market_snapshot_id':routed.market_snapshot_id,
                        'snapshot_provenance':{
                            'provider':routed.provider,
                            'symbol':sym,
                            'contract_type':'linear_usdt_perpetual',
                            'received_at':routed.checked_at.isoformat(),
                            'observation_skew_seconds':routed.observation_skew_seconds,
                            'max_observation_skew_seconds':15.0,
                            'timeframes':provenance,
                            'coherent':True,
                        },
                        'bias':overall,
                        'note':'All timeframes use one provider and completed candles from one coherent retrieval bundle. EMA/RSI/MACD/ATR are descriptive, not trade instructions.',
                    }
                result,hit=cached('analysis-mtf-v2:'+sym,build_analysis); result=dict(result); result['cached']=hit; self.send_json(200,result)
            except Exception as exc: self.send_json(502,{'error':'Analysis unavailable','detail':str(exc)})
            return
        if u.path == '/api/agent-engine':
            sym = str(q.get('symbol', ['BTCUSDT'])[0]).strip().upper()
            tf = str(q.get('timeframe', ['15m'])[0]).strip()
            if not re.fullmatch(r'[A-Z0-9]{2,25}USDT', sym):
                self.send_json(400, {'status': 'invalid', 'error': 'Expected a USDT linear perpetual symbol', 'read_only': True})
                return
            if tf not in {'5m', '15m', '1h', '4h', '1d'}:
                self.send_json(400, {'status': 'invalid', 'error': 'Unsupported timeframe', 'allowed': ['5m', '15m', '1h', '4h', '1d'], 'read_only': True})
                return
            try:
                request_started = time.monotonic()
                stage_timings = {}
                # Provider-agnostic read-only failover. Binance is intentionally absent.
                from atlas.market_data.bitget import BitgetMarketDataProvider
                from atlas.market_data.okx import OKXMarketDataProvider
                from atlas.market_data.bybit import BybitMarketDataProvider
                from atlas.market_data.router import FuturesOHLCVRouter
                # Prefer the provider whose public Mark/Index, derivatives and
                # position-tier endpoints are verified by the Futures snapshot gate.
                # Other venues remain OHLCV-only research fallbacks until their
                # corresponding risk metadata is independently validated.
                bybit_provider = BybitMarketDataProvider(market_type='linear', timeout_seconds=7)
                bitget_provider = BitgetMarketDataProvider(timeout_seconds=8)
                okx_provider = OKXMarketDataProvider(timeout_seconds=8)
                router = FuturesOHLCVRouter([
                    bybit_provider, bitget_provider, okx_provider,
                ], max_age_seconds=120)
                routed = router.fetch_futures_ohlcv(sym, tf, 120)
                stage_timings['ohlcv_routing_ms'] = round((time.monotonic() - request_started) * 1000, 2)
                candles = list(routed.candles)
                verified_provider = {
                    'bitget': 'bitget:usdt_futures',
                    'okx': 'okx:swap',
                    'bybit': 'bybit:linear',
                }.get(routed.provider)
                if verified_provider is None:
                    raise ValueError('Selected provider has no verified linear-futures descriptor')
                from atlas.analysis.engine import analyze_candles as analyze_agent_candles
                market_metrics = {}
                raw_risk_tiers = []
                risk_tiers_fetched_at = None
                mark_price_value = None
                mark_timestamp_value = None
                futures_risk_validated = False
                futures_risk_reasons = []
                futures_risk_provenance = {
                    'status': 'BLOCKED', 'provider': routed.provider,
                    'mark_price_valid': False, 'risk_tier_count': 0,
                }
                sentiment_provenance = {
                    'status': 'UNAVAILABLE', 'scope': 'global_crypto_market',
                    'source': 'alternative_me_fear_greed',
                }
                sentiment_scope = None
                liquidation_provenance = {
                    'status': 'UNAVAILABLE', 'source': 'bybit_all_liquidation_websocket',
                    'window_seconds': 900, 'reason': 'not_started',
                }
                timeframe_seconds = {
                    '1m': 60, '3m': 180, '5m': 300, '15m': 900,
                    '30m': 1800, '1h': 3600, '2h': 7200, '4h': 14400,
                    '6h': 21600, '12h': 43200, '1d': 86400, '1w': 604800,
                }.get(tf)
                if timeframe_seconds is None:
                    raise ValueError(f'Unsupported risk snapshot timeframe: {tf}')
                try:
                    from atlas.market_data.bybit_snapshot import BybitSnapshotAssembler
                    from atlas.market_data.provider_snapshot import (
                        BitgetSnapshotAssembler, OKXSnapshotAssembler,
                    )
                    from atlas.market_data.snapshot import FuturesSnapshotRouter

                    # Snapshot venue is pinned to the OHLCV MTF provider. A failed
                    # risk snapshot blocks risk; it never silently switches venues.
                    assemblers = {
                        'bybit': BybitSnapshotAssembler(bybit_provider),
                        'bitget': BitgetSnapshotAssembler(bitget_provider),
                        'okx': OKXSnapshotAssembler(okx_provider),
                    }
                    assembler = assemblers.get(routed.provider)
                    if assembler is None:
                        raise ValueError(f'No verified snapshot assembler for {routed.provider}')
                    snapshot_route = FuturesSnapshotRouter([assembler]).fetch(sym, tf, 120)
                    snapshot = snapshot_route.snapshot
                    mark_ts = snapshot.observed_at
                    mark_value = float(snapshot.mark_price)
                    mark_age = (datetime.now(UTC) - mark_ts).total_seconds()
                    if snapshot.symbol != sym or snapshot.provider != routed.provider:
                        raise ValueError('Snapshot symbol/provider provenance mismatch')
                    if snapshot.contract_id != sym:
                        raise ValueError('Snapshot contract identity mismatch')
                    if not math.isfinite(mark_value) or mark_value <= 0 or mark_age < -5 or mark_age > 30:
                        raise ValueError('Mark Price is non-positive, stale or future-dated')
                    if not snapshot.risk_tiers:
                        raise ValueError('Exchange risk tiers are missing')
                    mark_price_value = mark_value
                    mark_timestamp_value = mark_ts
                    risk_tiers = snapshot.risk_tiers
                    raw_risk_tiers = [{
                        'tier': tier.tier,
                        'min_notional': str(tier.min_notional),
                        'max_notional': str(tier.max_notional),
                        'maintenance_margin_rate': str(tier.maintenance_margin_rate),
                        'initial_margin_rate': str(tier.initial_margin_rate) if tier.initial_margin_rate is not None else None,
                        'max_leverage': str(tier.max_leverage),
                        'maintenance_margin_deduction': str(tier.maintenance_margin_deduction),
                        'maintenance_margin_deduction_verified': tier.maintenance_margin_deduction_verified,
                        'source': tier.source,
                    } for tier in risk_tiers]
                    risk_tiers_fetched_at = snapshot.risk_tiers_fetched_at
                    futures_risk_validated = True
                    mark_price = mark_price_value
                    index_price = float(snapshot.index_price)
                    market_metrics.update({
                        'mark_price': mark_price,
                        'index_price': index_price,
                        'mark_index_basis_pct': (mark_price / index_price - 1.0) * 100.0,
                        'funding_rate': float(snapshot.funding_rate),
                        'open_interest': float(snapshot.open_interest),
                    })
                    futures_risk_provenance = {
                        'status': 'PASS', 'provider': snapshot.provider,
                        'contract_id': snapshot.contract_id,
                        'market_type': 'linear_usdt_perpetual',
                        'mark_price_valid': True, 'mark_price': mark_price,
                        'mark_age_seconds': round(mark_age, 3),
                        'index_price': index_price,
                        'mark_timestamp': mark_ts.isoformat(),
                        'derivatives_timestamp': mark_ts.isoformat(),
                        'snapshot_received_at': snapshot.received_at.isoformat() if snapshot.received_at else None,
                        'risk_tier_count': len(risk_tiers),
                        'risk_tier_deduction_verified': all(tier.maintenance_margin_deduction_verified for tier in risk_tiers),
                        'risk_tier_source': sorted({tier.source for tier in risk_tiers}),
                        'risk_tiers_fetched_at': risk_tiers_fetched_at.isoformat() if risk_tiers_fetched_at else None,
                        'snapshot_routed_at': snapshot_route.routed_at.isoformat(),
                        'snapshot_processing_at': snapshot_route.routed_at.isoformat(),
                        'snapshot_failover_attempts': list(snapshot_route.attempts),
                    }

                    # Additional history/depth/liquidation channels are explicitly
                    # provider-scoped; none can overwrite the atomic risk snapshot.
                    if routed.provider == 'bybit':
                        try:
                            oi_payload = bybit_provider._get_json(
                                '/v5/market/open-interest',
                                {'category': 'linear', 'symbol': sym, 'intervalTime': '1h', 'limit': '2'},
                            )
                            oi_rows = sorted(
                                oi_payload.get('result', {}).get('list', []),
                                key=lambda row: int(row['timestamp']),
                            )
                            if len(oi_rows) >= 2:
                                oi_latest = datetime.fromtimestamp(int(oi_rows[-1]['timestamp']) / 1000, tz=UTC)
                                oi_age = (datetime.now(UTC) - oi_latest).total_seconds()
                                old_oi, new_oi = float(oi_rows[-2]['openInterest']), float(oi_rows[-1]['openInterest'])
                                if -5 <= oi_age <= 5400 and old_oi > 0 and new_oi >= 0:
                                    market_metrics['open_interest_change_pct'] = (new_oi / old_oi - 1.0) * 100.0
                                    futures_risk_provenance['open_interest_history_timestamp'] = oi_latest.isoformat()
                                else:
                                    futures_risk_provenance['open_interest_history_error'] = 'historical OI timestamp stale/future or values invalid'
                        except Exception as oi_exc:
                            futures_risk_provenance['open_interest_history_error'] = str(oi_exc)[:160]
                        try:
                            book_payload = bybit_provider._get_json(
                                '/v5/market/orderbook',
                                {'category': 'linear', 'symbol': sym, 'limit': '25'},
                            )
                            book = book_payload.get('result', {})
                            book_ts = datetime.fromtimestamp(int(book_payload.get('time', 0)) / 1000, tz=UTC)
                            book_age = (datetime.now(UTC) - book_ts).total_seconds()
                            bids, asks = book.get('b', []), book.get('a', [])
                            bid_notional = sum(float(level[0]) * float(level[1]) for level in bids)
                            ask_notional = sum(float(level[0]) * float(level[1]) for level in asks)
                            if -5 <= book_age <= 15 and bids and asks and bid_notional + ask_notional > 0:
                                best_bid = max(float(level[0]) for level in bids)
                                best_ask = min(float(level[0]) for level in asks)
                                mid = (best_bid + best_ask) / 2.0
                                if 0 < best_bid < best_ask and mid > 0:
                                    market_metrics['order_flow_imbalance'] = (bid_notional - ask_notional) / (bid_notional + ask_notional)
                                    market_metrics['spread_pct'] = (best_ask - best_bid) / mid * 100.0
                        except Exception as book_exc:
                            futures_risk_provenance['order_book_error'] = str(book_exc)[:160]
                        try:
                            from atlas.market_data.bybit_liquidations import get_bybit_liquidation_collector
                            liquidation_collector = get_bybit_liquidation_collector(sym)
                            liquidation = liquidation_collector.snapshot(
                                window_seconds=900, max_heartbeat_age_seconds=35, min_events=3
                            )
                            liquidation_provenance = {
                                'status': 'VALID' if liquidation.valid else 'COLLECTING',
                                'source': liquidation.source, 'scope': 'symbol_specific',
                                'window_seconds': liquidation.window_seconds,
                                'observed_at': liquidation.observed_at.isoformat(),
                                'last_heartbeat_at': liquidation.last_heartbeat_at.isoformat() if liquidation.last_heartbeat_at else None,
                                'event_count': liquidation.event_count,
                                'long_liquidated_notional': liquidation.long_liquidated_notional,
                                'short_liquidated_notional': liquidation.short_liquidated_notional,
                                'imbalance': liquidation.imbalance, 'reason': liquidation.reason,
                            }
                            if liquidation.valid and liquidation.imbalance is not None:
                                market_metrics['liquidation_imbalance'] = float(liquidation.imbalance)
                                market_metrics['liquidation_count'] = int(liquidation.event_count)
                        except Exception as liquidation_exc:
                            liquidation_provenance['reason'] = f'{type(liquidation_exc).__name__}: {str(liquidation_exc)[:160]}'
                    # Global sentiment is independent evidence and never described
                    # as symbol-specific or mixed into the exchange snapshot.
                    try:
                        from atlas.market_data.sentiment import AlternativeMeSentimentProvider
                        sentiment, sentiment_cached = cached(
                            'global-sentiment:alternative-me',
                            lambda: AlternativeMeSentimentProvider(timeout_seconds=5).fetch_latest(max_age_seconds=172800),
                        )
                        market_metrics['sentiment_score'] = float(sentiment.normalized_score)
                        sentiment_scope = sentiment.scope
                        sentiment_provenance = {
                            'status': 'VALID', 'source': sentiment.source,
                            'scope': sentiment.scope, 'value': sentiment.value,
                            'classification': sentiment.classification,
                            'timestamp': sentiment.timestamp.isoformat(),
                            'cached': sentiment_cached, 'symbol_specific': False,
                        }
                    except Exception as sentiment_exc:
                        sentiment_provenance['reason'] = f'{type(sentiment_exc).__name__}: {str(sentiment_exc)[:160]}'
                except Exception as risk_exc:
                    futures_risk_validated = False
                    futures_risk_reasons.append(f'{type(risk_exc).__name__}: {str(risk_exc)[:200]}')
                    futures_risk_provenance.update({
                        'status': 'BLOCKED', 'mark_price_valid': False,
                        'reason': futures_risk_reasons[-1],
                    })
                stage_timings['risk_snapshot_ms'] = round((time.monotonic() - request_started) * 1000 - stage_timings['ohlcv_routing_ms'], 2)
                analysis_started = time.monotonic()
                scan = analyze_agent_candles(
                    candles,
                    verified_futures_provider=verified_provider,
                    max_age_seconds=max(120, int(timeframe_seconds * 1.5)),
                    market_metrics=market_metrics,
                    futures_risk_validated=futures_risk_validated,
                    futures_risk_reasons=tuple(futures_risk_reasons),
                    sentiment_scope=sentiment_scope,
                )
                stage_timings['specialist_analysis_ms'] = round((time.monotonic() - analysis_started) * 1000, 2)
                chief_started = time.monotonic()
                # The mobile API now evaluates the same Chief Intelligence layer
                # as the research dashboard, using only the verified Mark/tier pair.
                from atlas.analysis.chief_integration import evaluate_mobile_chief
                from atlas.analysis.chief_intelligence import build_chief_decision
                from atlas.analysis.specialist_feedback import (
                    classify_chief_feedback, specialist_evidence_family,
                    summarize_chief_feedback,
                )
                chief_error = None
                try:
                    chief_decision, chief_risk_report, chief_mark_data = evaluate_mobile_chief(
                        scan,
                        risk_validated=futures_risk_validated,
                        mark_price=mark_price_value,
                        mark_timestamp=mark_timestamp_value,
                        risk_tiers=raw_risk_tiers,
                        risk_tiers_fetched_at=risk_tiers_fetched_at,
                        symbol=sym,
                    )
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
                    chief_error = f'{type(exc).__name__}: {str(exc)[:180]}'
                    chief_decision = build_chief_decision(scan, None, None)
                    chief_risk_report = None
                    chief_mark_data = None
                final_for_feedback = scan.final_decision
                intelligence_links = {item.agent: item for item in getattr(scan, "intelligence_links", ())}
                specialist_payload = [
                    {
                        'name': item.agent,
                        'side': item.side.value,
                        'score': round(float(item.score), 6),
                        'eligible': item.eligible,
                        'veto': item.veto,
                        'reasons': list(item.reasons),
                        'execution_ms': dict(scan.audit.execution_ms).get(item.agent, 0.0) if scan.audit else None,
                        'evidence_family': specialist_evidence_family(item.agent),
                        'chief_feedback': classify_chief_feedback(item, final_for_feedback, chief_decision),
                        'consensus_weight': intelligence_links[item.agent].consensus_weight if item.agent in intelligence_links else None,
                        'weighted_influence': intelligence_links[item.agent].weighted_influence if item.agent in intelligence_links else None,
                        'consensus_role': intelligence_links[item.agent].consensus_role if item.agent in intelligence_links else 'NOT_LINKED',
                        'adjudicator_reviewed': intelligence_links[item.agent].adjudicator_reviewed if item.agent in intelligence_links else False,
                        'adjudicator_role': intelligence_links[item.agent].adjudicator_role if item.agent in intelligence_links else 'NOT_REVIEWED',
                        'execution_authorization': 'NONE',
                    }
                    for item in scan.agent_results
                ]
                stage_timings['chief_and_audit_ms'] = round((time.monotonic() - chief_started) * 1000, 2)
                # Persist forecasts only after market-data validation and audit.
                forecast_started = time.monotonic()
                chief_feedback_counts = summarize_chief_feedback(specialist_payload)
                # Persist forecasts only after market-data validation and audit.
                # This journal is advisory-only and has no exchange execution path.
                forecast_journal = {
                    'status': 'skipped', 'observation_count': 0,
                    'reason': 'data-quality gate or audit envelope not satisfied',
                }
                if scan.data_quality.allowed and scan.audit is not None:
                    try:
                        from atlas.ai.prediction_journal import PredictionJournal
                        from atlas.ai.journal_bridge import record_market_scan
                        forecast_ids = record_market_scan(PredictionJournal(), scan)
                        forecast_journal = {
                            'status': 'captured_or_already_captured',
                            'observation_count': len(forecast_ids),
                            'agents': len(scan.agent_results) + 2,
                            'horizons_bars': [1, 4, 12],
                            'source_candle_timestamp': scan.latest_timestamp.isoformat(),
                            'execution_authorized': False,
                        }
                    except Exception as journal_exc:
                        # Journal failure must not suppress a valid read-only scan.
                        forecast_journal = {
                            'status': 'unavailable', 'observation_count': 0,
                            'error': f'{type(journal_exc).__name__}: {str(journal_exc)[:180]}',
                        }
                stage_timings['journal_ms'] = round((time.monotonic() - forecast_started) * 1000, 2)
                stage_timings['total_ms'] = round((time.monotonic() - request_started) * 1000, 2)
                audit = scan.audit
                decision = scan.final_decision
                result = {
                    'contract_version': 'atlas.agent-trade-packet/1.0',
                    'intent': 'RESEARCH_ONLY',
                    'status': 'computed',
                    'analysis_state': 'ANALYSIS_COMPLETE' if scan.data_quality.allowed else 'ANALYSIS_PARTIAL',
                    'source_diversity': 'SINGLE_PROVIDER',
                    'provider_count': 1,
                    'symbol': scan.symbol,
                    'timeframe': scan.timeframe,
                    'provider': routed.provider,
                    'provider_attempts': list(routed.attempts) + [routed.provider + ': selected'],
                    'performance': {'stage_timings_ms': stage_timings, 'diagnostic_only': True},
                    'market_type': 'linear_usdt_perpetual',
                    'latest_price': scan.latest_price,
                    'latest_candle_timestamp': scan.latest_timestamp.isoformat(),
                    'market_snapshot_id': scan.context.get('market_snapshot_id'),
                    'snapshot_provenance': {
                        'provider': scan.context.get('snapshot_provider'),
                        'symbol': scan.context.get('snapshot_symbol'),
                        'timeframe': scan.context.get('snapshot_timeframe'),
                        'last_candle_timestamp': scan.context.get('snapshot_last_candle_timestamp'),
                        'received_at': scan.context.get('snapshot_received_at'),
                        'candle_count': scan.context.get('snapshot_candle_count'),
                        'data_age_seconds': scan.context.get('snapshot_data_age_seconds'),
                        'status': scan.context.get('snapshot_status'),
                    },
                    'data_age_seconds': round(scan.data_age_seconds, 3),
                    'futures_risk_gate': futures_risk_provenance,
                    'sentiment_feed': sentiment_provenance,
                    'liquidation_feed': liquidation_provenance,
                    'data_quality': {
                        'allowed': scan.data_quality.allowed,
                        'decision': scan.data_quality.decision.value,
                        'reasons': list(scan.data_quality.reasons),
                    },
                    'specialists': specialist_payload,
                    'agent_bridge': {
                        'status': 'CONNECTED' if len(intelligence_links) == 15 and len(specialist_payload) == 15 else 'INCOMPLETE',
                        'received_reports': len(specialist_payload),
                        'linked_reports': len(intelligence_links),
                        'family_counts': {family: sum(1 for item in intelligence_links.values() if item.evidence_family == family) for family in sorted({item.evidence_family for item in intelligence_links.values()})},
                        'execution_authorization': 'NONE',
                    },
                    'chief_feedback_counts': chief_feedback_counts,
                    'chief_intelligence': {
                        'recommendation': chief_decision.recommendation,
                        'direction': chief_decision.direction,
                        'status': chief_decision.status,
                        'evidence_strength_score': chief_decision.evidence_strength_score,
                        'confidence_scope': chief_decision.confidence_scope,
                        'supporting_evidence': list(chief_decision.supporting_evidence),
                        'conflicting_evidence': list(chief_decision.conflicting_evidence),
                        'blockers': list(chief_decision.blockers),
                        'execution_authorization': 'NONE',
                        'risk_report_status': chief_risk_report.status if chief_risk_report else 'UNAVAILABLE',
                        'mark_snapshot_verified': chief_mark_data is not None,
                        'error': chief_error,
                        'scope': chief_decision.scope,
                    },
                    'consensus': {
                        'side': scan.consensus.side.value,
                        'score': round(float(scan.consensus.score), 6),
                        'eligible': scan.consensus.eligible,
                        'veto': scan.consensus.veto,
                        'reasons': list(scan.consensus.reasons),
                    },
                    'adjudicator': None if decision is None else {
                        'side': decision.side,
                        'confidence_score': decision.confidence,
                        'status': decision.status,
                        'evidence_for': list(decision.evidence_for),
                        'evidence_against': list(decision.evidence_against),
                        'reasoning': list(decision.reasoning),
                        'scope': decision.scope,
                    },
                    'research_readiness': {
                        'data_status': scan.decision.data_status,
                        'research_side': scan.decision.research_side.value,
                        'research_evidence_share': scan.decision.research_evidence_share,
                        'directional_side': scan.decision.directional_side.value if scan.decision.directional_side else None,
                        'directional_confidence': scan.decision.directional_confidence,
                        'strategy_status': scan.decision.strategy_status,
                        'alignment_status': scan.decision.alignment_status,
                        'risk_status': scan.decision.risk_status,
                        'entry_authorization': scan.decision.entry_authorization,
                        'long_votes': scan.decision.long_votes,
                        'short_votes': scan.decision.short_votes,
                        'hold_votes': scan.decision.hold_votes,
                        'veto_agents': list(scan.decision.veto_agents),
                        'blockers': list(scan.decision.blockers),
                        'intelligence_score': scan.decision.intelligence_score,
                        'score_components': dict(scan.decision.score_components),
                    },
                    'directional_signal': {
                        'side': scan.directional_signal.direction.value if scan.directional_signal.direction else None,
                        'confidence_score': scan.directional_signal.confidence,
                        'entry_reference': scan.directional_signal.entry_price,
                        'stop_loss': scan.directional_signal.stop_loss,
                        'take_profit': scan.directional_signal.take_profit,
                        'reasons': list(scan.directional_signal.reasons),
                        'valid': scan.directional_signal.valid,
                    },
                    'market_context': dict(scan.context),
                    'scenario_plans': None if scan.scenarios is None else {
                        'candidate': scan.scenarios.candidate.value if scan.scenarios.candidate else None,
                        'setup_status': scan.scenarios.setup_status,
                        'setup_name': scan.scenarios.setup_name,
                        'diagnostics': list(scan.scenarios.diagnostics),
                        'long': {
                            'side': scan.scenarios.long.side.value,
                            'entry': scan.scenarios.long.entry,
                            'stop_loss': scan.scenarios.long.stop_loss,
                            'take_profit_1': scan.scenarios.long.take_profit_1,
                            'take_profit_2': scan.scenarios.long.take_profit_2,
                            'atr': scan.scenarios.long.atr,
                            'stop_distance_pct': scan.scenarios.long.stop_distance_pct,
                            'reward_risk': scan.scenarios.long.reward_risk,
                            'notional_quote': scan.scenarios.long.notional,
                            'quantity': scan.scenarios.long.quantity,
                            'risk_quote': scan.scenarios.long.risk_quote,
                            'status': scan.scenarios.long.status,
                            'conditions': list(scan.scenarios.long.conditions),
                        },
                        'short': {
                            'side': scan.scenarios.short.side.value,
                            'entry': scan.scenarios.short.entry,
                            'stop_loss': scan.scenarios.short.stop_loss,
                            'take_profit_1': scan.scenarios.short.take_profit_1,
                            'take_profit_2': scan.scenarios.short.take_profit_2,
                            'atr': scan.scenarios.short.atr,
                            'stop_distance_pct': scan.scenarios.short.stop_distance_pct,
                            'reward_risk': scan.scenarios.short.reward_risk,
                            'notional_quote': scan.scenarios.short.notional,
                            'quantity': scan.scenarios.short.quantity,
                            'risk_quote': scan.scenarios.short.risk_quote,
                            'status': scan.scenarios.short.status,
                            'conditions': list(scan.scenarios.short.conditions),
                        },
                        'cost_model': 'fees, funding, slippage and market impact not deducted',
                        'authorization': 'SCENARIO_ONLY',
                    },
                    'scenario': None if scan.scenarios is None else {
                        'candidate': scan.scenarios.candidate.value if scan.scenarios.candidate else None,
                        'setup_status': scan.scenarios.setup_status,
                    },
                    'decision_history_id': scan.decision_history_id,
                    'forecast_journal': forecast_journal,
                    'audit': None if audit is None else {
                        'run_id': audit.run_id,
                        'created_at': audit.created_at,
                        'engine_version': audit.engine_version,
                        'input_sha256': audit.input_sha256,
                        'output_sha256': audit.output_sha256,
                        'specialist_count': audit.specialist_count,
                        'specialist_roster': list(audit.specialist_roster),
                        'failed_specialists': list(audit.failed_specialists),
                        'execution_ms': dict(audit.execution_ms),
                        'execution_mode': audit.execution_mode,
                    },
                    'execution': {
                        'read_only': True,
                        'dry_run': True,
                        'live_trading_enabled': False,
                        'order_execution': False,
                        'instruction': 'Research output only; not an order or an authorization to trade.',
                    },
                }
                # A directional result is never surfaced as actionable unless
                # both market-data quality and the independent adjudicator pass.
                result['research_bias'] = (
                    decision.side if decision is not None and decision.status == 'DECIDED' else 'HOLD'
                )
                ready = (
                    scan.data_quality.allowed
                    and scan.context.get('risk_ok') is True
                    and scan.scenarios is not None
                    and scan.scenarios.setup_status == 'READY'
                    and decision is not None
                    and decision.status == 'DECIDED'
                    and scan.decision.directional_side is not None
                    and scan.decision.directional_side.value == decision.side
                    and not scan.decision.blockers
                    and chief_decision.status == 'PAPER_CANDIDATE'
                    and chief_decision.recommendation in {'BUY', 'SELL'}
                )
                # Paper lifecycle is the terminal stage of this read-only chain.
                # It can only simulate fills in SQLite; no exchange order adapter
                # is imported or called from this route.
                paper_execution = {
                    'status': 'NOT_READY', 'action': 'NO_ACTION',
                    'reason': 'adjudicator, strategy, data or Futures risk gate did not authorize a paper candidate',
                    'paper_only': True,
                }
                try:
                    paper_engine, paper_ledger = get_paper_engine()
                    with _paper_engine_lock:
                        open_position = paper_ledger.get_open_position(sym)
                        if open_position is not None:
                            if mark_price_value is None or mark_timestamp_value is None:
                                paper_execution = {
                                    'status': 'MONITOR_BLOCKED', 'action': 'BLOCKED',
                                    'reason': 'fresh Mark Price unavailable; open position was not evaluated',
                                    'paper_only': True,
                                }
                            else:
                                latest = candles[-1]
                                monitored = paper_engine.monitor_position(
                                    sym, mark_price=mark_price_value,
                                    mark_fetched_at=mark_timestamp_value,
                                    candle_open=float(latest.open),
                                    candle_high=float(latest.high),
                                    candle_low=float(latest.low),
                                    candle_timestamp=latest.timestamp,
                                    max_mark_age_seconds=30,
                                )
                                paper_execution = {
                                    'status': 'MONITORED', 'action': monitored.action.value,
                                    'reason': monitored.reason,
                                    'closed_trade_id': monitored.closed_trade_id,
                                    'fill_price': monitored.fill_price,
                                    'paper_only': True,
                                }
                        elif ready and mark_price_value is not None and mark_timestamp_value is not None and raw_risk_tiers:
                            from atlas.trading.futures_risk import FuturesRiskInput, assess_futures_position_risk
                            from atlas.trading.models import Direction, TradeSignal
                            direction = Direction(decision.side)
                            plan = scan.scenarios.long if direction == Direction.LONG else scan.scenarios.short
                            entry = float(plan.entry)
                            notional = float(paper_ledger.parameters.fixed_quote_notional)
                            quantity = notional / entry
                            tier = next((row for row in raw_risk_tiers
                                if float(row['min_notional']) <= mark_price_value * quantity <= float(row['max_notional'])), None)
                            if tier is None:
                                paper_execution = {
                                    'status': 'BLOCKED', 'action': 'BLOCKED',
                                    'reason': 'fixed paper notional is not covered by an exchange-published risk tier',
                                    'paper_only': True,
                                }
                            else:
                                tier_fetched_at = datetime.now(UTC)
                                risk_report = assess_futures_position_risk(FuturesRiskInput(
                                    symbol=sym, direction=direction, entry_price=entry,
                                    mark_price=mark_price_value, quantity=quantity, leverage=1.0,
                                    maintenance_margin_rate=float(tier['maintenance_margin_rate']),
                                    tier_source=str(tier['source']), tier_fetched_at=tier_fetched_at,
                                    tier_symbol=sym, max_leverage=float(tier['max_leverage']),
                                    mark_price_source='bybit', mark_fetched_at=mark_timestamp_value,
                                    max_mark_age_seconds=30, max_tier_age_seconds=900,
                                    maintenance_margin_deduction=float(tier['maintenance_margin_deduction']),
                                    taker_fee_rate=float(paper_ledger.parameters.fee_rate),
                                ))
                                if risk_report.allowed:
                                    paper_signal = TradeSignal(
                                        symbol=sym, timeframe=tf, timestamp=datetime.now(UTC),
                                        direction=direction,
                                        confidence=float(decision.confidence),
                                        entry_price=entry, stop_loss=float(plan.stop_loss),
                                        take_profit=float(plan.take_profit_1),
                                        reasons=tuple(decision.evidence_for), valid=True,
                                    )
                                    executed = paper_engine.process_futures(
                                        paper_signal, current_price=mark_price_value,
                                        mark_price=mark_price_value, risk_report=risk_report,
                                    )
                                    attribution_error = None
                                    if executed.opened_position_id is not None:
                                        try:
                                            paper_ledger.record_attribution(executed.opened_position_id, {
                                                'execution_mode': 'PAPER_ONLY',
                                                'provider': routed.provider,
                                                'symbol': sym, 'timeframe': tf,
                                                'market_snapshot_id': scan.context.get('market_snapshot_id'),
                                                'source_candle_timestamp': scan.latest_timestamp.isoformat(),
                                                'mark_price': mark_price_value,
                                                'mark_fetched_at': mark_timestamp_value.isoformat(),
                                                'risk_tier': int(tier['tier']),
                                                'risk_tier_source': str(tier['source']),
                                                'maintenance_margin_rate': float(tier['maintenance_margin_rate']),
                                                'maintenance_margin_deduction': float(tier['maintenance_margin_deduction']),
                                                'risk_status': risk_report.status,
                                                'liquidation_price_estimate': risk_report.liquidation_price,
                                                'liquidation_distance_pct': risk_report.liquidation_distance_pct,
                                                'agent_audit_run_id': scan.audit.run_id if scan.audit else None,
                                                'input_sha256': scan.audit.input_sha256 if scan.audit else None,
                                                'output_sha256': scan.audit.output_sha256 if scan.audit else None,
                                                'decision_side': decision.side,
                                                'entry': entry, 'stop_loss': float(plan.stop_loss),
                                                'take_profit': float(plan.take_profit_1),
                                                'fixed_quote_notional': notional,
                                                'leverage': 1.0,
                                                'fee_rate': float(paper_ledger.parameters.fee_rate),
                                                'slippage_rate': float(paper_ledger.parameters.slippage_rate),
                                                'funding_in_pnl': False,
                                            })
                                        except Exception as attribution_exc:
                                            attribution_error = f'{type(attribution_exc).__name__}: {str(attribution_exc)[:160]}'
                                    paper_execution = {
                                        'status': 'PROCESSED', 'action': executed.action.value,
                                        'reason': executed.reason,
                                        'opened_position_id': executed.opened_position_id,
                                        'closed_trade_id': executed.closed_trade_id,
                                        'fill_price': executed.fill_price,
                                        'risk_status': risk_report.status,
                                        'liquidation_distance_pct': risk_report.liquidation_distance_pct,
                                        'attribution_error': attribution_error,
                                        'paper_only': True,
                                    }
                                else:
                                    paper_execution = {
                                        'status': 'BLOCKED', 'action': 'BLOCKED',
                                        'reason': '; '.join(risk_report.reasons),
                                        'risk_status': risk_report.status,
                                        'paper_only': True,
                                    }
                        positions = paper_ledger.open_positions()
                        paper_execution['open_position_count'] = len(positions)
                        paper_execution['open_symbols'] = [item.symbol for item in positions]
                except Exception as paper_exc:
                    paper_execution = {
                        'status': 'ERROR', 'action': 'BLOCKED',
                        'reason': f'{type(paper_exc).__name__}: {str(paper_exc)[:180]}',
                        'paper_only': True,
                    }
                result['trade_candidate'] = decision.side if ready else 'HOLD'
                result['paper_review_ready'] = bool(ready)
                result['paper_execution'] = paper_execution
                # Fleet preview consumes the exact Chief/Risk/Mark objects from
                # this request. It is intentionally read-only and cannot open
                # positions or authorize exchange orders.
                fleet_management = {
                    'status': 'NOT_CONFIGURED',
                    'registered_bot_count': 0,
                    'eligible_bot_count': 0,
                    'quote_asset': 'USDT',
                    'allocations': [],
                    'reason': 'No bot profiles are registered.',
                    'preview_only': True,
                    'dispatch_enabled': False,
                    'ledger_mutation': False,
                    'live_trading_enabled': False,
                }
                try:
                    from pathlib import Path as _FleetPath
                    from atlas.agents.bot_registry import BotRegistry
                    from atlas.agents.fleet_allocation import FleetAllocationBook
                    from atlas.agents.chief_fleet_bridge import PaperFleetBrainBridge
                    _fleet_root = _FleetPath(__file__).resolve().parent
                    _registry_path = _fleet_root / 'runtime' / 'bot_registry.json'
                    _allocation_path = _fleet_root / 'runtime' / 'bot_allocations.json'
                    _profiles = BotRegistry(_registry_path).all()
                    fleet_management['registered_bot_count'] = len(_profiles)
                    if not _profiles:
                        fleet_management['status'] = 'NOT_CONFIGURED'
                    elif not _allocation_path.is_file():
                        fleet_management['status'] = 'ALLOCATION_POLICY_MISSING'
                        fleet_management['reason'] = 'Bot profiles exist, but no per-bot capital/risk allocation policy is configured.'
                    elif chief_decision.status != 'PAPER_CANDIDATE':
                        fleet_management['status'] = 'CHIEF_BLOCKED'
                        fleet_management['reason'] = 'Chief did not produce an eligible PAPER_CANDIDATE.'
                    else:
                        _allocation_book = FleetAllocationBook.load(_allocation_path)
                        fleet_management['quote_asset'] = _allocation_book.quote_asset
                        _profile_ids = {profile.bot_id for profile in _profiles}
                        _policy_ids = {policy.bot_id for policy in _allocation_book.policies}
                        if _profile_ids != _policy_ids:
                            fleet_management['status'] = 'POLICY_PROFILE_MISMATCH'
                            fleet_management['reason'] = 'Every registered bot must have exactly one allocation policy.'
                        else:
                            _preview = PaperFleetBrainBridge(None).preview(
                                chief_decision,
                                chief_risk_report,
                                chief_mark_data,
                                allocation_book=_allocation_book,
                                profiles=_profiles,
                            )
                            fleet_management['status'] = 'PREVIEW_READY' if _preview.ready else 'PREVIEW_BLOCKED'
                            fleet_management['reason'] = _preview.reason
                            fleet_management['eligible_bot_count'] = len(_preview.allocations)
                            fleet_management['allocations'] = [
                                {
                                    'bot_id': item.bot_id,
                                    'quantity': item.quantity,
                                    'notional_quote': item.notional_quote,
                                    'risk_budget_quote': item.risk_budget_quote,
                                    'allocation_weight': item.allocation_weight,
                                }
                                for item in _preview.allocations
                            ]
                except Exception as _fleet_exc:
                    fleet_management['status'] = 'UNAVAILABLE'
                    fleet_management['reason'] = f'{type(_fleet_exc).__name__}: {str(_fleet_exc)[:160]}'
                    fleet_management['allocations'] = []
                result['fleet_management'] = fleet_management
                result['execution'] = {
                    'read_only': True, 'dry_run': True,
                    'live_trading_enabled': False, 'order_execution': False,
                    'paper_simulation': True,
                    'instruction': 'Paper ledger simulation only; no exchange order was submitted.',
                }
                self.send_json(200, result)
            except Exception as exc:
                self.send_json(503, {
                    'status': 'unavailable',
                    'symbol': sym,
                    'timeframe': tf,
                    'trade_candidate': 'HOLD',
                    'error': str(exc)[:240],
                    'read_only': True,
                    'dry_run': True,
                    'live_trading_enabled': False,
                })
            return
        if u.path=='/api/predict-mtf':
            sym=q.get('symbol',['BTCUSDT'])[0].upper()
            if not re.fullmatch(r'[A-Z0-9]{5,30}',sym): self.send_json(400,{'error':'invalid symbol'}); return
            try:
                def build_mtf():
                    from atlas.trading.mobile_predictor import predict_ohlcv, confirm_multi_timeframe
                    results={}; providers={}; errors={}
                    for tf in ('15m','1h','4h'):
                        try:
                            candles,source=fetch_futures_ohlcv(sym,tf,120)
                            results[tf]=predict_ohlcv(candles);providers[tf]=source
                        except Exception as exc: errors[tf]=str(exc)[:240]
                    gate=confirm_multi_timeframe(results)
                    return {'symbol':sym,'timeframes':results,'providers':providers,'errors':errors,'confirmation':gate,'read_only':True,'scoring':'heuristic, not calibrated probability'}
                result,hit=cached('predict-mtf:'+sym,build_mtf);result=dict(result);result['cached']=hit;self.send_json(200,result)
            except Exception as exc: self.send_json(503,{'status':'unavailable','symbol':sym,'error':str(exc),'read_only':True})
            return
        if u.path=='/api/predict-scanner':
            tf=q.get('timeframe',['15m'])[0]
            try:
                requested=max(1,min(12,int(q.get('limit',['8'])[0])))
            except (ValueError,TypeError):
                self.send_json(400,{'error':'limit must be an integer'}); return
            if tf not in {'5m','15m','1h','4h','1d'}:
                self.send_json(400,{'error':'invalid timeframe'}); return
            try:
                def scan_predictions():
                    from concurrent.futures import ThreadPoolExecutor, as_completed
                    from atlas.trading.mobile_predictor import predict_ohlcv
                    symbols,universe_source=fetch_available_futures_symbols()
                    # Rank candidate contracts by verified crypto catalogue and
                    # observed 24h turnover; fall back to deterministic ordering
                    # only if the bulk ticker source is blocked.
                    targets=[]; rank_method='verified crypto catalogue + 24h turnover'
                    try:
                        payload=bybit()._get_json('/v5/market/tickers',{'category':'linear'})
                        ticker_rows=payload.get('result',{}).get('list',[])
                        crypto_rows=filter_crypto_ticker_rows(ticker_rows,symbols)
                        ranked=sorted(crypto_rows,key=lambda row:float(row.get('turnover24h',0) or 0),reverse=True)
                        targets=[str(row.get('symbol','')).upper() for row in ranked if re.fullmatch(r'[A-Z0-9]{2,25}USDT',str(row.get('symbol','')).upper())][:requested]
                        if not targets: raise RuntimeError('No crypto-only ticker candidates')
                    except Exception:
                        targets=sorted(set(s for s in symbols if re.fullmatch(r'[A-Z0-9]{2,25}USDT',str(s))))[:requested]
                        rank_method='deterministic symbol order fallback; not liquidity-ranked'
                    def evaluate(sym):
                        candles,source=fetch_futures_ohlcv(sym,tf,120)
                        if len(candles)<60: raise ValueError('insufficient candles')
                        newest=candles[-1].timestamp
                        if hasattr(newest,'timestamp'): newest_ms=int(newest.timestamp()*1000)
                        else: newest_ms=None
                        result=predict_ohlcv(candles)
                        result.update({'provider':source,'exchange_candle_timestamp_ms':newest_ms})
                        return result
                    predictions=[]; errors={}
                    with ThreadPoolExecutor(max_workers=3) as pool:
                        futures={pool.submit(evaluate,sym):sym for sym in targets}
                        for future in as_completed(futures):
                            sym=futures[future]
                            try: predictions.append(future.result())
                            except Exception as exc: errors[sym]=str(exc)[:240]
                    signals=[x for x in predictions if x.get('direction') in ('LONG','SHORT')]
                    signals.sort(key=lambda x:(x.get('confidence_score',0),abs(x.get('score_long',0)-x.get('score_short',0))),reverse=True)
                    waits=[x for x in predictions if x.get('direction')=='WAIT']
                    return {'timeframe':tf,'requested':requested,'scanned':len(targets),'computed':len(predictions),'signals':signals,'wait':waits,'errors':errors,'universe_source':universe_source,'rank_method':rank_method,'scoring':'heuristic score, not calibrated probability','read_only':True,'timestamp':int(time.time())}
                result,hit=cached('predict-scanner:'+tf+':'+str(requested),scan_predictions)
                result=dict(result);result['cached']=hit
                # Journal only fresh scanner computations; store has exact-signal dedupe/cooldown.
                if not hit:
                    try:
                        from atlas.trading.signal_store import SignalStore
                        store=SignalStore()
                        saved=[]
                        for item in result.get('signals',[]):
                            item=dict(item); item['timeframe']=tf
                            # If exchange timestamp isn't available, record generation time.
                            if not item.get('exchange_candle_timestamp_ms'):
                                item['signal_ts']=int(result.get('timestamp',time.time())*1000)
                            sid=store.record(item)
                            if sid is not None: saved.append(sid)
                        result['journaled_ids']=saved
                    except Exception as journal_exc:
                        result['journal_error']=str(journal_exc)[:180]
                self.send_json(200,result)
            except Exception as exc:
                self.send_json(503,{'status':'unavailable','error':'Predictive scan unavailable','detail':str(exc),'read_only':True})
            return
        if u.path=='/api/journal-overview':
            try:
                import sqlite3
                from atlas.trading.signal_store import SignalStore
                from atlas.analysis.decision_history import verify_history, recent_history
                from atlas.market_data.fx_history import FXHistoryStore
                signal_store=SignalStore()
                signals=signal_store.history(100)
                stats=signal_store.stats()
                counts={'total':len(signals),'open':0,'resolved':0,'ambiguous':0}
                # Total is queried directly to avoid the 100-row history cap.
                with signal_store._connect() as db:
                    counts['total']=int(db.execute('SELECT COUNT(*) FROM signals').fetchone()[0])
                    counts['open']=int(db.execute("SELECT COUNT(*) FROM signals WHERE status='OPEN'").fetchone()[0])
                    counts['resolved']=int(db.execute("SELECT COUNT(*) FROM signals WHERE status='RESOLVED'").fetchone()[0])
                    counts['ambiguous']=int(db.execute("SELECT COUNT(*) FROM signals WHERE outcome='AMBIGUOUS'").fetchone()[0])
                decision_db='runtime/decision_history.sqlite3'
                integrity=verify_history(decision_db)
                decision_rows=recent_history(limit=5,database=decision_db)
                decision_count=int(integrity.get('checked',0))
                quality={'status':'UNKNOWN','reasons':[]}
                decision_file=Path(decision_db)
                if decision_file.exists():
                    dcon=sqlite3.connect('file:'+str(decision_file.resolve())+'?mode=ro',uri=True,timeout=2)
                    # The quality assessor consumes mapping rows; sqlite's default
                    # tuple rows caused the entire journal overview endpoint to 503.
                    dcon.row_factory=sqlite3.Row
                    try:
                        from atlas.analysis.journal_quality import assess_decision_quality
                        quality_rows=dcon.execute('SELECT symbol,timeframe,timestamp,price,recorded_at,context_json FROM adjudicator_history ORDER BY id ASC').fetchall()
                        quality_input=[]
                        for row in quality_rows:
                            item={key:row[key] for key in ('symbol','timeframe','timestamp','price','recorded_at')}
                            try:
                                snapshot_context=json.loads(row['context_json'])
                                item['provider']=snapshot_context.get('snapshot_provider') or 'UNKNOWN'
                            except (TypeError,ValueError,json.JSONDecodeError):
                                item['provider']='UNKNOWN'
                            quality_input.append(item)
                        quality=assess_decision_quality(quality_input)
                        symbol_row=dcon.execute('SELECT symbol FROM adjudicator_history ORDER BY id DESC LIMIT 1').fetchone()
                        qrow=dcon.execute('SELECT COUNT(*),COUNT(DISTINCT symbol),COUNT(DISTINCT timeframe),COUNT(DISTINCT price),MIN(price),MAX(price),MIN(timestamp),MAX(timestamp),MIN(recorded_at),MAX(recorded_at),COUNT(DISTINCT timestamp) FROM adjudicator_history').fetchone()
                        quality.update({'decision_symbol':symbol_row[0] if symbol_row else None,'latest_decision_price':qrow[5],'min_price':qrow[4],'max_price':qrow[5],'first_decision_timestamp':qrow[6],'last_decision_timestamp':qrow[7],'first_recorded_at':qrow[8],'last_recorded_at':qrow[9]})
                    finally:dcon.close()
                candle_count=0; latest=None; latest_close=None; latest_symbol=None; inventories=[]
                runtime=Path('runtime')
                for db_path in runtime.rglob('*.sqlite3'):
                    try:
                        con=sqlite3.connect('file:'+str(db_path.resolve())+'?mode=ro',uri=True,timeout=2)
                        tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        if 'candles' in tables:
                            conflict_filter=(" AND NOT EXISTS (SELECT 1 FROM candle_conflicts q WHERE q.symbol=c.symbol AND q.timeframe=c.timeframe AND q.timestamp=c.timestamp AND q.source=c.source)" if 'candle_conflicts' in tables else "")
                            count=int(con.execute('SELECT COUNT(*) FROM candles c WHERE 1=1'+conflict_filter).fetchone()[0])
                            candle_count+=count
                            max_ts=con.execute('SELECT MAX(c.timestamp) FROM candles c WHERE 1=1'+conflict_filter).fetchone()[0]
                            latest_row=con.execute('SELECT c.symbol,c.timeframe,c.close,c.timestamp FROM candles c WHERE 1=1'+conflict_filter+' ORDER BY c.timestamp DESC LIMIT 1').fetchone()
                            if max_ts and (latest is None or max_ts>latest): latest=max_ts
                            if latest_row and (latest_close is None or latest_row[3]>=latest):
                                latest_close=float(latest_row[2]);latest_symbol=latest_row[0]
                            inventories.append({'database':str(db_path.relative_to(runtime)),'candles':count,'latest':max_ts,'latest_symbol':latest_row[0] if latest_row else None,'latest_close':float(latest_row[2]) if latest_row else None})
                        con.close()
                    except Exception:
                        try: con.close()
                        except Exception: pass
                if quality.get('decision_symbol') and latest_symbol and quality.get('latest_decision_price') and latest_close:
                    normalize_symbol=lambda value: ''.join(ch for ch in str(value).upper() if ch.isalnum()).replace('SWAP','')
                    if normalize_symbol(quality['decision_symbol'])==normalize_symbol(latest_symbol):
                        gap=abs(float(quality['latest_decision_price'])/latest_close-1.0)*100.0
                        quality['dataset_latest_close']=latest_close;quality['dataset_symbol']=latest_symbol;quality['price_gap_pct']=round(gap,4)
                        if gap>5.0:
                            quality['status']='SUSPECT';quality['reasons'].append('decision price differs from the matching historical dataset latest close by more than 5%')
                fx_count=FXHistoryStore('runtime/fx_history.sqlite3').count()
                from atlas.operations.worker_health import read_worker_health
                worker_root=Path('runtime/state/ai_predictions')
                workers={
                    'outcome':read_worker_health(worker_root/'outcome-worker-state.json',stale_after_seconds=660),
                    'forecast_capture':read_worker_health(worker_root/'capture-worker-state.json',stale_after_seconds=1860),
                }
                self.send_json(200,{'read_only':True,'workers':workers,'signals':{'total':counts['total'],'open':counts['open'],'resolved':counts['resolved'],'ambiguous':counts['ambiguous'],'stats':stats,'recent':signals[:20]},'decisions':{'count':decision_count,'integrity':integrity,'quality':quality,'archive':decision_rows[:3]},'datasets':{'candles':candle_count,'latest':latest,'latest_close':latest_close,'latest_symbol':latest_symbol,'databases':inventories},'fx_observations':fx_count})
            except Exception as exc:
                self.send_json(503,{'status':'unavailable','error':'Journal overview unavailable','detail':str(exc)[:200],'read_only':True})
            return
        if u.path=='/api/ai-agent-scorecard':
            try:
                from dataclasses import asdict
                from atlas.ai.prediction_journal import PredictionJournal
                minimum_raw=q.get('minimum_samples',['100'])[0]
                try: minimum_samples=int(minimum_raw)
                except (ValueError,TypeError):
                    self.send_json(400,{'error':'minimum_samples must be an integer'}); return
                if not 20<=minimum_samples<=1000:
                    self.send_json(400,{'error':'minimum_samples must be in 20..1000'}); return
                minimum_clusters_raw=q.get('minimum_time_blocks',['30'])[0]
                try: minimum_clusters=int(minimum_clusters_raw)
                except (ValueError,TypeError):
                    self.send_json(400,{'error':'minimum_time_blocks must be an integer'}); return
                if not 20<=minimum_clusters<=1000:
                    self.send_json(400,{'error':'minimum_time_blocks must be in 20..1000'}); return
                symbol=q.get('symbol',[None])[0]
                timeframe=q.get('timeframe',[None])[0]
                horizon_raw=q.get('horizon_bars',[None])[0]
                horizon=None
                if horizon_raw is not None:
                    try: horizon=int(horizon_raw)
                    except (ValueError,TypeError):
                        self.send_json(400,{'error':'horizon_bars must be an integer'}); return
                    if not 1<=horizon<=10000:
                        self.send_json(400,{'error':'horizon_bars must be in 1..10000'}); return
                journal=PredictionJournal()
                pending=journal.pending(limit=5000,symbol=symbol,timeframe=timeframe)
                scorecard=journal.agent_scorecard(minimum_samples=minimum_samples,minimum_time_blocks=minimum_clusters,
                    symbol=symbol,timeframe=timeframe,horizon_bars=horizon)
                for report in scorecard.get('reports',[]):
                    sc=report.get('scorecard',{})
                    if 'scores' in sc:
                        sc['scores']=[asdict(item) if hasattr(item,'__dataclass_fields__') else item for item in sc['scores']]
                self.send_json(200,{'read_only':True,'execution_enabled':False,'pending_count':len(pending),
                    'pending_markets':sorted({(item['symbol'],item['timeframe']) for item in pending}),
                    'scorecard':scorecard,'filters':{'symbol':symbol,'timeframe':timeframe,'horizon_bars':horizon},
                    'minimum_samples':minimum_samples,'minimum_time_blocks':minimum_clusters,
                    'note':'Forecast diagnostics only; scores are not calibrated profitability and do not alter decision weights.'})
            except Exception as exc:
                self.send_json(503,{'status':'unavailable','error':'AI scorecard unavailable','detail':str(exc)[:180],'read_only':True})
            return
        if u.path=='/api/signal-history':
            try:
                from atlas.trading.signal_store import SignalStore
                limit=max(1,min(500,int(q.get('limit',['100'])[0])))
                self.send_json(200,{'signals':SignalStore().history(limit),'read_only':True})
            except Exception as exc: self.send_json(500,{'error':'Signal history unavailable','detail':str(exc)[:200]})
            return
        if u.path=='/api/signal-stats':
            try:
                from atlas.trading.signal_store import SignalStore
                self.send_json(200,SignalStore().stats())
            except Exception as exc: self.send_json(500,{'error':'Signal stats unavailable','detail':str(exc)[:200]})
            return
        if u.path=='/api/signal-evaluate':
            try:
                from atlas.trading.signal_store import SignalStore
                store=SignalStore(); rows=store.history(200); updated=[]; errors={}
                for row in rows:
                    if row.get('status')!='OPEN': continue
                    try:
                        candles,provider=fetch_futures_ohlcv(row['symbol'],row['timeframe'],120)
                        candle_rows=[]
                        for candle in candles:
                            stamp=candle.timestamp
                            if hasattr(stamp,'timestamp'): stamp=int(stamp.timestamp()*1000)
                            else: stamp=int(stamp)
                            candle_rows.append({'timestamp_ms':stamp,'high':float(candle.high),'low':float(candle.low),'close':float(candle.close)})
                        outcome=store.evaluate(row['id'],candle_rows,horizon=48)
                        if outcome.get('outcome'): updated.append({'id':row['id'],'outcome':outcome.get('outcome'),'result_r':outcome.get('result_r')})
                    except Exception as exc: errors[str(row['id'])]=str(exc)[:160]
                self.send_json(200,{'updated':updated,'errors':errors,'stats':store.stats(),'read_only':True,'note':'OHLC-only resolution; ambiguous same-bar stop/target is excluded.'})
            except Exception as exc: self.send_json(503,{'error':'Signal evaluation unavailable','detail':str(exc)[:180]})
            return
        if u.path=='/api/scanner':
            try:
                limit=max(5,min(50,int(q.get('limit',['30'])[0])))
                def scan():
                    rows=[]
                    source='Bitget crypto USDT Futures primary'
                    exchange_time=None
                    coverage='fallback_provider_universe'
                    errors={}
                    try:
                        from atlas.market_data.bitget import BitgetMarketDataProvider
                        bitget_provider=BitgetMarketDataProvider(timeout_seconds=5)
                        bitget_rows=bitget_provider.fetch_tickers()
                        catalogue, _catalogue_cached = cached('symbols', fetch_available_futures_symbols)
                        crypto_symbols=set(catalogue[0])
                        exchange_time=max((int(item.get('ts',0) or 0) for item in bitget_rows), default=None)
                        candidates=[{
                            'symbol':item.get('symbol'),
                            'lastPrice':item.get('lastPr'),
                            'price24hPcnt':item.get('change24h'),
                            'turnover24h':item.get('usdtVolume'),
                            'fundingRate':item.get('fundingRate'),
                            'openInterestValue':(
                                item.get('openInterestValue')
                                if item.get('openInterestValue') not in (None, '')
                                else (
                                    float(item.get('holdingAmount', 0) or 0)
                                    * float(item.get('lastPr', 0) or 0)
                                    if float(item.get('holdingAmount', 0) or 0) > 0
                                    and float(item.get('lastPr', 0) or 0) > 0
                                    else None
                                )
                            ),
                            'bid1Price':item.get('bidPr'),
                            'ask1Price':item.get('askPr'),
                            'highPrice24h':item.get('high24h'),
                            'lowPrice24h':item.get('low24h')
                        } for item in bitget_rows if item.get('symbol') in crypto_symbols]
                        source='Bitget crypto USDT Futures primary'
                        coverage='full_bulk_ticker_universe'
                    except Exception as bitget_error:
                        errors={'bitget':str(bitget_error)}
                        try:
                            provider=bybit()
                            payload=provider._get_json('/v5/market/tickers',{'category':'linear'})
                            candidates=payload.get('result',{}).get('list',[])
                            exchange_time=payload.get('time')
                            source='Bybit crypto Linear fallback'
                            coverage='fallback_provider_universe'
                        except Exception as bybit_error:
                            errors['bybit']=str(bybit_error)
                            provider=bybit()
                            watchlist=['BTCUSDT','ETHUSDT','SOLUSDT','XRPUSDT','BNBUSDT','DOGEUSDT','ADAUSDT','AVAXUSDT','LINKUSDT','TONUSDT','LTCUSDT','BCHUSDT','DOTUSDT','TRXUSDT','UNIUSDT','SUIUSDT','APTUSDT','NEARUSDT','ARBUSDT','OPUSDT']
                            candidates=[]
                            def one(symbol):
                                data=provider._get_json('/v5/market/tickers',{'category':'linear','symbol':symbol}).get('result',{}).get('list',[])
                                return data[0] if data else None
                            from concurrent.futures import ThreadPoolExecutor, as_completed
                            with ThreadPoolExecutor(max_workers=3) as pool:
                                futures=[pool.submit(one,x) for x in watchlist]
                                for future in as_completed(futures):
                                    try:
                                        item=future.result()
                                        if item: candidates.append(item)
                                    except Exception: pass
                            source='Bybit Linear bounded watchlist fallback'
                            coverage='bounded_watchlist_partial'
                    for item in candidates:
                        sym=str(item.get('symbol','')).upper()
                        if not re.fullmatch(r'[A-Z0-9]{1,25}USDT',sym) or item.get('lastPrice') in (None,''):
                            continue
                        try:
                            rows.append({
                                'symbol':sym,
                                'last_price':float(item['lastPrice']),
                                'change_24h_pct':float(item.get('price24hPcnt',0))*100,
                                'turnover_24h':float(item.get('turnover24h',0)),
                                'funding_rate':float(item.get('fundingRate',0)),
                                'open_interest_value_usd':(
                                    float(item['openInterestValue'])
                                    if item.get('openInterestValue') not in (None, '') else None
                                ),
                                'spread_bps':(
                                    (float(item['ask1Price']) - float(item['bid1Price']))
                                    / ((float(item['ask1Price']) + float(item['bid1Price'])) / 2)
                                    * 10000
                                    if float(item.get('bid1Price', 0) or 0) > 0
                                    and float(item.get('ask1Price', 0) or 0) >= float(item.get('bid1Price', 0) or 0)
                                    else None
                                ),
                                'range_24h_pct':(
                                    (float(item.get('highPrice24h',0))-float(item.get('lowPrice24h',0)))
                                    / float(item.get('lastPrice',0))*100
                                    if float(item.get('lastPrice',0) or 0)>0
                                    and float(item.get('highPrice24h',0) or 0)>0
                                    and float(item.get('lowPrice24h',0) or 0)>0 else 0.0
                                )
                            })
                        except (ValueError,TypeError,OverflowError):
                            continue
                    # A bulk linear ticker feed can contain tokenized stocks/ETFs/
                    # commodities. Intersect every source against a verified crypto-only
                    # instrument catalogue; fail closed if no catalogue can be verified.
                    try:
                        # Share the exact same cached provider/catalogue with the
                        # dropdown so intermittent exchange failures cannot split them.
                        catalogue, _catalogue_cached = cached('symbols', fetch_available_futures_symbols)
                        active_symbols, active_provider = catalogue
                        rows = filter_crypto_ticker_rows(rows, active_symbols)
                        coverage = 'crypto_catalogue_verified_' + (
                            'bitget' if active_provider.startswith('Bitget crypto USDT Futures')
                            else 'bybit' if active_provider.startswith('Bybit Linear')
                            else 'fallback'
                        )
                    except Exception:
                        rows = []
                        coverage = 'crypto_catalogue_unverified_no_rows'
                    scored=score_market_universe(rows)
                    scored.sort(key=lambda item:(item['scan_eligible'], item['value_score'], item['turnover_24h']),reverse=True)
                    if coverage == 'full_bulk_ticker_universe' and len(scored) <= 100:
                        coverage='unexpectedly_small_bulk_response'
                    return {
                        'rows':scored,
                        'provider':source,
                        'coverage':coverage,
                        'exchange_timestamp_ms':exchange_time,
                        'universe_count':len(scored)
                    }
                result,hit=cached('scanner:'+str(limit),scan)
                rows=result['rows']
                valuable=sorted(rows,key=lambda z:(z['scan_eligible'],z['value_score'],z['turnover_24h']),reverse=True)[:limit]
                risky=sorted(rows,key=lambda z:(z['risk_score'],z['turnover_24h']),reverse=True)[:limit]
                eligible=[row for row in rows if row['scan_eligible']][:limit]
                self.send_json(200,{
                    'provider':result['provider'],
                    'count':len(rows),
                    'universe_count':result['universe_count'],
                    'rows':rows[:limit],
                    'valuable':valuable,
                    'eligible':eligible,
                    'eligible_count':sum(1 for row in rows if row['scan_eligible']),
                    'risky':risky,
                    'coverage':result['coverage'],
                    'scoring':'liquidity + open-interest value + spread + stability; heuristic, not predictive',
                    'eligibility':'research filter only; missing OI/spread fails closed; no trade authorization',
                    'cached':hit,
                    'exchange_timestamp_ms':result['exchange_timestamp_ms'],
                    'exchange_freshness':classify_exchange_freshness(result['exchange_timestamp_ms']),
                    'timestamp':int(time.time())
                })
            except Exception as exc:
                self.send_json(502,{'error':'Scanner unavailable','detail':str(exc)})
            return
        self.send_json(404,{'error':'not found'})
    def log_message(self,*args): pass

if __name__=='__main__':
    if HOST != '127.0.0.1':
        if len(os.environ.get('ATLAS_LAN_USERNAME', '')) < 3 or len(os.environ.get('ATLAS_LAN_PASSWORD', '')) < 20:
            raise SystemExit('Refusing LAN bind: set ATLAS_LAN_USERNAME and ATLAS_LAN_PASSWORD (minimum 20 characters).')
    from atlas.market_data.fx_collector import start_collector
    start_collector(interval_seconds=60)
    threading.Thread(target=paper_position_monitor_worker, kwargs={'interval_seconds': 15}, daemon=True, name='atlas-paper-position-monitor').start()
    print(f'Atlas mobile dashboard listening on {HOST}:{PORT}; LAN Basic Auth: {HOST != "127.0.0.1"} (FX collector: 60s)',flush=True)
    ThreadingHTTPServer((HOST,PORT),Handler).serve_forever()


# Note: MTF confirmation is exposed at /api/predict-mtf and remains fail-closed.
