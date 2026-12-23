"""Read-only probes, fed to the backend venv on stdin from the backend directory."""
import datetime
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import sys
import time


def database():
    import django
    from django.db import connection
    from django.utils import timezone

    django.setup()
    from apps.core.models import CameraState, CaptureCommand

    connection.settings_dict["OPTIONS"].update(connect_timeout=3, options="-c statement_timeout=3000 -c default_transaction_read_only=on")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone()[0] != "smartboard_physical_db":
            return "Unexpected database"
    seen = CameraState.objects.filter(pk=1).values_list("last_seen", flat=True).first()
    pending = CaptureCommand.objects.filter(
        session__status="capturing", status__in=["pending", "processing"]
    ).exists()
    return json.dumps(dict(recent=bool(seen and datetime.timedelta() <= timezone.now() - seen <= datetime.timedelta(seconds=10)),
                           pending=pending))


def mobile():
    ca = Path(os.environ["LOCALAPPDATA"]) / "SmartBoardPhysical/BT33B/Whiteboard Retrofit Local CA.pem"
    context = ssl.create_default_context(cafile=str(ca))
    client = http.client.HTTPSConnection("192.168.137.1", 8443, timeout=2, context=context)
    client.request("GET", "/api/health/")
    response = client.getresponse()
    if response.status == 200 and json.loads(response.read(4096)) == {
        "status": "ok", "service": "SmartBoard Retrofit backend"
    }:
        return "OK"
    return f"Unexpected mobile health response: HTTP {response.status}"


def ntp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2)
        sock.connect((sys.argv[2], 123))
        stamp = struct.pack("!II", int(time.time()) + 2208988800, int.from_bytes(os.urandom(4)))
        sock.send(b"\x23" + bytes(39) + stamp)
        reply = sock.recv(512)
    if len(reply) >= 48 and reply[24:32] == stamp and reply[0] >> 6 == 3:
        return f"W32Time unsynchronized (leap=3, stratum={reply[1]}). Check w32tm /query /status."
    if (len(reply) < 48 or reply[0] & 7 != 4 or not 1 <= reply[1] <= 15 or reply[24:32] != stamp
            or abs(int.from_bytes(reply[40:44]) - 2208988800 - time.time()) > 5):
        return "Invalid or unsynchronized NTP reply"
    return "OK"


try:
    print({"database": database, "mobile": mobile, "ntp": ntp}[sys.argv[1]]())
except ssl.SSLCertVerificationError as exc:
    print("TLS verification failed:", exc.verify_message)
except Exception as exc:
    # Driver and HTTP exceptions can contain private connection details.
    print(sys.argv[1], "probe failed:", type(exc).__name__)
