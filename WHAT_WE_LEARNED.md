# What We Learned — MinionHelp on OpenMinion 0.1.25

Actionable product feedback from building a real agent with the SDK.
Each item was verified live on 2026-12-04 (Python 3.12.3,
`openminion==0.1.25`, Groq provider) unless marked otherwise.

## Findings (verified live)

### 1. Fresh-folder `Agent()` fails: `ConfigManagerError: config file not found: .openminion/agents.json`

**Repro:** in an empty folder, `Agent(instructions=..., tools=[...])` then
`.run(...)` raises `ConfigManagerError` because no project-local config
exists. Copying `~/.openminion/agents.json` into `./.openminion/` fixes it;
so does running `openminion config init` first. MinionHelp works around it
by generating the config automatically (`minionhelp.agent.ensure_config`).

**Feedback:** the quickstart ("empty folder to a small tool-using agent")
never mentions this step — step 2 says "run guided setup", but a reader
who skips straight to step 3's `app.py` hits a wall with no pointer to the
fix. The error message should say which command creates the file, or
`Agent()` should create a default config on first use.

### 2. The documented Groq default model is gone: `llama-3.3-70b-versatile` 404s

**Repro:** with a valid Groq key, a run with the provider default model
fails: `groq request failed with HTTP 404: The model
'llama-3.3-70b-versatile' does not exist or you do not have access to
it.` The live Groq model list for this key has 11 models; the working
chat models are `openai/gpt-oss-120b`, `openai/gpt-oss-20b`,
`qwen/qwen3.8-27b`, `allam-2-7b`. MinionHelp defaults to
`openai/gpt-oss-120b` (verified live).

**Feedback:** `setup_catalog.py` and the provider config still list
`llama-3.3-70b-versatile` as Groq's recommended model. The recommended
model should be resolved against the live model list at setup time, or at
least the setup flow should warn when the recommended model 404s.

### 3. httpx + the VM egress proxy: `InvalidURL: Invalid port: ':1]'`

**Repro:** with the stock environment, any httpx request through the
egress proxy fails before connecting: `InvalidURL Invalid port: ':1]'`.
Root cause: the `no_proxy` list contains IPv6 bracketed entries
(`[::1]`, `*[::1]`, `[fd8b:...]`); httpx's `no_proxy` parsing chokes on
them, while curl and Node tolerate them. Trimming `no_proxy`/`NO_PROXY`
to drop bracketed/wildcard entries fixes it immediately (Groq then
answers HTTP 200).

**Feedback:** this is arguably an httpx bug, not OpenMinion's — but
OpenMinion is the surface where SDK users meet it, and the provider
error (`PROVIDER_ERROR ... InvalidURL`) gives no hint that the proxy env
is the cause. A startup check that validates proxy env parsing (or a
clearer error mapping) would save builders an hour of debugging.
MinionHelp sanitises the env at startup (`minionhelp/auth.py`).

### 4. Docs version drift: claimed 0.1.22 drift did NOT reproduce

The scout report suggested a 0.1.22-vs-0.1.25 drift in the docs. Checked
against this build's 42-page snapshot (fetched live 2026-12-04): **no
0.1.22 string appears anywhere**. The only other version named is 0.1.0,
as "Released 0.1.0" annotations on CLI subcommands — legitimate history,
not drift. The `check_version` tool still lists every version it finds so
a real drift would surface automatically, but in this snapshot there is
none to report. Lesson recorded honestly: a finding is only a finding
when it reproduces against the artifact you actually ship.

## Known-issue repro results (0.1.25)

Probes live in `minionhelp/probes.py`; run with
`python minionhelp.py probe`. Results from the live run on 2026-12-04:

*(filled in after the live probe run — see below)*

## What worked well (worth keeping)

- The quickstart's `app.py` is genuinely runnable end to end once the
  config exists — the smallest path from zero to a tool call is real.
- Typed output (`output_type`) and the `thread_id` approval-resume flow
  work as documented.
- `run_stream` progress events make long model turns feel alive — the CLI
  prints a dot per event while the model works.
- The provider catalog (`openminion setup --list-providers`) is accurate
  about endpoints, credential env names, and recommended models — except
  for finding #2 above.
