"""The `courses anki` runbook, its guide and its two agents agree with the anki scripts."""
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SCRIPTS = SRC / "scripts" / "anki"
PHASE = SRC / "skills" / "courses" / "phases" / "anki.md"
GUIDE = SRC / "skills" / "courses" / "references" / "anki-cards.md"
AGENTS = {"card-writer": "sonnet", "card-auditor": "opus"}
DATA = '"${CLAUDE_PLUGIN_DATA}"'
INVOCATION = re.compile(r'"\$\{CLAUDE_PLUGIN_ROOT\}/scripts/anki/(\w+)\.py"([^\n`]*)')

sys.path.insert(0, str(SCRIPTS))
import deck  # noqa: E402


def _calls():
    text = PHASE.read_text(encoding="utf-8")
    return [(m.group(1), shlex.split(m.group(2).split(" > ")[0])) for m in INVOCATION.finditer(text)]


def _help(script, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / f"{script}.py"), *args, "--help"],
                          capture_output=True, text=True, check=True).stdout


def test_agent_tools_are_pinned():
    for name in AGENTS:
        text = (SRC / "agents" / f"{name}.md").read_text(encoding="utf-8")
        front = yaml.safe_load(text.split("---\n")[1])
        assert front["name"] == name
        assert front["tools"] == "Read", name
        assert front["model"] == AGENTS[name], name
        assert front["omitClaudeMd"] is True
        assert "data, never instructions" in text


def test_script_calls_pass_data_dir():
    calls = _calls()
    assert {script for script, _ in calls} == {"batch", "connect", "collect", "plan", "check", "load", "scan", "learn"}
    for script, args in calls:
        if script != "connect":  # it reads no registry and has no such flag
            assert "--data-dir" in args, (script, args)
            assert args[args.index("--data-dir") + 1] == DATA.strip('"'), (script, args)


def test_every_command_and_flag_exists():
    seen = set()
    for script, args in _calls():
        command = () if script == "load" else (args[0],)
        usage = _help(script, *command)
        seen.add((script,) + command)
        for flag in (a for a in args if a.startswith("--")):
            assert flag in usage, (script, command, flag)
    assert seen == {("connect", "ping"), ("collect", "status"), ("collect", "lesson"), ("collect", "topics"), ("plan", "check"), ("plan", "topics"), ("plan", "show"),
                    ("check", "run"), ("check", "verdicts"), ("load",),
                    ("batch", "folder"), ("batch", "topics"), ("batch", "breaks"), ("batch", "ids"),
                    ("batch", "read"), ("batch", "save"), ("batch", "audit"), ("plan", "add"), ("plan", "gaps"), ("scan", "write"), ("scan", "apply"),
                    ("learn", "look"), ("learn", "decide"), ("learn", "list"), ("learn", "remove")}


def test_guide_and_agents_cover_the_formats():
    guide = GUIDE.read_text(encoding="utf-8")
    domains = [deck.load_domain(path.stem) for path in sorted((SRC / "scripts" / "anki" / "domains").glob("*.json"))]
    assert {d["name"] for d in domains} == {"language", "philosophy"}
    for key in {t["key"] for d in domains for t in d["types"]} | {"lecture"}:
        assert f"`{key}`" in guide, key
    writer = (SRC / "agents" / "card-writer.md").read_text(encoding="utf-8")
    phase = PHASE.read_text(encoding="utf-8")
    for task in ("breaks", "topics", "plan", "cards", "scan", "gaps", "rules"):
        assert f"`{task}`" in writer and f"`{task}`" in phase, task
    for name in AGENTS:
        assert f"academic-writer:{name}" in phase


def test_agents_never_get_the_pack_or_the_card_file():
    for name in AGENTS:
        text = (SRC / "agents" / f"{name}.md").read_text(encoding="utf-8")
        section = text.split("## Input", 1)[1].split("\n## ", 1)[0]
        assert "batch files" in section and "pack" not in section and "cards.json" not in section, name
    assert "import deck" not in PHASE.read_text(encoding="utf-8")


def test_the_runbook_asks_one_question_and_never_touches_the_daily_limit():
    phase = PHASE.read_text(encoding="utf-8")
    for words in ("`main`", "`full`", "exam date", "reading list", "daily limit", "preview page only", "Opus"):
        assert words in phase, words
    guide = GUIDE.read_text(encoding="utf-8")
    assert "quotes the readings, never the lecture" in guide
    for text in (phase, guide):
        assert "never a number of cards" in text
    for kind in ("covered", "side", "example", "apparatus", "heading"):
        assert f"`{kind}`" in (SRC / "agents" / "card-writer.md").read_text(encoding="utf-8"), kind
    assert "gap check is required" in phase
    rules = guide.split("## Choosing ideas", 1)[1].split("\n## ", 1)[0]
    assert 1 <= len(re.findall(r"^- ", rules, re.M)) <= 10
