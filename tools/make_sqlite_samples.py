#!/usr/bin/env python3
"""Write tests/samples/sqlite/*.sqlite with the stdlib sqlite3 module (deterministic content)."""
import os, sqlite3, struct, zlib

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "sqlite")


def png(w=2, h=2):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\0" + bytes([x * 60 % 256, 0, 200]) * w for x in range(h))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def main():
    os.makedirs(OUT, exist_ok=True)
    p = os.path.join(OUT, "shop.sqlite")
    if os.path.exists(p):
        os.unlink(p)
    con = sqlite3.connect(p)
    con.executescript("""
    PRAGMA page_size=1024; PRAGMA user_version=7; PRAGMA application_id=0x51305331;
    CREATE TABLE customer(id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT UNIQUE, score REAL DEFAULT 0.5);
    CREATE TABLE "order"(id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customer(id), total REAL, note BLOB);
    CREATE TABLE kv(k TEXT PRIMARY KEY, v) WITHOUT ROWID;
    CREATE TABLE media(id INTEGER PRIMARY KEY, kind TEXT, data BLOB);
    CREATE INDEX order_by_customer ON "order"(customer_id);
    CREATE VIEW big_orders AS SELECT * FROM "order" WHERE total > 100;
    CREATE TRIGGER order_touch AFTER INSERT ON "order" BEGIN UPDATE customer SET score = score + 1 WHERE id = NEW.customer_id; END;
    CREATE TABLE junk(x); 
    """)
    con.executemany("INSERT INTO customer(name,email,score) VALUES(?,?,?)", [(f"user{i}", f"u{i}@q0id.com", i / 3) for i in range(60)])
    con.executemany('INSERT INTO "order"(customer_id,total,note) VALUES(?,?,?)', [(i % 60 + 1, i * 7.25, bytes([i % 256]) * 3 if i % 5 == 0 else None) for i in range(200)])
    con.executemany("INSERT INTO kv VALUES(?,?)", [("pi", 3.14159), ("name", "Ðœ q0"), ("n", 42), ("nil", None)])
    big = png(40, 40) + b"\0" * 5000  # > BLOB_CHILD_MIN -> child report (PNG)
    con.execute("INSERT INTO media(kind,data) VALUES('png', ?)", (big,))
    con.execute("INSERT INTO media(kind,data) VALUES('small', ?)", (b"\x01\x02\x03",))
    con.executemany("INSERT INTO junk VALUES(?)", [("x" * 300,) for _ in range(40)])
    con.commit()
    con.execute("DELETE FROM junk")  # leaves freelist pages
    con.commit()
    con.close()
    print(p, os.path.getsize(p))


if __name__ == "__main__":
    main()
