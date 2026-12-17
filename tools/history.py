"""Keep the 340B registry's history small: one full copy a month, one delta a day.

A snapshot (from `opais snapshot`) is about 300 MB of JSON for the whole country.
Keeping one a day would grow by gigabytes a year. Most entities do not change from
one day to the next, so a day is kept as a delta: the full record of every entity
that is new or changed, and the 340B ID of every entity that is gone. Entities are
kept in 340B ID order, as `opais snapshot` writes them.

  make   OLD NEW OUT.json.gz     write the delta from snapshot OLD to snapshot NEW
  apply  BASE OUT DELTA...       rebuild a day: the base snapshot, then each delta in order
  check  OLD NEW                 make the delta, apply it to OLD, and confirm the result
                                 is NEW byte for byte (exit 1 if not)
  latest OUT                     rebuild the newest recorded day: download the newest full
                                 copy named in bases.json, check its fingerprint, then apply
                                 every later delta in days/
  record OLD NEW                 write days/YYYY/<day>.delta.json.gz, apply it back to OLD and
                                 confirm it gives NEW (stops if not)
  base   NEW OUT.json.gz         write NEW as a full copy, ready to attach to a release
  gaps                           list the days not kept between the first and the last day
                                 kept (a delta that starts more than one day before it ends)
  gap-notes                      for each day not kept, write days/YYYY/<day>.md if it is
                                 missing, and flag it once at the top of the next day's report;
                                 never touches a delta and never fails the run

Standard library only. Run with python3 -I.
"""

from __future__ import annotations

import datetime
import gzip
import hashlib
import http.client
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

FORMAT = "clinx-registry-delta"
VERSION = 1


def load(path: Path) -> dict[str, Any]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        data: dict[str, Any] = json.load(f)
    return data


def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def by_id(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for e in snapshot["entities"]:
        key = e["id_340b"]
        if key in out:
            raise SystemExit(f"two entities share the 340B ID {key}")
        out[key] = e
    return out


def make(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    a, b = by_id(old), by_id(new)
    upserts = [b[k] for k in sorted(b) if k not in a or canon(a[k]) != canon(b[k])]
    removed = sorted(set(a) - set(b))
    head = {k: v for k, v in new.items() if k != "entities"}
    return {
        "format": FORMAT,
        "format_version": VERSION,
        "from_date": old["taken_on"],
        "to_date": new["taken_on"],
        "from_sha256": old.get("source_sha256"),
        "head": head,
        "upserts": upserts,
        "removed": removed,
    }


def apply(base: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    if delta.get("format") != FORMAT:
        raise SystemExit("not a registry delta")
    if delta["from_date"] != base["taken_on"]:
        raise SystemExit(f"delta starts on {delta['from_date']}, base is {base['taken_on']}")
    cur = by_id(base)
    for k in delta["removed"]:
        cur.pop(k)
    for e in delta["upserts"]:
        cur[e["id_340b"]] = e
    if len(cur) != delta["head"].get("entity_count", len(cur)):
        raise SystemExit("the rebuilt day does not hold as many entities as the delta says")
    return {**delta["head"], "entities": [cur[k] for k in sorted(cur)]}


def write(obj: dict[str, Any], path: Path) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=None, sort_keys=True)
    if path.suffix == ".gz":
        with gzip.GzipFile(path, "wb", mtime=0, compresslevel=9) as f:
            f.write(text.encode("utf-8"))
    else:
        path.write_text(text, encoding="utf-8")


ROOT = Path(__file__).resolve().parent.parent
BASES = ROOT / "bases.json"
DAYS = ROOT / "days"


def delta_path(day: str) -> Path:
    return DAYS / day[:4] / f"{day}.delta.json.gz"


def bases() -> list[dict[str, str]]:
    found: list[dict[str, str]] = json.loads(BASES.read_text(encoding="utf-8"))["bases"]
    return sorted(found, key=lambda b: b["date"])


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


TRIES = 3
WAIT_SECONDS = 20
NO_ANSWER_SECONDS = 120


def fetch(url: str, dest: Path) -> None:
    """Download url to dest. No answer, a dropped connection or a 5xx is tried again after a
    wait, three tries in all. A 401, 403, 429 or any other refusal is not asked again."""
    for attempt in range(1, TRIES + 1):
        try:
            # a fixed https address
            with urllib.request.urlopen(url, timeout=NO_ANSWER_SECONDS) as answer:  # noqa: S310
                with open(dest, "wb") as out:
                    shutil.copyfileobj(answer, out)
            return
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == TRIES:
                raise SystemExit(f"{url} answered {e.code} {e.reason}") from e
        except (OSError, http.client.HTTPException) as e:
            if attempt == TRIES:
                raise SystemExit(f"{url} did not answer after {TRIES} tries: {e}") from e
        time.sleep(WAIT_SECONDS * attempt)


def latest(out: Path) -> str:
    base = bases()[-1]
    local = out.with_name(Path(base["url"]).name)
    if not local.exists() or sha256(local) != base["sha256"]:
        fetch(base["url"], local)
    if sha256(local) != base["sha256"]:
        raise SystemExit(f"the full copy of {base['date']} does not match its fingerprint")
    day = load(local)
    later = sorted(p for p in DAYS.glob("*/*.delta.json.gz") if p.name[:10] > base["date"])
    for p in later:
        day = apply(day, load(p))
    write(day, out)
    return str(day["taken_on"])


def write_base(new: Path, out: Path) -> None:
    with open(new, "rb") as src, gzip.GzipFile(out, "wb", mtime=0, compresslevel=9) as f:
        for block in iter(lambda: src.read(1 << 20), b""):
            f.write(block)


def spans(days: Path) -> list[tuple[str, str]]:
    """The (from_date, to_date) of every delta in days/, in order.

    Each delta is named for its day and starts from the day kept before it, so the names
    give the answer. Only the first delta is opened, for the day of the full copy it follows.
    """
    names = sorted(p.name[:10] for p in days.glob("*/*.delta.json.gz"))
    if not names:
        return []
    first = str(load(days / names[0][:4] / f"{names[0]}.delta.json.gz")["from_date"])
    return list(zip([first, *names[:-1]], names))


def gaps(days: Path) -> list[tuple[list[str], str, str]]:
    """The days not kept: for each delta that starts more than one day before it ends, the
    days in between, the last day kept before them and the next day kept."""
    out = []
    for start, end in spans(days):
        a, b = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
        missing = [(a + datetime.timedelta(n)).isoformat() for n in range(1, (b - a).days)]
        if missing:
            out.append((missing, start, end))
    return out


def link(from_day: str, to_day: str) -> str:
    """A relative link from the file of one day to the file of another."""
    name = f"{to_day}.md"
    return name if from_day[:4] == to_day[:4] else f"../{to_day[:4]}/{name}"


def listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def gap_note(day: str, before: str, after: str) -> str:
    return (
        f"# No copy was kept on {day}\n\n"
        f"No export of the registry was kept for this day. HRSA publishes only the current "
        f"export, so the registry as it stood on {day} cannot be rebuilt.\n\n"
        f"- Last day kept before it: {before}\n"
        f"- Next day kept: {after}\n\n"
        f"The report of {after} ([{after}.md]({link(day, after)})) compares that day with "
        f"{before}. It shows the net difference between the two: a change first seen there was "
        f"made some time after the export of {before} was pulled and before the export of "
        f"{after} was pulled. A change made and undone in between does not appear.\n"
    )


def gap_line(missing: list[str], before: str, after: str) -> str:
    links = ", ".join(f"[{m}.md]({link(after, m)})" for m in missing)
    return (f"> No copy was kept on {listed(missing)}. This report compares {before} with "
            f"{after} and holds the net difference between them; a change made and undone in "
            f"between does not appear. See {links}.")


def gap_notes(days: Path) -> list[str]:
    """Write down each day not kept. Safe to run again: an existing note is never rewritten,
    the flag goes into the next report only once, and no delta is touched."""
    done = []
    for missing, before, after in gaps(days):
        for day in missing:
            note = days / day[:4] / f"{day}.md"
            try:
                if not note.exists():
                    note.parent.mkdir(parents=True, exist_ok=True)
                    note.write_text(gap_note(day, before, after), encoding="utf-8")
                    done.append(f"wrote {note.relative_to(days.parent)}")
            except OSError as e:
                done.append(f"could not write the note of {day}: {e}")
        report = days / after[:4] / f"{after}.md"
        line = gap_line(missing, before, after)
        try:
            if not report.exists():
                continue
            text = report.read_text(encoding="utf-8")
            if line in text:
                continue
            title, _, rest = text.partition("\n")
            if title.startswith("# "):
                text = f"{title}\n\n{line}\n\n" + rest.lstrip("\n")
            else:
                text = f"{line}\n\n{text}"
            report.write_text(text, encoding="utf-8")
            done.append(f"flagged {report.relative_to(days.parent)}")
        except OSError as e:
            done.append(f"could not flag the report of {after}: {e}")
    return done


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, args = argv[1], [Path(a) for a in argv[2:]]
    if cmd == "make" and len(args) == 3:
        d = make(load(args[0]), load(args[1]))
        write(d, args[2])
        print(f"{d['from_date']} -> {d['to_date']}: {len(d['upserts'])} new or changed, "
              f"{len(d['removed'])} gone; {args[2].stat().st_size:,} bytes")
        return 0
    if cmd == "apply" and len(args) >= 3:
        day = load(args[0])
        for p in args[2:]:
            day = apply(day, load(p))
        write(day, args[1])
        print(f"rebuilt {day['taken_on']}: {len(day['entities'])} entities")
        return 0
    if cmd == "check" and len(args) == 2:
        old, new = load(args[0]), load(args[1])
        rebuilt = apply(old, json.loads(canon(make(old, new))))
        ok = canon(rebuilt) == canon(new)
        print("check: the rebuilt day matches" if ok else "check: MISMATCH")
        return 0 if ok else 1
    if cmd == "latest" and len(args) == 1:
        print(f"rebuilt {latest(args[0])} from the full copy and the deltas")
        return 0
    if cmd == "record" and len(args) == 2:
        old, new = load(args[0]), load(args[1])
        d = make(old, new)
        path = delta_path(str(d["to_date"]))
        path.parent.mkdir(parents=True, exist_ok=True)
        write(d, path)
        if canon(apply(old, load(path))) != canon(new):
            path.unlink()
            raise SystemExit("the delta does not rebuild the new day; nothing kept")
        print(f"{d['from_date']} -> {d['to_date']}: {len(d['upserts'])} new or changed, "
              f"{len(d['removed'])} gone; {path.stat().st_size:,} bytes")
        return 0
    if cmd == "base" and len(args) == 2:
        write_base(args[0], args[1])
        print(f"{args[1].name}: {args[1].stat().st_size:,} bytes, sha256 {sha256(args[1])}")
        return 0
    if cmd == "gaps" and not args:
        found = gaps(DAYS)
        for missing, before, after in found:
            for day in missing:
                print(f"{day} not kept (the report of {after} compares with {before})")
        if not found:
            print("no days missing")
        return 0
    if cmd == "gap-notes" and not args:
        try:
            done = gap_notes(DAYS)
        except Exception as e:  # noqa: BLE001 (a note is never worth failing the run)
            done = [f"could not write the notes of days not kept: {e}"]
        print("\n".join(done) if done else "gap notes: nothing to write")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
