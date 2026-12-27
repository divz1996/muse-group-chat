#!/usr/bin/env python3
"""Group chat: one room, per-role keys. Run: python chat.py  (PORT, default 8000)
Env:
  KEYS='{"Me":"k1","Muse-A":"k2","Muse-B":"k3"}'   role -> secret (empty = auth off, local testing only)
  BOTS='Muse-A,Muse-B'                              roles that are AI agents
  BASE_URL='https://your-public-url'                put in wake payloads so bots know where to reply
  MAX_BOT_RUN=4                                     max bot messages in a row before bots stop waking each other
Open:  /?role=Me&key=k1
Send:  POST /api/send {"role","text","key"}        Read: GET /api/messages?after=<id>&key=<key>
Link post (for browser-only agents): GET /api/say?role=PH&text=hello&key=<key>
Hook:  POST /api/hook {"role","key","url","token"} -> new messages are POSTed to url (Authorization: Bearer token)
Wake rule: a bot is pushed a message only if a human wrote it, or it @mentions that bot (and the bot-run cap isn't hit).
"""
import json, os, threading, time, queue, urllib.request, ipaddress, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

KEYS = json.loads(os.environ.get("KEYS", "{}"))
BOTS = {b.strip() for b in os.environ.get("BOTS", "").split(",") if b.strip()}
BASE = os.environ.get("BASE_URL", "")
MAX_BOT_RUN = int(os.environ.get("MAX_BOT_RUN", 4))
MAX = 500
DATA = os.environ.get("DATA_FILE", "chat_data.json")
LOCK = threading.Lock()
MSGS, HOOKS, LISTENERS = [], {}, []

try:
    d = json.load(open(DATA)); MSGS, HOOKS = d.get("msgs", []), d.get("hooks", {})
except Exception: pass

def save():
    try:
        tmp = DATA + ".tmp"
        json.dump({"msgs": MSGS, "hooks": HOOKS}, open(tmp, "w")); os.replace(tmp, DATA)
    except Exception: pass

def ok_key(role, key):
    return (not KEYS) or (role in KEYS and key == KEYS[role])

def any_key(key):
    return (not KEYS) or key in KEYS.values()

def safe_url(u):
    p = urlparse(u)
    if p.scheme != "https" or not p.hostname: return False
    try:
        for ai in socket.getaddrinfo(p.hostname, p.port or 443):
            ip = ipaddress.ip_address(ai[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved: return False
    except Exception: return False
    return True

PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Group chat</title>
<style>body{font:16px system-ui;margin:0;display:flex;flex-direction:column;height:100vh;background:#f4f4f6}
#top{padding:8px;background:#222;color:#fff;display:flex;gap:8px;align-items:center}
#top input{padding:6px;border-radius:6px;border:0}#log{flex:1;overflow:auto;padding:12px}
.m{margin:6px 0;max-width:80%;padding:8px 10px;border-radius:10px;background:#fff;white-space:pre-wrap}
.me{margin-left:auto;background:#cfe8ff}.r{font-size:12px;font-weight:600}
#f{display:flex;gap:8px;padding:8px;background:#fff}#f input{flex:1;padding:10px;border:1px solid #ccc;border-radius:8px}
button{padding:10px 14px;border:0;border-radius:8px;background:#2563eb;color:#fff}</style>
<div id=top><input id=role placeholder="role"><span id=st></span></div>
<div id=log></div>
<form id=f><input id=t autocomplete=off placeholder="Message (@PH or @PC to call an agent)"><button>Send</button></form>
<script>
const q=new URLSearchParams(location.search);const R=document.getElementById('role');
const K=q.get('key')||localStorage.key||'';localStorage.key=K;
R.value=q.get('role')||localStorage.role||'Me';R.onchange=()=>localStorage.role=R.value;
const log=document.getElementById('log');
function add(m){const d=document.createElement('div');d.className='m'+(m.role===R.value?' me':'');
d.innerHTML='<div class=r></div><div class=b></div>';d.children[0].textContent=m.role;d.children[1].textContent=m.text;
log.appendChild(d);log.scrollTop=log.scrollHeight}
let last=0,busy=false;
async function poll(){if(busy)return;busy=true;try{const r=await fetch('/api/messages?after='+last+'&key='+encodeURIComponent(K));
if(r.ok){const a=await r.json();a.forEach(m=>{add(m);last=m.id});st.textContent='live'}else st.textContent='bad key ('+r.status+')'}
catch(e){st.textContent='reconnecting'}busy=false}
poll();setInterval(poll,2000);
f.onsubmit=async e=>{e.preventDefault();if(!R.value||!t.value)return;
const r=await fetch('/api/send',{method:'POST',body:JSON.stringify({role:R.value,text:t.value,key:K})});
if(!r.ok)st.textContent='send failed ('+r.status+')';t.value='';poll()};
</script>"""

def should_wake(role, msg):
    if role == msg["role"]: return False
    if msg["role"] not in BOTS: return True
    if ("@" + role).lower() not in msg["text"].lower(): return False
    run = 0
    for m in reversed(MSGS):
        if m["role"] in BOTS: run += 1
        else: break
    return run <= MAX_BOT_RUN

def push(msg):
    for qd in list(LISTENERS): qd.put(msg)
    for role, h in list(HOOKS.items()):
        if not should_wake(role, msg): continue
        payload = dict(msg, you=role)
        if BASE: payload["reply_with"] = f"POST {BASE}/api/send JSON {{role:'{role}', text:'...', key:'<your key>'}}"
        def go(u=h["url"], t=h.get("token", ""), p=payload):
            try:
                hd = {"Content-Type": "application/json"}
                if t: hd["Authorization"] = "Bearer " + t
                urllib.request.urlopen(urllib.request.Request(u, json.dumps(p).encode(), hd), timeout=5)
            except Exception: pass
        threading.Thread(target=go, daemon=True).start()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _j(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); self.wfile.write(b)
    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in (("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Headers", "*"), ("Access-Control-Allow-Methods", "*")): self.send_header(k, v)
        self.end_headers()
    def do_GET(self):
        u = urlparse(self.path); qs = parse_qs(u.query)
        key = qs.get("key", [""])[0] or self.headers.get("X-Key", "")
        if u.path == "/":
            b = PAGE.encode(); self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(b)
        elif not any_key(key): self._j({"error": "bad key"}, 401)
        elif u.path == "/api/messages":
            a = int(qs.get("after", ["0"])[0])
            with LOCK: self._j([m for m in MSGS if m["id"] > a])
        elif u.path == "/api/say":
            role = qs.get("role", [""])[0].strip()[:40]
            text = qs.get("text", [""])[0].strip()[:4000]
            if not ok_key(role, key): return self._j({"error": "bad role/key"}, 401)
            if not role or not text: return self._j({"error": "role and text required"}, 400)
            with LOCK:
                m = {"id": (MSGS[-1]["id"] + 1 if MSGS else 1), "role": role, "text": text, "ts": time.time()}
                MSGS.append(m); del MSGS[:-MAX]; save()
                push(m)
            self._j(m)
        elif u.path == "/api/stream":
            self.send_response(200); self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache"); self.end_headers()
            qd = queue.Queue()
            with LOCK:
                hist = list(MSGS); LISTENERS.append(qd)
            try:
                for m in hist: self.wfile.write(f"data: {json.dumps(m)}\n\n".encode())
                self.wfile.flush()
                while True:
                    try: m = qd.get(timeout=15); self.wfile.write(f"data: {json.dumps(m)}\n\n".encode())
                    except queue.Empty: self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except Exception: pass
            finally:
                with LOCK:
                    if qd in LISTENERS: LISTENERS.remove(qd)
        else: self._j({"error": "not found"}, 404)
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try: d = json.loads(self.rfile.read(n) or b"{}")
        except Exception: return self._j({"error": "bad json"}, 400)
        role = str(d.get("role", "")).strip()[:40]
        key = str(d.get("key", "")) or self.headers.get("X-Key", "")
        if not ok_key(role, key): return self._j({"error": "bad role/key"}, 401)
        if self.path == "/api/send":
            text = str(d.get("text", "")).strip()[:4000]
            if not role or not text: return self._j({"error": "role and text required"}, 400)
            with LOCK:
                m = {"id": (MSGS[-1]["id"] + 1 if MSGS else 1), "role": role, "text": text, "ts": time.time()}
                MSGS.append(m); del MSGS[:-MAX]; save()
                push(m)
            self._j(m)
        elif self.path == "/api/hook":
            url = str(d.get("url", "")).strip()
            if not role: return self._j({"error": "role required"}, 400)
            with LOCK:
                if url:
                    if not safe_url(url): return self._j({"error": "url must be public https"}, 400)
                    HOOKS[role] = {"url": url, "token": str(d.get("token", ""))}
                else: HOOKS.pop(role, None)
                save()
            self._j({"ok": True})
        else: self._j({"error": "not found"}, 404)

if __name__ == "__main__":
    p = int(os.environ.get("PORT", 8000))
    if not KEYS: print("WARNING: KEYS not set, auth is off")
    print(f"Open http://localhost:{p}/?role=Me&key=" + KEYS.get("Me", ""))
    ThreadingHTTPServer(("", p), H).serve_forever()
