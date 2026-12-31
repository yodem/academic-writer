"""tools/dates_page.py: the page of open dates in a course book, built by code."""
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import dates_page as dp  # noqa: E402

TODAY = date(2026, 12, 31)
TERM = {"semesters": {"A": {"start": "2026-10-11", "end": "2027-01-29"}, "B": {"start": "2027-03-07", "end": "2027-06-25"}}}
COURSE = {"slug": "c1", "name": "Course one", "book_id": "b1", "lemida_course_id": 7, "slots": [{"day": "Mon", "start": "12:00", "end": "14:00", "semester": "yearly"}],
          "tasks": [{"title": "Handed in", "due_at": "2027-01-05T10:00:00+02:00", "status": "submitted", "chore_ids": ["x1"]},
                    {"title": "Same as a chore", "due_at": "2027-01-03T23:59:00+02:00", "status": "open", "chore_ids": ["x2"]},
                    {"title": "Only a task", "due_at": "2027-01-04T23:59:00+02:00", "status": "open", "chore_ids": []}]}


def chore(cid, title, due, kind="assignment", status="open", course="c1"):
    return {"id": cid, "title": title, "due_at": due, "kind": kind, "status": status, "course": course}


CHORES = [chore("x1", "Handed in", "2027-01-05T10:00:00+02:00"), chore("x2", "Lesson 10", "2027-01-03T23:59:00+02:00"),
          chore("x3", "Yesterday", "2026-12-30T12:00:00+02:00"), chore("x4", "Today", "2026-12-31T08:00:00+02:00", "manual"),
          chore("x5", "Done", "2027-01-09T12:00:00+02:00", status="done"), chore("x6", "Other course", "2027-01-09T12:00:00+02:00", course="c2"),
          chore("x7", "No date yet", None, "exam"), chore("x8", "A chore of the machine", None, "manual")]


def test_only_what_is_open_and_not_over_each_once_nearest_first():
    assert [title for _, title, _ in dp.open_items(COURSE, CHORES, TODAY)] == ["Today", "Lesson 10", "Only a task", "No date yet"]


def test_a_line_leaves_when_its_date_has_passed():
    assert "Lesson 10" in dp.render(COURSE, CHORES, [], TERM, date(2027, 1, 3))
    assert "Lesson 10" not in dp.render(COURSE, CHORES, [], TERM, date(2027, 1, 4))


@pytest.mark.parametrize("day, expected", [(date(2026, 12, 31), "יום שני, 4.1.2027"), (date(2027, 1, 4), "יום שני, 4.1.2027"),
                                           (date(2027, 2, 1), "יום שני, 8.3.2027"), (date(2027, 6, 26), None)])
def test_next_meeting_knows_the_semesters(day, expected):
    got = dp.next_meeting(COURSE, TERM, day)
    assert got is None if expected is None else got.startswith(expected)


def test_notes_stay_two_weeks_and_a_deadline_is_not_a_note(tmp_path):
    f = tmp_path / "n.json"
    note = lambda day, title, kind="announcement": {"date": day, "title": title, "kind": kind, "text": "t", "url": "https://x"}  # noqa: E731
    f.write_text(json.dumps({"notes": [note("2026-12-17", "last day"), note("2026-12-16", "too old"), note("2027-01-10", "ahead", "event"),
                                       note("2026-12-30", "deadline", "assignment"), note("not a date", "bad")]}))
    (tmp_path / "broken.json").write_text("{")
    assert [n["title"] for n in dp.recent_notes([f, f, tmp_path / "broken.json"], TODAY)] == ["ahead", "last day"]


def test_the_page_has_one_heading_a_load_line_the_lasting_rules_and_no_build_date():
    text = dp.render({**COURSE, "standing": ["Late hand-ins  by mail"]}, CHORES, [], TERM, TODAY)
    assert text.startswith("# Course · מועדים ומטלות\n\n> Load this page when: ")
    assert sum(line.startswith("# ") for line in text.splitlines()) == 1
    assert "- Late hand-ins by mail" in text and "31.12.2026 08:00" in text
    assert text.count("31.12.2026") == 1  # only the open item, so an unchanged day writes nothing


class Book:
    """A book whose write resets the contents list, as Trove does."""

    def __init__(self, monkeypatch, tmp_path, title="Course · Changelog - old", page="# Course · Changelog\n\n- 2026-10-12 · made\n"):
        self.toc = [{"title": "Course · Course one - about", "page": 1, "level": 1}, {"title": title, "page": 2, "level": 1}]
        self.pages, self.version, self.locks, self.restored, self.puts = {2: page}, 5, [], [], 0
        monkeypatch.setattr(dp, "fetch_toc", lambda book: (self.toc, 2, ""))
        monkeypatch.setattr(dp.tr, "book_version", lambda book: self.version)
        monkeypatch.setattr(dp, "page_text", lambda book, page: self.pages[page])
        monkeypatch.setattr(dp, "put_page", self.put)
        monkeypatch.setattr(dp, "restore_toc", lambda course, toc, page, count: self.restored.append((page, count)))
        monkeypatch.setattr(dp, "lock", lambda action, slug: self.locks.append(action) or True)
        self.reg = tmp_path
        (tmp_path / "queue" / "trove-notes").mkdir(parents=True)
        self.note = tmp_path / "queue" / "trove-notes" / "c1-2026.json"
        self.note.write_text("{}")

    def put(self, book, page, text, version):
        assert version == self.version
        self.pages[page], self.version, self.puts = text, self.version + 1, self.puts + 1


def test_the_old_log_is_replaced_in_its_place_and_the_second_run_writes_nothing(monkeypatch, tmp_path):
    book = Book(monkeypatch, tmp_path)
    text = dp.render(COURSE, CHORES, [], TERM, TODAY)
    assert dp.update(COURSE, text, book.reg, [book.note]) == "written on page 2"
    assert book.pages[2] == text and book.restored == [(2, 2)] and book.locks == ["acquire", "release"]
    assert (book.reg / "queue/trove-notes/done/c1-2026.json").exists()
    book.toc[1]["title"] = "Course · מועדים ומטלות - x"
    assert dp.update(COURSE, text + "\n\n", book.reg, []) == "unchanged"
    assert book.puts == 1


def test_a_failure_keeps_the_notes_and_releases_the_lock(monkeypatch, tmp_path):
    book = Book(monkeypatch, tmp_path)

    def fail(*_):
        raise RuntimeError("the contents list fails the audit")
    monkeypatch.setattr(dp, "restore_toc", fail)
    with pytest.raises(RuntimeError):
        dp.update(COURSE, "# new", book.reg, [book.note])
    assert book.note.exists() and book.locks == ["acquire", "release"]


def test_a_book_without_the_page_and_a_held_book_are_not_written(monkeypatch, tmp_path):
    book = Book(monkeypatch, tmp_path, title="Something else - x")
    with pytest.raises(RuntimeError, match="no single page"):
        dp.update(COURSE, "# new", book.reg, [])
    monkeypatch.setattr(dp, "lock", lambda action, slug: False)
    assert dp.update(COURSE, "# new", book.reg, []).startswith("held")
    assert book.puts == 0


def test_the_saved_contents_list_goes_back_with_its_repeated_pages(monkeypatch):
    toc = [{"title": "Course · Changelog - old", "page": 3, "level": 1, "bytes": 9}, {"title": "Sources - a", "page": 4, "level": 1},
           {"title": "Text - b", "page": 4, "level": 2}]
    sent = {}

    def run(args, **_):
        sent["toc"] = json.loads(args[args.index("--toc") + 1])
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    monkeypatch.setattr(dp.subprocess, "run", run)
    monkeypatch.setattr(dp, "fetch_toc", lambda book: (sent["toc"], 4, ""))
    dp.restore_toc(COURSE, toc, 3, 4)
    assert sent["toc"][0] == {"title": f"{dp.TITLE} - {dp.HINT}", "page": 3, "level": 1}
    assert sent["toc"][1:] == [{k: e[k] for k in ("title", "page", "level")} for e in toc[1:]]
    with pytest.raises(RuntimeError, match="had 5 pages and has 4"):
        dp.restore_toc(COURSE, toc, 3, 5)
    monkeypatch.setattr(dp, "fetch_toc", lambda book: (sent["toc"][:-1], 4, ""))
    with pytest.raises(RuntimeError, match="does not show"):
        dp.restore_toc(COURSE, toc, 3, 4)


@pytest.mark.parametrize("read_at, says", [("2026-12-30T23:00:00+02:00", None), ("2026-12-28T23:00:00+02:00", "28.12.2026"), (None, "לא ידוע")])
def test_a_page_says_when_the_dates_may_be_old(tmp_path, read_at, says):
    (tmp_path / "nightly-status.json").write_text(json.dumps({"read_at": read_at}))
    warning = dp.freshness(tmp_path, TODAY)
    assert warning is None if says is None else says in warning
    if warning:
        assert warning in dp.render(COURSE, CHORES, [], TERM, TODAY, warning)


def test_without_the_record_of_chores_no_page_is_written(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dp, "registry_dir", lambda: tmp_path)
    monkeypatch.setattr(dp, "load_registry", lambda: [COURSE])
    monkeypatch.setattr(dp, "update", lambda *a: pytest.fail("wrote"))
    assert dp.main(["--all", "--apply"]) == 1
    assert "no page was written" in capsys.readouterr().err
