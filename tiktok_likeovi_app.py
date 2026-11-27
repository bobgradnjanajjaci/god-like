import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta
from flask import Flask, jsonify, render_template_string, request

app = Flask(__name__)

# ==========================================
# KONFIGURACIJA PANELA
# ==========================================
PANEL_URL = os.environ.get("PANEL_URL", "https://godofpanel.com/api/v2")
API_KEY = os.environ.get("GODOFPANEL_API_KEY", "ff9e106148468ef7b5639e9b46e2d2f4")
SERVICE_ID = int(os.environ.get("SERVICE_ID", "8771"))
MIN_LIKES = 50

PROFILES = {
    "momentum": [
        (0.55, 0),
        (0.15, 30),
        (0.10, 45),
        (0.10, 45),
        (0.10, 60),
    ],
    "70_5": [
        (0.70, 0),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
        (0.05, 45),
    ],
}

JOBS = {}
JOBS_LOCK = threading.Lock()


def api_request(payload: dict, retries: int = 3) -> dict:
    data = urllib.parse.urlencode({"key": API_KEY, **payload}).encode("utf-8")
    req = urllib.request.Request(
        PANEL_URL,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "Mozilla/5.0 (DripLikesWeb/1.0)",
        },
        method="POST",
    )
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 * attempt)
    raise RuntimeError(f"API greška nakon {retries} pokušaja: {last_err}")


def get_balance() -> str:
    try:
        res = api_request({"action": "balance"}, retries=1)
        if "balance" in res:
            return f"{res['balance']} {res.get('currency', 'USD')}"
        return f"N/A ({res})"
    except Exception as e:
        return f"Greška ({e})"


def send_comment_likes(link: str, username: str, quantity: int) -> dict:
    return api_request({
        "action": "add",
        "service": SERVICE_ID,
        "link": link,
        "username": username,
        "quantity": quantity,
    })


def build_schedule(total_likes: int, profile_name: str = "momentum", min_qty: int = MIN_LIKES) -> list[tuple[int, int]]:
    if total_likes < min_qty:
        raise ValueError(f"Minimum je {min_qty} lajkova.")
    if total_likes < min_qty * 2:
        return [(total_likes, 0)]

    template = PROFILES.get(profile_name, PROFILES["momentum"])
    waves = []
    remaining = total_likes

    for idx, (pct, delay_min) in enumerate(template):
        if idx == 0:
            qty = max(min_qty, round(total_likes * pct))
            if total_likes - qty < min_qty and total_likes >= min_qty * 2:
                qty = total_likes - min_qty
        else:
            qty = round(total_likes * pct)
        waves.append([qty, delay_min])
        remaining -= qty

    if remaining != 0:
        waves[0][0] += remaining

    merged = [waves[0]]
    buffer_qty = 0
    buffer_delay = 0
    for qty, delay_min in waves[1:]:
        buffer_qty += qty
        buffer_delay += delay_min
        if buffer_qty >= min_qty:
            merged.append([buffer_qty, buffer_delay])
            buffer_qty = 0
            buffer_delay = 0

    if buffer_qty > 0:
        merged[-1][0] += buffer_qty

    return [(q, d) for q, d in merged]


def run_job_worker(job_id: str) -> None:
    with JOBS_LOCK:
        job = JOBS[job_id]
        waves = job["waves"]
        link = job["link"]
        username = job["username"]

    for idx, wave in enumerate(waves):
        with JOBS_LOCK:
            if job["cancelled"]:
                wave["status"] = "Otkazano"
                continue

        delay_min = wave["delay_min"]
        if delay_min > 0:
            total_wait_sec = delay_min * 60
            waited = 0
            while waited < total_wait_sec:
                with JOBS_LOCK:
                    if job["cancelled"]:
                        break
                step = min(2, total_wait_sec - waited)
                time.sleep(step)
                waited += step

            with JOBS_LOCK:
                if job["cancelled"]:
                    wave["status"] = "Otkazano"
                    continue

        with JOBS_LOCK:
            wave["status"] = "Šaljem..."

        try:
            resp = send_comment_likes(link, username, wave["quantity"])
            with JOBS_LOCK:
                if "order" in resp:
                    wave["status"] = "Poslano"
                    wave["order_id"] = str(resp["order"])
                    job["sent_likes"] += wave["quantity"]
                else:
                    wave["status"] = f"Greška: {resp}"
        except Exception as e:
            with JOBS_LOCK:
                wave["status"] = f"Greška: {e}"

    with JOBS_LOCK:
        job["status"] = "Otkazano" if job["cancelled"] else "Završeno"


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="bs">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Comment Likes</title>
  <style>
    :root {
      --bg: #0b0f17; --card: #131a26; --border: #243044;
      --text: #e6edf7; --muted: #93a4bd; --accent: #3b82f6;
      --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
    }
    * { box-sizing: border-box; font-family: Inter, system-ui, -apple-system, sans-serif; }
    body { margin: 0; background: var(--bg); color: var(--text); padding: 18px; }
    .wrap { max-width: 680px; margin: 0 auto; }
    .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }
    h1 { font-size: 18px; margin: 0; }
    .bal { font-size: 13px; color: var(--muted); }
    .bal strong { color: var(--ok); }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 14px; }
    .field { margin-bottom: 10px; }
    .row2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    input, select {
      width: 100%; padding: 11px 12px; border-radius: 8px;
      border: 1px solid var(--border); background: #0d131d;
      color: var(--text); font-size: 14px; outline: none;
    }
    input:focus, select:focus { border-color: var(--accent); }
    .presets { display: flex; gap: 6px; margin-top: 6px; flex-wrap: wrap; }
    .preset-btn {
      background: #1b2536; color: var(--muted); border: 1px solid var(--border);
      border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer;
    }
    .preset-btn:hover { color: var(--text); border-color: var(--accent); }
    .send-btn {
      width: 100%; margin-top: 12px; background: var(--accent); color: #fff;
      border: none; border-radius: 8px; padding: 12px; font-weight: 600;
      font-size: 15px; cursor: pointer;
    }
    .send-btn:hover { opacity: 0.92; }
    #msg { margin-top: 8px; font-size: 13px; min-height: 18px; }
    .job { border-top: 1px solid var(--border); padding-top: 12px; margin-top: 12px; }
    .job:first-child { border-top: none; padding-top: 0; margin-top: 0; }
    .job-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; font-size: 14px; }
    .danger { background: #dc2626; color: #fff; border: none; border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
    .waves { width: 100%; border-collapse: collapse; font-size: 12px; }
    .waves th, .waves td { text-align: left; padding: 5px 6px; border-bottom: 1px solid #1d2738; }
    .waves th { color: var(--muted); font-weight: 500; }
    .pill { display: inline-block; padding: 2px 7px; border-radius: 5px; font-size: 11px; background: #1e293b; }
    .pill.ok { background: rgba(34,197,94,0.15); color: var(--ok); }
    .pill.wait { background: rgba(245,158,11,0.15); color: var(--warn); }
    .pill.err { background: rgba(239,68,68,0.15); color: var(--err); }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <h1>Comment Likes (#{{ service_id }})</h1>
      <div class="bal">Balans: <strong id="bal">...</strong></div>
    </div>

    <div class="card">
      <form id="dripForm" autocomplete="off">
        <div class="field">
          <input type="url" id="link" placeholder="TikTok link videa" autofocus required />
        </div>
        <div class="row2 field">
          <input type="text" id="username" placeholder="Username komentara" required />
          <select id="profile">
            <option value="momentum">Momentum (55 / 15 / 10 / 10 / 10)</option>
            <option value="70_5">70% + 6×5% (svakih 45m)</option>
          </select>
        </div>
        <div class="field" style="margin-bottom:0;">
          <input type="number" id="total" min="50" placeholder="Količina lajkova (min 50)" required />
          <div class="presets">
            <button type="button" class="preset-btn" onclick="setQty(250)">250</button>
            <button type="button" class="preset-btn" onclick="setQty(500)">500</button>
            <button type="button" class="preset-btn" onclick="setQty(1000)">1000</button>
            <button type="button" class="preset-btn" onclick="setQty(1500)">1500</button>
            <button type="button" class="preset-btn" onclick="setQty(2000)">2000</button>
          </div>
        </div>
        <button type="submit" class="send-btn">Pošalji</button>
        <div id="msg"></div>
      </form>
    </div>

    <div class="card">
      <div id="jobs" style="color:#93a4bd;font-size:13px;">Nema aktivnih zadataka.</div>
    </div>
  </div>

  <script>
    function setQty(val) {
      const el = document.getElementById('total');
      el.value = val;
      el.focus();
    }

    async function refreshStatus() {
      try {
        const res = await fetch('/status', { cache: 'no-store' });
        const data = await res.json();
        document.getElementById('bal').textContent = data.balance;
        const container = document.getElementById('jobs');
        if (!data.jobs.length) {
          container.innerHTML = '<span style="color:#93a4bd;font-size:13px;">Nema aktivnih zadataka.</span>';
          return;
        }
        container.innerHTML = data.jobs.map(job => {
          const rows = job.waves.map((w, i) => {
            let cls = 'wait';
            if (w.status === 'Poslano') cls = 'ok';
            else if (w.status.startsWith('Greška') || w.status === 'Otkazano') cls = 'err';
            return `<tr>
              <td>#${i + 1}</td>
              <td>${w.quantity}</td>
              <td>${w.eta}</td>
              <td><span class="pill ${cls}">${w.status}</span></td>
              <td>${w.order_id ? '#' + w.order_id : '-'}</td>
            </tr>`;
          }).join('');
          const cancelBtn = job.status === 'U toku'
            ? `<button class="danger" onclick="cancelJob('${job.id}')">Otkaži</button>`
            : '';
          return `<div class="job">
            <div class="job-top">
              <div><strong>@${job.username}</strong> — ${job.sent_likes} / ${job.total_likes}</div>
              <div>${cancelBtn}</div>
            </div>
            <table class="waves">
              <thead><tr><th>Talas</th><th>Količina</th><th>Vrijeme</th><th>Status</th><th>Order</th></tr></thead>
              <tbody>${rows}</tbody>
            </table>
          </div>`;
        }).join('');
      } catch (e) {}
    }

    async function cancelJob(id) {
      await fetch('/cancel/' + id, { method: 'POST' });
      refreshStatus();
    }

    document.getElementById('dripForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const msg = document.getElementById('msg');
      const linkEl = document.getElementById('link');
      const userEl = document.getElementById('username');
      const totalEl = document.getElementById('total');
      const profileEl = document.getElementById('profile');

      const payload = {
        link: linkEl.value,
        username: userEl.value,
        total: parseInt(totalEl.value, 10),
        profile: profileEl.value
      };

      msg.style.color = '#93a4bd';
      msg.textContent = 'Šaljem...';

      const res = await fetch('/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();

      if (res.ok) {
        msg.style.color = '#22c55e';
        msg.textContent = `Pokrenuto za @${payload.username.replace(/^@/, '')} (${payload.total})!`;
        linkEl.value = '';
        userEl.value = '';
        totalEl.value = '';
        linkEl.focus();
        refreshStatus();
      } else {
        msg.style.color = '#ef4444';
        msg.textContent = data.error || 'Greška.';
      }
    });

    refreshStatus();
    setInterval(refreshStatus, 3000);
  </script>
</body>
</html>"""


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE, service_id=SERVICE_ID)


@app.route("/start", methods=["POST"])
def start_drip():
    data = request.get_json(silent=True) or {}
    link = (data.get("link") or "").strip()
    username = (data.get("username") or "").strip().lstrip("@")
    profile = data.get("profile", "momentum")

    try:
        total = int(data.get("total", 0))
        schedule = build_schedule(total, profile_name=profile)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

    if not link or not username:
        return jsonify({"error": "Link i username su obavezni."}), 400

    job_id = str(uuid.uuid4())[:8]
    now = datetime.now()
    cumulative = 0
    waves = []
    for qty, delay_min in schedule:
        cumulative += delay_min
        eta = "ODMAH" if delay_min == 0 else (now + timedelta(minutes=cumulative)).strftime("%H:%M:%S")
        waves.append({
            "quantity": qty,
            "delay_min": delay_min,
            "eta": eta,
            "status": "Čeka",
            "order_id": None,
        })

    job = {
        "id": job_id,
        "link": link,
        "username": username,
        "total_likes": total,
        "sent_likes": 0,
        "profile": profile,
        "status": "U toku",
        "cancelled": False,
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "waves": waves,
    }

    with JOBS_LOCK:
        JOBS[job_id] = job

    t = threading.Thread(target=run_job_worker, args=(job_id,), daemon=True)
    t.start()
    return jsonify({"ok": True, "job_id": job_id})


@app.route("/cancel/<job_id>", methods=["POST"])
def cancel_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "Not found"}), 404
        job["cancelled"] = True
    return jsonify({"ok": True})


@app.route("/status")
def status():
    with JOBS_LOCK:
        job_list = list(reversed(list(JOBS.values())))
    resp = jsonify({
        "balance": get_balance(),
        "jobs": job_list,
    })
    resp.headers["Cache-Control"] = "no-store"
    return resp


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
