"""Windows Task Scheduler integration: runs `app.py --check` in the background every N hours."""
import os
import subprocess
import sys

TASK_NAME = "Game Sales Tracker - price check"
BASE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(BASE, "app.py")


def _pythonw():
    exe = sys.executable
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return cand if os.path.exists(cand) else exe


def _ps(script, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-Command", script], capture_output=True, text=True, env=env, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def install(hours=4):
    """Create (or replace) the scheduled task. Runs as the current user, only while logged on,
    so notifications appear on your desktop. Catches up on missed runs after sleep/shutdown."""
    hours = max(1, min(24, int(hours)))
    script = r"""
$action  = New-ScheduledTaskAction -Execute $env:GST_EXE -Argument ('"' + $env:GST_APP + '" --check') -WorkingDirectory $env:GST_DIR
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours ([int]$env:GST_HOURS))
$logon   = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$logon.Delay = 'PT3M'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $env:GST_TASK -Action $action -Trigger @($trigger, $logon) -Settings $settings -Principal $principal -Description 'Checks your game wishlist prices and shows a notification when a game hits your target price.' -Force | Out-Null
"ok"
"""
    code, out, err = _ps(script, {"GST_EXE": _pythonw(), "GST_APP": APP, "GST_DIR": BASE,
                                  "GST_HOURS": str(hours), "GST_TASK": TASK_NAME})
    if code != 0 or "ok" not in out:
        raise RuntimeError(err or out or "Could not create the scheduled task")
    return status()


def uninstall():
    _ps("Unregister-ScheduledTask -TaskName $env:GST_TASK -Confirm:$false -ErrorAction SilentlyContinue",
        {"GST_TASK": TASK_NAME})
    return status()


def status():
    code, out, _ = _ps(r"""
$t = Get-ScheduledTask -TaskName $env:GST_TASK -ErrorAction SilentlyContinue
if (-not $t) { 'none'; exit }
$i = $t | Get-ScheduledTaskInfo
$rep = ($t.Triggers | Where-Object { $_.Repetition.Interval } | Select-Object -First 1).Repetition.Interval
"$($t.State)|$($i.NextRunTime.ToString('s'))|$($i.LastRunTime.ToString('s'))|$rep"
""", {"GST_TASK": TASK_NAME})
    if code != 0 or not out or out == "none":
        return {"installed": False}
    state, nxt, last, rep = (out.splitlines()[-1].split("|") + ["", "", "", ""])[:4]
    hours = None
    if rep.startswith("PT") and rep.endswith("H"):
        try:
            hours = int(rep[2:-1])
        except ValueError:
            pass
    elif rep == "P1D":
        hours = 24
    return {"installed": True, "state": state, "next_run": nxt or None,
            "last_run": last if last and not last.startswith("1999") else None, "hours": hours}
