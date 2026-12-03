"""Sending email from the user's accounts.

* Microsoft 365 accounts: Microsoft Graph /me/sendMail (delegated Mail.Send; a copy is
  kept in Sent Items). People.Read finds recipients by name. Same Entra app and DPAPI
  token cache as the calendar; sign in once with:  jarvis.exe --email-login (Mac: .venv/bin/jarvis)
* Gmail: smtp.gmail.com with a Google app password (needs 2-Step Verification),
  stored encrypted with Windows DPAPI in data/ (on a Mac, in the Keychain); set it with:  --email-login

Nothing is ever sent without the user's yes to a read-back of the exact email: at the
desk through the normal confirmation (voice or HUD); from the car app, Jarvis reads it
back as his reply and the user's next words ("yes" / "no") send or cancel it.
"""

from __future__ import annotations

import logging
import re
import smtplib
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr

import httpx

from ..config import PROJECT_ROOT
from . import ToolRegistry, confirm_action, params
from ..persona import name as _name

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
MAIL_SCOPES = ["Calendars.Read", "Mail.Send", "People.Read", "Mail.Read"]   # asked for at sign-in
# each operation asks only for what it needs, so sending works even before Mail.Read is granted
SEND_SCOPES, PEOPLE_SCOPES, READ_SCOPES = ["Mail.Send"], ["People.Read"], ["Mail.Read"]
# moving mail between folders; asked for only by accounts with allow_moving = true (an automation that files mail away)
MOVE_SCOPES = ["Mail.ReadWrite"]
SECRETS = PROJECT_ROOT / "data"
EMAIL_RX = re.compile(r"^[\w.+'-]+@[\w-]+(\.[\w-]+)+$")
# well-known folders left out of "all folders" (and their subfolders)
SKIP_FOLDERS = ("deleteditems", "junkemail", "drafts", "sentitems", "outbox", "conversationhistory",
                "syncissues", "recoverableitemsdeletions")
FOLDER_CACHE = 600
ALL_FOLDERS_RX = re.compile(r"^(all|every(where| ?thing)?|any|all (of )?(my |the )?(mail ?)?folders?|"
                            r"any folders?|every folders?|all mail)$")
# automated senders: never "waiting on" them for a reply
FYI_ADDR = re.compile(r"(^|[._-])(no-?reply|do-?not-?reply|donotreply|notifications?|mailer-daemon)[._-]?\d*@", re.I)
FOLDER_NOISE = {"the", "my", "folder", "folders", "subfolder", "mail", "email", "emails", "in", "under", "a"}


def folder_words(s: str, drop: bool = True) -> set[str]:
    """'the Invoices folder' -> {'invoice'}; plurals folded so 'invoice' finds 'Invoices'."""
    ws = {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", s.lower())}
    return ws - FOLDER_NOISE if drop else ws


def _cli() -> str:
    from .. import platforms as osx

    return osx.CLI


# ---------------------------------------------------------------- secrets (Gmail app password)
def _secret_path(address: str):
    return SECRETS / f"smtp_{re.sub(r'[^a-z0-9]+', '_', address.lower())}.bin"


def save_password(address: str, password: str) -> None:
    """Kept for this user only: Windows DPAPI in data/, or the macOS Keychain."""
    from .. import platforms as osx

    SECRETS.mkdir(parents=True, exist_ok=True)
    _secret_path(address).write_bytes(osx.protect(password, f"Jarvis mail {address.lower()}"))


def load_password(address: str) -> str | None:
    p = _secret_path(address)
    if not p.exists():
        return None
    from .. import platforms as osx

    return osx.unprotect(p.read_bytes(), f"Jarvis mail {address.lower()}")


# ---------------------------------------------------------------- accounts
class Account:
    def __init__(self, spec: dict, client_id: str):
        self.label = str(spec.get("label") or spec.get("address") or "Gmail")
        self.address = str(spec.get("address", "")).strip()
        self.kind = str(spec.get("type", "microsoft")).lower()
        self.signature = str(spec.get("signature", "")).strip()
        self.display_name = str(spec.get("display_name", "")).strip()
        self.edge_profile = str(spec.get("edge_profile", "")).strip()   # gmail_web: which Edge profile
        names = [self.label, self.address]
        if "@" in self.address:
            names.append(self.address.split("@")[1].split(".")[0])
        names += [str(n) for n in spec.get("names", [])]
        self.names = {_plain(n) for n in names if n}
        # folders whose new mail is announced too (besides the Inbox); ["all"] = every folder
        self.watch = [str(x) for x in spec.get("watch_folders", [])]
        self._folders: list[dict] | None = None
        self._folders_at = 0.0
        self._gate = threading.BoundedSemaphore(3)   # concurrent Graph reads (Outlook throttles above 4)
        self.ms = None
        if self.kind == "microsoft":
            from .calendar import MicrosoftAccount

            self.ms = MicrosoftAccount(client_id, self.label, self.address, spec.get("tenant", ""),
                                       scopes=MAIL_SCOPES + (MOVE_SCOPES if spec.get("allow_moving") else []))

    @property
    def compose_only(self) -> bool:
        """Gmail in the browser: Jarvis fills a compose window, the user clicks Send."""
        return self.kind == "gmail_web"

    def compose(self, to: list[str], subject: str, body: str, cc: list[str]) -> None:
        from urllib.parse import urlencode

        from .music import open_music

        q = {"view": "cm", "fs": "1", "to": ",".join(to), "su": subject, "body": body}
        if cc:
            q["cc"] = ",".join(cc)
        if "@" in self.address:
            q["authuser"] = self.address          # the right Google account if several are signed in
        open_music("https://mail.google.com/mail/?" + urlencode(q), self.edge_profile)

    def ready(self) -> str | None:
        """None if this account can send, else why not."""
        if self.compose_only:
            return None
        if self.ms is not None:
            return None if self.ms.signed_in(SEND_SCOPES) else f"{self.label} isn't signed in for email yet " \
                                                     f"(run {_cli()} --email-login)"
        return None if load_password(self.address) else f"no app password saved for {self.label} " \
                                                         f"(run {_cli()} --email-login)"

    def send(self, to: list[str], subject: str, body: str, cc: list[str]) -> None:
        if self.ms is not None:
            msg = {"subject": subject, "body": {"contentType": "Text", "content": body},
                   "toRecipients": [{"emailAddress": {"address": a}} for a in to],
                   "ccRecipients": [{"emailAddress": {"address": a}} for a in cc]}
            r = httpx.post(f"{GRAPH}/me/sendMail", timeout=30,
                           headers={"Authorization": f"Bearer {self.ms.token(SEND_SCOPES)}"},
                           json={"message": msg, "saveToSentItems": True})
            if r.status_code >= 300:
                raise RuntimeError(f"Microsoft refused: {r.status_code} {r.text[:200]}")
            return
        password = load_password(self.address)
        if not password:
            raise RuntimeError("no app password saved")
        m = EmailMessage()
        m["From"] = formataddr((self.display_name, self.address)) if self.display_name else self.address
        m["To"] = ", ".join(to)
        if cc:
            m["Cc"] = ", ".join(cc)
        m["Subject"] = subject
        m.set_content(body)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(self.address, password)
            s.send_message(m)

    def people(self, name: str) -> list[tuple[str, str]]:
        """(display name, address) for a name, from this Microsoft account's contacts/people."""
        if self.ms is None or not self.ms.signed_in(PEOPLE_SCOPES):
            return []
        try:
            r = httpx.get(f"{GRAPH}/me/people", timeout=15,
                          headers={"Authorization": f"Bearer {self.ms.token(PEOPLE_SCOPES)}"},
                          params={"$search": f'"{name}"', "$top": "6",
                                  "$select": "displayName,scoredEmailAddresses"})
            r.raise_for_status()
        except Exception as e:
            log.warning("people search on %s failed: %s", self.label, e)
            return []
        out = []
        for p in r.json().get("value", []):
            for e in p.get("scoredEmailAddresses") or []:
                if e.get("address"):
                    out.append((p.get("displayName") or e["address"], e["address"]))
                    break
        return out

    # ---------------------------------------------------- reading (Microsoft 365, read-only)
    def can_read(self) -> bool:
        return self.ms is not None and self.ms.signed_in(READ_SCOPES)

    def _get(self, path: str, params: dict | None = None, text_body: bool = False) -> dict:
        h = {"Authorization": f"Bearer {self.ms.token(READ_SCOPES)}"}
        if text_body:
            h["Prefer"] = 'outlook.body-content-type="text"'
        url = path if path.startswith("http") else f"{GRAPH}{path}"     # paging: @odata.nextLink is a full URL
        with self._gate:                         # Outlook allows ~4 requests at a time per mailbox
            for attempt in range(4):
                r = httpx.get(url, headers=h, params=params, timeout=20)
                if r.status_code not in (429, 503) or attempt == 3:
                    break
                try:                             # throttled: wait as told (briefly), then try again
                    wait = min(float(r.headers.get("Retry-After", 1)), 8.0)
                except ValueError:
                    wait = 2.0
                time.sleep(max(0.5, wait))
        r.raise_for_status()
        return r.json()

    def can_move(self) -> bool:
        return self.ms is not None and self.ms.signed_in(MOVE_SCOPES)

    def move(self, message_id: str, folder_id: str) -> str:
        """Move one message to a folder; returns its new id. Raises LookupError if the message is gone."""
        r = httpx.post(f"{GRAPH}/me/messages/{message_id}/move", timeout=30,
                       headers={"Authorization": f"Bearer {self.ms.token(MOVE_SCOPES)}"},
                       json={"destinationId": folder_id})
        if r.status_code == 404:
            raise LookupError("message not found")
        if r.status_code >= 300:
            raise RuntimeError(f"Microsoft refused: {r.status_code} {r.text[:200]}")
        return r.json().get("id", "")

    def unread_count(self) -> int:
        return int(self._get("/me/mailFolders/inbox", {"$select": "unreadItemCount"}).get("unreadItemCount", 0))

    # ---- folders (subfolders included)
    def folders(self, fresh: bool = False) -> list[dict]:
        """Every mail folder at any depth: {id, name, path ('Inbox/Clients'), unread, total, skip}.
        skip = Deleted Items, Junk, Drafts, Sent and the like (left out of "all folders"). Cached 10 min."""
        if not fresh and self._folders is not None and time.monotonic() - self._folders_at < FOLDER_CACHE:
            return self._folders
        skip_ids = set()
        for wk in SKIP_FOLDERS:
            try:
                skip_ids.add(self._get(f"/me/mailFolders/{wk}", {"$select": "id"})["id"])
            except Exception:
                pass                                  # not every mailbox has every well-known folder
        sel = {"$select": "id,displayName,unreadItemCount,totalItemCount,childFolderCount", "$top": "100"}
        out: list[dict] = []

        def walk(url: str, parent: str, skipped: bool, depth: int) -> None:
            data = self._get(url, sel)
            while True:
                for f in data.get("value", []):
                    path = f"{parent}/{f['displayName']}" if parent else f["displayName"]
                    skip = skipped or f["id"] in skip_ids
                    out.append({"id": f["id"], "name": f["displayName"], "path": path, "skip": skip,
                                "unread": int(f.get("unreadItemCount") or 0),
                                "total": int(f.get("totalItemCount") or 0)})
                    if f.get("childFolderCount") and depth < 8:
                        walk(f"/me/mailFolders/{f['id']}/childFolders", path, skip, depth + 1)
                nxt = data.get("@odata.nextLink")
                if not nxt:
                    break
                data = self._get(nxt)

        walk("/me/mailFolders", "", False, 0)
        self._folders, self._folders_at = out, time.monotonic()
        return out

    def find_folder(self, name: str) -> list[dict]:
        """Folders matching a spoken name: 'clients', 'the Invoices folder', 'inbox/clients'.
        An exact name wins; otherwise every folder whose name holds all the words said."""
        want = folder_words(name)
        if not want:
            return []
        fs = [f for f in self.folders() if not f["skip"]] or self.folders()
        squash = lambda s: _plain(s).replace(" ", "")
        hit = [f for f in fs if squash(name) in (squash(f["path"]), squash(f["name"]))
               or folder_words(f["name"]) == want]
        if not hit:
            hit = [f for f in fs if set(want) <= folder_words(f["name"], drop=False)]
        if not hit:                                   # "inbox clients" = the path
            hit = [f for f in fs if set(want) <= folder_words(f["path"], drop=False)]
        return hit

    def folder_path(self, folder_id: str) -> str:
        return next((f["path"] for f in (self._folders or []) if f["id"] == folder_id), "")

    def messages(self, unread_only: bool = True, sender: str = "", limit: int = 8,
                 since: datetime | None = None, folder: str | None = "inbox") -> list[dict]:
        """Messages newest first, from one folder (an id, or 'inbox'), or folder=None for all folders
        except Deleted / Junk / Drafts / Sent. GETs never mark anything as read."""
        sel = ("id,internetMessageId,subject,from,receivedDateTime,bodyPreview,isRead,importance,"
               "hasAttachments,parentFolderId")
        skip = set()
        if folder is None:
            fs = self.folders()
            skip = {f["id"] for f in fs if f["skip"]}
        p: dict = {"$top": str(limit * 2 if folder is None else limit), "$select": sel}
        if sender:
            p["$search"] = f'"from:{sender}"'           # $search can't be combined with $filter/$orderby
        else:
            f = []
            if unread_only:
                f.append("isRead eq false")
            if since:
                f.append(f"receivedDateTime gt {since.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
            if f:
                p["$filter"] = " and ".join(f)      # (Graph rejects $filter on isRead + $orderby; the
            else:                                   #  inbox already comes newest first, sorted below too)
                p["$orderby"] = "receivedDateTime desc"
        out = []
        url = "/me/messages" if folder is None else f"/me/mailFolders/{folder}/messages"
        for m in self._get(url, p).get("value", []):
            if sender and unread_only and m.get("isRead"):
                continue
            if m.get("parentFolderId") in skip:
                continue
            who = (m.get("from") or {}).get("emailAddress") or {}
            out.append({"account": self, "id": m["id"], "msgid": m.get("internetMessageId") or m["id"],
                        "folder": self.folder_path(m.get("parentFolderId", "")),
                        "subject": m.get("subject") or "(no subject)",
                        "from": who.get("name") or who.get("address") or "unknown",
                        "from_address": who.get("address") or "",
                        "received": datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00")).astimezone(),
                        "preview": (m.get("bodyPreview") or "").strip(), "unread": not m.get("isRead"),
                        "important": m.get("importance") == "high", "attachments": bool(m.get("hasAttachments"))})
        out.sort(key=lambda m: m["received"], reverse=True)
        return out[:limit]

    def body(self, message_id: str) -> str:
        m = self._get(f"/me/messages/{message_id}", {"$select": "body"}, text_body=True)
        return ((m.get("body") or {}).get("content") or "").strip()

    def reply(self, message_id: str, comment: str, reply_all: bool = False) -> None:
        """Reply in the thread (Graph adds the quoted original; a copy goes to Sent Items)."""
        r = httpx.post(f"{GRAPH}/me/messages/{message_id}/{'replyAll' if reply_all else 'reply'}", timeout=30,
                       headers={"Authorization": f"Bearer {self.ms.token(SEND_SCOPES)}"},
                       json={"comment": comment})
        if r.status_code >= 300:
            raise RuntimeError(f"Microsoft refused: {r.status_code} {r.text[:200]}")

    def sent(self, since: datetime, until: datetime, limit: int = 40) -> list[dict]:
        """Mail the user sent between two times: {id, subject, to [(name, address)], sent, conversation}."""
        p = {"$top": str(limit), "$orderby": "sentDateTime desc",
             "$select": "id,subject,toRecipients,ccRecipients,sentDateTime,conversationId",
             "$filter": f"sentDateTime ge {since.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ} and "
                        f"sentDateTime le {until.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}
        out = []
        for m in self._get("/me/mailFolders/sentitems/messages", p).get("value", []):
            to = [((r.get("emailAddress") or {}).get("name") or "", (r.get("emailAddress") or {}).get("address") or "")
                  for r in (m.get("toRecipients") or [])]
            out.append({"id": m["id"], "subject": m.get("subject") or "(no subject)", "to": to,
                        "conversation": m.get("conversationId") or "",
                        "sent": datetime.fromisoformat(m["sentDateTime"].replace("Z", "+00:00")).astimezone()})
        return out

    def answered(self, conversation: str, after: datetime) -> bool:
        """Did anyone other than the user write in this conversation after `after`?"""
        p = {"$filter": f"conversationId eq '{conversation}'", "$select": "from,receivedDateTime", "$top": "25"}
        me = self.address.lower()
        for m in self._get("/me/messages", p).get("value", []):
            who = (((m.get("from") or {}).get("emailAddress") or {}).get("address") or "").lower()
            when = datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
            if who and who != me and when > after:
                return True
        return False


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s@.]", " ", str(s).lower()).split())


class Mailer:
    def __init__(self, cfg, reg: ToolRegistry):
        raw = cfg.raw.get("email", {})
        client_id = cfg.raw.get("calendar", {}).get("client_id", "")
        self.reg = reg
        self.accounts = [Account(a, client_id) for a in raw.get("accounts", [])
                         if a.get("address") or str(a.get("type", "")).lower() == "gmail_web"]
        self.contacts = {_plain(k): str(v).strip() for k, v in raw.get("contacts", {}).items()}
        music_profile = str(cfg.raw.get("music", {}).get("edge_profile", ""))
        for a in self.accounts:
            if a.compose_only and not a.edge_profile:
                a.edge_profile = music_profile        # same Edge profile as YouTube Music by default
        self.user = getattr(cfg.assistant, "user_name", "") or ""

    # ---------------------------------------------------- resolving
    def account(self, name: str) -> Account | None:
        n = _plain(name)
        if not n:
            return None
        squash = lambda x: x.replace(" ", "")
        # 1) the whole name ("teamwork hub" = "TeamworkHub"), 2) whole words only
        # ("my personal account" -> "personal"); never parts of words ("framework" holds "work")
        for a in self.accounts:
            if any(squash(n) == squash(x) for x in a.names):
                return a
        said = set(n.split())
        hits = [a for a in self.accounts if any(x.split() and set(x.split()) <= said for x in a.names)]
        return hits[0] if len(hits) == 1 else None

    def recipients(self, spoken: str, acct: Account) -> tuple[list[str], str | None]:
        """(addresses, problem). A problem is a question to ask the user instead of guessing."""
        out = []
        for part in [p.strip() for p in re.split(r"[;,]| and ", spoken or "") if p.strip()]:
            addr = _spoken_address(part)
            if EMAIL_RX.match(addr):
                out.append(addr)
                continue
            key = _plain(part)
            book = [v for k, v in self.contacts.items() if k == key or key in k.split() or k in key.split()]
            if len(set(book)) == 1:
                out.append(book[0])
                continue
            found: dict[str, str] = {}
            for a in [acct] + [x for x in self.accounts if x is not acct]:
                for disp, address in a.people(part):
                    found.setdefault(address.lower(), disp)
                if found:
                    break
            if len(found) == 1:
                out.append(next(iter(found)))
            elif not found:
                return [], f"I couldn't find an email address for {part!r}. Ask the user to spell it out."
            else:
                opts = "; ".join(f"{d} <{a}>" for a, d in list(found.items())[:5])
                return [], f"Several matches for {part!r}: {opts}. Ask the user which one."
        if not out:
            return [], "Who should it go to? Ask the user for the recipient."
        return out, None

    # ---------------------------------------------------- the tool
    def send_email(self, to: str, subject: str, body: str, account: str = "", cc: str = "") -> str:
        if not self.accounts:
            return "Email isn't set up: no accounts in [email] in config.toml."
        acct = self.account(account)
        if acct is None:
            names = ", ".join(a.label for a in self.accounts)
            return (f"NOT SENT: ask the user which account to send from ({names}). "
                    + (f"'{account}' isn't one of them. " if account else "") + "Don't guess.")
        problem = acct.ready()
        if problem:
            return f"NOT SENT: {problem}."
        to_list, problem = self.recipients(to, acct)
        if problem:
            return f"NOT SENT: {problem}"
        cc_list, problem = self.recipients(cc, acct) if cc.strip() else ([], None)
        if problem:
            return f"NOT SENT (cc): {problem}"
        subject = (subject or "").strip() or "(no subject)"
        body = (body or "").strip()
        if acct.signature and acct.signature not in body:
            body = f"{body}\n\n{acct.signature}"
        if acct.compose_only:
            # Gmail in Edge: the filled-in compose window is the review; the user clicks Send
            if getattr(self.reg, "remote", False):
                others = ", ".join(a.label for a in self.accounts if not a.compose_only)
                return (f"NOT SENT: {acct.label} can only be sent from the desk (a compose window on the PC). "
                        f"Offer to send it from {others or 'another account'} instead.")
            try:
                acct.compose(to_list, subject, body, cc_list)
            except Exception as e:
                return f"Couldn't open Gmail: {e}"
            log.warning("gmail compose opened for %s", ", ".join(to_list + cc_list))
            return (f"Opened a Gmail compose window ({acct.label}) to {', '.join(to_list + cc_list)} with the "
                    "subject and text filled in. NOT SENT YET: tell the user to check it and click Send.")
        question = (f"Send this email from {acct.label} to {', '.join(to_list + cc_list)}? "
                    f"Subject: {subject}. It says: {body}")

        def do_send() -> str:
            try:
                acct.send(to_list, subject, body, cc_list)
            except Exception as e:
                log.warning("email from %s failed: %s", acct.address, e)
                return f"The email could not be sent: {e}"
            log.warning("email sent from %s to %s (%d chars)", acct.address, ", ".join(to_list + cc_list), len(body))
            return f"Sent from {acct.label} to {', '.join(to_list + cc_list)}."

        out = confirm_action(self.reg, question, do_send, no_reply="Okay, sir, I won't send it.")
        return "Not sent: the user declined." if out.startswith("Not done") else out

    # ---------------------------------------------------- reading
    def _readers(self, account: str) -> tuple[list[Account], list[str]]:
        """Accounts to read (one, or all), plus notes about ones that can't be read."""
        pool = [self.account(account)] if account and self.account(account) else self.accounts
        readers, notes = [], []
        for a in pool:
            if a.ms is None:
                notes.append(f"{a.label} can't be read: Google Advanced Protection blocks other apps from "
                             "Gmail (offer to open it in the browser with open_gmail)" if len(pool) == 1 else
                             f"{a.label} isn't included: {_name()} can't read Gmail")
            elif not a.can_read():
                notes.append(f"{a.label} isn't signed in for reading yet (run {_cli()} --email-login)")
            else:
                readers.append(a)
        return readers, notes

    # ---------------------------------------------------- what the user actually said
    def _said(self, prev: bool = False) -> str:
        """The user's words this turn (or the turn before, if it was under 3 minutes ago), without the
        time / car notes Jarvis appends."""
        r = self.reg
        if prev:
            if not getattr(r, "prev_turn_text", "") or time.time() - getattr(r, "prev_turn_at", 0) > 180:
                return ""
            text = r.prev_turn_text
        else:
            text = getattr(r, "turn_text", "") or ""
        return text.split("\n\n(")[0].strip()

    def _folders_said(self, text: str) -> list[str]:
        """Mail folder names the user said ('…in the Receipts folder'); only when they said 'folder'."""
        if not re.search(r"\bfolders?\b", text, re.I):
            return []
        said, out = f" {_plain(text)} ", []
        for a in self.accounts:
            if a.ms is None or not a.can_read():
                continue
            try:
                fs = a.folders()
            except Exception:
                continue
            for f in fs:
                name = _plain(f["name"])
                if not f["skip"] and len(name) >= 3 and f" {name} " in said and f["name"] not in out:
                    out.append(f["name"])
        # "Clients" inside "Acme Clients": keep the longest names only
        return [n for n in out if not any(n != m and _plain(n) in _plain(m) for m in out)]

    def _accounts_said(self, text: str) -> list[Account]:
        said = f" {_plain(text)} "
        return [a for a in self.accounts if any(n and f" {n} " in said for n in a.names)]

    def _understand(self, account: str, folder: str) -> tuple[str, list[str]]:
        """The account and folder(s) to check, from the user's own words when they said them: small
        models sometimes pick an account the user never named, or drop the folder they asked about."""
        text = self._said()
        if not text:                                   # called directly (tests, other code): as given
            return account, [folder]
        prev = self._said(prev=True)
        folders = self._folders_said(text)
        bare = text
        for f in folders:                              # "TeamworkHub Clients folder" isn't the account
            bare = re.sub(re.escape(f), " ", bare, flags=re.I)
        said = self._accounts_said(bare)
        named = self.account(account) if account else None
        if len(said) == 1:
            account = said[0].label
        elif said:
            account = account if named in said else ""
        elif named is not None and named not in self._accounts_said(prev):
            account = ""                               # the model picked an account nobody named
        if folders:
            return account, folders
        low = _plain(folder)
        if folder and low not in ("inbox", "the inbox", "my inbox"):
            return account, [folder]
        carried = self._folders_said(prev) if prev and "inbox" not in text.lower() else []
        return account, ([""] + carried) if carried else [folder]

    def wants_check(self, text: str) -> bool:
        """Is this plainly a request to check for (new) email? (Then it's looked up before answering.)"""
        t = text.split("\n\n(")[0].lower()
        if re.search(r"\b(send|write|reply|respond|forward|compose|draft|tell|open)\b", t):
            return False
        if re.search(r"\bread\b", t) or re.search(r"\b(what|which|list)\b.{0,20}\bfolders\b", t):
            return False                                   # read_email / list_mail_folders
        mail = r"\b(e-?mails?|mail|messages?|inbox)\b"
        return bool(re.search(r"\b(check|any|new|unread|got|have|anything|look)\b.*" + mail, t)
                    or re.search(mail + r".*\b(check|new|unread)\b", t))

    def check_email(self, account: str = "", unread_only: bool = True, sender: str = "", limit: int = 6,
                    folder: str = "", **_) -> str:
        """folder: '' = the Inbox (all folders when a sender is given), a folder name (subfolders
        included, e.g. 'Clients' or 'Inbox/Clients'), or 'all' for every folder."""
        account, wanted = self._understand(account, folder)
        return self._check(account, unread_only, sender, limit, wanted)

    def _check(self, account: str, unread_only: bool, sender: str, limit: int, wanted: list[str]) -> str:
        global _last_read
        readers, notes = self._readers(account)
        limit = max(1, min(int(limit or 6), 15))
        lines, found, missing, asked = [], [], [], []
        for a in readers:
            try:
                boxes = []
                for fname in wanted:
                    fname = (fname or "").strip()
                    low = _plain(fname)
                    if low in ("inbox", "the inbox", "my inbox"):
                        fname = ""
                    if ALL_FOLDERS_RX.match(low) or (not fname and sender and len(wanted) == 1):
                        count = sum(f["unread"] for f in a.folders() if not f["skip"])
                        boxes.append((None, f"{a.label}, all folders", count))
                    elif fname:
                        asked.append(fname) if fname not in asked else None
                        hits = a.find_folder(fname)
                        if not hits:
                            missing.append((a, fname))
                        boxes += [(f["id"], f"{a.label} > {f['path']}", f["unread"]) for f in hits[:4]]
                    else:
                        boxes.append(("inbox", a.label, a.unread_count()))
                for fid, where, count in boxes:
                    msgs = a.messages(unread_only=unread_only, sender=sender, limit=limit, folder=fid)
                    what = (f"{count} unread" if not sender else
                            f"{len(msgs)} {'unread ' if unread_only else ''}from {sender}")
                    lines.append(f"{where}: {what}" + (":" if msgs else "."))
                    for m in msgs:
                        found.append(m)
                        flags = ((" [important]" if m["important"] else "")
                                 + (" [attachment]" if m["attachments"] else "")
                                 + (f" [in {m['folder']}]" if fid is None and m.get("folder") else ""))
                        lines.append(f"  {len(found)}. {_ago(m['received'])} from {m['from']}: {m['subject']}"
                                     f"{flags} - {m['preview'][:140]}")
            except Exception as e:
                notes.append(f"{a.label}: couldn't check ({e})")
        _last_read = found
        # a folder in none of the accounts checked (one that's in some of them is just "that account's")
        nowhere = [n for n in asked if sum(1 for _, x in missing if x == n) == len(readers)]
        if nowhere and not lines:
            names = []
            for a in readers:
                try:
                    names.append(f"{a.label}: " + ", ".join(f["path"] for f in a.folders() if not f["skip"]))
                except Exception:
                    pass
            return (f"No folder called {' or '.join(repr(n) for n in nowhere)} in "
                    f"{', '.join(a.label for a in readers)}. The folders are:\n"
                    + "\n".join(names) + "\nAsk the user which one they meant.")
        for n in nowhere:
            notes.append(f"no {n!r} folder in {', '.join(a.label for a in readers)}")
        if not lines and not notes:
            return "No email accounts can be read."
        return ("\n".join(lines + [f"(Note: {n}.)" for n in notes]) +
                "\n\nSummarize briefly: counts per account and folder, then the most relevant senders and "
                "subjects. Offer to read one (read_email with its number).")

    def list_mail_folders(self, account: str = "") -> str:
        readers, notes = self._readers(account)
        out = []
        for a in readers:
            try:
                fs = [f for f in a.folders(fresh=True) if not f["skip"]]
            except Exception as e:
                notes.append(f"{a.label}: couldn't list folders ({e})")
                continue
            busy = [f"{f['path']} ({f['unread']} unread)" for f in fs if f["unread"]]
            quiet = [f["path"] for f in fs if not f["unread"]]
            out.append(f"{a.label}: " + ("; ".join(busy) + ". " if busy else "nothing unread. ")
                       + (f"No unread mail in: {', '.join(quiet)}." if quiet else ""))
        if not out and not notes:
            return "No email accounts can be read."
        return ("\n".join(out + [f"(Note: {n}.)" for n in notes]) + "\n\nAnswer briefly: name the folders "
                "with unread mail and their counts; list the others only if asked.")

    def read_email(self, number: int) -> str:
        if not 1 <= int(number) <= len(_last_read):
            return "That number isn't in the last email list; check email first."
        global _last_opened
        m = _last_read[int(number) - 1]
        _last_opened = m                       # "reply to that"
        try:
            text = m["account"].body(m["id"])
        except Exception as e:
            return f"Couldn't open that email: {e}"
        text = re.sub(r"\n\s*\n+", "\n\n", text)
        cut = text[:3000] + (" …(the rest is cut off)" if len(text) > 3000 else "")
        return (f"From {m['from']} <{m['from_address']}>, {_ago(m['received'])}, to {m['account'].label}. "
                f"Subject: {m['subject']}.\n\n{cut}\n\nRead it out or summarize it as the user asked; skip "
                "signatures, legal footers and quoted earlier messages.")

    def open_gmail(self) -> str:
        g = next((a for a in self.accounts if a.compose_only), None)
        if g is None:
            return "No Gmail account is set up."
        asked = self._said().lower()
        if asked and not re.search(r"\b(g ?mail|google|open|show|pull up|bring up)\b", asked):
            return ("NOT DONE: the user didn't ask to open Gmail (it opened by itself once when they asked "
                    "about another account). Answer what they asked; offer to open Gmail only if it helps.")
        from urllib.parse import urlencode

        from .music import open_music

        q = ("?" + urlencode({"authuser": g.address})) if "@" in g.address else ""
        open_music("https://mail.google.com/mail/u/" + q + "#inbox", g.edge_profile)
        return f"Opened the {g.label} inbox in the browser."


_last_read: list[dict] = []
_last_opened: dict | None = None      # the email read out last (reply_email's default)


def in_quiet_hours(spec: str, now: datetime | None = None) -> bool:
    """'22:00-07:00' -> True between those times (can wrap past midnight). Empty = never quiet."""
    try:
        a, b = [datetime.strptime(x.strip(), "%H:%M").time() for x in spec.split("-")]
    except ValueError:
        return False
    t = (now or datetime.now()).time()
    return (a <= t < b) if a <= b else (t >= a or t < b)


def mail_sentence(account: str, msgs: list[dict]) -> str:
    """What Jarvis says about newly arrived mail (at the desk, and in the car through the app)."""
    if len(msgs) == 1:
        where = msgs[0].get("folder") or ""
        where = f" in {where.split('/')[-1]}" if where and where.lower() != "inbox" else ""
        return f"New email on {account}{where} from {msgs[0]['from']}: {msgs[0]['subject']}"
    senders = ", ".join(dict.fromkeys(m["from"] for m in msgs[-3:]))
    return f"{len(msgs)} new emails on {account}, from {senders}."


# ---------------------------------------------------------------- new-mail announcements for the phone / car
# The same sentence the desk speaks is queued here; the app collects it with its heartbeat (web/remote.py),
# like home alerts. Only what the desk would announce is queued (focus mode holds non-VIP mail; quiet hours
# keep it silent); old ones are dropped so a phone that reconnects after hours isn't flooded.
ALERT_MAX_AGE = 1800
_alerts: list[dict] = []
_alerts_lock = threading.Lock()
_alert_n = 0


def push_alert(account: str, msgs: list[dict], text: str | None = None) -> dict:
    global _alert_n
    with _alerts_lock:
        _alert_n += 1
        a = {"id": f"m-{int(time.time())}-{_alert_n}", "kind": "email", "text": text or mail_sentence(account, msgs),
             "account": account, "count": len(msgs), "at": time.time(),
             "messages": [{"from": m.get("from", ""), "subject": m.get("subject", "")} for m in msgs[-5:]]}
        _alerts.append(a)
        del _alerts[:-50]
    return a


def announce_new_mail(account: str, msgs: list[dict], *, focus=None, notify: str = "speak",
                      quiet_hours: str = "22:00-07:00", publish=lambda event: None, speak=lambda text: None,
                      now: datetime | None = None) -> str | None:
    """New mail from the watcher: every message to the HUD; then, by the desk's rules, one spoken sentence at the
    desk and the same sentence queued for the phone / car app. Focus mode holds non-VIP mail (VIPs still come
    through), quiet hours stay silent, and notify other than 'speak' only shows it. Returns what was said."""
    say = focus.hold(account, msgs) if focus is not None else msgs
    for m in msgs:
        publish({"type": "mail", "account": account, "from": m["from"], "subject": m["subject"],
                 "held": m not in say})
    if not say or notify != "speak" or in_quiet_hours(quiet_hours, now):
        return None
    text = mail_sentence(account, say)
    push_alert(account, say, text)
    speak(text)
    return text


def take_alerts(now: float | None = None) -> list[dict]:
    """The queued new-mail announcements not older than ALERT_MAX_AGE (each delivered once)."""
    now = time.time() if now is None else now
    with _alerts_lock:
        out = [a for a in _alerts if now - a["at"] <= ALERT_MAX_AGE]
        _alerts.clear()
    return out


def _ago(t: datetime) -> str:
    now = datetime.now().astimezone()
    mins = int((now - t).total_seconds() // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min ago"
    if t.date() == now.date():
        return t.strftime("%I:%M %p").lstrip("0")
    if (now.date() - t.date()).days == 1:
        return "yesterday " + t.strftime("%I:%M %p").lstrip("0")
    return t.strftime("%a %b %d").replace(" 0", " ")


ANNOUNCED_PATH = PROJECT_ROOT / "data" / "announced_mail.json"


class AnnouncedLog:
    """Emails already announced (by account + Internet message id, which survives moving folders),
    plus each account's last check time. Kept in data/ so a restart never repeats an alert;
    entries older than `keep_days` are dropped."""

    def __init__(self, path=ANNOUNCED_PATH, keep_days: int = 30):
        import json

        self.path, self.keep = path, timedelta(days=keep_days)
        self._lock = threading.Lock()
        self.seen: dict[str, str] = {}
        self.checked: dict[str, str] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.seen, self.checked = dict(data.get("announced", {})), dict(data.get("checked", {}))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("announced-mail log unreadable (%s); starting a new one", e)

    @staticmethod
    def key(address: str, msg: dict) -> str:
        return f"{address.lower()}|{msg.get('msgid') or msg['id']}"

    def has(self, address: str, msg: dict) -> bool:
        return self.key(address, msg) in self.seen

    def add(self, address: str, msgs: list[dict], now: datetime) -> None:
        with self._lock:
            for m in msgs:
                self.seen[self.key(address, m)] = now.isoformat(timespec="seconds")

    def last_check(self, address: str) -> datetime | None:
        t = self.checked.get(address.lower())
        try:
            return datetime.fromisoformat(t) if t else None
        except ValueError:
            return None

    def set_check(self, address: str, now: datetime) -> None:
        with self._lock:
            self.checked[address.lower()] = now.isoformat(timespec="seconds")

    def save(self, now: datetime) -> None:
        import json

        with self._lock:
            cutoff = now - self.keep
            self.seen = {k: v for k, v in self.seen.items()
                         if datetime.fromisoformat(v) >= cutoff}
            data = {"announced": self.seen, "checked": self.checked}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save the announced-mail log: %s", e)


class MailWatcher(threading.Thread):
    """Checks the readable accounts every `interval` seconds and calls on_new(account, messages) with
    unread messages not announced before, oldest first (nothing is marked read). Every announced
    email is recorded in an AnnouncedLog, so it's never announced twice -- not on later checks
    while it stays unread, and not after a restart."""

    OVERLAP = timedelta(minutes=10)    # re-look a little before the last check (late-arriving mail)
    CATCH_UP = timedelta(hours=2)      # after downtime, announce at most this far back

    def __init__(self, mailer: Mailer, on_new, interval: float = 120, announced: AnnouncedLog | None = None):
        super().__init__(daemon=True, name="mail-watcher")
        self.mailer, self.on_new, self.interval = mailer, on_new, interval
        self.announced = announced if announced is not None else AnnouncedLog()
        self._stop = threading.Event()

    def check(self) -> None:
        now = datetime.now().astimezone()
        for a in self.mailer.accounts:
            if a.ms is None:
                continue
            try:
                if not a.can_read():
                    continue
                last = self.announced.last_check(a.address)
                if last is None:     # very first look: mail already there isn't "new" -- log it silently
                    old = self._look(a, now - self.OVERLAP)
                    self.announced.add(a.address, old, now)
                    self.announced.set_check(a.address, now)
                    continue
                since = max(last - self.OVERLAP, now - self.CATCH_UP)
                msgs = self._look(a, since)
                self.announced.set_check(a.address, now)   # only after a successful look
                new = [m for m in msgs if not self.announced.has(a.address, m)]
                if new:
                    self.announced.add(a.address, new, now)    # logged first: never repeated, even on error
                    self.on_new(a, sorted(new, key=lambda m: m["received"]))
            except Exception as e:
                log.warning("mail check on %s failed: %s", a.label, e)
        self.announced.save(now)

    @staticmethod
    def _look(a: Account, since: datetime) -> list[dict]:
        """Unread mail since `since` in the Inbox and the account's watch_folders (["all"] = everywhere)."""
        if any(ALL_FOLDERS_RX.match(_plain(w)) for w in a.watch):
            return a.messages(unread_only=True, limit=25, since=since, folder=None)
        msgs = a.messages(unread_only=True, limit=25, since=since)
        if a.watch:
            seen = {m["msgid"] for m in msgs}
            ids = []
            for w in a.watch:
                hits = a.find_folder(w)
                if not hits:
                    log.warning("watch folder %r not found in %s", w, a.label)
                ids += [f["id"] for f in hits if f["id"] not in ids]
            for fid in ids:
                for m in a.messages(unread_only=True, limit=25, since=since, folder=fid):
                    if m["msgid"] not in seen:
                        seen.add(m["msgid"])
                        msgs.append(m)
        return msgs

    def run(self) -> None:
        while not self._stop.is_set():
            self.check()
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()


def _spoken_address(s: str) -> str:
    """'sam at example dot com' -> 'sam@example.com' (only if it then looks like an address)."""
    t = s.strip().strip(".").lower()
    if "@" in t and " " not in t:
        return t
    t = re.sub(r"\s+at\s+", "@", t)
    t = re.sub(r"\s*\bdot\b\s*", ".", t)
    t = t.replace(" ", "") if "@" in t else t
    return t


def register(reg: ToolRegistry, cfg) -> None:
    raw = cfg.raw.get("email", {})
    if not raw.get("enabled", True) or not raw.get("accounts"):
        return
    m = Mailer(cfg, reg)
    labels = ", ".join(f"'{a.label}'" for a in m.accounts)
    reg.add(
        "send_email",
        "Send an email from one of the user's accounts (" + labels + "). account = which one; if the user "
        "didn't say, call with account empty and ask them. to = names or addresses (comma-separated); names "
        "are looked up in the user's contacts. Write subject and body as the user would write them (first "
        "person, plain text, no placeholders); keep the user's wording when they dictate. The user always "
        "hears a read-back and must say yes before anything is sent"
        + ("; " + ", ".join(f"'{a.label}'" for a in m.accounts if a.compose_only)
           + " instead opens a filled-in compose window for the user to check and send (desk only)"
           if any(a.compose_only for a in m.accounts) else "") + ".",
        params({
            "to": {"type": "string"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
            "account": {"type": "string", "description": "Which account to send from"},
            "cc": {"type": "string"},
        }, ["to", "subject", "body"]),
        m.send_email,
    )
    readable = [a.label for a in m.accounts if a.ms is not None]
    if readable:
        reg.add(
            "check_email",
            "Check the user's email (read-only, nothing is marked as read): unread counts and the newest "
            "messages per account (" + ", ".join(f"'{x}'" for x in readable) + "). account = one of them ONLY if "
            "the user named it; otherwise empty (all accounts). folder = a mail folder or subfolder by name as the user said it ('Clients', "
            "'Invoices', 'Inbox/Clients'), 'all' for every folder, or empty for the Inbox. sender = only "
            "mail from this person (searches all folders unless a folder is given). unread_only=false to "
            "include read mail. Gmail can't be read (offer open_gmail).",
            params({"account": {"type": "string"}, "unread_only": {"type": "boolean"},
                    "sender": {"type": "string"}, "limit": {"type": "integer"},
                    "folder": {"type": "string"}}),
            m.check_email,
        )
        reg.add(
            "list_mail_folders",
            "List the mail folders and subfolders of the user's email accounts with their unread counts "
            "('what folders do I have', 'which folders have unread mail'). account = one, or empty for all.",
            params({"account": {"type": "string"}}),
            m.list_mail_folders,
        )
        reg.add(
            "read_email",
            "Read one email from the last check_email list by its number (the full text, for reading out "
            "or summarizing).",
            params({"number": {"type": "integer"}}, ["number"]),
            m.read_email,
        )
    if any(a.compose_only for a in m.accounts):
        reg.add("open_gmail", "Open the user's Gmail inbox in the browser on the PC, only when the user asks to "
                "open Gmail (you can't read Gmail directly).", params({}), m.open_gmail)
    reg.mailer = m


def login_all(cfg) -> None:
    """jarvis.exe --email-login: Microsoft sign-in with send permission, Gmail app passwords."""
    import getpass

    raw = cfg.raw.get("email", {})
    client_id = cfg.raw.get("calendar", {}).get("client_id", "")
    for spec in raw.get("accounts", []):
        a = Account(spec, client_id)
        if a.compose_only:
            print(f"[{a.label}] Gmail in Edge: nothing to set up ({_name()} fills a compose window, you click Send).")
            continue
        if a.ms is not None:
            if a.ms.signed_in():
                print(f"[{a.label}] already signed in for email ({a.address}).")
                continue
            try:
                print(f"[{a.label}] signed in as {a.ms.login()}; {_name()} can now send email from it.")
            except Exception as e:
                print(f"[{a.label}] sign-in failed: {e}")
        else:
            if load_password(a.address):
                print(f"[{a.label}] app password already saved for {a.address}.")
                continue
            print(f"\n[{a.label}] Gmail {a.address}: create an app password at "
                  "https://myaccount.google.com/apppasswords (needs 2-Step Verification),\n"
                  "then paste it here (input is hidden; spaces are fine).")
            pw = getpass.getpass("  App password: ").replace(" ", "").strip()
            if not pw:
                print("  skipped.")
                continue
            try:
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                    s.login(a.address, pw)
            except Exception as e:
                print(f"  Gmail refused that password: {e}")
                continue
            save_password(a.address, pw)
            print(f"  Saved (encrypted for this Windows user). {_name()} can now send from {a.address}.")
