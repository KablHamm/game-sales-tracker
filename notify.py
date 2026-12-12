"""Notifications: Windows toasts (driven through PowerShell) and phone push via ntfy (https://ntfy.sh)."""
import base64
import json
import pathlib
import secrets
import subprocess
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape, quoteattr

# Windows PowerShell's AppUserModelID: lets an unpackaged script show toasts.
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def toast(title, body, url=None):
    """Show a Windows notification. Clicking it (or the button) opens `url` in the browser."""
    launch = f" activationType=\"protocol\" launch={quoteattr(url)}" if url else ""
    actions = (f"<actions><action content=\"Open store page\" activationType=\"protocol\" "
               f"arguments={quoteattr(url)}/></actions>") if url else ""
    icon = pathlib.Path(__file__).resolve().parent / "web" / "icon.png"
    logo = f"<image placement=\"appLogoOverride\" src={quoteattr(icon.as_uri())}/>" if icon.exists() else ""
    # "reminder" keeps the toast on screen until dismissed; it needs a button, so only with a url
    scenario = " scenario=\"reminder\"" if url else ""
    xml = (f"<toast{launch}{scenario}><visual><binding template=\"ToastGeneric\">"
           f"<text>{escape(title)}</text><text>{escape(body)}</text>{logo}"
           f"<text placement=\"attribution\">Wishlist</text>"
           f"</binding></visual>{actions}<audio src=\"ms-winsoundevent:Notification.Default\"/></toast>")
    xml_b64 = base64.b64encode(xml.encode("utf-8")).decode("ascii")
    script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml([System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{xml_b64}')))
$t = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($t)
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                    "-EncodedCommand", encoded],
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60, check=False,
                   capture_output=True)


# --------------------------------------------------------------------------- phone (ntfy)
DEFAULT_NTFY_SERVER = "https://ntfy.sh"


def new_topic():
    """A long random topic name. Anyone who knows it could read your alerts, so it must be unguessable."""
    return "game-sales-" + secrets.token_urlsafe(15).replace("_", "x").replace("-", "y")


def phone(topic, title, body, url=None, server=DEFAULT_NTFY_SERVER, priority=4):
    """Send a push notification to the ntfy app on your phone. Tapping it opens `url`."""
    if not topic:
        raise ValueError("No phone topic set up")
    msg = {"topic": topic, "title": title, "message": body, "priority": priority, "tags": ["video_game"]}
    if url:
        msg["click"] = url
        msg["actions"] = [{"action": "view", "label": "Open store page", "url": url}]
    req = urllib.request.Request((server or DEFAULT_NTFY_SERVER).rstrip("/") + "/",
                                 data=json.dumps(msg).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "GameSalesTracker/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


# --------------------------------------------------------------------------- phone (web app push)
def web_push(subscriptions, title, body, url, vapid_private_key, app_url):
    """Send a browser push notification to each subscribed phone. Needs the `pywebpush` package
    (installed by the GitHub Actions workflow). Returns (sent_count, expired_endpoints, errors)."""
    from pywebpush import WebPushException, webpush

    payload = json.dumps({"title": title, "body": body, "url": url or app_url})
    # VAPID "sub" must be a contact: an https origin (no path) is allowed and avoids publishing an email
    parts = urllib.parse.urlsplit(app_url or "https://github.com")
    contact = f"https://{parts.hostname}"
    sent, expired, errors, errors_detail = 0, set(), [], []
    for sub in subscriptions:
        try:
            webpush(subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]}, data=payload,
                    vapid_private_key=vapid_private_key, ttl=86400,
                    vapid_claims={"sub": contact})
            sent += 1
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            reason = ""
            try:
                reason = (e.response.text or "").strip().replace("\n", " ")[:160]
            except Exception:
                pass
            if status in (404, 410):  # the push service says this subscription no longer exists
                expired.add(sub["endpoint"])
                errors_detail.append(f"{status} {reason}".strip())
            else:
                errors.append(f"Web push: {status or e} {reason}".strip())
    web_push.last_expired_reasons = errors_detail
    return sent, expired, errors
