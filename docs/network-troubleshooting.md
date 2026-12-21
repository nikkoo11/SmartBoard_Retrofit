# SERVER OFFLINE: physical testing checklist

**Unresolved.** A healthy laptop endpoint does not prove the ESP32 can reach it.

From the repository root run:

```powershell
.\scripts\Test-Connectivity.ps1
```

1. Confirm the active Wi-Fi address, gateway and profile. If unavailable, check Windows adapter status and permissions. Do not use a virtual switch address.
2. Expect one Django listener on 0.0.0.0:8000. Multiple PIDs listening on the same address are ambiguous even when health returns 200. Verify each launch context privately before deciding which instance to retain. The diagnostic does not read another process's environment.
3. Both localhost and Wi-Fi IP health checks must return the expected SmartBoard JSON. A failure can indicate no listener, wrong binding, host validation, timeout or another application. Verify the current IP is explicitly allowed in the external physical settings.
4. Compare the primary and fallback firmware addresses with the selected network. A fallback mismatch on the primary network can be normal. Local source is not evidence of what is flashed.
5. Firewall output lists candidate inbound rules by name, not effective access. Check profile, application path, TCP port, remote scope and blocking rules in Windows Firewall. Do not disable the firewall or add unrestricted rules.
6. From a second device on the same Wi-Fi, with cellular data off, open http://<laptop-IPv4>:8000/api/health/ using the reported address. If only this check fails, investigate guest network isolation, routing and firewall policy.
7. Verify the board's actual IP, gateway and active server host on the device. Confirm the installed firmware version before considering any upload. Distinguish no Wi-Fi, transport failure, authentication error and server response error on the TFT. Do not share Wi-Fi credentials or tokens.

The scripts never request authenticated device status: a successful GET updates the device heartbeat. They do not claim commands, capture images, change settings or alter networking. Confirm the physical TFT reports online before moving to the [camera-to-PDF workflow](setup-windows.md).
