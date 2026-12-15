"""Chat with Claude about one paper (the reader's side panel)."""
from __future__ import annotations

import json
import os
import subprocess
import threading

from . import claude_suggest, config

MAX_CHARS = 300_000            # ~75k tokens of paper text; longer papers are cut

SYSTEM = """You help a robotics / machine-learning researcher read one paper. \
The paper's full text is given in the first message (extracted from the PDF, so \
figures are missing and equations may be garbled); images of pages or regions \
are attached when the reader asks about them. Answer from the paper; when \
something is not in it, say so, and mark your own background knowledge as such. \
Quote or name the section, figure or equation number when it helps the reader \
find the spot. {language} Keep answers compact: \
short paragraphs and "- " bullets, plain text, no headings, no bold."""

LANGUAGES = {
    "Korean": "Always answer in Korean (한국어), whatever language the question or the "
              "paper is in; keep technical terms, method names and equations in English "
              "where Korean researchers would.",
    "English": "Always answer in English.",
    "Auto": "Reply in the language the user writes in.",
}


def system_prompt(language="Korean"):
    return SYSTEM.format(language=LANGUAGES.get(language, LANGUAGES["Korean"]))


def chat_dir():
    """Fixed working dir for Claude Code chats, so sessions can be resumed and stay out of the
    user's own projects."""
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
    """One conversation about one paper."""

    def __init__(self, title, authors, year, pdf_bytes, session_id=None, prior=None,
                 language="Korean"):
        self.system = system_prompt(language)
        self.title, self.authors, self.year = title, authors or [], year
        self._pdf = pdf_bytes
        self._text = None
        self.session_id = session_id
        self.prior = [t for t in (prior or []) if t and t[1]]
        self.history = []               # API messages
        self.proc = None
        self.busy = False
        self.truncated = False
        self.via = None

    def _header(self):
        a = ", ".join(self.authors[:6]) + (" et al." if len(self.authors) > 6 else "")
        return f"Title: {self.title}\nAuthors: {a or 'unknown'}\nYear: {self.year or 'unknown'}"

    def _paper_block(self):
        if self._text is None:
            self._text, self.truncated = paper_text(self._pdf)
        block = f"<paper>\n{self._header()}\n\n{self._text}\n</paper>"
        if self.prior:
            convo = "\n\n".join(f"Q: {q}\nA: {a}" for q, a in self.prior[-12:])
            block += ("\n\n<earlier_conversation>\nWe already discussed this paper:\n\n"
                      f"{convo}\n</earlier_conversation>")
        return block

    def send(self, question, on_delta, on_done, images=()):
        """images: base64 PNG strings to attach."""
        self.busy = True

        def run():
            err = None
            try:
                if claude_suggest.backend() == "code":
                    self.via = "Claude Code"
                    self._send_code(question, images, on_delta)
                elif claude_suggest.api_key():
                    self.via = "Claude API"
                    self._send_api(question, images, on_delta)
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

    @staticmethod
    def _content(text, images):
        return [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                             "data": b}} for b in images] + \
               [{"type": "text", "text": text}]

    # ---- Claude Code (headless) ----
    def _send_code(self, question, images, on_delta):
        if self.session_id:
            try:
                return self._run_code(question, images, on_delta, resume=True)
            except _ResumeFailed:
                self.session_id = None          # session gone: start over with context
        text = f"{self._paper_block()}\n\n{question}"
        return self._run_code(text, images, on_delta, resume=False)

    def _run_code(self, text, images, on_delta, resume):
        exe = claude_suggest.claude_code_path()
        home = os.path.expanduser("~")
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([f"{home}/.local/bin", "/opt/homebrew/bin",
                                       "/usr/local/bin", "/usr/bin", "/bin", env.get("PATH", "")])
        cmd = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages", "--tools", "",
               "--strict-mcp-config", "--effort", "medium", "--system-prompt", self.system]
        if resume:
            cmd += ["--resume", self.session_id]
        msg = {"type": "user", "message": {"role": "user",
                                            "content": self._content(text, images)}}
        self.proc = p = subprocess.Popen(cmd, cwd=chat_dir(), env=env, text=True,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, bufsize=1)
        p.stdin.write(json.dumps(msg) + "\n")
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
        err_txt = (p.stderr.read() or "").strip()
        if resume and not got_text and (not result or result.get("is_error")):
            raise _ResumeFailed()
        if not result:
            msg = err_txt.splitlines()
            raise RuntimeError("Claude Code failed" + (f": {msg[-1][:200]}" if msg else ".")
                               + " Is it signed in? Run `claude` once in Terminal.")
        self.session_id = result.get("session_id") or self.session_id
        if result.get("is_error"):
            raise RuntimeError(str(result.get("result") or result.get("subtype"))[:300])
        if not got_text and result.get("result"):
            on_delta(result["result"])

    # ---- Claude API (key from Settings) ----
    def _send_api(self, question, images, on_delta):
        anthropic, client = claude_suggest._client()
        if not self.history:
            content = [{"type": "text", "text": self._paper_block(),
                        "cache_control": {"type": "ephemeral"}}] + self._content(question, images)
        else:
            content = self._content(question, images)
        self.history.append({"role": "user", "content": content})
        try:
            with client.beta.messages.stream(
                    model=claude_suggest.MODEL, max_tokens=16000, system=self.system,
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


class _ResumeFailed(Exception):
    pass
