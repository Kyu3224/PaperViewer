"""Chat with Claude about one paper (the reader's side panel).

Backends, as in claude_suggest: the installed Claude Code CLI (headless,
`claude -p`, no tools, resumed per turn with --resume) under the account it is
signed in with; otherwise the Claude API with the key from Settings.

What is sent: the paper's extracted text (first turn), its title/authors/year,
and the questions typed in the panel. Nothing else from the library.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading

from . import claude_suggest, config

MAX_CHARS = 300_000            # ~75k tokens of paper text; longer papers are cut

SYSTEM = """You help a robotics / machine-learning researcher read one paper. \
The paper's full text is given in the first message (extracted from the PDF, so \
figures are missing and equations may be garbled). Answer from the paper; when \
something is not in it, say so, and mark your own background knowledge as such. \
Quote or name the section, figure or equation number when it helps the reader \
find the spot. Reply in the language the user writes in. Keep answers compact: \
short paragraphs and "- " bullets, plain text, no headings, no bold."""


def chat_dir():
    """Fixed working dir for Claude Code chats, so sessions can be resumed and
    stay out of the user's own projects."""
    d = os.path.join(config.support_dir(), "claude-chat")
    os.makedirs(d, exist_ok=True)
    return d


def paper_text(pdf_bytes):
    import fitz
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        parts = [f"[page {i + 1}]\n{page.get_text()}" for i, page in enumerate(doc)]
    text = "\n".join(parts)
    cut = len(text) > MAX_CHARS
    return (text[:MAX_CHARS] + "\n[… text cut here: the paper is longer]") if cut else text, cut


class ChatSession:
    """One conversation about one paper. send() runs in a worker thread and
    reports through callbacks (called from that thread)."""

    def __init__(self, title, authors, year, pdf_bytes):
        self.title, self.authors, self.year = title, authors or [], year
        self._pdf = pdf_bytes
        self._text = None
        self.session_id = None          # Claude Code session
        self.history = []               # API messages
        self.proc = None
        self.busy = False
        self.truncated = False

    def _header(self):
        a = ", ".join(self.authors[:6]) + (" et al." if len(self.authors) > 6 else "")
        return f"Title: {self.title}\nAuthors: {a or 'unknown'}\nYear: {self.year or 'unknown'}"

    def _first_prompt(self, question):
        if self._text is None:
            self._text, self.truncated = paper_text(self._pdf)
        return (f"<paper>\n{self._header()}\n\n{self._text}\n</paper>\n\n{question}")

    def send(self, question, on_delta, on_done):
        """on_delta(text) for streamed text; on_done(error_or_None)."""
        self.busy = True

        def run():
            err = None
            try:
                if claude_suggest.backend() == "code":
                    self._send_code(question, on_delta)
                elif claude_suggest.api_key():
                    self._send_api(question, on_delta)
                else:
                    err = ("Claude Code was not found and no API key is set "
                           "(Settings → Claude API key…).")
            except Exception as e:                 # report, never crash the UI
                err = str(e) or type(e).__name__
            finally:
                self.busy = False
                self.proc = None
                on_done(err)
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        p = self.proc
        if p and p.poll() is None:
            p.terminate()

    # ---- Claude Code (headless) ----
    def _send_code(self, question, on_delta):
        exe = claude_suggest.claude_code_path()
        home = os.path.expanduser("~")
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([f"{home}/.local/bin", "/opt/homebrew/bin",
                                       "/usr/local/bin", "/usr/bin", "/bin", env.get("PATH", "")])
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose",
               "--include-partial-messages", "--tools", "", "--strict-mcp-config",
               "--effort", "medium", "--system-prompt", SYSTEM]
        if self.session_id:
            cmd += ["--resume", self.session_id]
            prompt = question
        else:
            prompt = self._first_prompt(question)
        self.proc = p = subprocess.Popen(cmd, cwd=chat_dir(), env=env, text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, bufsize=1)
        p.stdin.write(prompt)
        p.stdin.close()
        result, got_text = None, False
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            if t == "stream_event":
                e = ev.get("event", {})
                if e.get("type") == "content_block_delta" and \
                        e.get("delta", {}).get("type") == "text_delta":
                    got_text = True
                    on_delta(e["delta"]["text"])
            elif t == "result":
                result = ev
        p.wait()
        if p.returncode and p.returncode < 0:
            raise RuntimeError("Stopped.")
        if not result:
            msg = (p.stderr.read() or "").strip().splitlines()
            raise RuntimeError("Claude Code failed" + (f": {msg[-1][:200]}" if msg else ".")
                               + " Is it signed in? Run `claude` once in Terminal.")
        self.session_id = result.get("session_id") or self.session_id
        if result.get("is_error"):
            raise RuntimeError(str(result.get("result") or result.get("subtype"))[:300])
        if not got_text and result.get("result"):
            on_delta(result["result"])

    # ---- Claude API (key from Settings) ----
    def _send_api(self, question, on_delta):
        anthropic, client = claude_suggest._client()
        if not self.history:
            content = [{"type": "text", "text": self._first_prompt(""),
                        "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "text": question}]
        else:
            content = question
        self.history.append({"role": "user", "content": content})
        try:
            with client.beta.messages.stream(
                    model=claude_suggest.MODEL, max_tokens=16000, system=SYSTEM,
                    messages=self.history, output_config={"effort": "medium"},
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default") as stream:
                for text in stream.text_stream:
                    on_delta(text)
                msg = stream.get_final_message()
        except anthropic.APIStatusError as e:
            self.history.pop()
            raise RuntimeError(f"Claude API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            self.history.pop()
            raise RuntimeError("Could not reach the Claude API.") from e
        if msg.stop_reason == "refusal":
            self.history.pop()
            raise RuntimeError("Claude declined to answer this.")
        self.history.append({"role": "assistant", "content": msg.content})
