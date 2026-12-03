#!/usr/bin/env python3
"""inboxctl: several Gmail accounts from one command line.

Scheduled send with an "unless replied" guard, JSON output, standard library only.
"""
import argparse
import base64
import fcntl
import hashlib
import http.server
import json
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

HOME = Path(os.environ.get("INBOXCTL_HOME", Path.home() / ".config" / "inboxctl"))
API = "https://gmail.googleapis.com/gmail/v1/users/me"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly"


def die(msg):
    sys.exit(f"inboxctl: {msg}")


def out(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def write_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)


def client():
    p = HOME / "client.json"
    if not p.exists():
        die(f"put your OAuth desktop client JSON at {p} (see README)")
    c = json.loads(p.read_text())
    return c.get("installed", c)


def post_form(url, data):
    req = urllib.request.Request(url, urllib.parse.urlencode(data).encode())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


# ---------- auth ----------

def auth(alias):
    """Loopback OAuth with PKCE. Stores only the refresh token, file mode 600."""
    c = client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if q.get("state") == state:
                got.update(q)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"inboxctl: you can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    url = AUTH_URL + "?" + urllib.parse.urlencode(dict(
        client_id=c["client_id"], redirect_uri=redirect, response_type="code", scope=SCOPES,
        access_type="offline", prompt="consent", state=state,
        code_challenge=challenge, code_challenge_method="S256"))
    print(f"Open this link if the browser did not start:\n{url}", file=sys.stderr)
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        srv.handle_request()
    if "error" in got:
        die(f"consent refused: {got['error']}")
    tok = post_form(TOKEN_URL, dict(
        code=got["code"], client_id=c["client_id"], client_secret=c.get("client_secret", ""),
        redirect_uri=redirect, grant_type="authorization_code", code_verifier=verifier))
    acc = {"refresh_token": tok["refresh_token"]}
    acc["email"] = Gmail(alias, acc).call("GET", "/profile")["emailAddress"]
    write_private(HOME / "accounts" / f"{alias}.json", acc)
    out({"alias": alias, "email": acc["email"]})


class Gmail:
    def __init__(self, alias, acc=None):
        p = HOME / "accounts" / f"{alias}.json"
        if acc is None:
            if not p.exists():
                die(f"unknown account '{alias}', run: inboxctl auth {alias}")
            acc = json.loads(p.read_text())
        self.alias, self.email, self.refresh = alias, acc.get("email"), acc["refresh_token"]
        self.token, self.exp = None, 0

    def call(self, method, path, body=None):
        if time.time() > self.exp - 60:
            c = client()
            t = post_form(TOKEN_URL, dict(client_id=c["client_id"], client_secret=c.get("client_secret", ""),
                                          refresh_token=self.refresh, grant_type="refresh_token"))
            self.token, self.exp = t["access_token"], time.time() + t["expires_in"]
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)


# ---------- pure logic (tested in test_inboxctl.py) ----------

def header(msg, name):
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def replied(thread, me, since_ms):
    """True if anyone other than `me` wrote in the thread after `since_ms`."""
    for m in thread.get("messages", []):
        if int(m.get("internalDate", 0)) > since_ms and me.lower() not in header(m, "From").lower():
            return True
    return False


def build_raw(sender, to, subject, body, thread=None):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    if thread and thread.get("messages"):
        last = thread["messages"][-1]
        mid = header(last, "Message-ID")
        if mid:
            msg["In-Reply-To"] = mid
            msg["References"] = (header(last, "References") + " " + mid).strip()
        if not subject:
            s = header(thread["messages"][0], "Subject")
            msg.replace_header("Subject", s if s.lower().startswith("re:") else f"Re: {s}")
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def due(queue, now):
    return [j for j in queue if j["status"] == "queued" and j["at"] <= now]


# ---------- queue ----------

class Queue:
    """JSON file with an exclusive lock, so cron and a manual run never double send."""

    def __enter__(self):
        HOME.mkdir(parents=True, exist_ok=True)
        self.f = open(HOME / "queue.json", "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        self.f.seek(0)
        self.items = json.loads(self.f.read() or "[]")
        return self

    def __exit__(self, *exc):
        self.f.seek(0)
        self.f.truncate()
        json.dump(self.items, self.f, indent=2, ensure_ascii=False)
        self.f.close()


def send_now(g, job):
    thread = g.call("GET", f"/threads/{job['thread']}?format=metadata") if job.get("thread") else None
    if job.get("unless_replied") and thread and replied(thread, g.email, job["created"]):
        return {"id": job["id"], "status": "skipped", "reason": "replied"}
    body = {"raw": build_raw(g.email, job["to"], job["subject"], job["body"], thread)}
    if job.get("thread"):
        body["threadId"] = job["thread"]
    r = g.call("POST", "/messages/send", body)
    return {"id": job["id"], "status": "sent", "message": r["id"]}


def run(now=None, gmail=Gmail):
    now = now or time.time()
    done = []
    with Queue() as q:
        accounts = {}
        for job in due(q.items, now):
            g = accounts.setdefault(job["account"], gmail(job["account"]))
            try:
                res = send_now(g, job)
            except Exception as e:  # one bad job must not block the rest
                res = {"id": job["id"], "status": "error", "reason": str(e)}
            if res["status"] != "error":
                job["status"] = res["status"]
            job["result"] = res
            done.append(res)
    return done


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(prog="inboxctl", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("auth", help="connect an account").add_argument("alias")
    sub.add_parser("accounts", help="list connected accounts")
    p = sub.add_parser("inbox", help="list messages")
    p.add_argument("alias")
    p.add_argument("-q", "--query", default="in:inbox")
    p.add_argument("-n", type=int, default=10)
    p = sub.add_parser("send", help="send now or schedule")
    p.add_argument("alias")
    p.add_argument("--to")
    p.add_argument("--subject", default="")
    p.add_argument("--body", help="text, or @file to read it from a file")
    p.add_argument("--thread", help="reply inside this thread id")
    p.add_argument("--at", help="local time, e.g. '2026-12-04 09:00'")
    p.add_argument("--unless-replied", action="store_true", help="skip if someone answered the thread first")
    sub.add_parser("queue", help="show scheduled messages")
    sub.add_parser("cancel", help="cancel a scheduled message").add_argument("id")
    sub.add_parser("run", help="send what is due (run from cron or a systemd timer)")
    a = ap.parse_args(argv)

    if a.cmd == "auth":
        auth(a.alias)
    elif a.cmd == "accounts":
        out([{"alias": p.stem, "email": json.loads(p.read_text()).get("email")}
             for p in sorted((HOME / "accounts").glob("*.json"))])
    elif a.cmd == "inbox":
        g = Gmail(a.alias)
        ids = g.call("GET", "/messages?" + urllib.parse.urlencode({"q": a.query, "maxResults": a.n}))
        rows = []
        for m in ids.get("messages", []):
            full = g.call("GET", f"/messages/{m['id']}?format=metadata")
            rows.append({"id": m["id"], "thread": full["threadId"], "from": header(full, "From"),
                         "subject": header(full, "Subject"), "snippet": full.get("snippet", "")})
        out(rows)
    elif a.cmd == "send":
        if not a.body or not (a.to or a.thread):
            die("send needs --body and --to (or --thread)")
        if a.unless_replied and not a.thread:
            die("--unless-replied needs --thread")
        body = Path(a.body[1:]).read_text() if a.body.startswith("@") else a.body
        job = {"id": uuid.uuid4().hex[:8], "account": a.alias, "to": a.to or "", "subject": a.subject,
               "body": body, "thread": a.thread, "unless_replied": a.unless_replied,
               "created": int(time.time() * 1000), "status": "queued"}
        if not a.to:  # reply: answer the other side of the thread
            g = Gmail(a.alias)
            t = g.call("GET", f"/threads/{a.thread}?format=metadata")
            others = [header(m, "From") for m in t["messages"] if g.email.lower() not in header(m, "From").lower()]
            job["to"] = others[-1] if others else header(t["messages"][-1], "To")
        if a.at:
            job["at"] = datetime.strptime(a.at, "%Y-%m-%d %H:%M").timestamp()
            Gmail(a.alias)  # fail now, not at send time, if the account is unknown
            with Queue() as q:
                q.items.append(job)
            out({"id": job["id"], "status": "queued", "at": a.at})
        else:
            out(send_now(Gmail(a.alias), job))
    elif a.cmd == "queue":
        with Queue() as q:
            out([{k: j.get(k) for k in ("id", "account", "to", "subject", "status")} |
                 {"at": datetime.fromtimestamp(j["at"]).strftime("%Y-%m-%d %H:%M")} for j in q.items])
    elif a.cmd == "cancel":
        with Queue() as q:
            hit = [j for j in q.items if j["id"] == a.id and j["status"] == "queued"]
            for j in hit:
                j["status"] = "cancelled"
        out({"id": a.id, "cancelled": bool(hit)})
    elif a.cmd == "run":
        out(run())


if __name__ == "__main__":
    main()
