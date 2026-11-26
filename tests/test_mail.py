import os
import subprocess
import sys

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.formats import mail as M
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "mail")


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def section(rep, title):
    return dict(rep.markdown_sections)[title]


def test_rfc2047_addresses_params_dates():
    assert M.decode_words("=?utf-8?B?0J/RgNC40LLQtdGC?= =?utf-8?Q?_=D0=BC=D0=B8=D1=80?= x =?iso-8859-1?q?caf=E9?=") == "Привет мир x café"
    # a multi-byte character split across two adjacent encoded words
    assert M.decode_words("=?utf-8?B?0J8=?= =?utf-8?B?0YA=?=") == "Пр"
    a = M.parse_addresses('"Smith, John" <j@x.com>, =?utf-8?Q?Art=C3=A9m?= <a@q0id.com>, bob@x (Bob B), team: c@d, e@f;, <g@h>')
    assert [(x["name"], x["address"]) for x in a] == [("Smith, John", "j@x.com"), ("Artém", "a@q0id.com"), ("Bob B", "bob@x"),
                                                     ("", "c@d"), ("", "e@f"), ("", "g@h")]
    assert a[3]["group"] == "team"
    main, p = M.parse_params("attachment; filename*0*=utf-8''%D0%BF%D1%80; filename*1=\"ivet.txt\"; size=5")
    assert main == "attachment" and p == {"size": "5", "filename": "прivet.txt"}
    assert M.parse_date("Thu, 26 Nov 2026 07:12:00 +0300")["utc"] == "2026-11-26T04:12:00Z"
    assert "error" in M.parse_date("not a date")
    assert M.unflow("one \ntwo\n> q \n> r\n-- \nsig", False) == "one two\n> q r\n-- \nsig"


def test_simple_eml_headers_and_qp_body():
    rep = conv("simple.eml")
    assert rep.format_id == "eml" and not rep.errors and not rep.warnings
    env = rep.data["message"]["envelope"]
    assert env["subject"] == "q0editor beta.6 — привет"
    assert env["from"] == ["Артем <q0s@q0id.com>"] and env["cc"] == ["André <andre@example.fr>"]
    assert env["to"] == ["Goji, the bot <goji@example.org>", "alice@example.org", "Bob B <bob@example.org>"]
    assert env["date_utc"] == "2026-11-26T04:00:00Z" and env["x_mailer"] == "q0mail 0.1"
    hdr = rep.data["message"]["headers"]
    assert hdr[0]["offset"] == 0 and hdr[1]["name"] == "Received" and "\n" in hdr[1]["raw"]
    body = rep.data["message"]["body"]
    assert body["raw"].offset == body["body_offset"] and body["text"].startswith("Hi Goji,")
    assert "beta.6 — привет!" in body["text"] and "A soft break joins this line." in body["text"]
    assert rep.stats["covered_bytes"] == rep.source["size"] and not rep.unparsed
    md = render(rep, Options())
    assert "**Subject:** q0editor beta.6 — привет" in md


def test_multipart_tree_attachments_forward():
    rep = conv("multipart.eml")
    assert rep.format_id == "eml" and not rep.errors and not rep.warnings
    root = rep.data["message"]["body"]
    assert root["content_type"] == "multipart/mixed" and root["preamble"].data.startswith(b"This is a multi-part")
    assert root["epilogue"].data.strip() == b"epilogue text is kept"
    alt = root["parts"][0]
    assert [p["content_type"] for p in alt["parts"]] == ["text/plain", "text/html"]
    assert "soft-wrapped by format=flowed and must come back as one line." in alt["parts"][0]["text"]
    html = alt["parts"][1]
    assert html["html"]["title"] == "Release notes" and "| q0lang | .q0l |" in html["markdown"]
    assert "[q0id.com](https://q0id.com/)" in html["markdown"] and html["html"]["images"][0]["cid"] == "logo@q0id"
    atts = {a["filename"]: a for a in rep.data["attachments"]}
    assert atts["logo.png"]["detected"] == "png" and atts["logo.png"]["inline"] and atts["logo.png"]["content_id"] == "<logo@q0id>"
    assert atts["файлы.csv"]["detected"] == "csv" and rep.children[atts["файлы.csv"]["child"]].source["path"].endswith("!/файлы.csv")
    fwd = root["parts"][3]["message"]
    assert fwd["envelope"]["subject"] == "Original question" and fwd["body"]["text"].strip() == "Does q0player embed in any site?"
    md = section(rep, "Message")
    assert "> **Attached message (1.4)**" in md and "Does q0player embed" in md and "Attachments:** logo.png" in md
    assert "1.3 `text/csv` · “файлы.csv”" in section(rep, "MIME structure")
    assert rep.stats["covered_bytes"] == rep.source["size"]


def test_legacy_charsets_unknown_charset_uuencode():
    rep = conv("legacy-charsets.eml")
    assert rep.format_id == "eml" and not rep.errors
    env = rep.data["message"]["envelope"]
    assert env["subject"] == "Привет" and env["from"] == ["Привет <ivan@example.ru>"]
    p = rep.data["message"]["body"]["parts"]
    assert p[0]["text"] == "Привет, это KOI8-R текст.\n" and p[0]["charset_used"] == "koi8-r"
    assert "unknown charset" in p[1]["charset_note"] and any("x-unknown-cs" in w for w in rep.warnings)
    assert rep.children[p[2]["child"]].data  # uuencoded attachment decoded
    assert p[2]["decoded_length"] == len(b"hello from uuencode\n")


def test_mhtml_web_archive():
    rep = conv("page.mht")
    assert rep.format_id == "mht" and rep.summary["title"] == "q0player" and rep.summary["resources"] == 1
    md = section(rep, "Message")
    assert "## Embed q0player" in md and "`<iframe>`" in md
    res = rep.data["attachments"][0]
    assert res["detected"] == "png" and res["filename"] == "logo.png"


def test_mbox_messages_quoting_and_attachments():
    rep = conv("inbox.mbox")
    assert rep.format_id == "mbox" and not rep.errors and not rep.warnings
    assert rep.summary["messages"] == 3 and rep.summary["parsed"] == 3 and rep.summary["attachments"] == 1
    msgs = rep.data["messages"]
    assert [m["envelope"]["subject"] for m in msgs] == ["first", "second ✓", "third (no date)"]
    assert msgs[0]["from_line"].startswith("From q0s@q0id.com") and rep.data["escaped_from_lines"] == 1
    assert "\nFrom the mboxrd quoting" in msgs[0]["body"]["text"]
    assert rep.children[msgs[1]["attachments"][0]["child"]].format_id == "json"
    assert "### 2. second ✓" in section(rep, "Message bodies")
    assert rep.stats["covered_bytes"] == rep.source["size"]


def test_mbox_message_cap(monkeypatch):
    monkeypatch.setattr(M, "MAX_MBOX_MESSAGES", 2)
    rep = conv("inbox.mbox")
    assert rep.summary["parsed"] == 2 and len(rep.data["index"]) == 3
    assert rep.data["index"][2]["subject"] == "third (no date)" and rep.data["index"][2]["raw"].data.startswith(b"From: bob")
    assert any(b["what"] == "messages parsed per mailbox" for b in rep.stats["budget_exceeded"])


def test_emlx_trailer_plist():
    rep = conv("apple.emlx")
    assert rep.format_id == "eml" and rep.source["container"] == "emlx"
    assert rep.data["message"]["envelope"]["subject"] == "Original question"
    assert rep.children[rep.data["emlx_trailer"]["child"]].format_id == "plist"


def test_sniffing_and_damage():
    assert pick(b"From: a@b.c\r\nTo: d@e.f\r\nSubject: x\r\n\r\nhi", "noext").id == "eml"
    assert pick(b"From x@y Thu Nov 26 07:00:00 2026\nFrom: x@y\nSubject: s\n\nb\n", "box").id == "mbox"
    assert pick(b"Name: value\nOther: thing\n", "x.txt").id != "eml"
    # missing closing boundary, bad base64, no blank line after headers
    raw = (b"From: a@b\nSubject: t\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=X\n\n--X\n"
           b"Content-Type: application/pdf; name=a.pdf\nContent-Transfer-Encoding: base64\n\nJVBERi0x!!!\n--X\nno headers here\n")
    rep = convert_bytes(raw, "d.eml")
    assert rep.format_id == "eml" and not rep.errors
    assert any("closing boundary" in w for w in rep.warnings)
    parts = rep.data["message"]["body"]["parts"]
    assert parts[0]["filename"] == "a.pdf" and parts[1]["header_problems"][0]["kind"] == "no header block"
    render(rep, Options())


def test_crosscheck_against_python_email():
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_mail.py")], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0 and "0 mismatches" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_mail.py"), "--generate", "60"], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0 and "0 mismatches" in r.stdout, r.stdout + r.stderr
