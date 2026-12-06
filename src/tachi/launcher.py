"""`manhwa`: one command, from any folder, that makes sure the tachi server is running in the
background and opens the app.

    manhwa            start the server if needed, open the app in your browser
    manhwa phone      show the link + QR code for your phone
    manhwa status     is it running? where?
    manhwa stop       stop the background server
    manhwa restart    restart it (e.g. after updating tachi)
    manhwa log        show the server log
    manhwa check      refresh the source list and test every source now (it also runs by itself weekly)
    manhwa autostart on|off   start the server automatically when you log in (macOS)
    manhwa <anything else>    passed to the tachi CLI, e.g. `manhwa solo leveling`, `manhwa updates`
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from .config import data_dir

PORT = int(os.environ.get("TACHI_PORT", "8765"))
LABEL = "com.tachi.serve"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _pid_file() -> Path:
    return data_dir() / "server.pid"


def _log_file() -> Path:
    return data_dir() / "server.log"


def _running() -> bool:
    """True if a tachi server answers on PORT (whoever started it)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/manifest.webmanifest", timeout=1.5) as r:
            return b"tachi" in r.read(2000)
    except Exception:  # noqa: BLE001
        return False


def _port_busy() -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _serve_cmd() -> list[str]:
    return [sys.executable, "-c", "from tachi.cli import run; run()", "serve", "--port", str(PORT)]


def start(quiet: bool = False) -> bool:
    if _running():
        return True
    if _port_busy():
        print(f"Port {PORT} is used by another program. Pick another with TACHI_PORT=8790 manhwa", file=sys.stderr)
        return False
    data_dir().mkdir(parents=True, exist_ok=True)
    log = open(_log_file(), "ab", buffering=0)
    log.write(f"\n--- started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n".encode())
    proc = subprocess.Popen(_serve_cmd(), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    _pid_file().write_text(str(proc.pid))
    if not quiet:
        print("Starting tachi in the background…", end="", flush=True)
    for _ in range(60):
        if _running():
            if not quiet:
                print(" ready.")
            return True
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    print(f"\nThe server didn't start. Last lines of {_log_file()}:", file=sys.stderr)
    print("".join(_log_file().read_text(errors="replace").splitlines(True)[-15:]), file=sys.stderr)
    return False


def stop() -> None:
    if PLIST.exists():
        subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    pid = _pid_file().read_text().strip() if _pid_file().exists() else ""
    if pid.isdigit():
        try:
            os.kill(int(pid), signal.SIGINT)  # serve() handles Ctrl-C and shuts down cleanly
        except ProcessLookupError:
            pass
    for _ in range(40):
        if not _running():
            break
        time.sleep(0.2)
    _pid_file().unlink(missing_ok=True)
    print("Stopped." if not _running() else f"Something else is still serving tachi on port {PORT}.")


def _links() -> tuple[str, list[str]]:
    from .web.server import access_key, has_password, lan_addresses

    key = access_key()
    # with a password set, phone links carry no key: the app asks for the password once per device
    lan_q = "" if has_password() else f"?key={key}"
    return f"http://127.0.0.1:{PORT}/?key={key}", [f"http://{h}:{PORT}/{lan_q}" for h in lan_addresses()]


def phone() -> None:
    local, lan = _links()
    if not lan:
        print("No network address found: is Wi-Fi on?")
        return
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(lan[0])
        qr.print_ascii(invert=True)
    except Exception:  # noqa: BLE001
        pass
    print("On your phone (same Wi-Fi), open:")
    for u in lan:
        print("  " + u)
    from .web.server import has_password
    if has_password():
        print("It asks for your tachi password the first time (change it with `tachi password`).")
    print("iPhone: Safari → Share → Add to Home Screen.")
    print("Offline reading (downloads): in the app, Settings → Offline reading → Set up.")


def autostart(on: bool) -> None:
    if sys.platform != "darwin":
        print("autostart is only set up for macOS. On Linux, add `manhwa start` to your session startup.")
        return
    if not on:
        if PLIST.exists():
            subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
            PLIST.unlink()
        print("Autostart off.")
        return
    stop() if _running() else None
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    args = "".join(f"<string>{a}</string>" for a in _serve_cmd())
    PLIST.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array>{args}</array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{_log_file()}</string>
  <key>StandardErrorPath</key><string>{_log_file()}</string>
  <key>EnvironmentVariables</key><dict><key>PYTHONUNBUFFERED</key><string>1</string></dict>
</dict></plist>
""")
    subprocess.run(["launchctl", "load", str(PLIST)], check=False)
    for _ in range(40):
        if _running():
            break
        time.sleep(0.25)
    print(f"Autostart on: tachi now runs in the background whenever you're logged in ({PLIST}).")


def weekly_check() -> None:
    """Every few days (config `auto_check_days`, default 7) refresh the source list and test the
    sources, in the background. Shows the result of the last one once it has finished."""
    from . import maintenance
    try:
        line = maintenance.take_unseen_summary()
        if line:
            print(line + " Details: tachi doctor, or " + str(maintenance.log_path()))
        if maintenance.due() and maintenance.start_background():
            print("Running the weekly check in the background: refreshing the source list and testing sources.")
    except Exception as e:  # noqa: BLE001 - never stand between you and the app
        print(f"(weekly check skipped: {e})", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    cmd = args[0] if args else "open"
    if cmd in ("open", "start"):
        if not start():
            sys.exit(1)
        local, lan = _links()
        if cmd == "open":
            webbrowser.open(local)
            print(f"Opened {local.split('?')[0]} in your browser.")
        if lan:
            print(f"Phone: {lan[0]}   (`manhwa phone` for a QR code)")
        weekly_check()
    elif cmd == "phone":
        if start(quiet=True):
            phone()
    elif cmd == "status":
        if _running():
            local, lan = _links()
            auto = " (autostart on)" if PLIST.exists() else ""
            print(f"Running{auto} on port {PORT}.\n  This computer: {local}" + "".join(f"\n  Phone: {u}" for u in lan))
        else:
            print("Not running. Start it with: manhwa")
    elif cmd == "stop":
        stop()
    elif cmd == "restart":
        stop()
        if start():
            print("Restarted.")
    elif cmd == "check":
        from . import maintenance
        if maintenance.running():
            print("A check is already running in the background. Follow it with: tail -f " + str(maintenance.log_path()))
        else:
            maintenance.run()
    elif cmd == "log":
        f = _log_file()
        print(f.read_text(errors="replace")[-6000:] if f.exists() else "No log yet.")
    elif cmd == "autostart":
        if len(args) < 2 or args[1] not in ("on", "off"):
            print("Usage: manhwa autostart on|off")
            sys.exit(2)
        autostart(args[1] == "on")
    elif cmd in ("-h", "--help", "help"):
        print(__doc__.strip())
    else:  # everything else is the regular tachi CLI
        from .cli import run

        sys.argv = ["tachi", *args]
        run()


if __name__ == "__main__":
    main()
