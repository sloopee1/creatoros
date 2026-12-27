"""The page a person sees when Google sends them back after a channel connection: what happened, in plain words, and
what to do next. It changes nothing; the connection code has already decided and recorded the outcome."""
from __future__ import annotations

NOTHING = "Nothing was connected, and nothing was changed on YouTube."
# (a piece of the recorded reason, the heading, what it means and what to do). The first match wins.
PLAIN = [
    ("access_denied", "Google did not give access", "Either Cancel was pressed, or this Google account is not on the test-user list in Google Cloud."
     " Press Connect again, pick {name}'s own Google account, and press Continue on every screen."),
    ("took too long", "The sign-in took too long", "Google's page has to be finished within 15 minutes. Press Connect and go through it again."),
    ("missing or altered", "This page was opened without a sign-in", "It only works straight after Google sends you back. Start from the Connect button on Analytics."),
    ("another workspace", "This sign-in is not yours to finish", "It was started by someone else, or you are not the owner here. The owner has to press Connect."),
    ("no pending", "This sign-in was already used", "The page was reloaded, or a newer sign-in replaced it. Look at Analytics first: {name} may already be connected."),
    ("already linked", "That YouTube channel belongs to another channel here", "The channel you picked is already connected under a different name in CreatorOS."
     " Press Connect again and pick {name}."),
    ("does not own its videos", "That was the wrong channel", "The YouTube channel you picked does not hold {name}'s videos. CreatorOS handed the access back. Press Connect again and pick {name}."),
    ("no YouTube channel", "That Google account has no YouTube channel", "Create the {name} channel on YouTube first, signed in to its own Google account. Then press Connect again."),
    ("different YouTube channel", "That was the wrong channel", "You picked a different YouTube channel. CreatorOS handed the access back. Press Connect again and pick {name}."),
    ("missing offline access", "Google left out part of the access", "CreatorOS could not stay connected, so it handed the access back. Press Connect again."),
    ("instead of", "Google gave the wrong permissions", "CreatorOS needs exactly the two permissions it asks for, so it handed the access back."
     " Press Connect again and leave both boxes ticked."),
    ("refused the code", "Google did not accept the sign-in", "The sign-in had run out or was already used. Press Connect again."),
    ("not configured", "Google sign-in is not set up on this PC", "The Google client file has not been added. Run SETUP.cmd with the client file in the folder, then try again."),
    ("could not be reached", "Google could not be reached", "Check the internet connection, then press Connect again."),
    ("quota", "YouTube's daily limit is used up", "Try again tomorrow after about 7 pm Sydney time."),
]


def words(name: str | None, error: str | None, publish: bool = False, locked: bool = True) -> tuple[str, str, str]:
    """(heading, text, tone) for one outcome. An outcome nobody has written words for still says what to do."""
    who = name or "the channel"
    if error is None:
        if publish:
            return (f"{who} is connected for uploading", "Publishing is still locked, so CreatorOS cannot upload anything." if locked else
                    "Publishing is unlocked. Every upload still needs your consent for that video.", "ok" if locked else "warn")
        return (f"{who} is connected to YouTube", "CreatorOS can now read its videos and figures. It cannot upload, change or delete anything."
                " Open Analytics and press Fetch now to bring the figures in. YouTube's detailed figures run 2 to 3 days behind.", "ok")
    for bit, title, text in PLAIN:
        if bit in error:
            return title, f"{text.format(name=who)} {NOTHING}", "bad"
    return "The connection did not work", f"Press Connect and try again. If it happens twice, tell Claude; the exact reason is saved under Channels, {who}. {NOTHING}", "bad"


def body(channel: dict | None, error: str | None, *, owner: bool, publish: bool = False, locked: bool = True) -> str:
    from .ui import components as U
    name = channel["name"] if channel else None
    title, text, tone = words(name, error, publish, locked)
    acts = U.button("Open Analytics", ic="chart-line", kind="primary" if error is None else "", href="/measure")
    if error is not None and channel and owner and not publish and "not configured" not in error:
        acts = connect_button(channel) + acts
    return U.header(title, eyebrow="YouTube connection") + U.callout("Connected" if error is None else "Not connected", text, tone=tone) + \
        U.raw(f'<div class="row" style="display:flex;gap:8px;margin-top:16px">{acts}</div>')


def connect_button(channel: dict, size: str = "") -> str:
    from .ui import components as U
    return U.button(f"Connect {channel['name']} to YouTube", ic="link", kind="primary", size=size, act=f"/api/v1/channels/{channel['id']}/youtube/connect",
                    body={}, go="consent_url", done="Opening Google", title=f"Read-only. At Google, pick {channel['name']}'s own account.")
