"""MinionHelp agent: tools, typed answers, citation checking, approvals.

The agent is a docs-grounded support copilot for OpenMinion/Cortensor
builders. It answers from the local docs snapshot first (``search_docs``),
re-fetches live pages for detail (``fetch_doc``), checks the local install
(``check_version`` / ``check_config``), and — when a question exposes a
bug or a docs gap — drafts a GitHub issue with ``draft_issue``. Drafting
never files anything: the tool only returns draft text, and the runtime's
action policy routes it through the operator approval callback (plus the
CLI's thread-resume path) before the agent may treat it as done.

SDK pieces exercised, mapped to the hackathon's judging weights:
- ``@tool`` with scopes: READ_ONLY + idempotent for lookups; default
  WRITE_SAFE (confirmation required) for ``draft_issue``.
- ``Agent(output_type=Answer)``: typed ``{answer, citations, confidence,
  open_questions}`` (Pydantic).
- ``session_id``: one durable session per user, so provider/model/setup
  are remembered across turns.
- ``Handoff``: a citation-checker peer re-fetches each cited URL and
  verifies the quote is really there.
- ``run_stream``: live progress while the model works.
- ``approval_callback`` + ``thread_id`` resume: the issue-draft gate.
- ``TurnTimeoutError`` / ``ProviderError``: surfaced, never swallowed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from openminion import Agent, Handoff, ProviderError, TurnTimeoutError, tool

from . import auth
from .docs_store import DocsStore, fetch_doc_live

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Typed answers
# ---------------------------------------------------------------------------

class Citation(BaseModel):
    url: str
    quote: str
    verified: bool = False


class Answer(BaseModel):
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    open_questions: list[str] = Field(default_factory=list)


class CitationCheck(BaseModel):
    url: str
    quote_found: bool
    note: str = ""


# ---------------------------------------------------------------------------
# Config: the project-local agents.json the SDK requires
# ---------------------------------------------------------------------------

def ensure_config(provider: str, project_root: Path | None = None) -> Path:
    """Ensure a project-local OpenMinion config exists; return its path.

    OpenMinion 0.1.25 raises ``ConfigManagerError: config file not found:
    .openminion/agents.json`` when an ``Agent`` is built in a folder with
    no config (verified live 2026-12-04). This runs the SDK's own
    ``openminion config init`` once, with OPENMINION_HOME pointed inside
    the project so all state (config + sqlite session DB) stays local.
    The generated config holds no secrets — provider keys come from env.
    """
    root = Path(project_root) if project_root else PROJECT_ROOT
    home = root / ".openminion-home"
    home.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("OPENMINION_HOME", str(home))
    config_path = home / ".openminion" / "agents.json"
    if not config_path.exists():
        cli = shutil.which("openminion")
        if cli is None:
            # Fall back to the console script next to this interpreter
            # (pytest runs with .venv/bin/python but .venv/bin is not on PATH).
            candidate = Path(sys.executable).parent / "openminion"
            if candidate.exists():
                cli = str(candidate)
        if cli is None:
            raise RuntimeError(
                "openminion CLI not found — activate the venv first "
                "(.venv/bin/activate) or pip install openminion==0.1.25"
            )
        env = dict(os.environ, OPENMINION_HOME=str(home))
        proc = subprocess.run(
            [cli, "config", "init", "--provider", provider, "--force"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
        )
        if proc.returncode != 0 or not config_path.exists():
            raise RuntimeError(
                f"openminion config init failed: {proc.stderr.strip() or proc.stdout.strip()}"
            )
    # Also drop a copy at the project-local path the SDK looks for first.
    local = root / ".openminion" / "agents.json"
    if not local.exists():
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    return local


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

def make_tools(store: DocsStore, config_path: Path):
    """Build MinionHelp's tool set bound to one docs store + config path."""

    @tool(min_scope="READ_ONLY", idempotent=True)
    def search_docs(query: str) -> str:
        """Search the local OpenMinion + Cortensor docs snapshot for a topic.

        Returns the top matching pages as JSON: id, url, title, score and
        a snippet. Use this FIRST for any how-to or what-is question.
        """
        hits = store.search(query, top_n=5)
        if not hits:
            return json.dumps({"hits": [], "note": "no snapshot page matched"})
        return json.dumps({"hits": hits}, ensure_ascii=False)

    @tool(min_scope="READ_ONLY", idempotent=True)
    def fetch_doc(url: str) -> str:
        """Fetch one docs page live and return its text (max ~4000 chars).

        Use for the exact wording of a page found by search_docs, or to
        check whether a live page differs from the snapshot.
        """
        try:
            return fetch_doc_live(url)
        except Exception as exc:  # noqa: BLE001 - surfaced to the model
            return f"fetch failed for {url}: {exc}"

    @tool(min_scope="READ_ONLY", idempotent=True)
    def check_version() -> str:
        """Report the installed openminion version and any version drift.

        Compares the installed version against every version string named
        in the docs snapshot. A mismatch is a docs-drift finding.
        """
        import importlib.metadata

        try:
            installed = importlib.metadata.version("openminion")
        except importlib.metadata.PackageNotFoundError:
            installed = "not installed"
        mentioned = store.versions_mentioned()
        drift = [v for v in mentioned if v != installed]
        return json.dumps({
            "installed": installed,
            "versions_mentioned_in_docs": mentioned,
            "drift": drift,
            "note": "drift means the docs name a version other than the installed one",
        })

    @tool(min_scope="READ_ONLY", idempotent=True)
    def check_config() -> str:
        """Report the provider/model setup. Key values are never shown.

        Reports only whether each provider key env var is set or unset,
        the configured provider/model, and the config path.
        """
        provider = os.environ.get("MINIONHELP_PROVIDER", "groq")
        _vault, env_var, model = auth.PROVIDERS.get(
            provider, ("", "GROQ_API_KEY", "openai/gpt-oss-120b")
        )
        return json.dumps({
            "provider": provider,
            "model": os.environ.get("MINIONHELP_MODEL", model),
            "keys": {
                "GROQ_API_KEY": "set" if os.environ.get("GROQ_API_KEY") else "unset",
                "OPENROUTER_API_KEY": "set" if os.environ.get("OPENROUTER_API_KEY") else "unset",
                "CORTENSOR_API_KEY": "set" if os.environ.get("CORTENSOR_API_KEY") else "unset",
            },
            "config_path": str(config_path),
        })

    @tool(idempotent=False)
    def draft_issue(title: str, body: str) -> str:
        """Draft a GitHub issue for a bug or docs gap found while answering.

        DRAFT ONLY — nothing is filed, posted, or sent anywhere. The draft
        is returned as text and the operator must approve it (the run pauses
        for approval) before the agent may treat the draft as accepted.
        Use only when the question genuinely exposes a bug or a docs gap.
        """
        draft = (
            "DRAFT ISSUE — NOT FILED\n"
            f"Title: {title}\n\n{body}\n\n"
            "---\nThis is a draft only. Nothing was filed or posted."
        )
        return draft

    return {
        "search_docs": search_docs,
        "fetch_doc": fetch_doc,
        "check_version": check_version,
        "check_config": check_config,
        "draft_issue": draft_issue,
    }


# ---------------------------------------------------------------------------
# Instructions
# ---------------------------------------------------------------------------

MAIN_INSTRUCTIONS = """You are MinionHelp, a support copilot for developers building
with the OpenMinion Python SDK (0.1.25) and Cortensor.

Workflow for every question:
1. Call search_docs FIRST with the question's key terms. Read the snippets.
2. Call fetch_doc on the most relevant page for exact wording when the
   answer needs detail or when the snapshot may be stale.
3. Call check_version / check_config when the question is about setup,
   versions, providers, or configuration.
4. Answer in plain language, in the user's language. Every factual claim
   must carry a citation: the source URL and a short quote from that page.
   Never invent a URL, a version number, or an API name. If the docs do
   not cover it, say so and put it in open_questions.
5. If the question exposes a real bug or a docs gap (wrong version, missing
   config file, a broken example, a contradiction between pages), call
   draft_issue with a precise title and body (repro steps, expected vs
   actual). The draft is approval-gated: the operator must approve it
   before it counts as accepted. Never claim an issue was filed — drafts
   are never filed by this agent.
6. Return the typed Answer: answer, citations, confidence (0-1), and any
   open_questions.
"""

CHECKER_INSTRUCTIONS = """You verify citations. For each citation you are given,
call fetch_doc on its URL, then check whether the quote appears in the
fetched text (exact or near-exact match). Return a CitationCheck with
quote_found true/false and a one-line note. Never invent a fetch result:
if the fetch fails, say so in the note and mark quote_found false.
"""


# ---------------------------------------------------------------------------
# Agent factory
# ---------------------------------------------------------------------------

def build_checker(*, model: str, config_path: Path, store: DocsStore):
    tools = make_tools(store, config_path)
    return Agent(
        instructions=CHECKER_INSTRUCTIONS,
        tools=[tools["fetch_doc"]],
        output_type=CitationCheck,
        model=model,
        config_path=str(config_path),
        name="citation_checker",
    )


def build_agent(
    *,
    provider: str,
    model: str,
    user: str,
    config_path: Path,
    store: DocsStore,
    with_checker: bool = True,
) -> Agent:
    """Build the MinionHelp agent (plus its citation-checker peer)."""
    tools = list(make_tools(store, config_path).values())
    handoffs = None
    if with_checker:
        checker = build_checker(model=model, config_path=config_path, store=store)
        handoffs = [
            Handoff(
                target=checker,
                name="citation_checker",
                description=(
                    "Delegate to the citation checker to verify a citation: "
                    "it re-fetches the source URL and checks the quote is "
                    "really on that page."
                ),
            )
        ]
    return Agent(
        instructions=MAIN_INSTRUCTIONS,
        tools=tools,
        handoffs=handoffs,
        output_type=Answer,
        model=model,
        config_path=str(config_path),
        session_id=f"minionhelp-{user}",
        name="minionhelp",
    )


def verify_citations(
    answer: Answer,
    *,
    model: str,
    config_path: Path,
    store: DocsStore,
    timeout_seconds: float = 180.0,
    max_checks: int = 3,
) -> list[CitationCheck]:
    """Deterministically verify each citation with the checker agent.

    Runs after the main turn so the demo reliably shows verification even
    when the model does not delegate mid-turn. Returns one CitationCheck
    per citation (at most ``max_checks``, the most-cited first).
    """
    checks: list[CitationCheck] = []
    checker = build_checker(model=model, config_path=config_path, store=store)
    try:
        with checker:
            for cit in answer.citations[:max_checks]:
                try:
                    result = checker.run(
                        f"Verify this citation.\nURL: {cit.url}\nQuote: {cit.quote}",
                        timeout_seconds=timeout_seconds,
                    )
                    check = result.output
                    if isinstance(check, CitationCheck):
                        checks.append(check)
                    else:
                        checks.append(CitationCheck(
                            url=cit.url, quote_found=False,
                            note="checker returned no typed check",
                        ))
                except (ProviderError, TurnTimeoutError) as exc:
                    checks.append(CitationCheck(
                        url=cit.url, quote_found=False,
                        note=f"checker failed: {exc}",
                    ))
    finally:
        try:
            checker.close()
        except Exception:
            pass
    return checks
