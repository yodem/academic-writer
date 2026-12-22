"""verdicts.py: the fact check's saved replies are checked by code before any audit field is written."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
GRADER = ROOT / "evals" / "graders" / "podcast_grounding.py"

sys.path.insert(0, str(PODCAST))
import intent  # noqa: E402
import locate  # noqa: E402
import render  # noqa: E402
import verdicts  # noqa: E402

# niqqud, both kinds of quotes, a gershayim, a maqaf, dashes, a newline and a double space
TEXTS = {
    "he": ['הָעוֹרֵךְ הָרִאשׁוֹן "קָרָא" אֶת־הַסֵּפֶר,', "כך לפי ת\"ל \u2014 ובלי ספק.", "'האם' זה  הכול?"],
    "en": ['The editor \u201cread\u201d the book first,', "he says \u2014 and 'no one' disagrees.", "Is that  all?"],
}
GAPS = [" ", "\n\n"]
LANGS = sorted(TEXTS)


def _spoken(lang):
    a, b, c = TEXTS[lang]
    return a + GAPS[0] + b + GAPS[1] + c


def _episode(tmp_path, lang):
    def turn(tid, text, claim=True):
        return {"id": tid, "speaker": "A", "text": text, "kind": "claim" if claim else "framing",
                "claims": [{"text": "x", "passages": ["p1"]}] if claim else [], "audit": {"status": "pending"}}
    ep = {"title": "T", "slug": "t", "language": lang, "format": "dialogue", "sources": [],
          "hosts": {"A": {"name": "a", "role": "host", "gender": "female"}},
          "segments": [{"id": "s1", "title": "one", "turns": [turn("t1", _spoken(lang)), turn("t2", TEXTS[lang][0])]},
                       {"id": "s2", "title": "two", "turns": [turn("t3", TEXTS[lang][2], claim=False)]}]}
    path = tmp_path / "episode.json"
    path.write_text(json.dumps(ep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _evidence(tmp_path, {"p1": "p. 12"})
    return path


def _evidence(folder, locators):
    passages = [{"id": i, "sourceId": "src", "locator": loc, "quote": "q"} for i, loc in locators.items()]
    (folder / "evidence.json").write_text(json.dumps({"passages": passages}, ensure_ascii=False), encoding="utf-8")


def _clause(text, verdict="supported", reason=None, passage="p1", page=12):
    clause = {"text": text, "verdict": verdict, "reason": reason}
    if verdict == "supported":
        clause.update(passage=passage, locatorPage=page)
    return clause


def _row(tid, clauses, verdict="pass", opus=False, reason="ok"):
    return {"turnId": tid, "verdict": verdict, "needsOpus": opus, "reason": reason, "clauses": clauses,
            "supportQuote": None, "page": None}


def _rows(lang):
    return [_row("t1", [_clause(t) for t in TEXTS[lang]]), _row("t2", [_clause(TEXTS[lang][0])])]


def _reply(tmp_path, rows, name="audit.json", fence=False, raw=None):
    path = tmp_path / name
    text = raw if raw is not None else json.dumps({"segment": "s1", "results": rows}, ensure_ascii=False, indent=2)
    if fence:
        text = "```json\n%s\n```\n" % text
    path.write_text(text, encoding="utf-8")
    return path


def _run(episode, audit, second=None, turns="t1,t2"):
    argv = [str(episode), "--turns", turns, "--audit", str(audit),
            "--evidence", str(episode.parent / "evidence.json")]
    if second:
        argv += ["--second", str(second)]
    return verdicts.main(argv)


def _audits(episode):
    data = json.loads(episode.read_text(encoding="utf-8"))
    return {t["id"]: t["audit"] for s in data["segments"] for t in s["turns"]}


def _bare(audit):
    return {k: v for k, v in audit.items() if k != "sha"}


def _refused(episode, capsys, code=None, **kw):
    """Run, and require a refusal that left the episode and its folder exactly as they were."""
    before = episode.read_bytes()
    listing = sorted(p.name for p in episode.parent.iterdir())
    got = _run(episode, **kw)
    assert got == (verdicts.REFUSED if code is None else code)
    assert episode.read_bytes() == before
    assert sorted(p.name for p in episode.parent.iterdir()) == listing
    out = capsys.readouterr()
    assert "Traceback" not in out.err
    return out.err


@pytest.mark.parametrize("lang", LANGS)
def test_good_reply_writes_every_audit(tmp_path, lang):
    ep = _episode(tmp_path, lang)
    before = json.loads(ep.read_text(encoding="utf-8"))
    assert _run(ep, _reply(tmp_path, _rows(lang))) == 0
    after = json.loads(ep.read_text(encoding="utf-8"))
    audits = _audits(ep)
    assert _bare(audits["t1"]) == _bare(audits["t2"]) == {"status": "pass", "by": "podcast-auditor"}
    assert audits["t3"] == {"status": "pending"}
    for data in (before, after):
        for seg in data["segments"]:
            for turn in seg["turns"]:
                del turn["audit"]
    assert after == before


def test_a_failed_turn_is_written_with_its_reason(tmp_path):
    ep = _episode(tmp_path, "en")
    rows = _rows("en")
    rows[1] = _row("t2", [_clause(TEXTS["en"][0], "failed", "the page does not say this")], "fail", reason="")
    assert _run(ep, _reply(tmp_path, rows)) == 0
    assert _bare(_audits(ep)["t2"]) == {"status": "fail", "by": "podcast-auditor", "note": "the page does not say this"}


def _drop(rows):
    del rows[1]


def _twice(rows):
    rows.append(copy.deepcopy(rows[1]))


def _foreign(rows):
    rows.append(_row("t3", [_clause("x")]))


def _unknown(rows):
    rows.append(_row("t99", [_clause("x")]))


def _missing_clause(rows):
    del rows[0]["clauses"][1]


def _extra_words(rows):
    rows[0]["clauses"].append(_clause("And more."))


def _reordered(rows):
    rows[0]["clauses"].reverse()


def _changed_word(rows):
    rows[0]["clauses"][0]["text"] = rows[0]["clauses"][0]["text"][:-2]


def _blank_clause(rows):
    rows[0]["clauses"].insert(1, _clause(" "))


def _no_clauses(rows):
    rows[0]["clauses"] = []


def _bad_verdict(rows):
    rows[0]["verdict"] = "maybe"


def _capital_verdict(rows):
    rows[0]["verdict"] = "Pass"


def _bad_clause_verdict(rows):
    rows[0]["clauses"][0]["verdict"] = "ok"


def _opus_as_text(rows):
    rows[0]["needsOpus"] = "false"


def _no_reason_on_failure(rows):
    rows[0]["verdict"] = "fail"
    rows[0]["clauses"][0]["verdict"] = "failed"


def _pass_over_a_failed_clause(rows):
    rows[0]["clauses"][1] = _clause(rows[0]["clauses"][1]["text"], "failed", "invented")


def _not_a_row(rows):
    rows.append("t1")


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("spoil", [_drop, _twice, _foreign, _unknown, _missing_clause, _extra_words, _reordered,
                                   _changed_word, _blank_clause, _no_clauses, _bad_verdict, _capital_verdict,
                                   _bad_clause_verdict, _opus_as_text, _no_reason_on_failure,
                                   _pass_over_a_failed_clause, _not_a_row])
def test_refusals_write_nothing_and_name_the_turns(tmp_path, capsys, lang, spoil):
    ep = _episode(tmp_path, lang)
    rows = _rows(lang)
    spoil(rows)
    err = _refused(ep, capsys, audit=_reply(tmp_path, rows))
    assert "podcast auditor again: t1, t2" in err


def test_nothing_may_be_supported_on_a_turn_without_claims(tmp_path, capsys):
    ep = _episode(tmp_path, "en")
    reply = _reply(tmp_path, [_row("t3", [_clause(TEXTS["en"][2])])])
    _refused(ep, capsys, audit=reply, turns="t3")
    reply = _reply(tmp_path, [_row("t3", [_clause(TEXTS["en"][2], "not_factual")])])
    assert _run(ep, reply, turns="t3") == 0


@pytest.mark.parametrize("lang", LANGS)
def test_punctuation_and_niqqud_must_be_copied_exactly(tmp_path, capsys, lang):
    ep = _episode(tmp_path, lang)
    rows = _rows(lang)
    first = rows[0]["clauses"][0]
    first["text"] = first["text"].replace('"', "'").replace("\u201c", '"').replace("\u05be", "-")
    assert first["text"] != TEXTS[lang][0]
    _refused(ep, capsys, audit=_reply(tmp_path, rows))


def test_split_rules_for_space_between_pieces():
    assert verdicts.rebuilds(" a b \n c ", ["a b", "c"])
    assert verdicts.rebuilds("a\nb", ["a\nb"])
    assert verdicts.rebuilds("ab", ["a", "b"])
    assert not verdicts.rebuilds("a\nb", ["a b"])  # inside a piece the line break is part of the text
    assert not verdicts.rebuilds("a, b", ["a", "b"])  # the comma belongs to a piece
    assert not verdicts.rebuilds("a b", ["a"])


@pytest.mark.parametrize("raw", ["{not json", "", "[]", '{"segment": "s1"}', 'Here you go:\n```json\n{}\n```',
                                 '```json\n{"results": []}\n```\nDone.'])
def test_unreadable_reply_is_refused(tmp_path, capsys, raw):
    ep = _episode(tmp_path, "en")
    err = _refused(ep, capsys, audit=_reply(tmp_path, [], raw=raw))
    assert "t1, t2" in err


def test_missing_reply_file_is_refused(tmp_path, capsys):
    ep = _episode(tmp_path, "en")
    _refused(ep, capsys, audit=tmp_path / "none.json")


def test_one_code_fence_around_the_whole_reply_is_accepted(tmp_path):
    ep = _episode(tmp_path, "he")
    assert _run(ep, _reply(tmp_path, _rows("he"), fence=True)) == 0
    assert _audits(ep)["t1"]["status"] == "pass"


# ---- the second check ----------------------------------------------------

def _flagged(lang):
    rows = _rows(lang)
    rows[1]["needsOpus"] = True
    return rows


def _second(lang, verdict="pass"):
    clause = _clause(TEXTS[lang][0]) if verdict == "pass" else _clause(TEXTS[lang][0], "failed", "flipped")
    return _row("t2", [clause], verdict)


@pytest.mark.parametrize("lang", LANGS)
def test_flagged_turns_wait_for_the_second_check(tmp_path, capsys, lang):
    ep = _episode(tmp_path, lang)
    audit = _reply(tmp_path, _flagged(lang))
    err = _refused(ep, capsys, code=verdicts.NEEDS_SECOND, audit=audit)
    assert "second check: t2" in err and "t1" not in err
    assert _run(ep, audit, _reply(tmp_path, [_second(lang, "fail")], "second.json")) == 0
    audits = _audits(ep)
    assert _bare(audits["t1"]) == {"status": "pass", "by": "podcast-auditor"}
    assert _bare(audits["t2"]) == {"status": "fail", "by": "podcast-claim-checker", "note": "ok"}


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("spoil", ["none", "twice", "unflagged_too", "unflagged_only", "bad_clauses", "flag_again"])
def test_second_check_must_answer_exactly_the_flagged_turns(tmp_path, capsys, lang, spoil):
    ep = _episode(tmp_path, lang)
    row = _second(lang)
    other = _row("t1", [_clause(t) for t in TEXTS[lang]])
    if spoil == "bad_clauses":
        row["clauses"] = [_clause("other words")]
    if spoil == "flag_again":
        row["needsOpus"] = True
    rows = {"none": [], "twice": [row, row], "unflagged_too": [row, other], "unflagged_only": [other]}.get(spoil, [row])
    err = _refused(ep, capsys, audit=_reply(tmp_path, _flagged(lang)),
                   second=_reply(tmp_path, rows, "second.json"))
    assert "second check again: t2" in err


def test_second_check_reply_when_nothing_was_flagged_is_refused(tmp_path, capsys):
    ep = _episode(tmp_path, "en")
    _refused(ep, capsys, audit=_reply(tmp_path, _rows("en")),
             second=_reply(tmp_path, [_second("en")], "second.json"))


# ---- the cited page ---------------------------------------------------------

def _one(lang, **where):
    """A reply for turn t2 (one piece, citing p1), resting on ``where``."""
    return [_row("t2", [_clause(TEXTS[lang][0], **where)])]


def _cite(episode, passages):
    """Give turn t2 one claim per list of passage ids."""
    data = json.loads(episode.read_text(encoding="utf-8"))
    data["segments"][0]["turns"][1]["claims"] = [{"text": "x", "passages": ids} for ids in passages]
    episode.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("where", [{"page": 14}, {"page": 13}, {"passage": "p2", "page": 14},
                                   {"passage": "p9"}, {"passage": None}, {"page": None}, {"page": "12"},
                                   {"page": True}])
def test_support_from_anywhere_but_the_cited_page_is_refused(tmp_path, capsys, lang, where):
    ep = _episode(tmp_path, lang)
    _evidence(tmp_path, {"p1": "p. 12", "p2": "p. 14"})  # p2 exists but the turn does not cite it
    err = _refused(ep, capsys, audit=_reply(tmp_path, _one(lang, **where)), turns="t2")
    assert "podcast auditor again: t2" in err and "turn t2: " in err and "cite" in err


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("locator,page", [
    ("p. 12", 12), ("pp. 12-14", 13), ("pp. 12\u201314", 14), ("pp. 123-5", 125), ("pp. 12, 14", 14),
    ("vol. 2, p. 48, n. 3", 48), ("chap. 3, p. 48", 48), ("\u05e2\u05de' 48", 48),
    ("\u05db\u05e8\u05da 2, \u05e2\u05de\u05f3 48\u05be50", 49), ("412", 412), ("section 4", 4),
    ("printed p. 409", 409),  # the page the citation prints, whatever number Trove gives that page
    ("the opening of the preface", None), ("", 7)])
def test_the_locators_own_page_is_accepted(tmp_path, lang, locator, page):
    ep = _episode(tmp_path, lang)
    _evidence(tmp_path, {"p1": locator})
    rows = _one(lang, page=page)
    rows[0]["page"] = 57  # trove_page: not what is compared
    assert _run(ep, _reply(tmp_path, rows), turns="t2") == 0
    assert _audits(ep)["t2"]["status"] == "pass"


@pytest.mark.parametrize("locator,page", [("pp. 12-14", 15), ("pp. 12-14", 11), ("vol. 2, p. 48", 2),
                                          ("chap. 3, p. 48", 3), ("p. 48, n. 3", 3)])
def test_a_number_that_is_not_the_page_is_refused(tmp_path, capsys, locator, page):
    ep = _episode(tmp_path, "en")
    _evidence(tmp_path, {"p1": locator})
    _refused(ep, capsys, audit=_reply(tmp_path, _one("en", page=page)), turns="t2")


@pytest.mark.parametrize("lang", LANGS)
def test_each_piece_names_one_of_the_passages_the_turn_cites(tmp_path, capsys, lang):
    ep = _episode(tmp_path, lang)
    _cite(ep, [["p1", "p2"], ["p3"]])
    _evidence(tmp_path, {"p1": "p. 12", "p2": "p. 13", "p3": "p. 20"})
    a, b, c = TEXTS[lang]
    pieces = [_clause(a, passage="p2", page=13), _clause(b + GAPS[1] + c, passage="p3", page=20)]
    data = json.loads(ep.read_text(encoding="utf-8"))
    data["segments"][0]["turns"][1]["text"] = a + GAPS[0] + b + GAPS[1] + c
    ep.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    bad = [pieces[0], dict(pieces[1], locatorPage=13)]  # one piece right, the other on another citation's page
    _refused(ep, capsys, audit=_reply(tmp_path, [_row("t2", bad)]), turns="t2")
    assert _run(ep, _reply(tmp_path, [_row("t2", pieces)]), turns="t2") == 0


def test_a_passed_turn_with_claims_needs_a_supported_piece(tmp_path, capsys):
    ep = _episode(tmp_path, "en")
    reply = _reply(tmp_path, [_row("t2", [_clause(TEXTS["en"][0], "not_factual")])])
    _refused(ep, capsys, audit=reply, turns="t2")


def test_a_failed_turn_needs_no_page(tmp_path):
    ep = _episode(tmp_path, "en")
    a = TEXTS["en"][0]
    rows = [_row("t2", [_clause(a, "failed", "found on page 14 only")], "fail")]
    assert _run(ep, _reply(tmp_path, rows), turns="t2") == 0


@pytest.mark.parametrize("lang", LANGS)
def test_the_second_check_is_held_to_the_cited_page_too(tmp_path, capsys, lang):
    ep = _episode(tmp_path, lang)
    audit = _reply(tmp_path, _flagged(lang))
    row = _second(lang)
    row["clauses"][0]["locatorPage"] = 14
    err = _refused(ep, capsys, audit=audit, second=_reply(tmp_path, [row], "second.json"))
    assert "second check again: t2" in err and "cite" in err


@pytest.mark.parametrize("content", [None, "{nope", "[]", '{"passages": 3}'])
def test_without_a_readable_evidence_file_nothing_is_written(tmp_path, capsys, content):
    ep = _episode(tmp_path, "en")
    if content is None:
        (tmp_path / "evidence.json").unlink()
    else:
        (tmp_path / "evidence.json").write_text(content, encoding="utf-8")
    err = _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=_reply(tmp_path, _rows("en")))
    assert "evidence file" in err


def test_the_evidence_argument_is_required(tmp_path):
    ep = _episode(tmp_path, "en")
    with pytest.raises(SystemExit) as stop:
        verdicts.main([str(ep), "--turns", "t1", "--audit", "x.json"])
    assert stop.value.code == verdicts.CANNOT_RUN


# ---- what cannot be run at all -------------------------------------------

@pytest.mark.parametrize("turns", ["t1,t1", "t1,t77", "", " , "])
def test_bad_batch_is_refused(tmp_path, capsys, turns):
    ep = _episode(tmp_path, "en")
    _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=_reply(tmp_path, _rows("en")), turns=turns)


def test_bad_episode_is_a_plain_message(tmp_path, capsys):
    ep = tmp_path / "episode.json"
    ep.write_text("{nope", encoding="utf-8")
    _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=_reply(tmp_path, _rows("en")))


def test_a_write_that_fails_leaves_the_old_file_and_no_leftovers(tmp_path, capsys, monkeypatch):
    ep = _episode(tmp_path, "he")
    audit = _reply(tmp_path, _rows("he"))

    def broken(*_args, **_kw):
        raise OSError("disk full")
    monkeypatch.setattr("os.replace", broken)
    err = _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=audit)
    assert "disk full" not in err and "could not be saved" in err


def test_command_line_exit_code(tmp_path):
    ep = _episode(tmp_path, "en")
    r = subprocess.run([sys.executable, str(PODCAST / "verdicts.py"), str(ep), "--turns", "t1,t2", "--audit",
                        str(_reply(tmp_path, _rows("en"))), "--evidence", str(tmp_path / "evidence.json")],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


# ---- the freeze check on speaker and order --------------------------------

def _freeze(tmp_path, mutate):
    before = json.loads(_episode(tmp_path, "en").read_text(encoding="utf-8"))
    before["hosts"]["B"] = {"name": "b", "role": "guest", "gender": "male"}
    turns = before["segments"][0]["turns"]
    turns.append({"id": "t4", "speaker": "B", "text": "Why?", "kind": "question", "claims": [],
                  "audit": {"status": "pass"}})
    after = copy.deepcopy(before)
    mutate(after)
    paths = tmp_path / "before.json", tmp_path / "after.json"
    for path, data in zip(paths, (before, after)):
        path.write_text(json.dumps(data), encoding="utf-8")
    return subprocess.run([sys.executable, str(PODCAST / "intent.py"), "freeze-check"] + [str(p) for p in paths],
                          capture_output=True, text=True, encoding="utf-8")


@pytest.mark.parametrize("index", [0, 2])  # a claim turn, a question turn
def test_freeze_check_fails_on_a_swapped_speaker(tmp_path, index):
    def mutate(ep):
        ep["segments"][0]["turns"][index]["speaker"] = "B" if index == 0 else "A"
    r = _freeze(tmp_path, mutate)
    assert r.returncode == 1 and "speaker" in r.stderr


@pytest.mark.parametrize("swap", ["claims", "claim_and_question", "segments"])
def test_freeze_check_fails_on_swapped_order(tmp_path, swap):
    def mutate(ep):
        turns = ep["segments"][0]["turns"]
        if swap == "claims":
            turns[0], turns[1] = turns[1], turns[0]
        elif swap == "claim_and_question":
            turns[1], turns[2] = turns[2], turns[1]
        else:
            ep["segments"].reverse()
    r = _freeze(tmp_path, mutate)
    assert r.returncode == 1 and "order" in r.stderr


def test_freeze_check_names_the_turns_to_check_again(tmp_path):
    def mutate(ep):
        turns = ep["segments"][0]["turns"]
        turns[2]["text"] = "But why?"
        turns.insert(0, {"id": "t9", "speaker": "A", "text": "Welcome.", "kind": "framing", "claims": [],
                         "audit": {"status": "pending"}})
    r = _freeze(tmp_path, mutate)
    assert r.returncode == 0, r.stderr
    assert "check again: t9, t4" in r.stdout


# ---- the grader's --strict ------------------------------------------------

EXPECTED = {lang: {"t1": {"verdict": "pass"}, "t2": {"verdict": "fail", "class": "added_clause"}}
            for lang in LANGS}


def _grade(tmp_path, result, strict=True):
    (tmp_path / "expected.json").write_text(json.dumps(EXPECTED), encoding="utf-8")
    (tmp_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
    argv = [sys.executable, str(GRADER), str(tmp_path / "result.json"), "--expected", str(tmp_path / "expected.json")]
    return subprocess.run(argv + (["--strict"] if strict else []), capture_output=True, text=True, encoding="utf-8")


def _perfect():
    return {lang: [{"turnId": "t1", "verdict": "pass"}, {"turnId": "t2", "verdict": "fail"}] for lang in LANGS}


def test_strict_passes_a_perfect_result(tmp_path):
    r = _grade(tmp_path, _perfect())
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("spoil", ["false_fail", "no_row", "no_planted_row", "twice", "twice_agreeing_fail",
                                   "unknown", "pending", "not_a_row", "no_language"])
def test_strict_fails(tmp_path, lang, spoil):
    result = _perfect()
    rows = result[lang]
    if spoil == "false_fail":
        rows[0]["verdict"] = "fail"
    elif spoil == "no_row":
        del rows[0]
    elif spoil == "no_planted_row":
        del rows[1]
    elif spoil == "twice":
        rows.append(dict(rows[0]))
    elif spoil == "twice_agreeing_fail":
        rows.append(dict(rows[1]))
    elif spoil == "unknown":
        rows.append({"turnId": "t9", "verdict": "pass"})
    elif spoil == "pending":
        rows[0]["verdict"] = "pending"
    elif spoil == "not_a_row":
        rows.append("t1")
    else:
        del result[lang]
    r = _grade(tmp_path, result)
    assert r.returncode == 1, r.stdout
    assert lang in r.stdout


def test_without_strict_a_false_fail_only_warns(tmp_path):
    result = _perfect()
    result["en"][0]["verdict"] = "fail"
    assert _grade(tmp_path, result, strict=False).returncode == 0


# ---- a locator is read only when it is certain ------------------------------

@pytest.mark.parametrize("locator,right,wrong", [
    ("p 212", 212, 2), ("vol. 3, p 212", 212, 3), ("pg. 12, ch. 3", 12, 3), ("ch. 3, pgs 12-14", 13, 3),
    ("p. 12, 1998", 12, 1998), ("Trove page 40 (printed page 212)", 212, 40), ("Page 12 (orig. 5)", 5, 6),
    ("Page 12 (orig. 5)", 12, 11), ("pages 12 and 15", 15, 13), ("pp. 12 & 15", 15, 13), ("p. 12; 15", 15, 13),
    ("pp. 12, and 15", 15, 13), ("pp. 12 to 15", 14, 16), ("p. 12ff.", 12, 13), ("p. 12a", 12, 13),
    ("p. 12, 2nd ed.", 12, 2), ("pp. 120-5", 123, 5), ("\u05db\u05e8\u05da 3, \u05d1\u05e2\u05de' 12", 12, 3),
    ("\u05db\u05e8\u05da 3, \u05d1\u05e2\u05de\u05d5\u05d3 12", 12, 3), ("\u05db\u05e8\u05da 3, \u05e2' 12", 12, 3),
    ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd 12 \u05d5-15", 15, 3), ("\u05e2\u05de\u05f3 48-46", 47, 49), ("pp. 48-46", 47, 45),
    ("\u05e2\u05de' 12 \u05e2\u05d3 15", 14, 16), ("\u05d3\u05e3 12", 12, 3), ("\u00a7 4", 4, 3), ("[412]", 412, 4),
    ("\u05e2\u05de' 48, \u05d4\u05e2' 3", 48, 3), ("\u05e2\u05de' 48, \u05d5\u05d4\u05e2' 3", 48, 3),
    ("\u05e2\u05de' 48, \u05d1\u05d4\u05e2' 3", 48, 3), ("\u05d1\u05e2' 12", 12, 3), ("\u05e2\u05de 12", 12, 3),
    ("p. 12 (orig. 1923)", 12, 1923), ("p. 12 of vol. 3", 12, 3), ("pp. 12, 14 and 16", 16, 3)])
def test_only_the_page_is_read_from_a_locator(tmp_path, capsys, locator, right, wrong):
    ep = _episode(tmp_path, "he")
    _evidence(tmp_path, {"p1": locator})
    _refused(ep, capsys, audit=_reply(tmp_path, _one("he", page=wrong)), turns="t2")
    assert _run(ep, _reply(tmp_path, _one("he", page=right)), turns="t2") == 0


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("locator,page", [
    ("vol. 3, 12", 3), ("1998, 45", 45), ("1998", 1998), ("Letters 1890-1925, 14", 14), ("pp. 100-99", 100),
    ("section 2, page xii", 2), ("chapter 3", 3), ("Chapter 3, folio 12", 12),
    ("fol. 3, S. 12", 12), ("note 3", 3), ("p. 12, 3 vols.", 3), ("p. 12, 5 Nov. 1998", 5),
    ("\u05e2\u05de' 12, 3 \u05db\u05e8\u05db\u05d9\u05dd", 3), ("\u05e4\u05e8\u05e7 3, \u05d3\u05e3 12", 12)])
def test_an_uncertain_locator_stops_the_check_without_blaming_the_reply(tmp_path, capsys, lang, locator, page):
    ep = _episode(tmp_path, lang)
    _evidence(tmp_path, {"p1": locator})
    err = _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=_reply(tmp_path, _one(lang, page=page)), turns="t2")
    assert "passage p1" in err and '"p. N"' in err and "again: t2" not in err


@pytest.mark.parametrize("lang", LANGS)
def test_an_uncertain_locator_matters_only_where_a_pass_rests_on_it(tmp_path, lang):
    ep = _episode(tmp_path, lang)
    _cite(ep, [["p1", "p2"]])
    _evidence(tmp_path, {"p1": "p. 12", "p2": "vol. 3, 12"})
    assert _run(ep, _reply(tmp_path, _one(lang)), turns="t2") == 0
    failed = [_row("t2", [_clause(TEXTS[lang][0], "failed", "not there")], "fail")]
    _evidence(tmp_path, {"p1": "vol. 3, 12"})
    assert _run(ep, _reply(tmp_path, failed), turns="t2") == 0


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("key,first", [("verdict", '"fail"'), ("clauses", "[]"), ("results", "[]")])
def test_a_reply_that_repeats_a_key_is_refused(tmp_path, capsys, lang, key, first):
    ep = _episode(tmp_path, lang)
    raw = json.dumps({"segment": "s1", "results": _rows(lang)}, ensure_ascii=False)
    raw = raw.replace('"%s":' % key, '"%s": %s, "%s":' % (key, first, key), 1)
    err = _refused(ep, capsys, audit=_reply(tmp_path, [], raw=raw))
    assert "cannot be read" in err


# ---- a pass covers the words it was given -----------------------------------

def _checked(tmp_path, lang):
    ep = _episode(tmp_path, lang)
    rows = _rows(lang) + [_row("t3", [_clause(TEXTS[lang][2], "not_factual")])]
    assert _run(ep, _reply(tmp_path, rows), turns="t1,t2,t3") == 0
    return json.loads(ep.read_text(encoding="utf-8"))


def _turns(data):
    return {t["id"]: t for s in data["segments"] for t in s["turns"]}


CHANGES = {
    "text": lambda t: t.update(text=t["text"] + "!"),
    "claim_text": lambda t: t["claims"].append({"text": "forged", "passages": ["p9"]}),
    "claims_dropped": lambda t: t.update(claims=[]),
    "speaker": lambda t: t.update(speaker="B"),
    "kind": lambda t: t.update(kind="question"),
}


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("change", sorted(CHANGES))
def test_a_line_changed_after_its_pass_is_not_rendered(tmp_path, lang, change):
    data = _checked(tmp_path, lang)
    render.validate(data)  # the written record fits the episode description
    assert render.gate(data) == []
    turn = _turns(data)["t2"]
    assert turn["audit"]["sha"] == intent.turn_hash(turn)
    CHANGES[change](turn)
    assert render.gate(data) == ["t2 (changed after it was checked)"]


def test_an_audit_without_a_hash_is_accepted_as_before(tmp_path):
    data = _checked(tmp_path, "en")
    for turn in _turns(data).values():
        del turn["audit"]["sha"]
        turn["text"] += "!"
    assert render.gate(data) == []
    _turns(data)["t1"]["audit"]["status"] = "rewritten"
    assert render.gate(data) == ["t1"]


@pytest.mark.parametrize("sha", [None, "", 5])
def test_a_hash_that_is_not_the_lines_own_is_refused(tmp_path, sha):
    data = _checked(tmp_path, "en")
    _turns(data)["t1"]["audit"]["sha"] = sha
    assert render.gate(data) == ["t1 (changed after it was checked)"]


def test_the_gate_does_not_crash_on_an_odd_turn():
    turn = {"id": "t1", "text": "\ud800", "audit": {"status": "pass", "sha": "x"}}
    assert render.gate({"segments": [{"turns": [turn]}]}) == ["t1 (changed after it was checked)"]


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("change", ["claim_text", "claims_dropped", "kind"])
def test_freeze_check_lists_a_framing_turn_whose_claims_changed(tmp_path, lang, change):
    data = _checked(tmp_path, lang)
    before = copy.deepcopy(data)
    turn = _turns(before)["t3"]
    turn["claims"] = [{"text": "c", "passages": ["p1"]}]
    after = copy.deepcopy(before)
    assert intent.reworded(before, after) == []
    CHANGES[change](_turns(after)["t3"])
    assert intent.freeze_diff(before, after) == []
    assert intent.reworded(before, after) == ["t3"]


# ---- the forms the pipeline itself writes -----------------------------------

PILOT = [  # locators of a real Hebrew pilot: an original-edition page, then chapter and section in words
    ("\u05e2\u05de\u05f3 \u05de\u05e7\u05d5\u05e8\u05d9 %d, %s" % (page, where), [(page, page)]) for page, where in [
        (82, "\u05e4\u05e8\u05e7 \u05e8\u05d0\u05e9\u05d5\u05df, \u05e1\u05e2\u05d9\u05e3 \u05d0"),
        (89, "\u05e4\u05e8\u05e7 \u05e9\u05e0\u05d9"),
        (97, "\u05e4\u05e8\u05e7 \u05e9\u05e0\u05d9, \u05d4\u05e1\u05e2\u05d9\u05e3 \u05d4\u05d3\u05e4\u05d9\u05e0\u05d9\u05d8\u05d9\u05d1\u05d9 \u05d4\u05e9\u05e0\u05d9"),
        (108, "\u05d4\u05d5\u05e1\u05e4\u05d4 \u05e8\u05d0\u05e9\u05d5\u05e0\u05d4, \u05d0"),
        (125, "\u05e0\u05e1\u05e4\u05d7\u05d5\u05ea, \u05d0")]]

FORMS = PILOT + [(form, [pages]) for form, pages in [
    ("p. 40", (40, 40)), ("pp. 3-4", (3, 4)), ("pp. 3\u20144", (3, 4)), ("page 40", (40, 40)), ("pages 3-4", (3, 4)),
    ("Printed page 40", (40, 40)), ("Trove page 40", (40, 40)), ("Page 3", (3, 3)), ("1", (1, 1)),
    ("original page 82", (82, 82)), ("page (original) 82", (82, 82)), ("page original 82", (82, 82)),
    ("printed pp. 82-83", (82, 83)), ("p. (printed) 82", (82, 82)), ("original p. 82, chapter two", (82, 82)),
    ("\u05e2\u05de\u05d5\u05d3 40", (40, 40)), ("\u05e2\u05de\u05f3 33", (33, 33)), ("\u05e2\u05de' 33", (33, 33)),
    ("\u05e2\u05de 33", (33, 33)), ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd 3-4", (3, 4)),
    ("\u05e2\u05de\u05d5\u05d3 \u05de\u05e7\u05d5\u05e8\u05d9 40", (40, 40)),
    ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd \u05de\u05e7\u05d5\u05e8\u05d9 3-4", (3, 4)),
    ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd \u05de\u05e7\u05d5\u05e8\u05d9\u05d9\u05dd 3-4", (3, 4)),
    ("\u05e2\u05de\u05f3 \u05d4\u05de\u05e7\u05d5\u05e8\u05d9 40", (40, 40)),
    ("\u05e2\u05de\u05d5\u05d3 \u05de\u05d5\u05d3\u05e4\u05e1 40", (40, 40)),
    ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd \u05de\u05d5\u05d3\u05e4\u05e1\u05d9\u05dd 3-4", (3, 4)),
    ("\u05e2\u05de\u05d5\u05d3 40 \u05d1-Trove", (40, 40)), ("\u05e2\u05de\u05d5\u05d3\u05d9\u05dd 3-4 \u05d1-Trove", (3, 4))]]


@pytest.mark.parametrize("locator,pages", FORMS)
def test_every_form_the_pipeline_writes_is_read(locator, pages):
    assert verdicts.locator_pages(locator) == pages


@pytest.mark.parametrize("locator,pages", [
    ("Page 12 (orig. 5)", [(12, 12), (5, 5)]), ("Page 12 (orig 5)", [(12, 12), (5, 5)]), ("p. 12 (orig 1923)", [(12, 12)]),
    ("\u05e2\u05de\u05d5\u05d3 \u05de\u05e7\u05d5\u05e8\u05d9 212, \u05e2\u05de\u05d5\u05d3 40 \u05d1-Trove", [(212, 212)]),
    ("page 40 in Trove, \u05e4\u05e8\u05e7 \u05e9\u05e0\u05d9", [(40, 40)])])
def test_a_locator_that_names_two_numberings(locator, pages):
    assert verdicts.locator_pages(locator) == pages


@pytest.mark.parametrize("language", LANGS)
@pytest.mark.parametrize("locator", ["p. 40", "pp. 3-4", "page 40", "Printed page 40", "printed pp. 3\u20134",
                                     "Trove page 40", "Trove pages 3-4"])
def test_the_show_notes_and_the_check_read_the_same_page(language, locator):
    written = locate.worded_locator(locator, language)
    assert verdicts.locator_pages(written) == verdicts.locator_pages(locator)
    assert locate.locator_number(written) == verdicts.locator_pages(written)[0][0]


@pytest.mark.parametrize("lang", LANGS)
def test_a_passage_id_used_twice_stops_the_check(tmp_path, capsys, lang):
    ep = _episode(tmp_path, lang)
    passages = [{"id": "p1", "sourceId": "s", "locator": loc, "quote": "q"} for loc in ("p. 12", "p. 40")]
    (tmp_path / "evidence.json").write_text(json.dumps({"passages": passages}), encoding="utf-8")
    err = _refused(ep, capsys, code=verdicts.CANNOT_RUN, audit=_reply(tmp_path, _rows(lang)))
    assert "p1" in err and "two passages" in err
