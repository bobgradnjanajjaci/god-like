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
        dry_run = job["dry_run"]

    for idx, wave in enumerate(waves):
        with JOBS_LOCK:
            if job["cancelled"]:
                wave["status"] = "Otkazano"
                continue

        delay_min = wave["delay_min"]
        if delay_min > 0 and not dry_run:
            # Provjeravaj cancel svake 2 sekunde dok čekaš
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
            if dry_run:
                resp = {"order": f"DRY-{idx + 1}"}
            else:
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
  <title>TikTok Comment Likes Drip-Feed</title>
  <style>
    :root {
      --bg: #0b0f17; --card: #131a26; --border: #243044;
      --text: #e6edf7; --muted: #93a4bd; --accent: #3b82f6;
      --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
    }
    * { box-sizing: border-box; font-family: Inter, system-ui, -apple-system, sans-serif; }
    body { margin: 0; background: var(--bg); color: var(--text); padding: 24px; }
    .wrap { max-width: 860px; margin: 0 auto; }
    .header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; gap: 12px; flex-wrap: wrap; }
    h1 { font-size: 22px; margin: 0; }
    .badge { background: #1b2536; border: 1px solid var(--border); padding: 6px 12px; border-radius: 999px; font-size: 13px; color: var(--muted); }
    .badge strong { color: var(--ok); }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 20px; margin-bottom: 18px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; }
    label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 6px; }
    input, select { width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--border); background: #0d131d; color: var(--text); font-size: 14px; }
    .row { display: flex; align-items: center; justify-content: space-between; margin-top: 14px; gap: 12px; flex-wrap: wrap; }
    .check { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); cursor: pointer; }
    .check input { width: auto; }
    button { background: var(--accent); color: #fff; border: none; border-radius: 8px; padding: 11px 18px; font-weight: 600; cursor: pointer; font-size: 14px; }
    button:hover { opacity: 0.92; }
    button.danger { background: #dc2626; padding: 6px 12px; font-size: 12px; }
    .job { border-top: 1px solid var(--border); padding-top: 14px; margin-top: 14px; }
    .job:first-child { border-top: none; padding-top: 0; margin-top: 0; }
    .job-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
    .waves { width: 100%; border-collapse: collapse; font-size: 13px; }
    .waves th, .waves td { text-align: left; padding: 7px 8px; border-bottom: 1px solid #1d2738; }
    .waves th { color: var(--muted); font-weight: 500; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 6px; font-size: 12px; background: #1e293b; }
    .pill.ok { background: rgba(34,197,94,0.15); color: var(--ok); }
    .pill.wait { background: rgba(245,158,11,0.15); color: var(--warn); }
    .pill.err { background: rgba(239,68,68,0.15); color: var(--err); }
    #msg { margin-top: 10px; font-size: 13px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="header">
      <h1>TikTok Comment Likes Drip-Feed</h1>
      <div class="badge">Servis #{{ service_id }} | Balans: <strong id="bal">Učitavam...</strong></div>
    </div>

    <div class="card">
      <form id="dripForm">
        <div class="grid">
          <div>
            <label>TikTok Link videa</label>
            <input type="url" id="link" placeholder="https://www.tiktok.com/@.../video/..." required />
          </div>
          <div>
            <label>Username komentara</label>
            <input type="text" id="username" placeholder="@username" required />
          </div>
          <div>
            <label>Ukupno lajkova (min 50)</label>
            <input type="number" id="total" min="50" value="1000" required />
          </div>
          <div>
            <label>Krivulja slanja</label>
            <select id="profile">
              <option value="momentum">Momentum (55% → 15% → 10% → 10% → 10%)</option>
              <option value="70_5">70% odmah + 6×5% svakih 45 min</option>
            </select>
          </div>
        </div>
        <div class="row">
          <label class="check">
            <input type="checkbox" id="dry_run" /> Dry-run (test bez trošenja balansa)
          </label>
          <button type="submit">Pokreni Drip-Feed</button>
        </div>
        <div id="msg"></div>
      </form>
    </div>

    <div class="card">
      <h2 style="font-size:16px; margin:0 0 12px 0;">Aktivni i završeni zadaci</h2>
      <div id="jobs">Nema pokrenutih zadataka.</div>
    </div>
  </div>

  <script>
    async function refreshStatus() {
      try {
        const res = await fetch('/status', { cache: 'no-store' });
        const data = await res.json();
        document.getElementById('bal').textContent = data.balance;
        const container = document.getElementById('jobs');
        if (!data.jobs.length) {
          container.innerHTML = '<span style="color:#93a4bd;font-size:13px;">Nema pokrenutih zadataka.</span>';
          return;
        }
        container.innerHTML = data.jobs.map(job => {
          const rows = job.waves.map((w, i) => {
            let cls = 'wait';
            if (w.status === 'Poslano') cls = 'ok';
            else if (w.status.startsWith('Greška') || w.status === 'Otkazano') cls = 'err';
            return `<tr>
              <td>Talas ${i + 1}</td>
              <td>${w.quantity}</td>
              <td>${w.eta}</td>
              <td><span class="pill ${cls}">${w.status}</span></td>
              <td>${w.order_id ? '#' + w.order_id : '-'}</td>
            </tr>`;
          }).join('');
          const cancelBtn = job.status === 'U toku'
            ? `<button class="danger" onclick="cancelJob('${job.id}')">Otkaži preostale</button>`
            : '';
          return `<div class="job">
            <div class="job-top">
              <div>
                <strong>@${job.username}</strong> — ${job.sent_likes} / ${job.total_likes} lajkova
                <span class="pill" style="margin-left:6px;">${job.profile}${job.dry_run ? ' | DRY-RUN' : ''}</span>
              </div>
              <div>${cancelBtn}</div>
            </div>
            <table class="waves">
              <thead><tr><th>Talas</th><th>Količina</th><th>Planirano</th><th>Status</th><th>Order ID</th></tr></thead>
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
      msg.textContent = 'Pokrećem...';
      const payload = {
        link: document.getElementById('link').value,
        username: document.getElementById('username').value,
        total: parseInt(document.getElementById('total').value, 10),
        profile: document.getElementById('profile').value,
        dry_run: document.getElementById('dry_run').checked
      };
      const res = await fetch('/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok) {
        msg.style.color = '#22c55e';
        msg.textContent = 'Zadano! Talasi su pokrenuti.';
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
    dry_run = bool(data.get("dry_run", False))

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
        "dry_run": dry_run,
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
