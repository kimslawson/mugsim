#!/usr/bin/env python3
"""Stand in for the Bot between mugsims: what one mug reports goes to the others.

    python3 examples/relay.py 8732 8733 [more ports]

On real mugs, a mug's mpyvm_event.report(INFO, ...) reaches its Bot as an
mpyVmEvent, and the Bot can pushMessage another mug, whose mpy_message.onMessage
callback gets the text. Here each mugsim is one mug (one port), and this relay is
the Bot: it reads each mugsim's new log lines (GET /state), and every report it
finds is posted, as it is, to all the other mugsims (POST /message).

That's enough for apps whose reports are meant for the other mug, like
examples/pair. An app with a Bot of its own logic needs a relay that does what
its Bot does instead; the same two calls are all it takes.
"""
import json
import re
import sys
import time
import urllib.request

REPORT = re.compile(r"^mpyVmEvent[^:]*: (.*)$")


def get(port, path):
    with urllib.request.urlopen("http://localhost:%d%s" % (port, path), timeout=2) as r:
        return json.load(r)


def post(port, path, body):
    req = urllib.request.Request("http://localhost:%d%s" % (port, path),
                                 data=json.dumps(body).encode(), method="POST")
    with urllib.request.urlopen(req, timeout=2) as r:
        return json.load(r)


def main():
    ports = [int(p) for p in sys.argv[1:]]
    if len(ports) < 2:
        sys.exit(__doc__)
    seq = {p: None for p in ports}       # the last log line seen, per mug
    fv = {p: -1 for p in ports}          # the last frame seen (so /state doesn't resend it)
    print("relay: between mugsims on ports %s; Ctrl-C stops it" % ", ".join(map(str, ports)))
    while True:
        for p in ports:
            try:
                st = get(p, "/state?since=%d&fv=%d" % (seq[p] or 0, fv[p]))
            except OSError:
                continue                 # that mugsim isn't running (yet)
            first, seq[p], fv[p] = seq[p] is None, st["logseq"], st["fv"]
            if first:
                continue                 # only what happens from now on
            for line in st["logs"]:
                m = line["kind"] == "event" and REPORT.match(line["text"])
                if not m:
                    continue
                for q in ports:
                    if q == p:
                        continue
                    try:
                        ok = post(q, "/message", {"text": m.group(1)}).get("ok")
                    except OSError:
                        ok = False
                    print("relay: %d -> %d %s%s" % (p, q, m.group(1), "" if ok else "  (not delivered)"))
        time.sleep(0.3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
