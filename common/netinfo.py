from __future__ import annotations

import socket


def lan_ip() -> str:
    """The address other machines on the LAN would use to reach this one (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
