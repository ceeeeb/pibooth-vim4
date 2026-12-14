"""Wi-Fi client connections through nmcli, shared by the web portal and the
settings screen of the network info window.

Connecting goes through 'sudo nmcli device wifi connect' only: the sudoers
grant of the installer allows nothing else.
"""
import subprocess
import time

# wlan1 runs the guest hotspot: client connections must stay on the built-in radio.
CLIENT_IFACE = "wlan0"

def list_saved_wifi():
    out = subprocess.run(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],
        capture_output=True, text=True, check=False,
    )
    rows = []
    for line in out.stdout.strip().splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[1] == "802-11-wireless":
            rows.append(parts[0])
    return rows


# Seconds NetworkManager takes to complete a scan once requested
SCAN_SECONDS = 4


def scan_networks():
    """Return the networks in range, strongest first, and why they could not
    be scanned again (None if they were): then they are the last known ones."""
    rescan = subprocess.run(
        ["nmcli", "device", "wifi", "rescan", "ifname", CLIENT_IFACE],
        capture_output=True, text=True, check=False,
    )
    refused = None
    if rescan.returncode == 0:
        time.sleep(SCAN_SECONDS)
    else:
        refused = (rescan.stderr or rescan.stdout).strip() or "nmcli rescan failed"
    out = subprocess.run(
        ["nmcli", "-t", "-f", "SSID,SIGNAL", "device", "wifi", "list",
         "ifname", CLIENT_IFACE],
        capture_output=True, text=True, check=False,
    )
    seen = set()
    rows = []
    for line in out.stdout.strip().splitlines():
        if ":" not in line:
            continue
        ssid, signal = line.rsplit(":", 1)
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        try:
            rows.append((ssid, int(signal)))
        except ValueError:
            pass
    rows.sort(key=lambda r: -r[1])
    return rows, refused


# nmcli has no "--" end-of-options sentinel: it reads "--" as a literal profile
# name. A value starting with "-" would therefore be parsed as an option, so
# reject those outright rather than trying to escape them.
MAX_SSID_BYTES = 32
MAX_PSK_LENGTH = 63


def reject_reason(ssid, password):
    """Return why these credentials are unusable, or None when they are fine."""
    if not ssid:
        return "SSID vide."
    if ssid.startswith("-") or password.startswith("-"):
        return "SSID et mot de passe ne peuvent pas commencer par un tiret."
    if len(ssid.encode("utf-8")) > MAX_SSID_BYTES:
        return f"SSID trop long (maximum {MAX_SSID_BYTES} octets)."
    if len(password) > MAX_PSK_LENGTH:
        return f"Mot de passe trop long (maximum {MAX_PSK_LENGTH} caracteres)."
    if any(char in ssid + password for char in "\0\r\n"):
        return "Caractere de controle interdit."
    return None


def connect(ssid, password):
    reason = reject_reason(ssid, password)
    if reason:
        return False, reason

    # 'nmcli device wifi connect' reuses an existing profile on its own. Deleting
    # the profile named after the submitted SSID would let a visitor drop any
    # connection, the guest hotspot included.
    cmd = ["sudo", "nmcli", "device", "wifi", "connect", ssid,
           "ifname", CLIENT_IFACE]
    if password:
        cmd += ["password", password]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return result.returncode == 0, (result.stdout + result.stderr).strip()


def current_network():
    """Return the connection of the client interface, or None if it has none
    (the hotspot one is also active, on another interface)."""
    try:
        out = subprocess.run(
            ["nmcli", "-t", "-g", "GENERAL.CONNECTION", "device", "show", CLIENT_IFACE],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        return None
    return out.stdout.strip() or None
