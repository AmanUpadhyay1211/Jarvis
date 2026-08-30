# 9. Future: Embedded AI Assistant

> **Status: design sketch. Nothing here is built.**
>
> This document captures the idea, works through the real design decisions, and
> shows exactly where it would attach to the existing code. It is deliberately
> written *before* implementation so the trade-offs are visible while the
> current build is still being verified.

---

## The idea

Today Jarvis is a **control layer**. You tell it *what to do* and it does it:

> "open chrome" → launches Chrome
> "close this tab" → Ctrl+W

The proposal is to add a second mode: **question answering**. You ask it
something and it *tells you*:

> "what's the news from the last 24 hours?"
> "what's the weather tomorrow?"
> "summarise what I copied"
> "how do I reverse a list in Python?"

Right now, getting news means dictating "open chrome", then "type news", then
pressing Enter, then reading. The goal is to skip the mechanics and get the
answer.

That is a genuinely different capability from everything currently in the
codebase, and it raises four questions worth settling before writing code.

---

## Question 1 — How does Jarvis know a question from a command?

This is the first real design problem, and getting it wrong makes the whole
feature annoying.

`parse_command()` currently returns `Action | None`, and `None` means "not
recognised, ignore". The naive approach is to treat every `None` as a question —
but that would send **every misheard fragment** to an LLM, producing spoken
nonsense in response to background chatter.

### Three options

**A. Explicit prefix (recommended to start).** A question needs a marker:

> "**jarvis**, what's the news today"
> "**hey jarvis**, how do I reverse a list in Python"

Unambiguous, zero false positives, no latency cost on commands. The infrastructure
already exists — `VoiceConfig.require_wake_word` and `wake_word` are implemented
but off by default.

**B. Interrogative detection.** Route to the LLM when the text starts with
what/why/how/when/who/where/is/can/should. Cheap and covers most real questions,
but misses "tell me about X" and misfires on "what's copied" style fragments.

**C. LLM intent router.** Send everything to a small local model that classifies
command-vs-question, and possibly parses the command too. Most flexible, but adds
latency to *every* utterance and makes the fast path depend on the model.

### Recommendation

Start with **A**, add **B** as an opt-in convenience. Option C is interesting
later — it would let you say "shut the linkedin one" and have it resolve to a
proper `CloseTab` action — but it should not be on the critical path for a
simple "new tab" while the whole thing is unproven.

Crucially, the existing rule-based parser should stay **first**. Commands must
remain instant and offline. The LLM is the fallback, never the front door.

---

## Question 2 — Local model or cloud API?

|  | Local (Ollama) | Cloud (Claude / OpenAI) |
|---|---|---|
| Privacy | Everything stays on the machine | Prompts leave the machine |
| Cost | Free | Per token |
| Offline | Works | Does not |
| Quality | Good, model-dependent | Better |
| Latency | 1–5 s on CPU | 1–3 s + network |
| Setup | `ollama pull <model>` | An API key |
| Live info | **Needs a web-search tool** | **Needs a web-search tool** |

### You already have Ollama

Verified on this machine:

```
$ ollama --version
ollama version is 0.23.2
$ id -nG | grep ollama
ollama
```

No models pulled yet. Something like `llama3.2:3b` or `qwen2.5:7b` would be a
sensible starting point — small enough to answer quickly on CPU while MediaPipe
is also running, which is a real constraint here.

### Recommendation

Build the `LLMBackend` protocol with **both**, defaulting to Ollama. This mirrors
what the codebase already does for speech (`STTBackend`: Vosk default, Whisper
optional) and for input (`InputBackend`: uinput / Windows). It is the established
pattern, and it keeps the privacy-by-default posture.

---

## Question 3 — "Last 24 hours of news" needs live data

This deserves its own section because it is the example you gave, and it is the
one thing an LLM **cannot do alone**. A language model has a training cutoff. Ask
it for today's news and it will either refuse or confabulate — and confabulated
news is worse than no news.

Answering it properly needs a **tool-use loop**:

```
"what's the news from the last 24 hours?"
         │
         ▼
   LLM decides it needs current information
         │
         ▼
   calls  web_search("top news", freshness="24h")
         │
         ▼
   search results returned to the model
         │
         ▼
   LLM summarises, with sources
         │
         ▼
   spoken aloud + shown in the chat panel
```

### Search options

| Option | Notes |
|---|---|
| **Brave Search API** | Free tier, privacy-focused, clean JSON |
| **Tavily** | Purpose-built for LLM agents, returns summarised content |
| **SearXNG** | Self-hosted, fully private, more setup |
| **DuckDuckGo HTML scrape** | No key, but fragile and against ToS |

All require network access, which is worth being explicit about: **this is the
first feature that would break the "everything stays local" property.** It should
be opt-in, clearly labelled, and off by default.

### Tool-use, staged

1. **`web_search`** — the one that unlocks your news example
2. **`read_clipboard`** — "summarise what I copied" (`wl-paste` already available)
3. **`screenshot` + vision model** — "what does this error mean?"
4. **`run_command`** — powerful and genuinely dangerous; would need confirmation
   for every call, and probably an allowlist

Tools 1 and 2 are clearly worth it. Tool 4 needs real thought before it exists.

---

## Question 4 — How does the answer come back?

You raised this directly: a ChatGPT-style window, or something else?

### The problem with speech alone

A spoken three-paragraph news summary is unusable. You cannot skim it, re-read a
line, or copy a URL out of it. But a window you have to read defeats the point
of a hands-free assistant.

### Recommendation: both, with different content

**Speak a short answer. Show the full one.**

- **TTS** gets 1–2 sentences — the headline answer
- **A new "Assistant" tab** in the existing GUI shows the full response,
  conversation history, and clickable sources

This needs no new window. The GUI is already a tabbed `CTkTabview` with Debug,
Gestures, Voice and General; an Assistant tab fits the existing structure.

A floating always-on-top overlay could come later, but the tab is the right first
version — it reuses everything and costs almost nothing.

### Interaction sketch

```
┌─ Assistant ─────────────────────────────────────┐
│                                                 │
│  You    what's the news from the last 24 hours? │
│                                                 │
│  Jarvis Three main stories today...             │
│         1. ...                                  │
│         2. ...                                  │
│         Sources: reuters.com, bbc.co.uk         │
│                                                 │
│  [ Ask a question...              ] [ Send ]    │
│  ☑ Speak answers    ☑ Allow web search          │
└─────────────────────────────────────────────────┘
```

A text input matters: some questions are easier typed than spoken, and it makes
the feature testable without a microphone.

---

## How it attaches to the existing code

The current architecture was built with seams, and this is exactly the kind of
thing they exist for. The design below adds **one action type, one package, one
GUI tab** — and changes almost nothing else.

### New action

```python
# events.py
@dataclass(frozen=True, slots=True)
class AskQuestion(Action):
    text: str
    speak_answer: bool = True
```

### New package

```
assistant/
├── __init__.py        LLMBackend protocol + factory   (mirrors stt/)
├── ollama_backend.py  local, default
├── cloud_backend.py   Claude / OpenAI, optional
├── tools.py           web_search, read_clipboard
└── conversation.py    history, context window trimming
```

### Wiring

**1. Voice engine** — after the rule parser returns `None`:

```python
action = parse_command(text)
if action is None and self.config.ai_enabled and self._looks_like_question(text):
    action = AskQuestion(text=text, source="voice")
```

**2. Executor** — one new `case`, dispatched to a worker so a multi-second LLM
call never blocks the action loop:

```python
case AskQuestion(text=text, speak_answer=speak):
    self._ask_async(text, speak)
```

**3. GUI** — a new tab subscribing to conversation updates.

That is the entire integration surface. The gesture engine, backends,
integrations and config loader are untouched.

### Why it fits so cleanly

Because the existing code already establishes the pattern three times over:

| Existing seam | The AI equivalent |
|---|---|
| `STTBackend` — Vosk / Whisper | `LLMBackend` — Ollama / cloud |
| `InputBackend` — uinput / Windows | same shape |
| `parse_command() -> Action \| None` | `None` becomes the routing signal |
| `queue.Queue` of actions | `AskQuestion` is just another action |

The `None` return from `parse_command` was always the natural extension point.

---

## Things that will be harder than they look

Worth writing down now, while it is still cheap to change the plan.

**Latency.** A local model on CPU takes seconds, and MediaPipe is already using
those cores. Expect gesture FPS to drop while generating. Mitigations: a small
model, streaming tokens so speech starts early, and pausing vision during
generation.

**Speech recognition quality.** The grammar-constrained Vosk recogniser
**cannot** transcribe an arbitrary question — that is the whole point of the
constraint. Questions would need the same recogniser swap that dictation uses,
or faster-whisper as the default. This is a real dependency, not a detail.

**Interruption.** If it starts reading a long answer, you need to stop it. "stop
talking" must work *while* TTS is speaking, which means the voice engine cannot
be blocked on the TTS queue.

**Conversation state.** "What about tomorrow?" only means something after a
previous question. That needs history, a context window, and a rule for when to
reset it.

**Hallucination.** For news and factual claims specifically, answers without
sources are worse than useless. The chat panel should always show where the
information came from.

**The privacy boundary moves.** Right now nothing leaves the machine. Web search
and cloud models both break that. Local Ollama plus no web search preserves it;
anything more should be opt-in and clearly labelled in the UI.

---

## A staged plan

Each stage is independently useful and independently testable.

| Stage | Deliverable | Unlocks |
|---|---|---|
| **1** | `LLMBackend` protocol + Ollama backend, text input only in a new tab | Ask questions by typing; no speech risk |
| **2** | `AskQuestion` action + executor wiring + TTS of short answers | Ask by voice with the wake word |
| **3** | `web_search` tool | **"news from the last 24 hours"** |
| **4** | `read_clipboard` tool | "summarise what I copied" |
| **5** | Cloud backend option | Better quality when you want it |
| **6** | LLM intent router | Natural phrasing for commands too |

Stage 1 is small and answers the important unknown: **is a local model on this
CPU fast enough to be pleasant while MediaPipe is running?** That question should
be settled before building stages 2–6 on top of it.

---

## Open questions for you

When you are ready to start this, these are the decisions that shape it:

1. **Wake word, or a dedicated gesture to ask a question?** A gesture would keep
   it hands-free without a prefix.
2. **How much privacy are you willing to trade for the news feature?** Local-only
   means no live information at all.
3. **Should it read answers aloud by default, or only on request?**
4. **Should it see your screen?** A screenshot tool with a vision model is very
   capable and very invasive.
5. **Conversation, or one-shot?** Follow-ups are much more useful and much more
   complex.

---

## For now

This is on hold, as you asked. The immediate priority is verifying what exists:

- **Linux:** [Running on Linux](06-running-on-linux.md)
- **Windows:** [Running on Windows](07-running-on-windows.md)

Once both platforms are confirmed working, Stage 1 above is a small, contained
piece of work — and the architecture is already shaped to receive it.
