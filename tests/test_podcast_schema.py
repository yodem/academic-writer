"""Podcast episode schema, fixtures and thresholds."""
import copy
import json
import re
import unicodedata
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "podcast"
SCHEMA = json.loads((ROOT / "src/skills/write/references/podcast-episode.schema.json").read_text(encoding="utf-8"))
EVIDENCE_SCHEMA = json.loads((ROOT / "src/schemas/evidence.schema.json").read_text(encoding="utf-8"))


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def norm(text):
    text = unicodedata.normalize("NFC", text)
    text = re.sub("[\u0591-\u05c7]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def turns(episode):
    return [t for s in episode["segments"] for t in s["turns"]]


def failed_claim_turns(episode):
    return [t for t in turns(episode) if t["kind"] == "claim" and t["audit"]["status"] == "fail"]


@pytest.fixture(scope="module")
def evidence():
    return load(FIX / "evidence.json")


@pytest.mark.parametrize("name", ["episode-en.json", "episode-he.json"])
def test_fixture_validates(name):
    Draft202012Validator.check_schema(SCHEMA)
    Draft202012Validator(SCHEMA).validate(load(FIX / name))


@pytest.mark.parametrize("name", ["episode-en.json", "episode-he.json"])
def test_passage_ids_exist(name, evidence):
    ids = {p["id"] for p in evidence["passages"]}
    for t in turns(load(FIX / name)):
        for claim in t["claims"]:
            assert set(claim["passages"]) <= ids


def test_evidence_validates(evidence):
    Draft202012Validator(EVIDENCE_SCHEMA).validate(evidence)


def test_every_quote_on_exactly_one_page(evidence):
    pages = {}
    for src in evidence["sources"]:
        data = load(FIX / "pages" / (src["id"] + ".json"))
        pages[src["id"]] = [norm(p["text"]) for p in data["pages"]]
    for p in evidence["passages"]:
        hits = [t for t in pages[p["sourceId"]] if norm(p["quote"]) in t]
        assert len(hits) == 1, p["id"]


def test_claim_turn_without_claims_rejected():
    bad = copy.deepcopy(load(FIX / "episode-en.json"))
    for t in turns(bad):
        if t["kind"] == "claim":
            t["claims"] = []
            break
    assert list(Draft202012Validator(SCHEMA).iter_errors(bad))


def test_failed_claim_counts():
    assert len(failed_claim_turns(load(FIX / "episode-he.json"))) == 1
    assert len(failed_claim_turns(load(FIX / "episode-en.json"))) == 0


def test_thresholds_podcast_block():
    block = load(ROOT / "src/thresholds.json")["podcast"]
    for key in ("wpm", "pauseMs", "geminiChunkMinutes"):
        assert key in block
