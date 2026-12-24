"""Damages random databases and repairs them: python3 fuzz/fuzz.py SCAB [CASES] [SEED] [SQLITE3]

- Intact file: `check` finds nothing, and the copy has exactly the same schema and rows.
- Damaged file: `fix` does not crash, SQLite accepts the copy, and each row in the copy was in the original.
  For changed bytes ("bytes"), only that it does not crash and that SQLite accepts the copy.
With SQLITE3 (a sqlite3 that has .recover), it also counts the rows that .recover puts back in their tables.
Then no text has a zero byte, because .recover cuts such text and that would hide the other differences.
"""
import collections
import os
import pathlib
import random
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

SCAB = str(pathlib.Path(sys.argv[1]).resolve())
CASES = int(sys.argv[2]) if len(sys.argv) > 2 else 500
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else random.randrange(10**6)
SQLITE = sys.argv[4] if len(sys.argv) > 4 else None

TABLES = {
    "plain": "CREATE TABLE plain(a, b TEXT, c REAL)",
    "Key ed": 'CREATE TABLE "Key ed"(id INTEGER PRIMARY KEY, "a ""b" TEXT, c BLOB)',
    "auto": "CREATE TABLE auto(id INTEGER PRIMARY KEY AUTOINCREMENT, a, c)",
    "flat": "CREATE TABLE flat(a, b INTEGER, c, PRIMARY KEY(b, a)) WITHOUT ROWID",
    "gen": "CREATE TABLE gen(a INTEGER, b AS (a * 2), s AS (a + 1) STORED, c TEXT)",
    "strict": "CREATE TABLE strict(a INTEGER NOT NULL, rowid TEXT, c ANY) STRICT",
}


def value(rng):
    return rng.choice([
        lambda: None, lambda: rng.randint(-2**63, 2**63 - 1), lambda: rng.randint(-200, 200), lambda: rng.choice([0, 1]),
        lambda: rng.uniform(-1e9, 1e9), lambda: rng.choice([1e300, 5e-324, 0.1, 3.0, float("inf"), 1e16]),
        lambda: "it's \"ok\" é 漢" * rng.randint(0, 6), lambda: "ab" if SQLITE else "a\0b", lambda: "x" * rng.choice([10, 500, 9000]),
        lambda: rng.randbytes(rng.choice([0, 3, 40, 3000])),
    ])()


def make(path, rng):
    db = sqlite3.connect(path, isolation_level=None)
    db.create_function("dice", 0, lambda: rng.randrange(3) == 0)
    db.execute(f"PRAGMA page_size={rng.choice([512, 1024, 4096, 4096, 65536])}")
    db.execute(f"PRAGMA auto_vacuum={rng.choice([0, 0, 0, 1])}")
    db.execute(f"PRAGMA user_version={rng.randint(-5, 5)}")
    db.execute(f"PRAGMA journal_mode={rng.choice(['delete', 'wal'])}")
    for name in rng.sample(list(TABLES), rng.randint(1, 4)):
        db.execute(TABLES[name])
        db.execute("BEGIN")
        for i in range(rng.choice([0, 3, 60, 300])):
            v = lambda: value(rng)
            text = lambda: rng.choice([None, "t%d" % i, "é" * rng.randint(1, 50)])
            if name == "plain":
                db.execute("INSERT INTO plain VALUES(?,?,?)", (v(), v(), v()))
            elif name == "Key ed":
                db.execute('INSERT OR IGNORE INTO "Key ed" VALUES(?,?,?)', (rng.choice([None, rng.randint(-10**6, 10**6)]), text(), v()))
            elif name == "auto":
                db.execute("INSERT INTO auto(a, c) VALUES(?,?)", (v(), v()))
            elif name == "flat":
                db.execute("INSERT OR IGNORE INTO flat VALUES(?,?,?)", (rng.choice(["k%d" % i, i, b"%d" % i]), rng.randint(0, 9), v()))
            elif name == "gen":
                db.execute("INSERT INTO gen(a, c) VALUES(?,?)", (rng.randint(-99, 99), text()))
            else:
                db.execute("INSERT INTO strict VALUES(?,?,?)", (i, text(), v()))
        if rng.random() < .4:
            db.execute(f'DELETE FROM "{name}" WHERE dice()')
        db.execute("COMMIT")
        if rng.random() < .4 and name != "flat":
            db.execute(f'ALTER TABLE "{name}" ADD COLUMN later TEXT DEFAULT \'new\'')
        if rng.random() < .5:
            db.execute(f'CREATE INDEX "i {name}" ON "{name}"(c)' + rng.choice(["", " WHERE c IS NOT NULL"]))
        if rng.random() < .2:
            db.execute(f'CREATE VIEW "v {name}" AS SELECT c FROM "{name}"')
            db.execute(f'CREATE TRIGGER "g {name}" AFTER DELETE ON "{name}" BEGIN SELECT 1; END')
    return db


def dump(path):
    db = sqlite3.connect(path)
    db.text_factory = bytes
    schema = db.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_stat%' ORDER BY 1, 2").fetchall()
    out = {}
    for kind, name, _, _ in schema:
        name = name.decode()
        if kind != b"table":
            continue
        rowid = "" if name in ("flat", "sqlite_sequence", "lost_and_found") else "_rowid_, "
        cols = [c[1].decode().replace('"', '""') for c in db.execute(f'PRAGMA table_xinfo("{name}")')]
        out[name] = collections.Counter(db.execute(f'SELECT {rowid}{", ".join(f"""typeof("{c}"), "{c}" """ for c in cols)} FROM "{name}"'))
    ok = db.execute("PRAGMA integrity_check").fetchall()
    version = db.execute("PRAGMA user_version").fetchone()
    db.close()
    return schema, out, version, ok


def damage(path, rng):
    """All kinds but "bytes" only remove data. A changed byte inside a value is still a possible value, so no tool can see it."""
    data = bytearray(path.read_bytes())
    size = int.from_bytes(data[16:18], "big")
    size = 65536 if size == 1 else size
    pages = len(data) // size
    how = rng.choice(["page", "page", "pages", "cut", "header", "bytes"])
    if how == "cut" and pages > 2:
        del data[rng.randrange(size * 2, len(data)):]
    elif how == "bytes":
        for _ in range(rng.choice([1, 5, 100])):
            data[rng.randrange(len(data))] = rng.randrange(256)
    elif how == "header":
        n = rng.choice([16, 100])
        data[:n] = rng.choice([bytes(n), rng.randbytes(n)])
    elif pages > 1:
        for _ in range(1 if how == "page" else 4):
            n = rng.randrange(1, pages)
            data[n * size:(n + 1) * size] = rng.choice([bytes(size), rng.randbytes(size)])
    path.write_bytes(data)
    return how


def run(*args):
    return subprocess.run([str(a) for a in args], capture_output=True, timeout=60)


def kept(copy, truth):
    """Rows of the original tables that `copy` has, rows with a zeroed end, and rows that it invented.

    If the last page of a long value is now zeros, its size is still correct, so no tool can see that damage.
    """
    good = zeroed = bad = 0
    for name, rows in dump(copy)[1].items():
        if name in truth:
            good += (rows & truth[name]).total()
            for row, n in (rows - truth[name]).items():
                if any(isinstance(v, bytes) and v.endswith(b"\0") for v in row):
                    zeroed += n
                else:
                    bad += n
    return good, zeroed, bad


def case(n):
    rng = random.Random(f"{SEED}/{n}")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        file, copy = tmp / "a.db", tmp / "b.db"
        db = make(file, rng)
        before = dump(file)
        assert before[3] == [(b"ok",)]
        hurt = rng.random() < .7
        # An open connection leaves changes in the -wal file. A closed one moves them into the main file.
        if hurt:
            db.close()
            how = damage(file, rng)
        else:
            how = "intact"
        original = file.read_bytes()
        check, fix = run(SCAB, "check", file), run(SCAB, "fix", file, copy)
        text = f"case {n} ({how}): {check.stdout.decode()}{check.stderr.decode()}{fix.stdout.decode()}{fix.stderr.decode()}"
        assert file.read_bytes() == original, text + "THE ORIGINAL CHANGED"
        if not hurt:
            assert check.returncode == 0 and fix.returncode == 0, text
            after = dump(copy)
            assert after == before, f"{text}{[(a, b) for a, b in zip(before, after) if a != b]}"[:3000]
            db.close()
            return how, 0, 0, 0, 0
        if how == "bytes" and b"is not a SQLite database" in fix.stderr:
            return how, 0, 0, 0, 0
        assert check.returncode in (0, 1) and fix.returncode in (0, 1) and (copy.exists() or b"nothing in" in fix.stderr), text
        if not copy.exists():
            return how, sum(rows.total() for rows in before[1].values()), 0, 0, 0
        if how == "bytes":
            assert run("sqlite3" if not SQLITE else SQLITE, copy, "PRAGMA integrity_check").stdout == b"ok\n", text
            return how, 0, 0, 0, 0
        assert dump(copy)[3] == [(b"ok",)], text
        total = sum(rows.total() for name, rows in before[1].items() if name != "sqlite_sequence")
        truth = {k: v for k, v in before[1].items() if k != "sqlite_sequence"}
        good, zeroed, invented = kept(copy, truth)
        assert not invented, f"{text}{invented} rows were not in the original"
        assert check.returncode == 1 or good + zeroed == total, text + "missed damage"
        theirs = 0
        if SQLITE:
            sql = run(SQLITE, file, ".recover").stdout
            other = tmp / "c.db"
            subprocess.run([SQLITE, str(other)], input=sql, capture_output=True, timeout=60)
            try:
                theirs = kept(other, truth)[0]
            except sqlite3.Error:
                pass
        return how, total, good, theirs, 0


def guarded(n):
    try:
        return case(n)
    except Exception as e:  # noqa: BLE001 - a crash of one case is a result
        return "FAILED", 0, 0, 0, f"{type(e).__name__}: {e}"


with ThreadPoolExecutor(os.cpu_count()) as pool:
    results = list(pool.map(guarded, range(CASES)))
print(f"{CASES} cases, seed {SEED}, SQLite {sqlite3.sqlite_version}")
for how in sorted({r[0] for r in results}):
    rows = [r for r in results if r[0] == how]
    line = f"{how}: {len(rows)} cases"
    if how not in ("intact", "bytes", "FAILED"):
        line += f", {sum(r[1] for r in rows)} rows, scab kept {sum(r[2] for r in rows)}"
        line += f", .recover kept {sum(r[3] for r in rows)}" if SQLITE else ""
    print(line)
failed = [r[4] for r in results if r[0] == "FAILED"]
for f in failed[:6]:
    print("---\n" + f[:1500])
sys.exit(bool(failed))
