"""Runs offline: python3 test_inboxctl.py"""
import base64
import email
import os
import tempfile

os.environ["INBOXCTL_HOME"] = tempfile.mkdtemp()
import inboxctl as ix  # noqa: E402

ME = "me@example.com"


def msg(sender, ts, subject="Hello", mid="<1@x>"):
    return {"internalDate": str(ts), "payload": {"headers": [
        {"name": "From", "value": sender}, {"name": "Subject", "value": subject},
        {"name": "Message-ID", "value": mid}]}}


# replied(): only other people, only after the job was queued
t = {"messages": [msg(ME, 100), msg("Ann <ann@example.com>", 50)]}
assert not ix.replied(t, ME, 80)
t["messages"].append(msg("Ann <ann@example.com>", 200))
assert ix.replied(t, ME, 80)
assert not ix.replied({"messages": [msg(f"Me <{ME}>", 300)]}, ME, 80)

# build_raw(): threading headers and Re: subject
raw = ix.build_raw(ME, "ann@example.com", "", "hi", {"messages": [msg("ann@example.com", 1, "Offer", "<a@x>")]})
m = email.message_from_bytes(base64.urlsafe_b64decode(raw))
assert m["Subject"] == "Re: Offer" and m["In-Reply-To"] == "<a@x>", dict(m)

# due()
q = [{"status": "queued", "at": 10}, {"status": "queued", "at": 99}, {"status": "sent", "at": 1}]
assert ix.due(q, 50) == [q[0]]


# run(): end to end against a fake Gmail
class Fake:
    sent = []

    def __init__(self, alias):
        self.email = ME

    def call(self, method, path, body=None):
        if path.startswith("/threads/answered"):
            return {"messages": [msg(ME, 1), msg("ann@example.com", 10**15)]}
        if path.startswith("/threads/"):
            return {"messages": [msg(ME, 1)]}
        Fake.sent.append(body)
        return {"id": "m1"}


with ix.Queue() as qq:
    base = {"account": "work", "to": "ann@example.com", "subject": "s", "body": "b",
            "unless_replied": True, "created": 5, "status": "queued", "at": 1}
    qq.items = [base | {"id": "a", "thread": "answered"}, base | {"id": "b", "thread": "quiet"},
                base | {"id": "c", "thread": None, "at": 10**12}]
res = {r["id"]: r["status"] for r in ix.run(now=100, gmail=Fake)}
assert res == {"a": "skipped", "b": "sent"}, res
assert len(Fake.sent) == 1 and Fake.sent[0]["threadId"] == "quiet"
assert ix.run(now=100, gmail=Fake) == []  # nothing is sent twice
print("ok")
