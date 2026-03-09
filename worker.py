from js import fetch, Headers
from pyodide.ffi import to_js
from workers import Response, WorkerEntrypoint
import json


SCREEN_URL       = "https://www.screener.in/screens/3535927/opus-tele/"
QUERY = """Is not SME AND
Return over 1month > 0 AND
Return over 1week > 0 AND
Return over 1day > 0 AND
Return over 3months > 0 AND
Current price > DMA 50 AND
Current price > DMA 200 AND
DMA 50 > DMA 200 AND
DMA 50 > DMA 50 previous day AND
DMA 200 > DMA 200 previous day AND
RSI > 52 AND
RSI < 68 AND
MACD > MACD Signal AND
MACD > 0 AND
MACD > MACD Previous Day AND
MACD Signal > MACD Signal Previous Day AND
Volume > Volume 1month average AND
Current price > High price * 0.85 AND
Profit after tax > 0 AND
Return on capital employed > 15 AND
Return on equity > 12 AND
Debt to equity < 1 AND
Piotroski score > 5 AND
Sales growth 3Years > 8 AND
Profit growth 3Years > 5 AND
Cash from operations last year > 0 AND
Free cash flow last year > 0 AND
Pledged percentage < 10 AND
Promoter holding > 30 AND
Quick ratio > 0.8 AND
Price to Earning < 80 AND
YOY Quarterly sales growth > 10 AND
YOY Quarterly profit growth > 10"""

DEFAULT_SETTINGS = {
    "enabled": True,
    "interval_minutes": 1,
    "start_time": "09:15",
    "end_time": "15:30",
    "start_date": "",
    "end_date": "",
    "last_run": "",
    "total_runs": 0,
}


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        """Handle HTTP requests — serve dashboard and API."""
        url = str(request.url)
        method = str(request.method)

        # API: Get settings
        if "/api/settings" in url and method == "GET":
            settings = await self._get_settings()
            return Response(
                json.dumps(settings),
                headers={"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"}
            )

        # API: Update settings
        if "/api/settings" in url and method == "POST":
            body = await request.text()
            new_settings = json.loads(str(body))
            current = await self._get_settings()
            current.update(new_settings)
            await self.env.KV.put("settings", json.dumps(current))
            return Response(
                json.dumps({"ok": True, "settings": current}),
                headers={"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"}
            )

        # API: Manual trigger
        if "/api/trigger" in url and method == "POST":
            await self._run_screener()
            return Response(
                json.dumps({"ok": True, "message": "Triggered manually"}),
                headers={"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"}
            )

        # CORS preflight
        if method == "OPTIONS":
            return Response("", headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
            })

        # Serve dashboard HTML
        return Response(DASHBOARD_HTML, headers={"Content-Type": "text/html"})

    async def scheduled(self, event, env, ctx):
        """Cron trigger — checks settings before running."""
        settings = await self._get_settings()

        # Check if enabled
        if not settings.get("enabled", True):
            return

        # Check interval (skip if not enough time has passed)
        from datetime import datetime, timezone, timedelta
        IST = timezone(timedelta(hours=5, minutes=30))
        now = datetime.now(IST)
        interval = settings.get("interval_minutes", 1)

        last_run_str = settings.get("last_run", "")
        if last_run_str and interval > 1:
            try:
                last_run = datetime.fromisoformat(last_run_str)
                elapsed = (now - last_run).total_seconds() / 60
                if elapsed < interval:
                    return
            except:
                pass

        # Check time window (IST)
        start_time_str = settings.get("start_time", "09:15")
        end_time_str = settings.get("end_time", "15:30")
        try:
            sh, sm = map(int, start_time_str.split(":"))
            eh, em = map(int, end_time_str.split(":"))
            now_minutes = now.hour * 60 + now.minute
            start_minutes = sh * 60 + sm
            end_minutes = eh * 60 + em
            if now_minutes < start_minutes or now_minutes > end_minutes:
                return
        except:
            pass

        # Check date window
        start_date_str = settings.get("start_date", "")
        end_date_str = settings.get("end_date", "")
        today_str = now.strftime("%Y-%m-%d")
        if start_date_str and today_str < start_date_str:
            return
        if end_date_str and today_str > end_date_str:
            return

        # All checks passed — run
        await self._run_screener()

        # Update last_run and total_runs
        settings["last_run"] = now.isoformat()
        settings["total_runs"] = settings.get("total_runs", 0) + 1
        await self.env.KV.put("settings", json.dumps(settings))

    async def _get_settings(self):
        raw = await self.env.KV.get("settings")
        if raw:
            saved = json.loads(raw)
            merged = dict(DEFAULT_SETTINGS)
            merged.update(saved)
            return merged
        return dict(DEFAULT_SETTINGS)

    async def _run_screener(self):
        """Core screener logic."""
        try:
            get_headers = Headers.new(to_js({
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Accept": "text/html,application/xhtml+xml",
            }))
            get_resp = await fetch(SCREEN_URL, method="GET", headers=get_headers)
            html = await get_resp.text()
            csrf_token = extract_csrf(html)

            set_cookie = get_resp.headers.get("set-cookie") or ""
            csrf_cookie = ""
            for part in set_cookie.split(";"):
                part = part.strip()
                if part.startswith("csrftoken="):
                    csrf_cookie = part
                    break

            body = f"csrfmiddlewaretoken={csrf_token}&query={url_encode(QUERY)}&order="
            post_headers = Headers.new(to_js({
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": SCREEN_URL,
                "Origin": "https://www.screener.in",
                "X-Requested-With": "XMLHttpRequest",
                "Cookie": csrf_cookie,
            }))
            post_resp = await fetch(SCREEN_URL, method="POST",
                                    body=body, headers=post_headers)
            result_html = await post_resp.text()

            headers_row, rows = parse_table(result_html)

            prev_json = await self.env.KV.get("prev_names")
            prev_names = json.loads(prev_json) if prev_json else []
            curr_names = [dict(zip(headers_row, r)).get("Name", "") for r in rows]

            msg = format_message(headers_row, rows, curr_names, prev_names)
            await send_telegram(self.env.TELEGRAM_TOKEN, self.env.TELEGRAM_CHAT_ID, msg)

            await self.env.KV.put("prev_names", json.dumps(curr_names))

        except Exception as e:
            await send_telegram(self.env.TELEGRAM_TOKEN, self.env.TELEGRAM_CHAT_ID,
                                f"❌ <b>Error:</b> {str(e)}")


# ─── Helper functions ───

def extract_csrf(html: str) -> str:
    for line in html.split("\n"):
        if "csrfmiddlewaretoken" in line:
            try: return line.split('value="')[1].split('"')[0]
            except: pass
    return ""

def url_encode(text: str) -> str:
    result = ""
    safe = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~ "
    for ch in text:
        if ch in safe:
            result += "+" if ch == " " else ch
        else:
            result += "".join(f"%{b:02X}" for b in ch.encode())
    return result

def parse_table(html: str):
    """Manual string-based parser."""
    headers, rows = [], []
    th_parts = html.split("<th")
    for part in th_parts[1:]:
        cell = extract_between(part, ">", "</th>")
        while "<" in cell and ">" in cell:
            cell = cell[:cell.find("<")] + cell[cell.find(">")+1:]
        clean = " ".join(cell.split())
        if clean:
            headers.append(clean)

    tbody = extract_between(html, "<tbody>", "</tbody>")
    for tr in tbody.split("<tr")[1:]:
        cells = []
        for td in tr.split("<td")[1:]:
            inner = extract_between(td, ">", "</td>")
            if "<a" in inner:
                inner = extract_between(inner, ">", "</a>")
            while "<" in inner and ">" in inner:
                inner = inner[:inner.find("<")] + inner[inner.find(">")+1:]
            cells.append(" ".join(inner.split()))
        if cells:
            rows.append(cells)
    return headers, rows

def extract_between(s: str, start: str, end: str) -> str:
    i = s.find(start)
    if i == -1: return ""
    i += len(start)
    j = s.find(end, i)
    if j == -1: return ""
    return s[i:j]

def sign(val):
    try: return "🟢" if float(val) >= 0 else "🔴"
    except: return "⚪"

def format_message(headers, rows, curr_names, prev_names):
    from datetime import datetime, timezone, timedelta
    IST = timezone(timedelta(hours=5, minutes=30))
    now = datetime.now(IST).strftime("%d %b %Y, %I:%M:%S %p IST")
    entered = [n for n in curr_names if n not in prev_names]
    exited  = [n for n in prev_names if n not in curr_names]
    lines = ["📊 <b>opus-tele Screen</b>", f"🕐 {now}", "━━━━━━━━━━━━━━━━"]
    if entered: lines.append(f"🆕 <b>NEW:</b> {', '.join(entered)}")
    if exited:  lines.append(f"🚪 <b>EXITED:</b> {', '.join(exited)}")
    if entered or exited: lines.append("━━━━━━━━━━━━━━━━")
    if not rows:
        lines.append("⚠️ <b>No stocks passed all 33 filters</b>")
        return "\n".join(lines)
    lines.append(f"✅ <b>{len(rows)} stock(s) passed</b>\n")
    for row in rows:
        d      = dict(zip(headers, row))
        name   = d.get("Name", "?")
        cmp    = d.get("CMP Rs.", "?")
        pe     = d.get("P/E", "?")
        roce   = d.get("ROCE %", "?")
        ret1w  = d.get("1wk return %", "?")
        ret1m  = d.get("1mth return %", "?")
        mktcap = d.get("Mar Cap Rs.Cr.", "?")
        np_qtr = d.get("NP Qtr Rs.Cr.", "?")
        qpv    = d.get("Qtr Profit Var %", "?")
        t      = name.replace(" ","").replace(".","").replace("Inds","").upper()
        tag    = "🆕 " if name in entered else ""
        lines.append(
            f"{tag}🏢 <b>{name}</b>\n"
            f"   💰 CMP: <b>₹{cmp}</b>  |  P/E: {pe}\n"
            f"   📈 ROCE: {roce}%  |  Mkt Cap: ₹{mktcap} Cr\n"
            f"   {sign(ret1w)} 1W: {ret1w}%  |  {sign(ret1m)} 1M: {ret1m}%\n"
            f"   💹 NP Qtr: ₹{np_qtr} Cr  |  Profit Var: {sign(qpv)}{qpv}%\n"
            f"   🔗 <a href='https://www.screener.in/company/{t}/'>View on Screener</a>"
        )
        lines.append("─────────────────")
    return "\n".join(lines)

async def send_telegram(token: str, chat_id: str, text: str):
    url  = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": text,
                       "parse_mode": "HTML", "disable_web_page_preview": True})
    hdrs = Headers.new(to_js({"Content-Type": "application/json"}))
    await fetch(url, method="POST", body=body, headers=hdrs)


# ─── Dashboard HTML ───

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>opus-tele Monitor</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap" rel="stylesheet">
<style>
*{margin:0;padding:0;box-sizing:border-box}
:root{
  --bg:#0a0a0f;--surface:#12121a;--surface2:#1a1a26;--surface3:#22222f;
  --border:#2a2a3a;--text:#e4e4ed;--text2:#9494a8;--text3:#6a6a80;
  --accent:#6c5ce7;--accent2:#a29bfe;--accent-glow:rgba(108,92,231,0.15);
  --green:#00d68f;--green-glow:rgba(0,214,143,0.12);
  --red:#ff6b6b;--red-glow:rgba(255,107,107,0.12);
  --orange:#ffa726;
  --radius:12px;--radius-lg:16px;
}
body{font-family:'Inter',sans-serif;background:var(--bg);color:var(--text);min-height:100vh;padding:0}
.container{max-width:720px;margin:0 auto;padding:24px 16px}

/* Header */
.header{text-align:center;margin-bottom:32px;padding:32px 0 24px}
.header h1{font-size:22px;font-weight:700;letter-spacing:-0.5px;margin-bottom:4px}
.header h1 span{color:var(--accent2)}
.header p{color:var(--text3);font-size:13px;font-weight:400}

/* Status bar */
.status-bar{display:flex;align-items:center;gap:10px;padding:14px 18px;
  background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);margin-bottom:20px}
.status-dot{width:10px;height:10px;border-radius:50%;flex-shrink:0;
  animation:pulse 2s ease-in-out infinite}
.status-dot.on{background:var(--green);box-shadow:0 0 8px var(--green)}
.status-dot.off{background:var(--red);box-shadow:0 0 8px var(--red);animation:none}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.4}}
.status-text{font-size:13px;color:var(--text2);flex:1}
.status-text b{color:var(--text);font-weight:600}
.status-runs{font-size:12px;color:var(--text3);text-align:right}

/* Cards */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-lg);
  padding:22px;margin-bottom:16px;transition:border-color 0.2s}
.card:hover{border-color:var(--surface3)}
.card-title{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:1.2px;
  color:var(--text3);margin-bottom:16px}

/* Toggle */
.toggle-row{display:flex;align-items:center;justify-content:space-between;gap:16px}
.toggle-label{font-size:15px;font-weight:500}
.toggle-sub{font-size:12px;color:var(--text3);margin-top:2px}
.toggle{position:relative;width:52px;height:28px;flex-shrink:0}
.toggle input{opacity:0;width:0;height:0}
.toggle .slider{position:absolute;inset:0;background:var(--surface3);border-radius:14px;
  cursor:pointer;transition:all 0.3s cubic-bezier(0.4,0,0.2,1)}
.toggle .slider:before{content:'';position:absolute;width:22px;height:22px;left:3px;bottom:3px;
  background:#fff;border-radius:50%;transition:all 0.3s cubic-bezier(0.4,0,0.2,1)}
.toggle input:checked+.slider{background:var(--green)}
.toggle input:checked+.slider:before{transform:translateX(24px)}

/* Select / Inputs */
.field-group{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px}
.field{display:flex;flex-direction:column;gap:4px}
.field label{font-size:11px;font-weight:500;color:var(--text3);text-transform:uppercase;letter-spacing:0.8px}
.field select,.field input{background:var(--surface2);border:1px solid var(--border);border-radius:8px;
  padding:10px 12px;color:var(--text);font-family:inherit;font-size:14px;outline:none;
  transition:border-color 0.2s,box-shadow 0.2s;width:100%}
.field select:focus,.field input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-glow)}
.field select{cursor:pointer;appearance:none;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='%236a6a80'%3E%3Cpath d='M6 8L1 3h10z'/%3E%3C/svg%3E");
  background-repeat:no-repeat;background-position:right 12px center}

/* Buttons */
.btn-row{display:flex;gap:10px;margin-top:20px}
.btn{flex:1;padding:12px;border:none;border-radius:var(--radius);font-family:inherit;
  font-size:14px;font-weight:600;cursor:pointer;transition:all 0.2s;
  display:flex;align-items:center;justify-content:center;gap:6px}
.btn-primary{background:var(--accent);color:#fff}
.btn-primary:hover{background:#5b4bd5;box-shadow:0 4px 16px var(--accent-glow)}
.btn-primary:active{transform:scale(0.97)}
.btn-secondary{background:var(--surface2);color:var(--text);border:1px solid var(--border)}
.btn-secondary:hover{background:var(--surface3);border-color:var(--text3)}
.btn:disabled{opacity:0.5;cursor:not-allowed;transform:none!important}

/* Toast */
.toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%) translateY(80px);
  padding:12px 24px;border-radius:var(--radius);font-size:13px;font-weight:500;
  background:var(--surface2);border:1px solid var(--border);color:var(--text);
  box-shadow:0 8px 32px rgba(0,0,0,0.4);transition:transform 0.4s cubic-bezier(0.4,0,0.2,1);
  z-index:100;white-space:nowrap}
.toast.show{transform:translateX(-50%) translateY(0)}
.toast.success{border-color:var(--green);background:linear-gradient(135deg,var(--surface2),rgba(0,214,143,0.08))}
.toast.error{border-color:var(--red);background:linear-gradient(135deg,var(--surface2),rgba(255,107,107,0.08))}

/* Spinner */
.spinner{width:16px;height:16px;border:2px solid transparent;border-top:2px solid currentColor;
  border-radius:50%;animation:spin 0.6s linear infinite;display:none}
@keyframes spin{to{transform:rotate(360deg)}}

/* Footer */
.footer{text-align:center;padding:20px 0;font-size:11px;color:var(--text3)}
.footer a{color:var(--accent2);text-decoration:none}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>📊 <span>opus-tele</span> Monitor</h1>
    <p>Cloudflare Worker • Screener.in → Telegram</p>
  </div>

  <!-- Status Bar -->
  <div class="status-bar">
    <div class="status-dot" id="statusDot"></div>
    <div class="status-text" id="statusText">Loading...</div>
    <div class="status-runs" id="statusRuns"></div>
  </div>

  <!-- Power Toggle -->
  <div class="card">
    <div class="card-title">Power</div>
    <div class="toggle-row">
      <div>
        <div class="toggle-label" id="powerLabel">Cron Enabled</div>
        <div class="toggle-sub" id="powerSub">Worker fires every cron tick</div>
      </div>
      <label class="toggle">
        <input type="checkbox" id="enabledToggle" onchange="saveSettings()">
        <span class="slider"></span>
      </label>
    </div>
  </div>

  <!-- Schedule -->
  <div class="card">
    <div class="card-title">Schedule (IST)</div>
    <div class="field-group">
      <div class="field">
        <label>Interval</label>
        <select id="intervalSelect" onchange="saveSettings()">
          <option value="1">Every 1 min</option>
          <option value="2">Every 2 min</option>
          <option value="3">Every 3 min</option>
          <option value="5">Every 5 min</option>
          <option value="10">Every 10 min</option>
          <option value="15">Every 15 min</option>
          <option value="30">Every 30 min</option>
          <option value="60">Every 1 hour</option>
        </select>
      </div>
      <div class="field">
        <label>Last Run</label>
        <input type="text" id="lastRunDisplay" readonly style="color:var(--text3);cursor:default">
      </div>
    </div>
  </div>

  <!-- Time Window -->
  <div class="card">
    <div class="card-title">Active Window (IST)</div>
    <div class="field-group">
      <div class="field">
        <label>Start Time</label>
        <input type="time" id="startTime" onchange="saveSettings()">
      </div>
      <div class="field">
        <label>End Time</label>
        <input type="time" id="endTime" onchange="saveSettings()">
      </div>
    </div>
    <div class="field-group" style="margin-top:12px">
      <div class="field">
        <label>Start Date (optional)</label>
        <input type="date" id="startDate" onchange="saveSettings()">
      </div>
      <div class="field">
        <label>End Date (optional)</label>
        <input type="date" id="endDate" onchange="saveSettings()">
      </div>
    </div>
  </div>

  <!-- Actions -->
  <div class="btn-row">
    <button class="btn btn-primary" id="triggerBtn" onclick="triggerNow()">
      <span>⚡</span> Run Now
      <div class="spinner" id="triggerSpinner"></div>
    </button>
    <button class="btn btn-secondary" onclick="loadSettings()">
      <span>🔄</span> Refresh
    </button>
  </div>

  <div class="footer">
    <a href="https://www.screener.in/screens/3535927/opus-tele/" target="_blank">View on Screener.in ↗</a>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const API = window.location.origin;
let saving = false;

async function loadSettings() {
  try {
    const r = await fetch(API + '/api/settings');
    const s = await r.json();
    document.getElementById('enabledToggle').checked = s.enabled;
    document.getElementById('intervalSelect').value = String(s.interval_minutes || 1);
    document.getElementById('startTime').value = s.start_time || '09:15';
    document.getElementById('endTime').value = s.end_time || '15:30';
    document.getElementById('startDate').value = s.start_date || '';
    document.getElementById('endDate').value = s.end_date || '';
    updateStatus(s);
  } catch(e) {
    showToast('Failed to load settings', 'error');
  }
}

function updateStatus(s) {
  const dot = document.getElementById('statusDot');
  const text = document.getElementById('statusText');
  const runs = document.getElementById('statusRuns');
  const label = document.getElementById('powerLabel');
  const sub = document.getElementById('powerSub');

  if (s.enabled) {
    dot.className = 'status-dot on';
    text.innerHTML = '<b>Active</b> · ' + s.start_time + ' – ' + s.end_time +
      ' IST · every ' + s.interval_minutes + ' min';
    label.textContent = 'Cron Enabled';
    sub.textContent = 'Worker fires every cron tick within the window';
  } else {
    dot.className = 'status-dot off';
    text.innerHTML = '<b>Paused</b> · Cron triggers are being skipped';
    label.textContent = 'Cron Disabled';
    sub.textContent = 'Worker will skip all scheduled runs';
  }

  runs.innerHTML = s.total_runs ? '🔢 ' + s.total_runs + ' runs' : '';

  const lr = document.getElementById('lastRunDisplay');
  if (s.last_run) {
    try {
      const d = new Date(s.last_run);
      lr.value = d.toLocaleString('en-IN', {timeZone:'Asia/Kolkata',
        hour:'2-digit',minute:'2-digit',second:'2-digit',
        day:'2-digit',month:'short',year:'numeric',hour12:true});
    } catch(e) { lr.value = s.last_run; }
  } else {
    lr.value = 'Never';
  }
}

let saveTimer = null;
async function saveSettings() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    try {
      const payload = {
        enabled: document.getElementById('enabledToggle').checked,
        interval_minutes: parseInt(document.getElementById('intervalSelect').value),
        start_time: document.getElementById('startTime').value,
        end_time: document.getElementById('endTime').value,
        start_date: document.getElementById('startDate').value,
        end_date: document.getElementById('endDate').value,
      };
      const r = await fetch(API + '/api/settings', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify(payload)
      });
      const data = await r.json();
      if (data.ok) {
        updateStatus(data.settings);
        showToast('Settings saved ✓', 'success');
      }
    } catch(e) {
      showToast('Failed to save', 'error');
    }
  }, 300);
}

async function triggerNow() {
  const btn = document.getElementById('triggerBtn');
  const spinner = document.getElementById('triggerSpinner');
  btn.disabled = true;
  spinner.style.display = 'inline-block';
  try {
    const r = await fetch(API + '/api/trigger', {method:'POST'});
    const data = await r.json();
    showToast('⚡ Triggered! Check Telegram', 'success');
    setTimeout(loadSettings, 2000);
  } catch(e) {
    showToast('Trigger failed', 'error');
  } finally {
    btn.disabled = false;
    spinner.style.display = 'none';
  }
}

function showToast(msg, type) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'toast ' + type + ' show';
  setTimeout(() => t.className = 'toast', 2500);
}

loadSettings();
</script>
</body>
</html>"""
