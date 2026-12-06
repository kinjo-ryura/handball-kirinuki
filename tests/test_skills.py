"""skill は Codex（.agents/skills）と Claude Code（.claude/skills）で置き場が違うので、同じものを 2 か所に置く。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _tree(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def test_skills_are_the_same_for_codex_and_claude_code():
    codex = _tree(ROOT / ".agents" / "skills")
    claude = _tree(ROOT / ".claude" / "skills")
    assert any(name.endswith("/SKILL.md") for name in codex)
    assert sorted(codex) == sorted(claude), "片方にしか無い skill のファイルがあります"
    differ = [name for name in codex if codex[name] != claude[name]]
    assert not differ, f"中身が違います（片方を直したらもう片方にも写す）: {differ}"
