"""Ask Claude which categories a new paper belongs in (the main one is its folder)."""
from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import tempfile

from . import config
from .db import MAX_ALSO

MODEL = "claude-opus-5-5"
EXAMPLES_PER_CATEGORY = 6

SCHEMA = {
    "type": "object",
    "properties": {
        "existing": {"type": "string"},
        "existing_fit": {"type": "string", "enum": ["good", "partial", "poor"]},
        "new_category": {"type": "string"},
        "recommend": {"type": "string", "enum": ["existing", "new"]},
        "also": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["existing", "existing_fit", "new_category", "recommend", "also", "reason"],
    "additionalProperties": False,
}

META_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "authors": {"type": "array", "items": {"type": "string"}},
        "year": {"type": "integer"},
        "venue": {"type": "string"},
        "doi": {"type": "string"},
    },
    "required": ["title", "authors", "year", "venue", "doi"],
    "additionalProperties": False,
}
SCHEMA_WITH_META = {
    **SCHEMA,
    "properties": {**SCHEMA["properties"], "metadata": META_SCHEMA},
    "required": SCHEMA["required"] + ["metadata"],
}
META_INSTRUCTIONS = """

The paper's first-page text (extracted from the PDF) is also given. In \
"metadata", copy the paper's own title (full, including any subtitle), its \
author names in order, its year, its venue (conference or journal as printed, \
e.g. "Robotics: Science and Systems 2023"; "arXiv" for a preprint) and its DOI, \
exactly as they appear in that text. Don't guess: use "" (or 0 for year) for \
anything not in the text. Ignore running headers, page numbers, affiliations \
and email addresses."""

RULES = f"""The main category is the paper's core contribution: where its owner would look for \
it first. "also" lists up to {MAX_ALSO} further categories. Add one only if it is a central part of the \
contribution, or if somebody browsing that category would expect to find this paper there. \
Using, mentioning or testing something is not enough: PPO as the optimiser is not "RL", a \
hardware experiment is not "Sim2Real". Many papers need no further category; leave the list \
empty rather than fill it. Where a category has a description, the description decides, not \
the papers that happen to be in it."""

SYSTEM = """You file research papers into the folders (categories) of one person's paper \
library (robotics and machine learning). Each folder is listed with what belongs in it, if its \
owner described it, and a few of the papers already in it. The papers most similar to the new \
one are listed with their categories; they may help, but can be filed wrongly.

""" + RULES + """

Answer with:
- "existing": the existing folder this paper fits best, written exactly as \
listed, and "existing_fit": how well it really fits (good / partial / poor).
- "new_category": when the fit is partial or poor, a new folder that would \
suit this paper better, in the same style as the existing names (short, \
Title_Case words joined with underscores, e.g. "World_Model"), not a copy of \
an existing name. Use "" when the existing folder fits well.
- "recommend": "new" if the new folder is the better home, else "existing".
- "also": the further categories, existing ones only, written exactly as listed.
- "reason": one short sentence a busy researcher can scan."""


class ClaudeUnavailable(Exception):
    """No credentials, the SDK is missing, or the request failed."""


def api_key():
    return (config.load_config().get("anthropic_api_key")
            or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


def claude_code_path():
    """The Claude Code CLI, also when launched from Finder (minimal PATH)."""
    home = os.path.expanduser("~")
    for p in (shutil.which("claude"), f"{home}/.local/bin/claude",
              f"{home}/.claude/local/claude", "/opt/homebrew/bin/claude",
              "/usr/local/bin/claude"):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def backend():
    """'code' (Claude Code), 'api' (API key) or None."""
    if claude_code_path():
        return "code"
    return "api" if api_key() else None


def enabled():
    v = config.load_config().get("claude_categories")
    if v is None:                       # not decided yet: on if Claude Code is here
        return claude_code_path() is not None
    return bool(v)


def set_enabled(flag):
    cfg = config.load_config()
    cfg["claude_categories"] = bool(flag)
    config.save_config(cfg)


def set_api_key(key):
    cfg = config.load_config()
    if key:
        cfg["anthropic_api_key"] = key.strip()
        cfg["claude_categories"] = True
    else:
        cfg.pop("anthropic_api_key", None)
    config.save_config(cfg)


def _client():
    try:
        import anthropic
    except ImportError as e:
        raise ClaudeUnavailable("The Anthropic SDK is not installed.") from e
    key = api_key()
    try:
        # no key: the SDK falls back to an `ant auth login` profile, if any
        return anthropic, (anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic())
    except Exception as e:                       # no credentials at all
        raise ClaudeUnavailable("No Claude credentials: add an API key in "
                                "Settings → Claude API key…") from e


def _library_outline(lib):
    rows = lib.conn.execute(
        "SELECT category, title FROM papers WHERE missing=0 AND title IS NOT NULL "
        "ORDER BY category, id").fetchall()
    by_cat = {}
    for cat, title in rows:
        by_cat.setdefault(cat, []).append(title)
    rng = random.Random(0)                       # stable sample -> stable prompt
    lines = []
    about = {c.lower(): a for c, a in lib.category_info().items()}
    names = lib.category_names()
    for cat in names:
        titles = by_cat.get(cat, [])
        sample = titles if len(titles) <= EXAMPLES_PER_CATEGORY else \
            rng.sample(titles, EXAMPLES_PER_CATEGORY)
        lines.append(f"## {cat}  ({len(titles)} papers)")
        if cat.lower() in about:
            lines.append(f"What belongs here: {about[cat.lower()]}")
        lines += [f"- {t}" for t in sample]
    return "\n".join(lines), set(names)


def _clean_also(names, existing, main):
    """Existing categories only, in their own spelling, without the main one."""
    known, out = {c.lower(): c for c in existing}, []
    for n in names or []:
        c = known.get(str(n).strip().lower())
        if c and c not in out and c.lower() != (main or "").lower():
            out.append(c)
    return out[:MAX_ALSO]


def _finish(out, existing):
    """Normalise Claude's answer."""
    def find(name):
        return next((c for c in existing if c.lower() == (name or "").strip().lower()), None)
    ex = out.get("existing", "").strip()
    ex = find(ex) or ex
    new = (out.get("new_category") or "").strip().replace(" ", "_")
    if new and find(new):                    # "new" name that already exists
        ex, new = find(new), ""
    fit = out.get("existing_fit", "partial")
    if fit == "good" and out.get("recommend") != "new":
        new = ""
    pick_new = bool(new) and (out.get("recommend") == "new" or not find(ex))
    out.update(existing=ex if find(ex) else "", new_name=new,
               category=new if pick_new else (find(ex) or new),
               is_new=pick_new or not find(ex),
               also=_clean_also(out.get("also"), existing, new if pick_new else find(ex)),
               confidence={"good": "high", "partial": "medium", "poor": "low"}.get(fit, "medium"))
    return out


def _via_claude_code(prompt, schema, system, timeout):
    exe = claude_code_path()
    home = os.path.expanduser("~")
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([f"{home}/.local/bin", "/opt/homebrew/bin",
                                   "/usr/local/bin", "/usr/bin", "/bin",
                                   env.get("PATH", "")])
    cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(schema),
           "--tools", "", "--strict-mcp-config", "--no-session-persistence",
           "--effort", "low", "--system-prompt", system]
    with tempfile.TemporaryDirectory(prefix="paperlib_claude_") as cwd:   # no project context
        try:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                               timeout=timeout, cwd=cwd, env=env)
        except subprocess.TimeoutExpired as e:
            raise ClaudeUnavailable(f"Claude Code did not answer within {timeout // 60} minutes.") from e
        except OSError as e:
            raise ClaudeUnavailable(f"Could not run Claude Code: {e}") from e
    try:
        data = json.loads(r.stdout)
    except ValueError:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        raise ClaudeUnavailable("Claude Code failed" + (f": {msg[-1][:160]}" if msg else ".")
                                + " Is it signed in? Run `claude` once in Terminal.")
    if data.get("is_error") or data.get("subtype") != "success":
        raise ClaudeUnavailable(f"Claude Code: {str(data.get('result') or data.get('subtype'))[:160]}")
    out = data.get("structured_output")
    if not isinstance(out, dict):
        try:
            out = json.loads(data.get("result") or "")
        except ValueError as e:
            raise ClaudeUnavailable("Claude Code returned an unreadable answer.") from e
    return out


def _clean_meta(m):
    if not isinstance(m, dict):
        return None
    out = {"title": (m.get("title") or "").strip(),
           "authors": [a.strip() for a in m.get("authors") or [] if a and a.strip()][:30],
           "year": m.get("year") if isinstance(m.get("year"), int)
           and 1950 <= m["year"] <= 2100 else None,
           "venue": (m.get("venue") or "").strip() or None,
           "doi": (m.get("doi") or "").strip().replace("https://doi.org/", "") or None}
    return out if out["title"] else None


def suggest(lib, title, abstract=None, page_text=None):
    """Returns dict(category, also, is_new, confidence, reason, via[, metadata])."""
    from .importer import similar_papers
    outline, existing = _library_outline(lib)
    paper = f"Title: {title}\n\nAbstract: {(abstract or '(not available)')[:4000]}"
    prompt = f"<folders>\n{outline}\n</folders>\n\n"
    near = "\n".join(f"- {t}  [{', '.join(cats)}]" for t, cats in similar_papers(lib, title, abstract))
    if near:
        prompt += f"<similar_papers>\n{near}\n</similar_papers>\n\n"
    prompt += f"<paper>\n{paper}\n</paper>"
    schema, system = SCHEMA, SYSTEM
    if page_text:
        prompt += f"\n\n<first_page_text>\n{page_text[:6000]}\n</first_page_text>"
        schema, system = SCHEMA_WITH_META, SYSTEM + META_INSTRUCTIONS
    out = _finish(ask(prompt, schema, system), existing)
    out["via"] = "Claude Code" if backend() == "code" else "Claude API"
    out["metadata"] = _clean_meta(out.get("metadata"))
    return out


def ask(prompt, schema, system, timeout=120):
    """One question to Claude, answered as a dict that follows `schema`."""
    if backend() == "code":
        return _via_claude_code(prompt, schema, system, timeout)
    if not api_key():
        raise ClaudeUnavailable("Claude Code is not installed and no API key is set.")
    anthropic, client = _client()
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000 if timeout <= 120 else 16000,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as e:
        raise ClaudeUnavailable("Claude rejected the API key (Settings → Claude API key…).") from e
    except anthropic.PermissionDeniedError as e:
        raise ClaudeUnavailable("This API key may not use Claude Opus 5.5.") from e
    except anthropic.RateLimitError as e:
        raise ClaudeUnavailable("Claude is rate-limited right now; try again later.") from e
    except anthropic.APIStatusError as e:
        raise ClaudeUnavailable(f"Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ClaudeUnavailable("Could not reach the Claude API.") from e
    if resp.stop_reason == "refusal":
        raise ClaudeUnavailable("Claude declined to answer.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError as e:
        raise ClaudeUnavailable("Claude returned an unreadable answer.") from e
