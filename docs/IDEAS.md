# Things to try with Mneme

A catalogue of things this architecture makes **easy** that are awkward, expensive,
or outright impossible in a normal chat setup. None of these are features you have
to enable — they fall out of four properties Mneme already has:

1. **The proxy is a process, not a service you don't control.** You can run two,
   ten, or fifty of them, each with its own model, config, and memory.
2. **Memory is a directory.** `storage.chunk_dir` is plain files + SQLite. Copy it,
   share it, isolate it, diff it.
3. **Extensions talk HTTP only.** Anything that can make an HTTP request can be an
   extension — Python, bash, TypeScript, a shell one-liner.
4. **Almost everything is a config key.** 160+ keys, 42 hot-reloadable
   (`list_config_keys` / `describe_setting` show the live values).

Each entry below says *what to do*, *why it's hard elsewhere*, and *what to set*.

---

## 1. Two models in one conversation

**What:** Run two proxies on the same `chunk_dir` and the same session id. Both
windows read and write the same transcript; each turn from either proxy is archived
into it.

**Why it's hard elsewhere:** In ChatGPT/Claude you get one model per conversation,
and switching models starts fresh or silently drops context. Here the transcript is
a file on disk that any number of processes can attach to.

**Try:** Propose in window A → "critique the last answer" in window B → "revise
given the critique" back in A. Neither needs anything pasted between them.

**Watch out:** with a genuinely shared session, take turns deliberately. Two proxies
mid-turn at once interleave archives and can produce malformed history (an assistant
message landing before its user message).

**Setup:**
```bash
MNEME_CHUNK_DIR=~/mneme/chunks python3 proxy/mneme_proxy.py --port 8080   # model A
MNEME_CHUNK_DIR=~/mneme/chunks python3 proxy/mneme_proxy.py --port 8082   # model B
```
Open `/chat` on both, use the same session id.

---

## 2. Independent A/B evaluation (same memory, separate transcripts)

**What:** Give each proxy the **same** `chunk_dir` but a **different** session id.
Both models retrieve from the same accumulated memory but neither sees the other's
answer — so you get an honest side-by-side.

**Why it's hard elsewhere:** you cannot share a memory bank while keeping transcripts
independent; evaluation means re-priming each model by hand.

**Try:** Ask both the same question with `retrieval.inject_min_similarity` held fixed,
then compare which one cites sources correctly. This is how you find out whether your
local 14B is actually worse than the hosted model *on your own data*.

---

## 3. Hand-off mid-task (cheap model → strong model)

**What:** Start on a fast local model for exploration and scaffolding; when the task
gets hard, switch the second window to a frontier model and say "continue."

**Why it's hard elsewhere:** context doesn't survive a model switch — you re-explain,
or you lose half of what was established.

**Try:** Do all file reading/grep/summarising on a small local model (free), then hand
the actual reasoning to a big hosted one with full history intact.

---

## 4. Per-role proxies instead of one generalist

**What:** One proxy per job — `coding`, `writing`, `research`, `critic` — each with its
own system prompt (`agent_mode_coding.md`, etc.), its own sampling settings, and its own
memory directory so roles don't pollute each other.

**Why it's hard elsewhere:** custom instructions are global; every persona shares one
memory bank and one temperature.

**Try:** Set `sampling.temperature: 0.2` for coding and `1.1` for brainstorming as two
separate instances rather than fighting over one setting.

---

## 5. A mind module that runs alongside your main chat

This ships as `extensions/mind-inject/`. One "mind module" (creative, guardian,
curiosity) becomes **its own proxy instance** — own port, own config, own isolated DB —
and its output is injected into the main model's thought flow on a cadence.

The design point worth stealing: running the module *through* a proxy rather than as a
direct API call gives it novelty mode (`POST /mode/think`), the full config surface,
and a clean system-prompt boundary for free — while its isolated DB means its output
never pollutes main memory.

```bash
python3 extensions/mind-inject/mind_inject.py setup modules/creative.yaml
python3 extensions/mind-inject/mind_inject.py run   modules/creative.yaml   # cadence loop
```

---

## 6. Novelty mode as an anti-mode-collapse tool

**What:** `POST /mode/think {problem}` runs diverge → forbid → measure → judge:
generate a baseline answer, extract its clichés, forbid them at each decision point,
generate at varied temperatures plus one deliberately outlandish seed, then score each
candidate by **embedding distance from prior answers** (`novelty.min_dist`, default 0.35)
before judging quality.

The important part is that novelty is measured *objectively* by distance rather than by
asking a model "is this creative?" — which models are terrible at answering honestly.

```bash
curl -s localhost:8080/mode/think -H 'Content-Type: application/json' \
  -d '{"problem":"a story about a generation ship","iterations":4}' | jq '.candidates[] | {novelty}'
```

Requires `storage.memory_only: false`.

---

## 7. The creative-writing swarm (with novelty turned on)

The shipped example swarm (`extensions/swarm/swarm_config.yaml`) *is* a creative-writing
loop: inbox freeze → snapshot → two critics in parallel → gate → synthesize → decide →
revise or finalize → promote. It exercises every orchestrator primitive in one config.

The interesting move: point some steps at `/mode/think` instead of plain completions so
the divergence step is measured rather than vibed:

```yaml
steps:
  - name: freeze_idea          # swap_dir = atomic inbox snapshot for this tick
    swap_dir: input

  - name: snapshot             # copy OUT before consume wipes input.active
    copy_dir: input.active     # copy_dir + copy_to must always appear together

  - parallel:
      - name: critic_structure # same frozen input to both critics concurrently;
        backend: mneme         # sub-steps are LEAF steps — no goto/if inside a block,
        port: 8080             # and each must write a DISTINCT output file.
        read_dir: input.active # Different models that don't both fit VRAM get serialized by Ollama.
        write_dir: pass1/structure.txt

      - name: critic_prose     # hosted backends genuinely parallelize here;
        backend: mneme         # local Ollama only batches SAME-model sub-steps.
        port: 8082             # Watch HTTP 429 on large fan-outs against hosted keys.
        read_dir: input.active # A string if inside parallel still calls the model (ignored).
        write_dir: pass1/prose.txt

  - name: consume              # clear AFTER readers finish — hence snapshot above.
    clear_dir: input.active    # Single clear = string path; list = clear several boards.
```

### The directory-swap pattern (why it exists)

`swap_dir` renames `input` → `input.active` atomically and recreates an empty `input`
for the next tick's writes [`SWARM_REFERENCE.md`](../extensions/swarm/SWARM_REFERENCE.md). That solves two problems:

- **Readers see one consistent snapshot.** Every step in this tick reads identical bytes,
  even though new work may be arriving into fresh `input`.
- **Consume becomes safe.** Without freezing first there's no moment where clearing would race writers.

The mandatory companion step is `copy_dir` + `copy_to`: once you clear `input.active`,
the text only survives because you copied it into e.g. `buffer/`. Every downstream step —
synthesize, revise, finalize — reads from buffer instead of from the consumed snapshot.
Forgetting this pair means later steps read nothing and silently produce empty output;
the orchestrator rejects either field alone as invalid config [`SWARM_REFERENCE.md`](../extensions/swarm/SWARM_REFERENCE.md).

Branching needs no model call when it's about filesystem state:
```yaml
if:
  condition: count_ge     # also count_lt / empty / exists — action-only form B.
  dir: pass1              # count_* counts NON-HIDDEN files; missing dir counts as zero.
  value: 2                # so empty/count_lt are true on absent dirs — useful defaulting.
```
Use form A (`contains|equals|startswith|endswith|matches`) only when branching on actual generated text —
that form costs a full completion call [`SWARM_REFERENCE.md`](../extensions/swarm/SWARM_REFERENCE.md).

Run with either driver:
```bash
cd ~/swarm && python3 .../swarm_orchestrator.py swarm_config.yaml     # serial (goto-based loops)
cd ~/swarm && python3 .../swarm_p_orchestrator.py swarm_config.yaml   # parallel driver adds fan-out blocks above; a config written for the serial driver runs unchanged here
```

---

## 8. Memory as an artifact you can version-control

Because memory lives under `storage.chunk_dir`, you can:

- **Snapshot before risky work**, restore after (`cp -a chunks chunks.bak`)
- **Diff two memories**: what did this project teach me that last month didn't?
- **Share curated knowledge**: hand someone your chunk dir minus personal sessions —
  they inherit your research without your conversations.
- **Fork an experiment**: copy chunks + harness DB together so branches share history but diverge cleanly afterward

Nothing about retrieval cares whether chunks were created by you or copied in from another machine —
provenance tags travel with them (`[src:]`, grade letters) so imported knowledge stays distinguishable from earned knowledge — see [`docs/provenance-and-chunk-lifecycle.md`](provenance-and-chunk-lifecycle.md)

---

## 9. Provenance-aware automation

Every chunk carries a source origin plus a grade A–F describing the honesty of its specific claims (see [`docs/provenance-and-chunk-lifecycle.md`](provenance-and-chunk-lifecycle.md)). That makes these possible:

- Query `/search` filtered to high-grade chunks only before trusting an answer pipeline built on top of Mneme, rather than trusting whatever surfaces first
- Retract bad memories explicitly via `/memory/chunks/<id>/remove`, restore via `/memory/restore`, inspect lifecycle through `/memory/log`. Removed chunks are excluded from normal search unless the caller explicitly passes `include_removed=true`
- Let models propose retractions safely gated behind curation flags rather than editing their own memory freely (`curation.inject_retracted: false` keeps retracted material out even if something still references it; the code default is `true`)

---

## Things worth knowing before trying any of this

| Property | Consequence |
|---|---|
| Shared chunk dir = shared transcript | Two proxies mid-turn simultaneously interleave archives badly |
| Different session id + shared chunk dir | Shared memory AND independent transcripts (good) |
| Ollama serializes different models | Parallel fan-out only speeds up same-model sub-steps locally |
| Hosted backends parallelize genuinely | But watch per-key HTTP rate limits on large blocks |
| Novelty mode requires non-memory-only build | Returns explicit error otherwise rather than degrading quietly |
| Preferences inject every turn automatically | Confirmed live: `=== USER PREFERENCES ===` appears in the injected context |
