"""Push notifications to a phone with ntfy (https://ntfy.sh).

ntfy is a free publish/subscribe service: whoever publishes to a topic reaches every phone that
subscribed to that topic in the ntfy app. There is no account; the topic name is the password,
so it is a long random name (new_topic) and it is kept in this laptop's QSettings only, never in
the repository. Sending needs internet (the laptop's Wi-Fi; the printer cable has none).

Messages are published as JSON to the server root, so titles and text may hold any character.
"""
import json
import re
import secrets
import threading
import urllib.error
import urllib.request

DEFAULT_SERVER = "https://ntfy.sh"
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
TIMEOUT_S = 10


class NotifyError(Exception):
    pass


def new_topic():
    """A topic nobody guesses: 'bep-printer-' + 16 random URL-safe characters."""
    return "bep-printer-" + secrets.token_urlsafe(12)


def check(server, topic):
    """(server, topic) cleaned up, or NotifyError saying what is wrong."""
    server = (server or DEFAULT_SERVER).strip().rstrip("/")
    topic = (topic or "").strip()
    if not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", server):
        raise NotifyError(f"The ntfy server must be a web address such as {DEFAULT_SERVER}.")
    if not TOPIC_RE.fullmatch(topic):
        raise NotifyError("The topic must be 8 to 64 letters, digits, - or _ (use 'New topic').")
    return server, topic


def message(topic, text, title=None, priority=3, tags=()):
    """The JSON body ntfy expects. priority 1 (min) .. 5 (max, also sounds on silent)."""
    body = {"topic": topic, "message": text, "priority": int(priority)}
    if title:
        body["title"] = title
    if tags:
        body["tags"] = list(tags)
    return body


def send(server, topic, text, title=None, priority=3, tags=(), opener=urllib.request.urlopen):
    """Publish one message; raises NotifyError when it did not arrive at the server."""
    server, topic = check(server, topic)
    data = json.dumps(message(topic, text, title, priority, tags)).encode("utf-8")
    req = urllib.request.Request(server, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "touch-path-programmer"})
    try:
        with opener(req, timeout=TIMEOUT_S) as reply:
            status = getattr(reply, "status", 200)
    except urllib.error.HTTPError as e:
        raise NotifyError(f"The ntfy server refused the message (HTTP {e.code}).") from e
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise NotifyError(f"Cannot reach {server} ({reason}). Is the laptop on the internet?") from e
    if not 200 <= status < 300:
        raise NotifyError(f"The ntfy server answered HTTP {status}.")


def send_async(server, topic, text, title=None, priority=3, tags=(), done=None, opener=urllib.request.urlopen):
    """send() in a background thread, so a slow network never blocks the app.
    done(error message or None) is called from that thread."""
    def work():
        try:
            send(server, topic, text, title, priority, tags, opener)
        except NotifyError as e:
            if done:
                done(str(e))
        else:
            if done:
                done(None)
    thread = threading.Thread(target=work, name="ntfy", daemon=True)
    thread.start()
    return thread
