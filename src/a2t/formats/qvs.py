"""QlikView / Qlik Sense load script (.qvs, also scripts exported as .txt/.qlik).

NOTE: `.qvs` does not exist in the q0idmation code base (checked every branch, tag and
history of github.com/q0s0id/q0idmation); the established public meaning is the Qlik load
script. If a `.qvs` file actually starts with a q0 magic, the q0 converters win by sniffing.

The parser is a real tokenizer (quotes '…' "…" […] `…`, comments // /* */ REM, dollar
expansions $(…), INLINE blocks) + a statement splitter that knows Qlik's rules (control
statements end at end-of-line, everything else at a top-level ';'). Every statement is
classified and analysed (labels, prefixes, LOAD fields/aliases/sources/clauses, SQL tables,
SET/LET variables, STORE targets, subs/calls, includes, connections), tables and data lineage
are reconstructed, and the full original text is kept with line numbers.
"""
from __future__ import annotations

import bisect
import re

from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

CONTROL = {"IF", "ELSEIF", "ELSE", "END", "ENDIF", "SUB", "ENDSUB", "FOR", "NEXT", "DO", "LOOP", "SWITCH", "CASE",
           "DEFAULT", "EXIT", "CALL"}
LINE_CONTROL = {"IF", "ELSEIF", "ELSE", "END", "ENDIF", "SUB", "ENDSUB", "FOR", "NEXT", "DO", "LOOP", "SWITCH", "CASE", "DEFAULT",
                "CALL", "EXIT"}
PREFIXES = {"MAPPING", "NOCONCATENATE", "CONCATENATE", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "KEEP", "CROSSTABLE",
            "GENERIC", "HIERARCHY", "HIERARCHYBELONGSTO", "INTERVALMATCH", "BUFFER", "FIRST", "SAMPLE", "ADD", "REPLACE",
            "ONLY", "MERGE", "SEMANTIC", "UNLESS", "WHEN", "BUNDLE", "INFO", "IMAGE_SIZE"}
PREFIX_WITH_ARGS = {"CONCATENATE", "JOIN", "KEEP", "CROSSTABLE", "HIERARCHY", "HIERARCHYBELONGSTO", "INTERVALMATCH", "BUFFER", "IMAGE_SIZE"}
LOAD_END = {"FROM", "RESIDENT", "INLINE", "AUTOGENERATE", "FROM_FIELD", "EXTENSION"}
CLAUSES = ["WHERE", "WHILE", "GROUP BY", "ORDER BY"]
STATEMENT_KINDS = {
    "LOAD": "load", "SELECT": "sql", "SQL": "sql", "SET": "set", "LET": "let", "CONNECT": "connect", "ODBC": "connect",
    "OLEDB": "connect", "LIB": "connect", "CUSTOM": "connect", "DISCONNECT": "disconnect", "STORE": "store",
    "DROP": "drop", "RENAME": "rename", "QUALIFY": "qualify", "UNQUALIFY": "unqualify", "TAG": "tag", "UNTAG": "untag",
    "COMMENT": "comment_stmt", "ALIAS": "alias", "BINARY": "binary", "DIRECTORY": "directory", "EXECUTE": "execute",
    "TRACE": "trace", "SLEEP": "sleep", "EXIT": "exit", "CALL": "call", "SECTION": "section", "STAR": "star",
    "FORCE": "force", "LOOSEN": "loosen", "MAP": "map_using", "UNMAP": "unmap", "NULLASVALUE": "nullasvalue",
    "NULLASNULL": "nullasnull", "SEARCH": "search", "DECLARE": "declare", "DERIVE": "derive", "INPUTFIELD": "inputfield",
    "IF": "if", "ELSEIF": "elseif", "ELSE": "else", "ENDIF": "end_if", "FOR": "for", "NEXT": "next", "DO": "do", "LOOP": "loop",
    "SUB": "sub", "ENDSUB": "end_sub", "SWITCH": "switch", "CASE": "case", "DEFAULT": "default", "REM": "rem",
    "SEMANTIC": "load", "AUTONUMBER": "autonumber", "UNQUALIFY*": "unqualify",
}
IDENT = r"[A-Za-z_\u00C0-\uFFFF%#@$][\w.\u00C0-\uFFFF%#@$]*"
# table label: identifier (may contain $(…) expansions) or a quoted name, then ':' (not ':=')
LABEL = r"(?:(?:[\w.\u00C0-\uFFFF%#@]|\$\([^()\n]*\))+|\[[^\]\n]*\]|\"[^\"\n]*\"|'[^'\n]*')"


def decode_script(data: bytes) -> tuple[str, str]:
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8", "replace"), "utf-8-sig"
    if data[:2] == b"\xff\xfe":
        return data[2:].decode("utf-16-le", "replace"), "utf-16-le (BOM)"
    if data[:2] == b"\xfe\xff":
        return data[2:].decode("utf-16-be", "replace"), "utf-16-be (BOM)"
    if len(data) > 4 and data[1] == 0 and data[3] == 0:
        return data.decode("utf-16-le", "replace"), "utf-16-le"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "cp1252"


CLOSE = {"'": "'", '"': '"', "[": "]", "`": "`"}


def dollar_end(s: str, i: int) -> int:
    """i at '$(' → index after the matching ')' (nested parens and quotes allowed; stops at newline)."""
    depth, j, n = 0, i + 1, len(s)
    while j < n:
        c = s[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        elif c in "'\"[" and depth:
            j = quoted_end(s, j)
            continue
        elif c == "\n":
            return j
        j += 1
    return n


def quoted_end(s: str, i: int) -> int:
    """i at an opening quote → index after the closing quote, or len(s) if unterminated.
    Handles doubled-quote escapes and $(…) expansions inside '…' / "…" (Qlik expands those first)."""
    q = s[i]
    close = CLOSE[q]
    j, n = i + 1, len(s)
    while j < n:
        c = s[j]
        if c == close:
            if close in "'\"" and j + 1 < n and s[j + 1] == close:
                j += 2
                continue
            return j + 1
        if c == "$" and q in "'\"" and s.startswith("$(", j):
            j = dollar_end(s, j)
            continue
        j += 1
    return n


# ------------------------------------------------------------------ scanning

class Scanner:
    """Finds statement boundaries, comments and quoted spans."""

    def __init__(self, text: str):
        self.t = text
        self.nl = [i for i, c in enumerate(text) if c == "\n"]
        self.comments: list[dict] = []
        self.problems: list[str] = []

    def line(self, pos: int) -> int:
        return bisect.bisect_right(self.nl, pos - 1) + 1

    def skip_quoted(self, i: int) -> int:
        j = quoted_end(self.t, i)
        if j >= len(self.t) and not self.t.endswith(CLOSE[self.t[i]]):
            self.problems.append(f"unterminated {self.t[i]}…{CLOSE[self.t[i]]} starting at line {self.line(i)}")
        return j

    def skip_dollar(self, i: int) -> int:
        return dollar_end(self.t, i)

    def statements(self) -> list[dict]:
        t, n = self.t, len(self.t)
        out = []
        i = 0
        start = None  # start of current statement
        line_mode = False
        bracket_depth = 0
        while i < n:
            c = t[i]
            # comments
            if c == "/" and t.startswith("//", i) and not (i > 0 and t[i - 1] == ":"):
                j = t.find("\n", i)
                j = n if j < 0 else j
                txt = t[i:j]
                kind = "tab" if txt.startswith("///$tab") else "directive" if txt.startswith("///$") else "line"
                self.comments.append({"line": self.line(i), "kind": kind, "text": txt.rstrip("\r")})
                if kind == "tab" and start is None:
                    out.append({"start": i, "end": j, "tab": txt[7:].strip()})
                i = j
                continue
            if c == "/" and t.startswith("/*", i):
                j = t.find("*/", i + 2)
                if j < 0:
                    self.problems.append(f"unterminated /* comment at line {self.line(i)}")
                    j = n
                else:
                    j += 2
                self.comments.append({"line": self.line(i), "end_line": self.line(j), "kind": "block", "text": t[i:j]})
                i = j
                continue
            if start is None:
                if c.isspace() or c == ";":
                    i += 1
                    continue
                start = i
                m = re.match(r"(?:" + LABEL + r")\s*:(?!=)\s*", t[i:])
                word_at = i + (m.end() if m else 0)
                wm = re.match(r"[A-Za-z_]+", t[word_at:])
                w = wm.group(0).upper() if wm else ""
                if w == "REM":  # REM comment runs to the next ';'
                    j = t.find(";", i)
                    j = n if j < 0 else j + 1
                    self.comments.append({"line": self.line(i), "end_line": self.line(j), "kind": "rem", "text": t[i:j]})
                    start = None
                    i = j
                    continue
                if w == "END":
                    nxt = re.match(r"[A-Za-z_]+\s+([A-Za-z_]+)", t[word_at:])
                    w2 = nxt.group(1).upper() if nxt else ""
                    line_mode = w2 in ("IF", "SUB", "SWITCH")
                else:
                    line_mode = w in LINE_CONTROL or (t.startswith("$(", start) and not wm)
                bracket_depth = 0
            if c in "'\"`":
                i = self.skip_quoted(i)
                continue
            if c == "[":
                i = self.skip_quoted(i)
                continue
            if c == "$" and t.startswith("$(", i):
                i = self.skip_dollar(i)
                continue
            if c == "(":
                bracket_depth += 1
            elif c == ")":
                bracket_depth = max(0, bracket_depth - 1)
            if c == ";" and (bracket_depth == 0 or not line_mode):
                out.append({"start": start, "end": i + 1})
                start = None
            elif c == "\n" and line_mode:
                out.append({"start": start, "end": i})
                start = None
            i += 1
        if start is not None:
            seg = t[start:].strip()
            if seg:
                out.append({"start": start, "end": n, "unterminated": True})
        return out


def strip_comments(s: str) -> str:
    """Remove // and /* */ comments outside quotes (for analysis only)."""
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c in "'\"[`":
            j = quoted_end(s, i)
            out.append(s[i:j])
            i = j
            continue
        if s.startswith("$(", i):
            j = dollar_end(s, i)
            out.append(s[i:j])
            i = j
            continue
        if s.startswith("//", i) and not (i > 0 and s[i - 1] == ":"):
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def top_level_split(s: str, sep: str = ",") -> list[str]:
    parts, depth, cur, i, n = [], 0, [], 0, len(s)
    while i < n:
        c = s[i]
        if c in "'\"[`":
            j = quoted_end(s, i)
            cur.append(s[i:j])
            i = j
            continue
        if s.startswith("$(", i):
            j = dollar_end(s, i)
            cur.append(s[i:j])
            i = j
            continue
        if c in "(":
            depth += 1
        elif c == ")":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def find_top_keyword(s: str, words: list[str], start: int = 0) -> tuple[int, str] | None:
    """Position of the first top-level occurrence of any keyword (word-bounded, outside quotes/parens)."""
    depth, i, n = 0, start, len(s)
    pats = [(w, re.compile(r"(?<![\w.$])" + r"\s+".join(map(re.escape, w.split())) + r"(?![\w])", re.I)) for w in words]
    while i < n:
        c = s[i]
        if c in "'\"[`":
            i = quoted_end(s, i)
            continue
        if s.startswith("$(", i):
            i = dollar_end(s, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and (c.isalpha() or c == "_"):
            if i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "_.$"):
                for w, p in pats:
                    m = p.match(s, i)
                    if m and _plausible(w, s, m.end()):
                        return i, w
        i += 1
    return None


_NEXT_OK = {
    "FROM": re.compile(r"\s*[^\s,;)]"), "RESIDENT": re.compile(r"\s*[^\s,;)]"), "INLINE": re.compile(r"\s*[\[\"']"),
    "AUTOGENERATE": re.compile(r"\s*[(\w$]"), "FROM_FIELD": re.compile(r"\s*\("),
    "EXTENSION": re.compile(r"\s*[\w$]+\.[\w$]+\s*\("),
}


def _plausible(word: str, s: str, end: int) -> bool:
    """A keyword match only counts if what follows can start that clause (fields may be called Extension, From…)."""
    rx = _NEXT_OK.get(word)
    if rx is None:
        return True
    if s[end:end + 1] and s[end:end + 1] not in " \t\r\n([\"'":
        return False
    return bool(rx.match(s, end))


def unquote(name: str) -> str:
    name = name.strip()
    if len(name) >= 2 and ((name[0] == "[" and name[-1] == "]") or (name[0] == name[-1] and name[0] in "\"`'")):
        q = name[0]
        inner = name[1:-1]
        return inner.replace(q * 2, q) if q in "\"'" else inner
    return name


def parse_field(expr: str) -> dict:
    m = find_top_keyword(expr, ["AS"])
    if m:
        e, alias = expr[:m[0]].strip(), unquote(expr[m[0] + 2:].strip())
        return {"expression": e, "name": alias, "renamed": True}
    return {"expression": expr, "name": unquote(expr), "renamed": False}


def parse_inline(body: str, spec: str | None) -> dict:
    delim = ","
    if spec:
        m = re.search(r"delimiter\s+is\s+('(?:[^']|'')*'|\S+)", spec, re.I)
        if m:
            d = unquote(m.group(1)) if m.group(1).startswith("'") else m.group(1)
            delim = {"\\t": "\t", "tab": "\t", "spaces": " "}.get(d.lower(), d)
    lines = [l for l in body.replace("\r", "").split("\n") if l.strip()]
    if not lines:
        return {"columns": [], "rows": []}

    def split(l):
        return [x.strip() for x in (l.split(delim) if delim != " " else l.split())]
    labels = not (spec and re.search(r"no\s+labels", spec, re.I))
    cols = split(lines[0]) if labels else [f"@{i + 1}" for i in range(len(split(lines[0])))]
    rows = [split(l) for l in (lines[1:] if labels else lines)]
    return {"delimiter": delim, "columns": cols, "rows": rows, "row_count": len(rows)}


def analyse(stmt_text: str) -> dict:
    """Classify one statement and extract its structure."""
    s = strip_comments(stmt_text).strip()
    if s.endswith(";"):
        s = s[:-1].rstrip()
    info: dict = {}
    m = re.match(r"(" + LABEL + r")\s*:(?!=)\s*", s)
    if m and not re.match(r"(?i)(SQL|LOAD|SET|LET)\b", s):
        info["label"] = unquote(m.group(1))
        s = s[m.end():]
    prefixes = []
    while True:
        wm = re.match(r"([A-Za-z_]+)", s)
        if not wm:
            break
        w = wm.group(1).upper()
        if w not in PREFIXES:
            break
        if w in ("FIRST", "SAMPLE"):
            pm = re.match(r"[A-Za-z_]+\s+(\S+)\s*", s)
            prefixes.append({"prefix": w, "argument": pm.group(1) if pm else None})
            s = s[pm.end():] if pm else s[wm.end():]
            continue
        if w in ("UNLESS", "WHEN"):
            break  # conditional prefix: expression up to the statement; keep raw
        rest = s[wm.end():].lstrip()
        arg = None
        if w in PREFIX_WITH_ARGS and rest.startswith("("):
            d, j = 0, 0
            for j, ch in enumerate(rest):
                d += ch == "("
                d -= ch == ")"
                if d == 0:
                    break
            arg = rest[1:j].strip()
            rest = rest[j + 1:].lstrip()
        prefixes.append({"prefix": w, **({"argument": arg} if arg is not None else {})})
        s = rest
    if prefixes:
        info["prefixes"] = prefixes
        m = re.match(r"(" + LABEL + r")\s*:(?!=)\s*", s)
        if m and "label" not in info and not re.match(r"(?i)(SQL|LOAD|SET|LET)\b", s):
            info["label"] = unquote(m.group(1))
            s = s[m.end():]
            return {**info, **{k: v for k, v in analyse(s).items() if k not in ("label",)}, "prefixes": prefixes + analyse(s).get("prefixes", [])}
    cm = re.match(r"(?is)(WHEN|UNLESS)\s+(.*)$", s)
    if cm:
        return {**info, "kind": "conditional", "keyword": cm.group(1).upper(), "condition_and_statement": cm.group(2).strip(),
                "note": "Qlik WHEN/UNLESS prefix: the statement runs only if the condition is true/false"}
    wm = re.match(r"([A-Za-z_*]+)", s)
    kw = wm.group(1).upper() if wm else ""
    if kw == "END" or kw == "EXIT":
        w2 = re.match(r"[A-Za-z_]+\s+([A-Za-z_]+)", s)
        if w2:
            kw2 = w2.group(1).upper()
            info["keyword"] = f"{kw} {kw2}"
            info["kind"] = {"END IF": "end_if", "END SUB": "end_sub", "END SWITCH": "end_switch"}.get(info["keyword"], "exit" if kw == "EXIT" else "end")
            if kw == "EXIT":
                info["exit"] = kw2
            return info
    if s.startswith("$("):
        m2 = re.match(r"\$\(\s*(Must_Include|Include)\s*=\s*([^)]*)\)", s, re.I)
        if m2:
            return {**info, "kind": "include", "keyword": "$(" + m2.group(1) + ")", "file": m2.group(2).strip(), "must": m2.group(1).lower() == "must_include"}
        return {**info, "kind": "expansion", "keyword": "$()"}
    info["keyword"] = kw
    info["kind"] = STATEMENT_KINDS.get(kw, "unknown")
    if info["kind"] == "unknown":
        im = re.match(r"(" + IDENT + r"|\[[^\]]*\])\s*=(?!=)\s*(.*)$", s, re.S)
        if im:  # 'LET' is optional in Qlik script
            return {**info, "kind": "let", "keyword": "LET (implicit)", "variable": unquote(im.group(1)), "value": im.group(2).strip()}
    body = s[wm.end():].strip() if wm else s
    k = info["kind"]
    if k in ("set", "let"):
        m2 = re.match(r"(" + IDENT + r"|\[[^\]]*\])\s*=\s*(.*)$", body, re.S)
        if m2:
            info["variable"] = unquote(m2.group(1))
            v = m2.group(2).strip()
            info["value"] = v
            if k == "set" and len(v) >= 2 and v[0] == v[-1] == "'":
                info["value_unquoted"] = unquote(v)
        else:
            m3 = re.match(r"(" + IDENT + r")\s*$", body)
            if m3:
                info["variable"], info["value"] = m3.group(1), None  # SET x; deletes
    elif k == "load":
        info.update(analyse_load(body))
    elif k == "sql":
        sql = body[3:].strip() if kw == "SQL" else s
        if kw == "SQL":
            sql = body
        info["sql"] = sql
        part = r"(?:`[^`]+`|\"[^\"]+\"|\[[^\]]+\]|[\w$#@]+)"
        info["sql_tables"] = sorted(set(".".join(unquote(p) for p in re.findall(part, x)) for x in re.findall(
            r"(?i)\b(?:FROM|JOIN|INTO|UPDATE)\s+(" + part + r"(?:\s*\.\s*" + part + r")*)", sql)
            if not re.fullmatch(r"(?i)select|\(", x)))
    elif k == "connect":
        info["connection"] = s
        if re.search(r"(?i)(password|pwd|xpassword|xuserid)\s*(is|=)", s):
            info["contains_credentials"] = True
    elif k == "store":
        m2 = re.match(r"(?is)(.*?)\s+INTO\s+(.*?)(\s*\(([^)]*)\))?\s*$", body)
        if m2:
            what = m2.group(1).strip()
            fm = re.match(r"(?is)(.*?)\s+FROM\s+(.+)", what)
            info["table"] = unquote(fm.group(2)) if fm else unquote(what)
            if fm:
                info["fields"] = [unquote(x) for x in top_level_split(fm.group(1))]
            info["target"] = unquote(m2.group(2).strip())
            info["format"] = (m2.group(4) or "qvd").strip()
    elif k == "drop":
        m2 = re.match(r"(?is)(TABLES?|FIELDS?)\s+(.*?)(?:\s+FROM\s+(.*))?$", body)
        if m2:
            info["drops"] = m2.group(1).upper().rstrip("S").lower()
            info["names"] = [unquote(x) for x in top_level_split(m2.group(2))]
            if m2.group(3):
                info["from_tables"] = [unquote(x) for x in top_level_split(m2.group(3))]
    elif k == "rename":
        m2 = re.match(r"(?is)(TABLES?|FIELDS?)\s+(.*)$", body)
        if m2:
            info["renames"] = m2.group(1).upper().rstrip("S").lower()
            pairs = []
            for p in top_level_split(m2.group(2)):
                pm = find_top_keyword(p, ["TO"])
                if pm:
                    pairs.append({"from": unquote(p[:pm[0]]), "to": unquote(p[pm[0] + 2:])})
                else:
                    pairs.append({"using": p})
            info["pairs"] = pairs
    elif k in ("qualify", "unqualify"):
        info["fields"] = [unquote(x) for x in top_level_split(body)]
    elif k == "binary":
        info["file"] = unquote(body)
    elif k == "directory":
        info["path"] = unquote(body) if body else None
    elif k in ("trace", "execute", "sleep"):
        info["argument"] = body
    elif k == "call":
        m2 = re.match(r"(" + IDENT + r")\s*(?:\((.*)\))?\s*$", body, re.S)
        if m2:
            info["sub"] = m2.group(1)
            info["arguments"] = top_level_split(m2.group(2)) if m2.group(2) else []
    elif k == "sub":
        m2 = re.match(r"(" + IDENT + r")\s*(?:\((.*)\))?", body, re.S)
        if m2:
            info["sub"] = m2.group(1)
            info["parameters"] = top_level_split(m2.group(2)) if m2.group(2) else []
    elif k in ("if", "elseif"):
        m2 = re.match(r"(?is)(.*?)\s+THEN\b(.*)$", body)
        info["condition"] = (m2.group(1) if m2 else body).strip()
        if m2 and m2.group(2).strip():
            info["inline_then"] = m2.group(2).strip()
    elif k == "for":
        m2 = re.match(r"(?is)EACH\s+(" + IDENT + r")\s+IN\s+(.*)$", body)
        if m2:
            info.update(loop="for each", variable=m2.group(1), over=m2.group(2).strip())
        else:
            m2 = re.match(r"(?is)(" + IDENT + r")\s*=\s*(.*?)\s+TO\s+(.*?)(?:\s+STEP\s+(.*))?$", body)
            if m2:
                info.update(loop="for", variable=m2.group(1), start=m2.group(2).strip(), to=m2.group(3).strip(),
                            step=(m2.group(4) or "1").strip())
    elif k in ("do", "loop"):
        m2 = re.match(r"(?is)(WHILE|UNTIL)\s+(.*)$", body)
        if m2:
            info["condition_type"], info["condition"] = m2.group(1).upper(), m2.group(2).strip()
    elif k in ("switch", "case"):
        info["expression"] = body
    elif k == "next":
        info["variable"] = body or None
    elif k == "section":
        info["section"] = body.upper()
    elif k == "tag" or k == "untag":
        info["argument"] = body
    elif k == "comment_stmt":
        info["argument"] = body
    return info


def analyse_load(body: str) -> dict:
    out: dict = {}
    b = body
    if re.match(r"(?i)DISTINCT\b", b):
        out["distinct"] = True
        b = b[8:].lstrip()
    pos = find_top_keyword(b, sorted(LOAD_END) + CLAUSES)
    fields_txt = b[:pos[0]] if pos else b
    rest = b[pos[0]:] if pos else ""
    out["fields"] = [parse_field(f) for f in top_level_split(fields_txt)]
    if not rest:
        out["source"] = {"type": "preceding", "note": "feeds from the next LOAD/SELECT statement"}
        return out
    # source
    src_kw = find_top_keyword(rest, sorted(LOAD_END))
    clause_part = rest
    if src_kw and src_kw[0] == 0:
        kw = src_kw[1]
        after = rest[len(kw):].lstrip()
        nxt = find_top_keyword(after, CLAUSES)
        src_txt = after[:nxt[0]].strip() if nxt else after.strip()
        clause_part = after[nxt[0]:] if nxt else ""
        src: dict = {"type": kw.lower()}
        if kw == "FROM":
            m = re.match(r"(?s)(\[[^\]]*\]|'[^']*'|\"[^\"]*\"|\S+)\s*(?:\((.*)\))?\s*$", src_txt)
            if m:
                src["file"] = unquote(m.group(1))
                if m.group(2):
                    src["format_spec"] = m.group(2).strip()
                    src["format"] = [x.strip() for x in top_level_split(m.group(2))]
            else:
                src["file"] = src_txt
            src["file_type"] = file_type(src.get("file", ""), src.get("format_spec", ""))
        elif kw == "RESIDENT":
            src["table"] = unquote(src_txt)
        elif kw == "INLINE":
            m = re.match(r"(?s)(\[.*?\]|\".*?\"|'.*?')\s*(?:\((.*)\))?\s*$", src_txt)
            if m:
                data = m.group(1)[1:-1]
                src["spec"] = m.group(2)
                src["data"] = parse_inline(data, m.group(2))
            else:
                src["raw"] = src_txt
        elif kw == "AUTOGENERATE":
            src["count"] = src_txt.strip("() ")
        else:
            src["raw"] = src_txt
        out["source"] = src
    for i, c in enumerate(CLAUSES):
        m = find_top_keyword(clause_part, [c])
        if m:
            end = len(clause_part)
            for c2 in CLAUSES:
                if c2 != c:
                    m2 = find_top_keyword(clause_part, [c2], m[0] + len(c))
                    if m2 and m2[0] > m[0]:
                        end = min(end, m2[0])
            val = clause_part[m[0] + len(c):end].strip()
            key = c.lower().replace(" ", "_")
            out[key] = val if key in ("where", "while") else [x for x in top_level_split(val)]
    return out


def file_type(path: str, spec: str) -> str:
    s = spec.lower()
    for k in ("qvd", "biff", "ooxml", "txt", "xml", "html", "fix", "dif", "kml", "json", "parquet", "qvx"):
        if re.search(r"\b" + k + r"\b", s):
            return {"biff": "excel (xls)", "ooxml": "excel (xlsx)", "txt": "delimited text"}.get(k, k)
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"qvd": "qvd", "xlsx": "excel (xlsx)", "xls": "excel (xls)", "csv": "delimited text", "txt": "delimited text",
            "qvx": "qvx", "xml": "xml", "json": "json"}.get(ext, ext or "unknown")


# ------------------------------------------------------------------ model building

def build(text: str) -> tuple[dict, list[str]]:
    sc = Scanner(text)
    raw = sc.statements()
    stmts = []
    tab = "Main" if not text.lstrip("\ufeff").startswith("///$tab") else None
    tabs = []
    depth = 0
    for r in raw:
        if "tab" in r:
            tab = r["tab"]
            tabs.append({"name": tab, "line": sc.line(r["start"])})
            continue
        txt = text[r["start"]:r["end"]]
        a = analyse(txt)
        if a.get("kind") in ("end_if", "end_sub", "end_switch", "next", "loop") or a.get("kind") in ("elseif", "else", "case", "default"):
            depth = max(0, depth - 1)
        st = {"index": len(stmts), "tab": tab, "line": sc.line(r["start"]), "end_line": sc.line(max(r["start"], r["end"] - 1)),
              "depth": depth, **a, "text": txt}
        if r.get("unterminated"):
            st["unterminated"] = True
        if a.get("kind") in ("if", "sub", "for", "do", "switch", "elseif", "else", "case", "default") and not a.get("inline_then"):
            depth += 1
        stmts.append(st)
    if not tabs:
        tabs = [{"name": "Main", "line": 1}]
    # tables & lineage
    tables: dict = {}
    order = []
    pending: list[dict] = []  # preceding loads waiting for their source statement
    last_table = None
    for st in stmts:
        k = st.get("kind")
        if k == "load" and st.get("source", {}).get("type") == "preceding":
            pending.append(st)
            continue
        if k in ("load", "sql"):
            chain = pending + [st]
            pending = []
            label = next((c["label"] for c in chain if c.get("label")), None)
            pref = [p for c in chain for p in c.get("prefixes", [])]
            target = None
            for p in pref:
                if p["prefix"] in ("CONCATENATE", "JOIN", "KEEP") and p.get("argument"):
                    target = unquote(p["argument"])
                elif p["prefix"] in ("CONCATENATE", "JOIN", "KEEP") or (p["prefix"] in ("LEFT", "RIGHT", "INNER", "OUTER")):
                    target = target or last_table
            mapping = any(p["prefix"] == "MAPPING" for p in pref)
            name = target if target and not label else label
            if not name:
                name = f"<unlabelled #{len(order) + 1}>"
                src = st.get("source", {})
                if src.get("file"):
                    name = re.split(r"[\\/]", src["file"])[-1].rsplit(".", 1)[0] + " (auto-named from file)"
            t = tables.get(name)
            if t is None:
                t = tables[name] = {"name": name, "mapping": mapping, "statements": [], "fields": [], "sources": [], "operations": []}
                order.append(name)
            t["statements"].append([c["index"] for c in chain])
            def resolve(ci: int) -> list[str]:
                if ci >= len(chain):
                    return ["*"]
                c = chain[ci]
                if c.get("kind") == "sql":
                    return ["* (all SQL columns)"] if re.search(r"(?is)select\s+\*", c.get("sql", "")) else \
                        [unquote(x.split()[-1]) for x in top_level_split(re.sub(r"(?is)^\s*select\s+(distinct\s+)?|\s+from\s.*$", "", c.get("sql", "")))]
                names = []
                inline_cols = c.get("source", {}).get("data", {}).get("columns") if c.get("source", {}).get("type") == "inline" else None
                for f in c.get("fields", []):
                    if f["name"] == "*" and inline_cols:
                        names.extend(inline_cols)
                        continue
                    names.extend(resolve(ci + 1) if f["name"] == "*" else [f["name"]])
                return names
            for n in resolve(0):
                if n not in t["fields"]:
                    t["fields"].append(n)
            src = st.get("source") if k == "load" else {"type": "sql", "tables": st.get("sql_tables"), "sql": st.get("sql")}
            if src:
                t["sources"].append(src)
            for p in pref:
                t["operations"].append(p["prefix"] + (f"({p['argument']})" if p.get("argument") else ""))
            for c in chain:
                c["table"] = name
            if not mapping:
                last_table = name
    lineage = {"inputs": [], "outputs": [], "includes": [], "binary": [], "connections": []}
    for st in stmts:
        k = st.get("kind")
        src = st.get("source") or {}
        if k == "load" and src.get("type") == "from":
            lineage["inputs"].append({"line": st["line"], "file": src.get("file"), "type": src.get("file_type"), "table": st.get("table")})
        elif k == "load" and src.get("type") == "resident":
            lineage["inputs"].append({"line": st["line"], "resident": src.get("table"), "table": st.get("table")})
        elif k == "sql":
            lineage["inputs"].append({"line": st["line"], "sql_tables": st.get("sql_tables"), "table": st.get("table")})
        elif k == "store":
            lineage["outputs"].append({"line": st["line"], "table": st.get("table"), "file": st.get("target"), "format": st.get("format")})
        elif k == "include":
            lineage["includes"].append({"line": st["line"], "file": st.get("file"), "must": st.get("must")})
        elif k == "binary":
            lineage["binary"].append({"line": st["line"], "file": st.get("file")})
        elif k == "connect":
            lineage["connections"].append({"line": st["line"], "statement": st.get("connection"), "contains_credentials": st.get("contains_credentials", False)})
    # inline includes that sit inside other statements (e.g. after a LET on the same line)
    for m in re.finditer(r"\$\(\s*(Must_Include|Include)\s*=\s*([^)]*)\)", text, re.I):
        ln = sc.line(m.start())
        if not any(i["line"] == ln and i["file"] == m.group(2).strip() for i in lineage["includes"]):
            lineage["includes"].append({"line": ln, "file": m.group(2).strip(), "must": m.group(1).lower() == "must_include", "embedded": True})
    variables: dict = {}
    for st in stmts:
        if st.get("kind") in ("set", "let") and st.get("variable"):
            v = variables.setdefault(st["variable"], {"name": st["variable"], "assignments": []})
            v["assignments"].append({"line": st["line"], "kind": st["kind"].upper(), "value": st.get("value")})
    refs: dict = {}
    for m in re.finditer(r"\$\(\s*([^()=\s][^()]*?)\s*\)", text):
        name = m.group(1)
        if re.match(r"(?i)(must_)?include\s*=", name):
            continue
        refs.setdefault(name, []).append(sc.line(m.start()))
    for name, lines in refs.items():
        base = re.match(r"[^(]+", name).group(0).strip()
        v = variables.get(base)
        if v is not None:
            v["references"] = lines
    subs = {}
    for st in stmts:
        if st.get("kind") == "sub" and st.get("sub"):
            subs[st["sub"]] = {"name": st["sub"], "parameters": st.get("parameters", []), "line": st["line"], "calls": []}
    for st in stmts:
        if st.get("kind") == "call" and st.get("sub"):
            subs.setdefault(st["sub"], {"name": st["sub"], "external": True, "calls": []})["calls"].append(st["line"])
    problems = list(sc.problems)
    opened = sum(1 for s in stmts if s.get("kind") in ("if",) and not s.get("inline_then")) - sum(1 for s in stmts if s.get("kind") == "end_if")
    if opened:
        problems.append(f"IF/END IF imbalance: {opened:+d}")
    for s in stmts:
        if s.get("unterminated"):
            problems.append(f"statement at line {s['line']} has no terminating ';'")
    model = {"tabs": tabs, "statements": stmts, "tables": [tables[n] for n in order], "variables": list(variables.values()),
             "variable_references": refs, "subroutines": list(subs.values()), "lineage": lineage, "comments": sc.comments}
    return model, problems


# ------------------------------------------------------------------ converter

QLIK_HINTS = re.compile(r"(?im)^\s*(///\$tab\b|SET\s+(ThousandSep|DecimalSep|DateFormat|MoneyFormat)\s*=|LIB\s+CONNECT\s+TO|"
                        r"\w+\s*:\s*$|(MAPPING\s+)?LOAD\b|SQL\s+SELECT\b|STORE\s+.+\s+INTO\b|\$\((Must_)?Include\s*=)")


@register
class QvsConverter:
    id = "qvs"
    name = "QlikView / Qlik Sense load script"
    extensions = (".qvs",)
    description = "Qlik script: tabs, statements, LOAD fields/sources, SQL, variables, subs, includes, tables & lineage."

    def sniff(self, head, path):
        if head[:4] in (b"Q0S\x00",) or head[:3] in (b"Q0S", b"Q1S"):
            return 0.0
        if b"\x00" in head[:2000] and not (head[:2] in (b"\xff\xfe", b"\xfe\xff")):
            return 0.0
        try:
            txt = decode_script(head)[0]
        except Exception:
            return 0.0
        hits = len(QLIK_HINTS.findall(txt[:20000]))
        if hits >= 3 or (hits >= 2 and "///$tab" in txt):
            return 0.8
        if hits and path.lower().endswith(".qvs"):
            return 0.6
        return 0.1 if path.lower().endswith(".qvs") else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        text, enc = decode_script(data)
        model, problems = build(text)
        for p in problems:
            rep.warn(p)
        line_ending = "CRLF" if "\r\n" in text else "LF" if "\n" in text else "none"
        rep.data = {"encoding": enc, "line_ending": line_ending, "lines": text.count("\n") + 1, **model, "text": text}
        kinds: dict = {}
        for s in model["statements"]:
            kinds[s.get("kind")] = kinds.get(s.get("kind"), 0) + 1
        lin = model["lineage"]
        rep.summary = {
            "encoding": enc, "lines": rep.data["lines"], "tabs": [t["name"] for t in model["tabs"]],
            "statements": len(model["statements"]), "statement_kinds": kinds,
            "tables": [t["name"] for t in model["tables"]], "variables": len(model["variables"]),
            "subroutines": [s["name"] for s in model["subroutines"]],
            "input_files": sorted({i["file"] for i in lin["inputs"] if i.get("file")}),
            "output_files": sorted({o["file"] for o in lin["outputs"] if o.get("file")}),
            "includes": [i["file"] for i in lin["includes"]],
            "connections": len(lin["connections"]),
        }
        if any(c.get("contains_credentials") for c in lin["connections"]):
            rep.warn("a CONNECT statement contains credentials (kept verbatim — handle the output with care)")
        md = rep.markdown_sections
        md.append(("Tabs", table(model["tabs"], opts)))
        if model["tables"]:
            rows = []
            for t in model["tables"]:
                srcs = []
                for s in t["sources"]:
                    if s.get("type") == "from":
                        srcs.append(f"FROM {s.get('file')} [{s.get('file_type')}]")
                    elif s.get("type") == "resident":
                        srcs.append(f"RESIDENT {s.get('table')}")
                    elif s.get("type") == "inline":
                        srcs.append(f"INLINE ({s.get('data', {}).get('row_count', '?')} rows)")
                    elif s.get("type") == "autogenerate":
                        srcs.append(f"AUTOGENERATE {s.get('count')}")
                    elif s.get("type") == "sql":
                        srcs.append("SQL " + ", ".join(s.get("tables") or []))
                    else:
                        srcs.append(s.get("type", "?"))
                rows.append({"table": t["name"], "mapping": t["mapping"], "fields": ", ".join(t["fields"]), "sources": " ; ".join(srcs),
                             "operations": ", ".join(t["operations"]), "statements": ", ".join("+".join(map(str, c)) for c in t["statements"])})
            md.append(("Tables", table(rows, opts)))
        flow = []
        for i in lin["inputs"]:
            src = i.get("file") or (f"RESIDENT {i['resident']}" if i.get("resident") else "SQL " + ", ".join(i.get("sql_tables") or []))
            flow.append({"line": i["line"], "direction": "in", "what": src, "type": i.get("type", ""), "table": i.get("table")})
        for o in lin["outputs"]:
            flow.append({"line": o["line"], "direction": "out", "what": o["file"], "type": o["format"], "table": o["table"]})
        for i in lin["includes"]:
            flow.append({"line": i["line"], "direction": "include", "what": i["file"], "type": "must_include" if i["must"] else "include"})
        for b in lin["binary"]:
            flow.append({"line": b["line"], "direction": "binary", "what": b["file"]})
        for c in lin["connections"]:
            flow.append({"line": c["line"], "direction": "connect", "what": c["statement"][:300]})
        if flow:
            md.append(("Data flow", table(sorted(flow, key=lambda r: r["line"]), opts)))
        if model["variables"]:
            md.append(("Variables", table([{"name": v["name"], "assignments": " → ".join(f"{a['kind']} {a['value']} (L{a['line']})" for a in v["assignments"]),
                                            "referenced_on_lines": ", ".join(map(str, v.get("references", [])))} for v in model["variables"]], opts)))
        if model["subroutines"]:
            md.append(("Subroutines", table([{"name": s["name"], "parameters": ", ".join(s.get("parameters", [])), "defined_line": s.get("line", "external"),
                                              "called_on_lines": ", ".join(map(str, s["calls"]))} for s in model["subroutines"]], opts)))
        outline = []
        for s in model["statements"]:
            k = s.get("kind")
            d = ""
            if k == "load":
                src = s.get("source", {})
                d = f"{len(s.get('fields', []))} fields ← {src.get('type')} {src.get('file') or src.get('table') or src.get('count') or ''}".strip()
            elif k == "sql":
                d = "tables: " + ", ".join(s.get("sql_tables") or [])
            elif k in ("set", "let"):
                d = f"{s.get('variable')} = {s.get('value')}"
            elif k in ("if", "elseif"):
                d = s.get("condition", "")
            elif k == "for":
                d = f"{s.get('variable')} " + (f"in {s.get('over')}" if s.get("loop") == "for each" else f"= {s.get('start')} to {s.get('to')}")
            elif k == "store":
                d = f"{s.get('table')} → {s.get('target')} ({s.get('format')})"
            elif k in ("call", "sub"):
                d = s.get("sub", "")
            elif k == "include":
                d = s.get("file", "")
            elif k == "drop":
                d = f"{s.get('drops')}: {', '.join(s.get('names', []))}"
            first = s["text"].strip().splitlines()[0] if s["text"].strip() else ""
            outline.append({"stmt": s["index"], "tab": s["tab"], "lines": f"{s['line']}-{s['end_line']}" if s["end_line"] != s["line"] else str(s["line"]),
                            "kind": ("  " * s["depth"]) + str(k), "label": s.get("label", ""), "prefixes": " ".join(p["prefix"] for p in s.get("prefixes", [])),
                            "detail": d[:300], "first_line": first[:160]})
        md.append(("Statements", table(outline, opts)))
        inl = [s for s in model["statements"] if s.get("source", {}).get("type") == "inline"]
        for s in inl:
            dd = s["source"].get("data", {})
            if dd.get("columns"):
                md.append((f"INLINE data (statement {s['index']}, line {s['line']})",
                           table([dict(zip(dd["columns"], r)) for r in dd["rows"]], opts)))
        num = "\n".join(f"{i + 1:5d}  {l}" for i, l in enumerate(text.replace("\r\n", "\n").split("\n")))
        md.append(("Full script (line-numbered)", "```qlik\n" + num + "\n```"))
        rep._md_skip_full = True
        return rep
