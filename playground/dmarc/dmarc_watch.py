import gzip
import io
import json
import logging
import os
import re
import sys
import zipfile
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header
from ipaddress import IPv4Network, IPv6Network, ip_address
from pathlib import Path

import httpx
import typer
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET
from dotenv import load_dotenv
from imapclient import IMAPClient

PROJECT_DIR = Path(__file__).resolve().parent
STATE_FILE = PROJECT_DIR / "data" / "state.json"
MAX_COMPRESSED = 1 << 20
MAX_XML = 10 << 20
MAX_RECORDS = 10_000
LOOKBACK_DAYS = 30
BLOCKED = ("quarantine", "reject")
VERB = {"reject": "rejected", "quarantine": "quarantined"}
STRICT_SUBJECT = re.compile(r"report[- ]?domain", re.I)

load_dotenv(PROJECT_DIR / ".env")
logger = logging.getLogger("dmarc-watch")
app = typer.Typer(no_args_is_help=True)


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        raise typer.Exit(f"{name} is not set in {PROJECT_DIR / '.env'}", code=1)
    return value


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _child(element, name: str):
    return next((c for c in element if _tag(c) == name), None)


def _part(element, name: str):
    child = _child(element, name)
    return element if child is None else child


def _text(element, name: str) -> str | None:
    child = _child(element, name)
    if child is None or not child.text or not child.text.strip():
        return None
    return child.text.strip()


def _low(element, name: str) -> str | None:
    text = _text(element, name)
    return text.lower() if text else None


def unpack(data: bytes) -> bytes:
    try:
        if data.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                xml = stream.read(MAX_XML + 1)
        elif data.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = [n for n in archive.namelist() if n.lower().endswith(".xml")] or archive.namelist()
                with archive.open(names[0]) as stream:
                    xml = stream.read(MAX_XML + 1)
        else:
            xml = data
    except (OSError, EOFError, zipfile.BadZipFile, RuntimeError) as exc:
        raise ValueError(f"could not unpack: {exc}") from exc
    if len(xml) > MAX_XML:
        raise ValueError("unpacks to more than 10 MiB")
    return xml


def report_xml(raw: bytes) -> bytes | None:
    for part in message_from_bytes(raw).walk():
        if part.is_multipart() or (not part.get_filename() and part.get_content_type().startswith("text/")):
            continue
        data = part.get_payload(decode=True)
        if not isinstance(data, bytes) or not data:
            continue
        name = (part.get_filename() or "").lower()
        if name.endswith((".xml", ".gz", ".zip")) or data.startswith((b"\x1f\x8b", b"PK\x03\x04")):
            if len(data) > MAX_COMPRESSED:
                raise ValueError(f"{name or 'attachment'} is larger than 1 MiB")
            return unpack(data)
    return None


def parse_report(xml: bytes) -> dict:
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, DefusedXmlException) as exc:
        raise ValueError(f"XML not readable: {exc}") from exc
    if _tag(root) != "feedback":
        raise ValueError("not a DMARC report")
    meta, published = _child(root, "report_metadata"), _child(root, "policy_published")
    if meta is None or published is None:
        raise ValueError("no report metadata or published policy")
    rows = [c for c in root if _tag(c) == "record"]
    if len(rows) > MAX_RECORDS:
        raise ValueError(f"more than {MAX_RECORDS} records")
    policy = {
        "domain": _low(published, "domain") or "",
        "p": _low(published, "p"),
        "sp": _low(published, "sp"),
        "pct": _text(published, "pct") or "100",
        "adkim": _low(published, "adkim") or "r",
        "aspf": _low(published, "aspf") or "r",
    }
    records = [_record(row) for row in rows]
    if not policy["domain"]:
        policy["domain"] = next((r["header_from"] for r in records if r["header_from"]), "")
    if not policy["domain"]:
        raise ValueError("names no domain")
    return {
        "domain": policy["domain"],
        "org": _text(meta, "org_name") or "",
        "email": _low(meta, "email") or "",
        "id": _text(meta, "report_id") or "",
        "begin": _epoch(_part(meta, "date_range"), "begin"),
        "end": _epoch(_part(meta, "date_range"), "end"),
        "policy": policy,
        "records": records,
    }


def _epoch(element, name: str) -> str:
    try:
        return datetime.fromtimestamp(int(_text(element, name)), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return datetime(1970, 1, 1, tzinfo=timezone.utc).isoformat()


def _record(element) -> dict:
    row = _part(element, "row")
    evaluated = _part(row, "policy_evaluated")
    auth = []
    for kind, keys in (("dkim", ("domain", "selector", "result")), ("spf", ("domain", "scope", "result"))):
        for result in [c for c in _part(element, "auth_results") if _tag(c) == kind]:
            auth.append({"kind": kind, **{key: _low(result, key) for key in keys}})
    try:
        count = max(1, int(_text(row, "count") or 1))
    except ValueError:
        count = 1
    return {
        "ip": _text(row, "source_ip"),
        "n": count,
        "disposition": _low(evaluated, "disposition") or "",
        "dkim": _low(evaluated, "dkim"),
        "spf": _low(evaluated, "spf"),
        "header_from": _low(_part(element, "identifiers"), "header_from"),
        "auth": auth,
    }


def network(ip: str | None) -> str | None:
    try:
        address = ip_address((ip or "").strip())
    except ValueError:
        return None
    if address.version == 6:
        if not address.ipv4_mapped:
            return str(IPv6Network((address, 48), strict=False))
        address = address.ipv4_mapped
    return str(IPv4Network((address, 24), strict=False))


def policy_key(policy: dict) -> str:
    return f"p={policy['p']} sp={policy['sp'] or policy['p']} pct={policy['pct']} adkim={policy['adkim']} aspf={policy['aspf']}"


def _related(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def _add(groups: dict, key, count: int, index: int) -> None:
    groups.setdefault(key, [0, []])
    groups[key][0] += count
    groups[key][1].append(index)


def rate(report: dict, domains: dict) -> list[tuple[str, list[int]]]:
    """Reasons with the records behind them, judged against what was learned before this run."""
    known = domains.get(report["domain"])
    reasons = []
    if known is None:
        reasons.append((f"new_domain: first report for {report['domain']}", []))
    elif known["policy"] != policy_key(report["policy"]):
        reasons.append((f"policy_changed: {policy_key(report['policy'])} (was {known['policy']})", []))
    networks, selectors = set(known["networks"] if known else ()), set(known["selectors"] if known else ())
    own, broken, new = {}, {}, {}
    for index, record in enumerate(report["records"]):
        net, what = network(record["ip"]), record["disposition"]
        if what in BLOCKED:
            if net in networks:
                _add(own, (net, what), record["n"], index)
            for auth in record["auth"]:
                if auth["kind"] == "dkim" and auth.get("selector") in selectors and auth["result"] != "pass":
                    _add(broken, (auth["selector"], what), record["n"], index)
        elif what == "none" and net is not None and net not in networks:
            _add(new, net, record["n"], index)
    reasons += [(f"own_mail_rejected: {plural(n, 'message')} from {net} {VERB[what]}", rows) for (net, what), (n, rows) in sorted(own.items())]
    reasons += [
        (f"signature_broken: {plural(n, 'message')} with selector {selector} failed verification, {VERB[what]}", rows)
        for (selector, what), (n, rows) in sorted(broken.items())
    ]
    if new:
        listed = ", ".join(f"{net} ({n})" for net, (n, _) in sorted(new.items()))
        reasons.append((f"new_sender: first time seeing {listed} deliver mail as this domain", sorted(i for _, rows in new.values() for i in rows)))
    return reasons


def learn(domains: dict, report: dict) -> None:
    domain = domains.setdefault(report["domain"], {"policy": policy_key(report["policy"]), "networks": [], "selectors": []})
    for record in report["records"]:
        if record["dkim"] != "pass" and record["spf"] != "pass":
            continue
        net = network(record["ip"])
        if net and net not in domain["networks"]:
            domain["networks"].append(net)
        for auth in record["auth"]:
            selector = auth.get("selector")
            if record["dkim"] == "pass" and auth["kind"] == "dkim" and auth["result"] == "pass" and selector and _related(auth.get("domain"), report["domain"]):
                if selector not in domain["selectors"]:
                    domain["selectors"].append(selector)


def load_state() -> dict:
    state = {"seen": [], "reports": {}, "domains": {}, "pending": [], "last_run": None}
    if STATE_FILE.exists():
        state |= json.loads(STATE_FILE.read_text())
    return state


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False))


def _decode(value) -> str:
    if value is None:
        return ""
    text = value.decode("ascii", "replace") if isinstance(value, bytes) else value
    try:
        parts = [part.decode(charset or "ascii", "replace") if isinstance(part, bytes) else part for part, charset in decode_header(text)]
    except Exception:
        return " ".join(text.split())
    return "".join(parts).strip()


class Mailbox:
    """One folder. Bodies are only peeked at, so fetching a mail never reads it: only mark_read does."""

    def __init__(self) -> None:
        self.client = IMAPClient(env("IMAP_HOST"), port=int(env("IMAP_PORT", "993")), use_uid=True, ssl=True, timeout=60)
        self.client.login(env("IMAP_USERNAME"), env("IMAP_PASSWORD"))
        self.client.select_folder(env("IMAP_MAILBOX", "INBOX"), readonly=False)

    def __enter__(self) -> "Mailbox":
        return self

    def __exit__(self, *exc_info) -> None:
        self.client.logout()

    def envelopes(self, since: date, address: str) -> list[tuple[int, str, str]]:
        subject = ["OR", ["SUBJECT", "report domain"], ["SUBJECT", "dmarc"]]
        uids = self.client.search(["SINCE", since, ["OR", ["TO", address], subject]])
        fetched = self.client.fetch(uids, ["ENVELOPE"])
        return [(uid, _decode(fetched[uid][b"ENVELOPE"].message_id) or f"uid:{uid}", _decode(fetched[uid][b"ENVELOPE"].subject)) for uid in uids]

    def raw(self, uid: int) -> bytes:
        return self.client.fetch([uid], ["BODY.PEEK[]"])[uid][b"BODY[]"]

    def mark_read(self, uids: list[int]) -> None:
        self.client.add_flags(uids, [b"\\Seen"], silent=True)


def read_report(raw: bytes, subject: str) -> dict | str | None:
    """The report, a reason when a report could not be read, or None when the mail is no report."""
    try:
        xml = report_xml(raw)
    except ValueError as exc:
        return str(exc)
    if xml is None:
        return "its subject looks like a report, but it carries no report attachment" if STRICT_SUBJECT.search(subject) else None
    try:
        return parse_report(xml)
    except ValueError as exc:
        return f"attachment is not a readable report: {exc}"


def _outcome(disposition: str) -> str:
    return {"none": "delivered", "quarantine": "quarantined", "reject": "rejected"}.get(disposition, "other")


def describe(report: dict, reasons: list[tuple[str, list[int]]]) -> list[str]:
    totals, senders = Counter(), Counter()
    for record in report["records"]:
        totals[_outcome(record["disposition"])] += record["n"]
        senders[network(record["ip"]) or record["ip"] or "?"] += record["n"]
    lines = [
        f"{report['domain']} · {report['org']} <{report['email']}> · {report['end'][:10]} · {plural(totals.total(), 'message')}: "
        f"{totals['delivered']} delivered, {totals['quarantined']} quarantined, {totals['rejected']} rejected",
        f"  {policy_key(report['policy'])} · senders " + ", ".join(f"{net} ({n})" for net, n in senders.most_common(5)),
    ]
    lines += [f"  FLAGGED {text}" for text, _ in reasons]
    for index in sorted({i for _, rows in reasons for i in rows})[:10]:
        record = report["records"][index]
        auth = "; ".join(f"{a['kind']} {a.get('domain') or '?'} {a.get('selector') or a.get('scope') or ''}={a['result']}" for a in record["auth"])
        lines.append(f"    {record['ip']} x{record['n']} {record['disposition']} dkim={record['dkim']} spf={record['spf']}" + (f" [{auth}]" if auth else ""))
    return lines


def mikoshi() -> tuple[httpx.Client, str]:
    client = httpx.Client(base_url=env("MIKOSHI_BASE_URL", "http://localhost:9002"), timeout=30)
    name = env("MIKOSHI_WORKSPACE_NAME", "DMARC")
    existing = [w for w in client.get("/api/workspaces").raise_for_status().json()["workspaces"] if w["name"] == name]
    if not existing:
        existing = [client.post("/api/workspaces", json={"name": name}).raise_for_status().json()]
    return client, existing[0]["id"]


def sync_reports(client: httpx.Client, workspace_id: str, state: dict) -> None:
    months = sorted({report["end"][:7] for report in state["reports"].values()})
    for month in months:
        lines = [json.dumps(report, ensure_ascii=False) for report in state["reports"].values() if report["end"][:7] == month]
        client.put(f"/api/workspaces/{workspace_id}/files/reports/{month}.jsonl", json={"content": "\n".join(lines) + "\n"}).raise_for_status()


def post_chat(client: httpx.Client, workspace_id: str, chat: dict) -> None:
    payload = {"title": chat["title"], "workspace_id": workspace_id, "config": {"model": env("DMARC_AGENT", "dmarc_analyst")}}
    chat_id = client.post("/api/chats", json=payload).raise_for_status().json()["id"]
    # The reply streams for minutes. Opening the stream is enough: mikoshi runs the turn whatever the client does.
    with client.stream("POST", f"/api/chats/{chat_id}/messages", json={"message": chat["body"]}) as response:
        response.raise_for_status()


@app.command()
def check(dry_run: bool = typer.Option(False, "--dry-run", help="Poll and rate, but save nothing, mark nothing read and open no chat.")) -> None:
    """Poll the mailbox once."""
    state = load_state()
    known_before = deepcopy(state["domains"])
    now = datetime.now(timezone.utc)
    if state["last_run"]:
        since = (datetime.fromisoformat(state["last_run"]) - timedelta(days=1)).date()
    else:
        since = (now - timedelta(days=LOOKBACK_DAYS)).date()

    new, unreadable, stored = [], [], []
    with Mailbox() as mailbox:
        for uid, message_id, subject in mailbox.envelopes(since, env("REPORT_ADDRESS")):
            if message_id in state["seen"]:
                continue
            state["seen"].append(message_id)
            result = read_report(mailbox.raw(uid), subject)
            if result is None:
                continue
            if isinstance(result, str):
                unreadable.append(f'"{subject}" · {result}')
                continue
            stored.append(uid)
            key = f"{result['domain']}|{result['org']}|{result['id']}"
            if key in state["reports"]:
                continue
            reasons = rate(result, known_before)
            state["reports"][key] = result | {"verdict": "flagged" if reasons else "clean", "reasons": [text for text, _ in reasons]}
            learn(state["domains"], result)
            # Later reports of the same run are judged against what the earlier ones taught.
            learn(known_before, result)
            new.append((result, reasons))
        if not dry_run:
            mailbox.mark_read(stored)

    if new or unreadable:
        flagged = sum(1 for _, reasons in new if reasons) + len(unreadable)
        verdict = "flagged" if flagged else "clean"
        stamp = now.astimezone().strftime("%Y-%m-%d %H:%M")
        body = [f"[dmarc-watch] {stamp} · {plural(len(new), 'report')} · {verdict}", ""]
        for report, reasons in new:
            body += describe(report, reasons)
        body += [f"unreadable: {text}" for text in unreadable]
        months = sorted({report["end"][:7] for report, _ in new})
        if months:
            body.append("files: " + ", ".join(f"reports/{month}.jsonl" for month in months))
        state["pending"].append({"title": f"DMARC {stamp} · {verdict} · {plural(len(new), 'report')}", "body": "\n".join(body)})
        typer.echo("\n".join(body))
    elif not state["pending"]:
        typer.echo(f"Nothing new since {since}.")
    if dry_run:
        return

    state["last_run"] = now.isoformat()
    save_state(state)
    if not (new or unreadable or state["pending"]):
        return
    try:
        client, workspace_id = mikoshi()
        if new or state["pending"]:
            sync_reports(client, workspace_id, state)
        sent = 0
        while state["pending"]:
            post_chat(client, workspace_id, state["pending"][0])
            state["pending"].pop(0)
            save_state(state)
            sent += 1
        if sent:
            typer.echo(f"Opened {plural(sent, 'chat')} in mikoshi.")
    except httpx.HTTPError as exc:
        logger.error("mikoshi: %s. The chat waits for the next run.", exc)


@app.command()
def replay(
    file: Path = typer.Argument(..., exists=True, readable=True),
    fresh: bool = typer.Option(False, "--fresh", help="Judge as if nothing had been learned."),
) -> None:
    """Rate a saved report attachment (gzip, zip or XML). Writes nothing."""
    try:
        report = parse_report(unpack(file.read_bytes()))
    except ValueError as exc:
        raise typer.Exit(str(exc), code=1) from None
    state = load_state() if STATE_FILE.exists() and not fresh else {}
    typer.echo("\n".join(describe(report, rate(report, state.get("domains", {})))))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    for name in ("httpx", "imapclient"):
        logging.getLogger(name).setLevel(logging.WARNING)
    app()
