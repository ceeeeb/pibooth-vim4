#!/usr/bin/env python3
"""Mini web portal to add Wi-Fi networks to the Pi via nmcli.

Listens on port 8080. Intended for use on the local LAN only.
"""
import html
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from wifi_client import connect, list_saved_wifi, scan_networks

PORT = 8080
# Bound to every interface by default; the guest hotspot is kept out by the
# nftables input chain installed with the access point, not by this bind.
LISTEN_ADDRESS = "0.0.0.0"


PAGE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pibooth Wi-Fi</title>
<style>
body {{ font-family: -apple-system, sans-serif; max-width: 480px; margin: 1em auto; padding: 0 1em; }}
h1 {{ font-size: 1.3em; }}
input, select, button {{ width: 100%; padding: 0.7em; margin: 0.3em 0; font-size: 1em; box-sizing: border-box; border: 1px solid #ccc; border-radius: 4px; }}
button {{ background: #2563eb; color: white; border: none; }}
.msg {{ padding: 0.7em; border-radius: 4px; margin: 0.5em 0; }}
.ok {{ background: #d1fae5; }}
.err {{ background: #fee2e2; }}
.saved {{ font-size: 0.85em; color: #666; margin-top: 1em; }}
</style>
</head>
<body>
<h1>Pibooth Wi-Fi</h1>
{message}
<form method="post" action="/add">
<select name="ssid_select" onchange="document.getElementById('ssid').value=this.value">
<option value="">— réseaux détectés —</option>
{options}
</select>
<input id="ssid" name="ssid" placeholder="SSID" required>
<input name="password" type="password" placeholder="Mot de passe (vide si ouvert)">
<button type="submit">Connecter</button>
</form>
<p class="saved">Profils enregistrés : {saved}</p>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def _render(self, message=""):
        networks, refused = scan_networks()
        if refused and not message:
            message = f'<div class="msg err">Liste non actualisée : {html.escape(refused)}</div>'
        options = "\n".join(
            f'<option value="{html.escape(s)}">{html.escape(s)} ({sig}%)</option>'
            for s, sig in networks
        )
        saved = ", ".join(html.escape(n) for n in list_saved_wifi()) or "aucun"
        body = PAGE.format(message=message, options=options, saved=saved).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/wifi"):
            self._render()
        else:
            self.send_error(404)

    def _is_same_origin(self):
        """Return True when the request comes from a page served by this portal.

        A cross-site form submission carries the origin of the attacking page,
        which is what tells it apart from the portal own form. Browsers omitting
        'Origin' on same-origin posts are covered by the 'Referer' fallback.
        """
        expected = "http://{}".format(self.headers.get("Host", ""))
        origin = self.headers.get("Origin")
        if origin:
            return origin == expected
        referer = self.headers.get("Referer", "")
        return referer.startswith(expected + "/")

    def do_POST(self):
        if self.path != "/add":
            self.send_error(404)
            return
        if not self._is_same_origin():
            self.send_error(403, "Cross-site request rejected")
            return
        length = int(self.headers.get("Content-Length", 0))
        data = parse_qs(self.rfile.read(length).decode())
        ssid = data.get("ssid", [""])[0].strip()
        password = data.get("password", [""])[0]
        if not ssid:
            self._render('<div class="msg err">SSID requis</div>')
            return
        ok, msg = connect(ssid, password)
        css = "ok" if ok else "err"
        text = "Connecté !" if ok else f"Échec : {html.escape(msg)}"
        self._render(f'<div class="msg {css}">{text}</div>')

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer((LISTEN_ADDRESS, PORT), Handler).serve_forever()
