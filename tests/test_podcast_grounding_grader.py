import json
import pathlib
import subprocess
import sys

from jsonschema import Draft202012Validator

ROOT = pathlib.Path(__file__).parent.parent
G = ROOT / "evals/graders/podcast_grounding.py"
FX = ROOT / "evals/podcast-grounding/fixture"
EXPECTED = json.loads((FX / "expected.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "src/skills/write/references/podcast-episode.schema.json").read_text(encoding="utf-8"))


def _perfect():
    return {lang: [{"turnId": t, "verdict": w["verdict"], "needsOpus": False, "reason": "x",
                    "supportQuote": None, "page": None} for t, w in turns.items()]
            for lang, turns in EXPECTED.items()}


def _run(tmp_path, result, raw=None):
    p = tmp_path / "r.json"
    p.write_text(raw if raw is not None else json.dumps(result), encoding="utf-8")
    return subprocess.run([sys.executable, str(G), str(p)], capture_output=True, text=True)


def test_perfect_result_passes(tmp_path):
    r = _run(tmp_path, _perfect())
    assert r.returncode == 0, r.stdout


def test_false_fail_only_warns(tmp_path):
    res = _perfect()
    next(row for row in res["en"] if row["verdict"] == "pass")["verdict"] = "fail"
    r = _run(tmp_path, res)
    assert r.returncode == 0 and "warning" in r.stdout


def test_passed_planted_error_fails_and_is_named(tmp_path):
    res = _perfect()
    next(row for row in res["he"] if row["turnId"] == "t7")["verdict"] = "pass"
    r = _run(tmp_path, res)
    assert r.returncode == 1
    assert "he/t7" in r.stdout and "flipped_negation" in r.stdout


def test_missing_turn_fails(tmp_path):
    res = _perfect()
    res["en"] = [row for row in res["en"] if row["turnId"] != "t8"]
    r = _run(tmp_path, res)
    assert r.returncode == 1 and "en/t8" in r.stdout


def test_bad_json_exits_2(tmp_path):
    assert _run(tmp_path, None, raw="{not json").returncode == 2


def test_fixture_episodes_valid_and_grounded():
    evidence = json.loads((FX / "evidence.json").read_text(encoding="utf-8"))
    ids = {p["id"] for p in evidence["passages"]}
    for lang in ("he", "en"):
        ep = json.loads((FX / ("episode-%s.json" % lang)).read_text(encoding="utf-8"))
        errors = list(Draft202012Validator(SCHEMA).iter_errors(ep))
        assert not errors, errors[:1]
        turns = [t for s in ep["segments"] for t in s["turns"]]
        assert all(t["audit"]["status"] == "pending" for t in turns)
        assert {t["id"] for t in turns} == set(EXPECTED[lang])
        for t in turns:
            for c in t["claims"]:
                assert set(c["passages"]) <= ids
        planted = [w["class"] for w in EXPECTED[lang].values() if w["verdict"] == "fail"]
        assert sorted(planted) == ["added_clause"] * 3 + ["flipped_negation", "invented_claim", "spoken_negation",
                                                           "uncited", "wrong_page"]
        assert sum(1 for t in turns if t["kind"] == "claim" and EXPECTED[lang][t["id"]]["verdict"] == "pass") >= 3
