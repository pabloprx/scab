<div align="center">

# scab

**Repairs broken SQLite files. Written in [Blood](https://blood-lang.org).**

[![test](https://github.com/pabloprx/scab/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/pabloprx/scab/actions/workflows/test.yml)

</div>

[`broken.db`](broken.db) is in this repo. SQLite cannot open it:

```console
$ sqlite3 broken.db 'SELECT * FROM wounds'
Error: in prepare, malformed database schema (g) - cannot create trigger on system table (11)

$ scab check broken.db
  wounds: 3 rows
problem: trigger g is on the internal table sqlite_sequence: SQLite refuses to open this file

$ scab fix broken.db fixed.db
found: trigger g is on the internal table sqlite_sequence: SQLite refuses to open this file
Wrote fixed.db with 3 rows.

$ sqlite3 fixed.db 'SELECT * FROM wounds'
1|left knee|0
2|right elbow|0
3|production|0
```

A bug in Blood's own SQLite engine can make a file like this. I found it while testing [bloodbORM](https://github.com/pabloprx/bloodborm) and [reported it](https://github.com/anomalyco/blood/issues/3305).

> [!WARNING]
> **This is an experiment**, and Blood is early pre-alpha. For data that matters, make a copy of the file first, and try SQLite's own [`.recover`](https://www.sqlite.org/recovery.html) too.

## Build it

You need [Blood](https://blood-lang.org) 0.0.22.

```sh
git clone https://github.com/pabloprx/scab && cd scab
blood pkg fetch
blood build scab.main -o ./scab
./scab fix broken.db fixed.db
```

## Commands

| Command | What it does | Exit status |
|---|---|---|
| `check FILE` | Shows what is wrong | 1 if there is damage |
| `fix FILE COPY` | Writes a repaired copy, and then checks that copy | 1 if something is not back in its place |
| `sql FILE` | Prints the repaired database as SQL: `scab sql broken.db \| sqlite3 fixed.db` | 1 if Blood's engine refused a table, index, view or trigger |

It never changes `FILE`, and never overwrites a file. A wrong command line exits with 2.

## How it works

Scab does not ask SQLite to open the file. It reads the pages itself and trusts nothing in them.

1. **It walks each table's pages.** A bad page or row is counted and skipped, and the rest is kept. If the file header is gone, it tries each page size and uses the one that makes the most rows readable.
2. **It looks for rows that no table owns.** If only one table has missing pages and the list of free pages is good, those rows are from that table, so they go back there. If not, they go to a table named `lost_and_found`, as in `.recover`.
3. **It builds a new database** with the tables and rows, and then the indexes, views and triggers. So a damaged index is always made again.

It also reads the committed changes in the `-wal` file.

## Tests

[`fuzz/fuzz.py`](fuzz/fuzz.py) makes random databases with the real SQLite, damages most of them, and repairs them.

- **Not damaged:** the copy must have exactly the same schema and rows.
- **Damaged:** SQLite's `integrity_check` must accept the copy, and a row that was not in the original is a failure. There is one exception, in [Limits](#limits).

CI runs 2,000 cases on Linux for each push. On macOS (Apple silicon) I ran the tests and 4,000 cases by hand, on 2026-12-24.

Rows that are back in their own table, exactly as before, in 1,203 databases with lost data:

| Damage | Rows | scab | `.recover` (SQLite 3.55.0) |
|---|--:|--:|--:|
| One page lost | 94,574 | 89,696 | 86,639 |
| Up to four pages lost | 48,702 | 41,223 | 39,329 |
| End of the file lost | 36,159 | 18,670 | 18,455 |
| File header lost | 48,365 | 48,365 | 35,539 |

This is my own test with my own damage, so do not read too much into it. `.recover` puts more rows in `lost_and_found`, and those are not counted here. It is also faster: a file of 159 MB took it 10 seconds, and `scab fix` 15. To run it yourself: `python3 fuzz/fuzz.py ./scab 2000 1 /path/to/sqlite3`.

The `sqlite3` package of Ubuntu 24.04 cannot run `.recover` at all (`no such table: sqlite_dbpage`).

## Limits

- **It cannot see each type of damage.** If a byte changes inside a value, or the end of a long value is now zeros, the row still looks correct.
- `check` compares the number of entries in an index with its table, not each entry. `fix` always makes the indexes again.
- UTF-16 and encrypted databases are refused.
- Virtual tables, such as FTS5, are not restored.
- If Blood's engine does not accept a `CREATE TABLE`, for example with `ON CONFLICT`, `fix` names the table and puts its rows in `lost_and_found`. It also names each index, view or trigger that it cannot make, such as an index on an expression.
- `sqlite_stat` tables are not copied. Run `ANALYZE` again if you need them.
- If there is a `-journal` file, a transaction did not finish. Scab tells you, but does not undo it.
- The full file is read into memory.

## License

MIT
