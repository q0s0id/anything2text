"""Hand-made e-mail samples for tests/samples/mail/ (raw RFC 5322/MIME bytes written by hand, so every
encoding detail is controlled): .eml (plain/QP, multipart with alternative + attachments + RFC 2231 +
forwarded message, legacy charsets, uuencode, format=flowed), .mht (multipart/related web archive),
.mbox (mboxrd with >From quoting), .emlx (Apple Mail). Outlook .msg samples: tools/gen_msg_samples.py.

  python3 tools/gen_mail_samples.py [outdir]
"""
import base64
import binascii
import os
import sys

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")


def crlf(s: str) -> bytes:
    return s.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def b64(b: bytes) -> str:
    return "\n".join(base64.b64encode(b).decode()[i:i + 76] for i in range(0, len(base64.b64encode(b)), 76))


SIMPLE = """Return-Path: <q0s@q0id.com>
Received: from mail.q0id.com (mail.q0id.com [203.0.113.5])
\tby mx.example.org with ESMTPS id abc123
\tfor <goji@example.org>; Thu, 26 Nov 2026 07:00:01 +0300
From: =?UTF-8?B?0JDRgNGC0LXQvA==?= <q0s@q0id.com>
To: "Goji, the bot" <goji@example.org>, team: alice@example.org, bob@example.org (Bob B);
Cc: =?ISO-8859-1?Q?Andr=E9?= <andre@example.fr>
Subject: =?UTF-8?Q?q0editor_beta=2E6_=E2=80=94_?=
 =?UTF-8?Q?=D0=BF=D1=80=D0=B8=D0=B2=D0=B5=D1=82?=
Date: Thu, 26 Nov 2026 07:00:00 +0300
Message-ID: <beta6.1@q0id.com>
MIME-Version: 1.0
Content-Type: text/plain; charset="utf-8"
Content-Transfer-Encoding: quoted-printable
X-Mailer: q0mail 0.1

Hi Goji,

The Linux port of q0editor lands in beta.6 =E2=80=94 =D0=BF=D1=80=D0=B8=D0=
=B2=D0=B5=D1=82!
A soft=
 break joins this line.

-- 
q0s
"""

HTML_BODY = """<html><head><meta charset="utf-8"><title>Release notes</title><style>td{color:red}</style></head>
<body><h1>q0idmation release</h1><p>Hello <b>team</b>, see <a href="https://q0id.com/">q0id.com</a>.</p>
<ul><li>q0editor</li><li>q0player<ul><li>web port</li></ul></li></ul>
<table><tr><th>tool</th><th>ext</th></tr><tr><td>q0lang</td><td>.q0l</td></tr><tr><td>q0v</td><td>.q0v</td></tr></table>
<p><img src="cid:logo@q0id" alt="logo"></p></body></html>"""

FWD = """From: Bob <bob@example.org>
To: q0s@q0id.com
Subject: Original question
Date: Wed, 25 Nov 2026 20:15:00 +0000
Message-ID: <orig@example.org>

Does q0player embed in any site?
"""

MULTI = f"""From: Artem <q0s@q0id.com>
To: goji@example.org
Subject: Release notes with attachments
Date: Thu, 26 Nov 2026 07:05:00 +0300
Message-ID: <rel@q0id.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="==outer=="

This is a multi-part message in MIME format.

--==outer==
Content-Type: multipart/alternative; boundary="alt-1"

--alt-1
Content-Type: text/plain; charset=utf-8; format=flowed; delsp=no
Content-Transfer-Encoding: 8bit

Hello team, the release notes are in the HTML part. This paragraph is 
soft-wrapped by format=flowed and must come back as one line.
> quoted line

--alt-1
Content-Type: text/html; charset=utf-8
Content-Transfer-Encoding: base64

{b64(HTML_BODY.encode())}
--alt-1--

--==outer==
Content-Type: image/png
Content-Transfer-Encoding: base64
Content-ID: <logo@q0id>
Content-Disposition: inline; filename="logo.png"

{b64(PNG)}
--==outer==
Content-Type: text/csv; name="=?UTF-8?B?0YTQsNC50LvRiy5jc3Y=?="
Content-Transfer-Encoding: base64
Content-Disposition: attachment;
 filename*0*=UTF-8''%D1%84%D0%B0%D0%B9%D0%BB;
 filename*1*=%D1%8B.csv

{b64("tool,ext\\nq0editor,.q1s\\nq0v,.q0v\\n".encode())}
--==outer==
Content-Type: message/rfc822
Content-Disposition: inline

{FWD}
--==outer==--

epilogue text is kept
"""

LEGACY = "From: =?koi8-r?B?8NLJ18XU?= <ivan@example.ru>\nTo: q0s@q0id.com\nSubject: =?windows-1251?B?z/Do4uXy?=\nDate: Tue, 24 Nov 2026 10:00:00 +0300\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=b1\n\n--b1\nContent-Type: text/plain; charset=koi8-r\nContent-Transfer-Encoding: 8bit\n\n"

UU_BODY = "begin 644 hello.txt\n" + "".join(binascii.b2a_uu(b"hello from uuencode\n").decode()) + "`\nend\n"


def legacy_bytes():
    b = LEGACY.encode("ascii") + "Привет, это KOI8-R текст.\n".encode("koi8_r")
    b += b"\n--b1\nContent-Type: text/plain; charset=x-unknown-cs\n\nplain ascii with unknown charset\n"
    b += b"--b1\nContent-Type: application/octet-stream; name=hello.txt\nContent-Transfer-Encoding: x-uuencode\nContent-Disposition: attachment; filename=hello.txt\n\n"
    b += UU_BODY.encode() + b"--b1--\n"
    return b


MHT = f"""From: <Saved by Blink>
Snapshot-Content-Location: https://q0id.com/q0player
Subject: q0player web port
Date: Thu, 26 Nov 2026 06:50:00 +0300
MIME-Version: 1.0
Content-Type: multipart/related;
\ttype="text/html";
\tboundary="----MultipartBoundary--q0"

------MultipartBoundary--q0
Content-Type: text/html
Content-ID: <frame-1@mhtml.blink>
Content-Transfer-Encoding: quoted-printable
Content-Location: https://q0id.com/q0player

<!DOCTYPE html><html><head><meta http-equiv=3D"Content-Type" content=3D"text/=
html; charset=3DUTF-8"><title>q0player</title></head><body><h2>Embed q0play=
er</h2><p>Paste the <code>&lt;iframe&gt;</code> snippet.</p><img src=3D"htt=
ps://q0id.com/logo.png"></body></html>
------MultipartBoundary--q0
Content-Type: image/png
Content-Transfer-Encoding: base64
Content-Location: https://q0id.com/logo.png

{b64(PNG)}
------MultipartBoundary--q0--
"""

MBOX = """From q0s@q0id.com Thu Nov 26 07:00:00 2026
From: q0s@q0id.com
To: goji@example.org
Subject: first
Date: Thu, 26 Nov 2026 07:00:00 +0300
Message-ID: <m1@q0id.com>

Line one.
>From the mboxrd quoting: this line started with From.

From goji@example.org Thu Nov 26 07:01:00 2026
From: Goji <goji@example.org>
To: q0s@q0id.com
Subject: =?utf-8?q?second_=E2=9C=93?=
Date: Thu, 26 Nov 2026 07:01:00 +0300
In-Reply-To: <m1@q0id.com>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary=zz

--zz
Content-Type: text/plain; charset=utf-8

Reply with an attachment.
--zz
Content-Type: application/json; name=data.json
Content-Disposition: attachment; filename=data.json

{"format": "q0v", "lossless": true}
--zz--

From bob@example.org Thu Nov 26 07:02:00 2026
From: bob@example.org
Subject: third (no date)

Body three.
"""


def main(out):
    os.makedirs(out, exist_ok=True)
    files = {
        "simple.eml": crlf(SIMPLE),
        "multipart.eml": crlf(MULTI),
        "legacy-charsets.eml": legacy_bytes(),
        "page.mht": crlf(MHT),
        "inbox.mbox": MBOX.encode(),
    }
    msg = crlf(FWD)
    files["apple.emlx"] = f"{len(msg)}\n".encode() + msg + (b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                                                           b'"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict><key>flags</key>'
                                                           b'<integer>8590195713</integer></dict></plist>\n')
    for n, b in files.items():
        with open(os.path.join(out, n), "wb") as f:
            f.write(b)
        print(n, len(b))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "mail"))
