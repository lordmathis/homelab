import gzip
import io
import json
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest

import dmarc_watch
from dmarc_watch import MAX_XML, learn, network, parse_report, rate, read_report, unpack

SAMPLE = (Path(__file__).parent / "fixtures" / "sample.xml").read_bytes()


def packed(how: str) -> bytes:
    if how == "gzip":
        return gzip.compress(SAMPLE)
    if how == "zip":
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("report.xml", SAMPLE)
        return archive.getvalue()
    return SAMPLE


def mail(attachment: bytes, subject: str = "Report domain: example.com Submitter: google.com Report-ID: 1") -> bytes:
    message = EmailMessage()
    message["Subject"] = subject
    message.set_content("Report attached.")
    message.add_attachment(attachment, maintype="application", subtype="octet-stream", filename="report.xml.gz")
    return bytes(message)


def report(*records: dict) -> dict:
    base = parse_report(SAMPLE)
    return base | {"records": list(records)}


def record(**changes: dict) -> dict:
    return parse_report(SAMPLE)["records"][0] | changes


def reasons(report: dict, domains: dict) -> list[str]:
    return [text for text, _ in rate(report, domains)]


@pytest.mark.parametrize("how", ["gzip", "zip", "plain"])
def test_sample_parses_in_every_packing(how: str) -> None:
    parsed = read_report(mail(packed(how)), "Report domain: example.com")
    assert parsed["domain"] == "example.com" and parsed["end"].startswith("2026-11-26T00:00:00")
    assert [r["ip"] for r in parsed["records"]] == ["192.0.2.152", "192.0.2.171"]
    assert parsed["records"][0]["auth"] == [
        {"kind": "dkim", "domain": "example.com", "selector": "selector1", "result": "pass"},
        {"kind": "spf", "domain": "example.com", "scope": "mfrom", "result": "pass"},
    ]
    assert json.loads(json.dumps(parsed)) == parsed


def test_a_report_is_new_once_then_clean() -> None:
    state = {"domains": {}}
    sample = parse_report(SAMPLE)
    assert reasons(sample, state["domains"]) == [
        "new_domain: first report for example.com",
        "new_sender: first time seeing 192.0.2.0/24 (2) deliver mail as this domain",
    ]
    learn(state["domains"], sample)
    assert rate(sample, state["domains"]) == []
    assert state["domains"]["example.com"] == {
        "policy": "p=quarantine sp=quarantine pct=100 adkim=r aspf=r",
        "networks": ["192.0.2.0/24"],
        "selectors": ["selector1"],
    }


def test_within_a_run_something_is_new_only_once() -> None:
    state, known_before = {"domains": {}}, {}
    first = parse_report(SAMPLE)
    later = first | {"id": "later"}
    assert reasons(first, known_before)
    learn(state["domains"], first)
    learn(known_before, first)
    assert rate(later, known_before) == []


def test_rules() -> None:
    state = {"domains": {}}
    learn(state["domains"], parse_report(SAMPLE))
    domains = state["domains"]
    spoof = record(ip="198.51.100.9", disposition="reject", dkim="fail", spf="fail", auth=[{"kind": "dkim", "domain": "example.com", "selector": "other", "result": "fail"}])
    assert rate(report(spoof), domains) == []
    assert reasons(report(record(disposition="reject", dkim="fail", spf="fail")), domains) == ["own_mail_rejected: 1 message from 192.0.2.0/24 rejected"]
    forwarded = record(
        ip="198.51.100.9",
        disposition="quarantine",
        dkim="fail",
        spf="fail",
        auth=[{"kind": "dkim", "domain": "example.com", "selector": "selector1", "result": "fail"}],
    )
    assert reasons(report(forwarded), domains) == ["signature_broken: 1 message with selector selector1 failed verification, quarantined"]
    assert rate(report(record(ip="198.51.100.9", n=3)), domains) == [("new_sender: first time seeing 198.51.100.0/24 (3) deliver mail as this domain", [0])]
    changed = parse_report(SAMPLE) | {"policy": parse_report(SAMPLE)["policy"] | {"p": "none"}}
    assert reasons(changed, domains) == ["policy_changed: p=none sp=quarantine pct=100 adkim=r aspf=r (was p=quarantine sp=quarantine pct=100 adkim=r aspf=r)"]


def test_what_is_not_a_report() -> None:
    assert read_report(b"Subject: lunch\r\n\r\nhi", "lunch") is None
    assert "no report attachment" in read_report(b"Subject: x\r\n\r\nhi", "Report Domain: example.com")
    assert "not a readable report" in read_report(mail(b"this is not xml"), "Report Domain: example.com")
    with pytest.raises(ValueError):
        parse_report(b"<feedback>")
    with pytest.raises(ValueError, match="10 MiB"):
        unpack(gzip.compress(b" " * (MAX_XML + 1)))
    assert network("::ffff:192.0.2.5") == "192.0.2.0/24" and network("nonsense") is None


class FakeMailbox:
    def __init__(self, mails: dict[int, tuple[str, bytes]]) -> None:
        self.mails, self.read = mails, []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass

    def envelopes(self, since, address):
        return [(uid, f"<{uid}>", subject) for uid, (subject, _) in self.mails.items()]

    def raw(self, uid):
        return self.mails[uid][1]

    def mark_read(self, uids):
        self.read += uids


@pytest.mark.parametrize("dry_run, read", [(False, [1, 2]), (True, [])], ids=["run", "dry-run"])
def test_check_marks_read_only_mails_whose_report_is_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool, read: list[int]) -> None:
    report = mail(packed("gzip"))
    mailbox = FakeMailbox({
        1: ("Report domain: example.com", report),
        2: ("Report domain: example.com", report),
        3: ("lunch", b"Subject: lunch\r\n\r\nhi"),
        4: ("Report domain: example.com", mail(b"this is not xml")),
    })
    monkeypatch.setattr(dmarc_watch, "Mailbox", lambda: mailbox)
    monkeypatch.setattr(dmarc_watch, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(dmarc_watch, "mikoshi", lambda: (None, ""))
    monkeypatch.setattr(dmarc_watch, "sync_reports", lambda *args: None)
    monkeypatch.setattr(dmarc_watch, "post_chat", lambda *args: None)
    monkeypatch.setenv("REPORT_ADDRESS", "postmaster@example.com")
    dmarc_watch.check(dry_run=dry_run)
    assert mailbox.read == read
