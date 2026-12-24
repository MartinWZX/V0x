
import tempfile, urllib.request, urllib.error, json
from pathlib import Path
from v0x.engines.web_server import V0xDashboardServer
with tempfile.TemporaryDirectory() as td:
    srv = V0xDashboardServer(Path(td), host="127.0.0.1", port=0)
    url = srv.start()
    try:
        with urllib.request.urlopen(url + "/api/health", timeout=5) as r:
            body = json.loads(r.read().decode())
            assert r.status == 200 and body["read_only"] is True
            print("T3_DASHBOARD_HEALTH_OK", r.status, body["read_only"])
        req = urllib.request.Request(url + "/api/decide", data=b"{}", method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("POST should be rejected with 405")
        except urllib.error.HTTPError as e:
            assert e.code == 405
            print("T3_DASHBOARD_READONLY_405_OK", e.code)
    finally:
        srv.stop()
