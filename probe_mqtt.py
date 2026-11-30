import json
import threading
import time

import qqqr

cli = qqqr.QqClient()
qr = cli.create_qr()
print("①CREATE code=%s id_len=%s png_len=%s expires=%s"
      % (qr["code"], len(qr["qrcodeID"] or ""), len(qr["png"] or ""), qr["expiresIn"]))

events = []


def on(ev):
    events.append(ev.get("type"))
    if ev.get("type") == "subscribed":
        print("②MQTT SUBSCRIBED OK")


t = threading.Thread(
    target=lambda: qqqr.listen_events(qr["qrcodeID"], on, timeout=12), daemon=True)
t.start()
time.sleep(13)
print("events:", events[:8])
