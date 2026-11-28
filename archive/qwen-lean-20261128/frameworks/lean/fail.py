"""The files a 15k FAIL leaves behind, in ``<run>/fail/``: what was sent, all the thinking, and why.md.

``why.md`` is written by code alone, with no model call (Adam, 24 Nov): the prompt's sections and
their sizes, the reports the prompt showed, thinking statistics, where in the thinking it went long
(with its first and last paragraphs), the most repeated phrases, the prompt phrases the thinking
quotes, and simple counts that hint at hand search, goal guessing or re-deriving. A stronger reader
labels the thinking afterwards. Nothing here knows any game: the word lists are about how a reply
reasons, not about what it reasons about.
"""
from __future__ import annotations

import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

# Counted case-insensitively in the thinking; hints only, not labels.
SIGNS = {
    "hand search (tracing moves by hand)": ("let me trace", "trace", "simulate", "step by step", "path", "route",
                                            "sequence", "then ", "->", "reachable", "bfs", "search", "count the moves"),
    "goal guessing": ("goal", "win", "won(", "target", "objective", "level end", "complete the level", "solve"),
    "re-deriving what is already known": ("let me analyze", "let me re", "so far", "recap", "again", "reconsider",
                                          "re-check", "recheck", "from scratch", "what i know", "let me look at"),
    "doubt and looping": ("wait", "hmm", "actually", "hold on", "i'm going in circles", "let me think"),
}
CELL = re.compile(r"\(\s*\d+\s*,\s*\d+\s*\)")
BOARD_ROW = re.compile(r"^\W*(?:r\d+\W*)?(?:\d+[\s,]+){3,}\d+\W*$")
WORD = re.compile(r"[a-z0-9_()]+")


def sections(message: str) -> list[tuple[str, int]]:
    """(title, characters) of each ``# Title`` section of the state message."""
    found: list[tuple[str, int]] = []
    title, size, fenced = "(before the first section)", 0, False
    for line in message.splitlines(keepends=True):
        if line.startswith("```"):
            fenced = not fenced  # a "# " line inside the rule file's code is a comment, not a section
        if line.startswith("# ") and not fenced:
            if size or found:
                found.append((title, size))
            title, size = line[2:].strip(), 0
        else:
            size += len(line)
    found.append((title, size))
    return [(name, chars) for name, chars in found if chars or name != "(before the first section)"]


def section_text(message: str, prefix: str) -> str:
    match = re.search(rf"^# {re.escape(prefix)}[^\n]*\n(.*?)(?=^# |\Z)", message, re.S | re.M)
    return match[1].strip() if match else ""


def paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


def ngrams(text: str, size: int) -> Counter:
    words = WORD.findall(text.lower())
    return Counter(" ".join(words[i:i + size]) for i in range(len(words) - size + 1))


def short(text: str, limit: int = 700) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + " [...]"


def quote(text: str) -> str:
    return "\n".join("> " + line for line in text.splitlines()) or "> (empty)"


def why(system: str, message: str, thinking: str, record: dict[str, Any], limit: int) -> str:
    tokens = int(record.get("thinking_tokens") or 0)
    chars = len(thinking)
    per_token = chars / tokens if tokens else 2.4
    lines = ["# Why this reply went over the thinking limit", "",
             "Written by code from the prompt and the thinking; no model was called. The counts below are hints "
             "for a reader, not labels.", "",
             "## The reply", "",
             f"- Thinking: {tokens:,} tokens ({'estimate' if record.get('estimated') else 'the server count'}); "
             f"limit {limit:,}; {'cut while streaming' if record.get('cut') == 'thinking_limit' else 'the reply ended by itself'}.",
             f"- Thinking chunks received: {record.get('thinking_chunks', 0):,}; characters: {chars:,} "
             f"({per_token:.2f} per token); lines: {len(thinking.splitlines()):,}; paragraphs: {len(paragraphs(thinking)):,}.",
             f"- Picture sent: {'yes' if record.get('picture') else 'no'}.", "",
             "## The prompt", "",
             f"System prompt: {len(system):,} characters (about {len(system) // 4:,} tokens). State message: "
             f"{len(message):,} characters (about {len(message) // 4:,} tokens).", "",
             "| Section | Characters | About tokens |", "|---|---|---|"]
    lines += [f"| {name} | {size:,} | {size // 4:,} |" for name, size in sections(message)]
    lines += ["", "## The reports the prompt showed", ""]
    for title in ("Planner", "Rule check"):
        text = section_text(message, title)
        if text:
            lines += [f"{title}:", "", quote(short(text, 1200)), ""]
    stops = [line for line in section_text(message, "Moves").splitlines()
             if line.startswith(("stopped", "not played", "PLAN:", "the plan", "the harness"))]
    if stops:
        lines += ["Stop lines:", "", quote("\n".join(stops)), ""]
    lines += ["## Where it went long", ""]
    marks = [mark for mark in (2000, 4000, 8000, 12000, 15000) if mark < tokens]
    for mark in marks:
        at = min(chars, int(mark * per_token))
        lines.append(f"- token {mark:,}: about character {at:,} ({100 * at / max(1, chars):.0f}% of the text)")
    parts = paragraphs(thinking)
    if parts:
        lines += ["", "First paragraph:", "", quote(short(parts[0])), "", "Last paragraph:", "", quote(short(parts[-1]))]
    if 4000 < tokens and parts:
        at, seen = int(4000 * per_token), 0
        for part in parts:
            seen += len(part) + 2
            if seen >= at:
                lines += ["", "The paragraph around token 4,000:", "", quote(short(part))]
                break
    lines += ["", "## Repetition", ""]
    text_lines = [line.strip() for line in thinking.splitlines() if len(line.strip()) >= 20]
    repeated = Counter(text_lines)
    if text_lines:
        share = sum(count for count in repeated.values() if count > 1) / len(text_lines)
        lines.append(f"- Lines of 20+ characters that occur more than once: {100 * share:.1f}% of {len(text_lines):,}.")
    common = [(phrase, count) for phrase, count in ngrams(thinking, 6).most_common(12) if count >= 3]
    if common:
        lines += ["", "Most repeated 6-word phrases:", "", "| Phrase | Times |", "|---|---|"]
        lines += [f"| {phrase} | {count} |" for phrase, count in common]
    lines += ["", "## Prompt phrases the thinking quotes", ""]
    prompt_phrases = set(ngrams(message, 5))
    quoted = [(phrase, count) for phrase, count in ngrams(thinking, 5).items() if phrase in prompt_phrases and count >= 2]
    quoted.sort(key=lambda item: -item[1])
    if quoted:
        lines += ["| Phrase | Times | First at |", "|---|---|---|"]
        words = " ".join(WORD.findall(thinking.lower()))
        for phrase, count in quoted[:12]:
            first = words.find(phrase)
            lines.append(f"| {phrase} | {count} | {100 * max(0, first) / max(1, len(words)):.0f}% |")
    else:
        lines.append("(none quoted twice or more)")
    lines += ["", "## Signs of what the thinking did", "",
              f"- Cells written as (r,c): {len(CELL.findall(thinking)):,}.",
              f"- Lines that look like a board row (4+ numbers): "
              f"{sum(1 for line in thinking.splitlines() if BOARD_ROW.match(line.strip())):,}.", "",
              "| Kind | Count | Per 1,000 characters | Words counted |", "|---|---|---|---|"]
    low = thinking.lower()
    for kind, words in SIGNS.items():
        count = sum(low.count(word) for word in words)
        lines.append(f"| {kind} | {count:,} | {1000 * count / max(1, chars):.1f} | {', '.join(words)} |")
    return "\n".join(lines) + "\n"


def write(output: Path, session, record: dict[str, Any], *, reply: int, level: int, moves_used: int,
          limit: int) -> dict[str, Any]:
    """Write ``fail/prompt.md``, ``fail/thinking.txt`` and ``fail/why.md``; return the ``fail`` object of result.json."""
    folder = output / "fail"
    folder.mkdir(parents=True, exist_ok=True)
    request = getattr(session, "last_request", {}) or {}
    thinking = getattr(session, "last_thinking", "") or ""
    system, message = request.get("system", ""), request.get("user", "")
    pictures = []
    for index, image in enumerate(request.get("images") or [], 1):
        name = f"picture-{index}.png"
        try:
            shutil.copyfile(image, folder / name)
            pictures.append(name)
        except OSError:
            pictures.append(f"(could not copy {image})")
    (folder / "prompt.md").write_text(
        f"# System prompt\n\n```\n{system}\n```\n\n# State message (reply {reply})\n\n```\n{message}\n```\n\n"
        f"# Picture\n\n{', '.join(pictures) if pictures else '(none sent)'}\n", encoding="utf-8")
    (folder / "thinking.txt").write_text(thinking, encoding="utf-8")
    (folder / "why.md").write_text(why(system, message, thinking, record, limit), encoding="utf-8")
    return {"reply": reply, "level": level, "moves_used": moves_used, "thinking_tokens": record.get("thinking_tokens"),
            "estimated": bool(record.get("estimated")), "cut": record.get("cut") or "", "limit": limit,
            "thinking_chars": len(thinking), "files": ["fail/prompt.md", "fail/thinking.txt", "fail/why.md"] +
            [f"fail/{name}" for name in pictures if name.endswith(".png")]}
