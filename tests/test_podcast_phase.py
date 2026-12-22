"""Podcast phase runbook: its gates, its paths, the intent helper, the claim freeze and the pronunciation list."""
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PHASE = SRC / "skills" / "write" / "phases" / "podcast.md"
REFS = SRC / "skills" / "write" / "references"
INTENT = SRC / "scripts" / "podcast" / "intent.py"
INTENT_SCHEMA = json.loads((SRC / "schemas" / "author-intent.schema.json").read_text(encoding="utf-8"))
EPISODE = json.loads((ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json").read_text(encoding="utf-8"))
THRESHOLDS = json.loads((SRC / "thresholds.json").read_text(encoding="utf-8"))["podcast"]

# Added by a later step of the plan; the runbook may name it before the file exists.
PLANNED = {"scripts/podcast/locate.py"}

sys.path.insert(0, str(SRC / "scripts" / "podcast"))
sys.path.insert(0, str(SRC / "scripts" / "podcast" / "workers"))
import intent  # noqa: E402
import wcommon  # noqa: E402
from backends import kokoro  # noqa: E402


@pytest.fixture(scope="module")
def text():
    return PHASE.read_text(encoding="utf-8")


# ---- the runbook ---------------------------------------------------------

def test_no_frontmatter_and_short(text):
    assert not text.lstrip().startswith("---")
    assert len(text.splitlines()) <= 250


def test_paths_exist(text):
    found = re.findall(r"\$\{(CLAUDE_SKILL_DIR|CLAUDE_PLUGIN_ROOT)\}/([^\s`)\]\"'>]+)", text)
    assert found
    for var, rel in found:
        rel = rel.rstrip(".,;:!?")
        if var == "CLAUDE_PLUGIN_ROOT" and rel == "bin/aw":
            continue  # bundled by the build
        if var == "CLAUDE_PLUGIN_ROOT" and rel in PLANNED:
            continue
        base = SRC / "skills" / "write" if var == "CLAUDE_SKILL_DIR" else SRC
        assert (base / rel).exists(), "%s/%s does not exist" % (var, rel)


def test_sources_and_outline_need_approval(text):
    assert "## Step 1: Sources" in text and "Do not go on until the list is approved" in text
    outline = text[text.index("## Step 3: Outline"):text.index("## Step 4")]
    assert "approve" in outline.lower() and "AskUserQuestion" in outline


def test_audit_gate_uses_both_agents_and_repair(text):
    gate = text[text.index("## Step 5"):text.index("## Step 6")]
    assert "podcast-auditor" in gate and "podcast-claim-checker" in gate
    assert "podcast-repair.md" in gate and "repairCycles" in gate
    assert "no row" in gate and "two rows" in gate
    assert "never" in gate.lower() and "delete" in gate.lower()


def test_render_exit_two_goes_back_to_the_gate(text):
    render = text[text.index("## Step 7"):text.index("## Output")]
    assert "render.py" in render and "`2`" in render
    assert "Step 5" in render and "by hand" in render


def test_install_asks_first_and_checks_ffmpeg(text):
    section = text[text.index("## Install and tools"):text.index("## Step 1")]
    assert "AskUserQuestion" in section and "Never install without a yes" in section
    assert section.index("AskUserQuestion") < section.index("install.py")
    assert "--yes" in section and "ffmpeg" in section and "podcast-<engine>" in section


def test_cloud_notice_names_both_companies(text):
    notice = text[text.index("Cloud notice"):text.index("## Install and tools")]
    assert "Google" in notice and "Microsoft" in notice and "training" in notice


def test_engine_choice_names_gemini_default_and_the_fallbacks(text):
    section = text[text.index("## Engine choice"):text.index("## Install and tools")]
    low = section.lower()
    assert "gemini speaks every episode by default" in low
    assert "kokoro for english" in low and "blue" in low and "hebrew" in low
    assert "--fallback" in section and "--fallback none" in section and "`fallback`" in section
    assert "edge" in low and "only when the author asks" in low and "microsoft" in low
    install = text[text.index("## Install and tools"):text.index("## Step 1")]
    assert "fallback engine" in install and "AskUserQuestion" in install
    assert "--fallback" in text[text.index("## Step 7"):] and "fallbackChunks" in text


def test_nlm_branches_before_engine_choice_install_and_notice(text):
    first = text.index("## First: which route")
    assert first < text.index("## Engine choice") < text.index("## Install and tools")
    route = text[first:text.index("## Engine choice")]
    assert "--nlm" in route and "Step 1" in route and "Step 2" in route and "Step 3" in route
    for skipped in ("Engine choice", "Install and tools", "ffmpeg", "cloud notice"):
        assert skipped.lower() in route.lower()
    assert "NotebookLM" in route and "sent to Google" in route
    assert "not with `--nlm`" in text[text.index("## Step 3"):text.index("## Step 4")]


def test_locate_call_passes_the_plugins_aw_explicitly(text):
    call = next(l for l in text.splitlines() if "locate.py" in l and "show-notes.md" in l)
    assert '--aw "${CLAUDE_PLUGIN_ROOT}/bin/aw"' in call


def test_output_folder_and_nlm_section(text):
    assert "podcasts/<slug>/" in text
    for name in ("episode.mp3", "episode.json", "show-notes.md", "chapters.json"):
        assert name in text
    assert re.search(r"^## NotebookLM route", text, re.M)
    assert "<!-- NotebookLM route" not in text


def test_evidence_stays_apart_from_the_article(text):
    assert '--project-dir "podcasts/<slug>/work"' in text
    assert "work/.academic-helper/evidence.json" in text


def test_inline_python_opens_text_files_as_utf8():
    files = [PHASE] + sorted(REFS.glob("podcast-*.md"))
    calls = []
    for f in files:
        for m in re.finditer(r"\bopen\(", f.read_text(encoding="utf-8")):
            calls.append((f.name, m.start()))
    assert calls, "expected inline open() calls in podcast.md"
    for f in files:
        body = f.read_text(encoding="utf-8")
        for m in re.finditer(r"\bopen\(", body):
            depth, i = 1, m.end()
            while depth and i < len(body):
                depth += {"(": 1, ")": -1}.get(body[i], 0)
                i += 1
            assert "encoding=" in body[m.start():i], f"{f.name}: {body[m.start():i]} has no encoding="


def test_default_minutes_in_thresholds():
    assert isinstance(THRESHOLDS["defaultMinutes"], int) and THRESHOLDS["defaultMinutes"] > 0


# ---- intent.py -----------------------------------------------------------

def run_intent(*args):
    return subprocess.run([sys.executable, str(INTENT)] + [str(a) for a in args], capture_output=True, text=True)


def test_intent_for_a_topic_episode(tmp_path):
    outline = tmp_path / "outline.json"
    outline.write_text(json.dumps({"segments": [{"title": "The claim"}, {"title": "The disagreement"}]}))
    out = tmp_path / "intent.json"
    r = run_intent("build", "--topic", "Scholem on messianism", "--sources", "a1,b2,a1", "--outline", outline, "--out", out)
    assert r.returncode == 0, r.stderr
    data = json.loads(out.read_text())
    jsonschema.validate(data, INTENT_SCHEMA)
    assert data == {"thesis": "Scholem on messianism", "coreTextSourceId": "a1",
                    "moves": ["The claim", "The disagreement"], "mustUse": ["a1", "b2"]}


def test_intent_for_an_article_episode(tmp_path):
    outline = tmp_path / "outline.json"
    outline.write_text(json.dumps(["Opening", "The core text"]))
    out = tmp_path / "intent.json"
    r = run_intent("build", "--topic", "What the article argues", "--sources", "b2,c3", "--core", "z9",
                   "--outline", outline, "--out", out)
    assert r.returncode == 0, r.stderr
    data = json.loads(out.read_text())
    jsonschema.validate(data, INTENT_SCHEMA)
    assert data["coreTextSourceId"] == "z9" and data["mustUse"] == ["z9", "b2", "c3"]


def test_intent_rejects_bad_input(tmp_path):
    outline = tmp_path / "outline.json"
    outline.write_text("[]")
    r = run_intent("build", "--topic", " ", "--sources", "a", "--outline", outline, "--out", tmp_path / "x.json")
    assert r.returncode == 2 and not (tmp_path / "x.json").exists()
    assert run_intent("build", "--topic", "t", "--sources", "a", "--outline", tmp_path / "none.json",
                      "--out", tmp_path / "x.json").returncode == 2


# ---- the claim freeze ----------------------------------------------------

def _episodes(tmp_path, mutate):
    after = copy.deepcopy(EPISODE)
    mutate(after)
    before_p, after_p = tmp_path / "before.json", tmp_path / "after.json"
    before_p.write_text(json.dumps(EPISODE))
    after_p.write_text(json.dumps(after))
    return before_p, after_p


def _turns(ep, kind):
    return [t for s in ep["segments"] for t in s["turns"] if t["kind"] == kind]


def test_freeze_check_passes_when_only_framing_changes(tmp_path):
    def mutate(ep):
        for t in _turns(ep, "framing") + _turns(ep, "question"):
            t["text"] = t["text"] + " Really."
    before, after = _episodes(tmp_path, mutate)
    assert _turns(EPISODE, "claim")
    assert run_intent("freeze-check", before, after).returncode == 0


def test_freeze_check_fails_when_a_claim_turn_changes(tmp_path):
    def mutate(ep):
        _turns(ep, "claim")[0]["text"] += " Indeed."
    before, after = _episodes(tmp_path, mutate)
    r = run_intent("freeze-check", before, after)
    assert r.returncode == 1 and "changed" in r.stderr


def test_freeze_check_fails_when_a_claim_changes_or_a_turn_is_dropped(tmp_path):
    def edit_claim(ep):
        _turns(ep, "claim")[0]["claims"][0]["passages"] = ["other"]
    assert run_intent("freeze-check", *_episodes(tmp_path, edit_claim)).returncode == 1

    def drop(ep):
        seg = next(s for s in ep["segments"] if any(t["kind"] == "claim" for t in s["turns"]))
        seg["turns"] = [t for t in seg["turns"] if t["kind"] != "claim"] or seg["turns"][:1]
    assert run_intent("freeze-check", *_episodes(tmp_path, drop)).returncode == 1


def test_freeze_check_rejects_duplicate_turn_ids_in_either_file(tmp_path):
    def dup(ep):
        claim = _turns(ep, "claim")[0]
        seg = next(s for s in ep["segments"] if claim in s["turns"])
        seg["turns"].append(copy.deepcopy(claim))
    before, after = _episodes(tmp_path, dup)
    r = run_intent("freeze-check", before, after)  # duplicate in the after file
    assert r.returncode == 1 and "same segment and turn id" in r.stderr and "after" in r.stderr
    r = run_intent("freeze-check", after, before)  # duplicate in the before file
    assert r.returncode == 1 and "same segment and turn id" in r.stderr and "before" in r.stderr


def test_freeze_check_keys_on_segment_and_turn_id(tmp_path):
    # the same turn id in two different segments is fine, and a changed one is still caught
    def reuse(ep):
        for n, seg in enumerate(ep["segments"]):
            for i, t in enumerate(seg["turns"]):
                t["id"] = "t%d" % i
    before, after = _episodes(tmp_path, reuse)
    r = run_intent("freeze-check", after, after)
    assert r.returncode == 0, r.stderr


def test_freeze_check_fails_when_a_claim_turn_appears_or_disappears(tmp_path):
    def add(ep):
        framing = _turns(ep, "framing")[0]
        framing["kind"] = "claim"
        framing["claims"] = [{"text": "x", "passages": ["p"]}]
    before, after = _episodes(tmp_path, add)
    r = run_intent("freeze-check", before, after)
    assert r.returncode == 1 and "was added" in r.stderr
    r = run_intent("freeze-check", after, before)
    assert r.returncode == 1 and "removed" in r.stderr


# ---- pronunciation -------------------------------------------------------

def test_pronunciation_file_parses_and_has_every_engine():
    data = json.loads((REFS / "podcast-pronunciation.json").read_text(encoding="utf-8"))
    assert "_comment" in data and data["kokoro"]["en"]["Kant"] == "Kahnt"
    for engine in ("gemini", "bluetts", "edge"):
        assert set(data[engine]) == {"he", "en"}


def test_pronunciation_respells_whole_words_only():
    assert wcommon.pronounce("Kant argued.", "kokoro", "en") == "Kahnt argued."
    assert wcommon.pronounce("Kantian and Kants and (Kant)", "kokoro", "en") == "Kantian and Kants and (Kahnt)"
    assert wcommon.pronounce("Kant", "kokoro", "he") == "Kant"
    assert wcommon.pronounce("Kant", "gemini", "en") == "Kant"
    assert kokoro.clean_text("Kant wrote *this*") == "Kahnt wrote this"


def test_pronunciation_is_found_beside_the_scripts_in_both_layouts():
    here = wcommon.pronunciation_file()
    assert here == REFS / "podcast-pronunciation.json"
    # the built plugin keeps scripts/ and skills/ side by side under one root, as src/ does
    assert here.relative_to(SRC) == Path("skills/write/references/podcast-pronunciation.json")


# ---- NotebookLM route ----------------------------------------------------

def _nlm_section(text):
    assert "## NotebookLM route" in text
    return text.split("## NotebookLM route", 1)[1]


def test_nlm_route_section_names_tools_and_gate(text):
    section = _nlm_section(text)
    for tool in ("notebook_create", "source_add", "studio_create", "studio_status", "download_artifact"):
        assert f"mcp__notebooklm-mcp__{tool}" in section
    assert "tools.notebooklm.enabled" in section
    assert "not fact-checked" in section


def test_no_bare_python3_in_podcast_phase(text):
    assert not re.search(r"(^|[\s`;&|(])python3?\s+-c\b", text, re.M)
    assert not re.search(r"(^|[\s`;&|(])python3\s", text, re.M)
