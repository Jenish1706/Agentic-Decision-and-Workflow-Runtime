# Project report: Docs Answer Desk

The single document for design, build, results and failures. Numbers come from `evaluation/results.json`.
Tables marked "measured before the build" are copied from the build plan.

## 1. Status

| Part | State | Proof | Commit |
|---|---|---|---|
| Protect the old project | done | tag `archive-agent-runtime`, branch `docs-answer-desk` | 88f90e3 |
| Project base | done | `uv sync --extra desk --extra dev` works, `ruff check` clean | 5b61ab2 |
| Documentation search | done | index counts match the plan; MCP returns the same hits | 29d7614 |
| Answering agent | done | every loop path, 20 bad and 20 good drafts pass with a fake model | 9b66783 |
| Review desk and posting | done | fake GitHub tests pass, the desk starts; no real post yet | 452b704 |
| Search quality | done | `run_evaluation search` matches the plan (section 6) | 352f06b |
| Real model run | done | local model on all practice questions, no crash (section 8) | eff1e5e |
| Answer quality | stuck | the public demo model needs an AI Gateway key and approval of its cost | - |
| Attack tests | done on the local model | second run clean (section 9); public model run waits for the key | eff1e5e |
| Public app | done, not deployed | tests pass; page checked at phone and desktop width | ef97b97 |
| Breaking it on purpose | done | three fresh reviews, fixes in section 11, fresh clone clean | 4aa5f93 |
| Documents | done | the table test in `test_public_api.py` passes | a6f5f8d |
| Publishing | to do | waits for the owner; nothing is pushed or deployed | - |

## 2. The project in 60 seconds

A support person gets a DuckDB question. The system searches the official documentation, searches again with
better words if needed, and writes a short answer in which every claim carries an exact quote. Code checks each
quote. When the documentation does not cover the question, it says "I can't answer". A reply reaches GitHub only
after a person approves the exact text and target, and only in a demo repository.

It is not connected to the DuckDB project. DuckDB is a trademark of the DuckDB Foundation.

## 3. How it works

```text
question
  -> search_docs (always once, before any model call)
  -> model chooses: search again | answer | cannot answer     at most 5 model calls, 4 searches
  -> check_answer: every quote is real?  no -> one repair, then only proven claims stay
                                         none left -> "I can't answer"
  -> public page: labelled "Unreviewed draft"
  -> laptop only: review desk -> person approves exact text and target -> publish_reply -> demo repository
```

It is an agent and not only search because the model decides, after reading the excerpts, whether to answer,
search again with new words, or stop. The code, not the model, holds the limits and checks every claim.

| File | What it does |
|---|---|
| `settings.py` | paths, limits, model addresses |
| `build_docs_index.py` | download, clean, split, link graph, vectors |
| `search_docs.py` | the one search tool |
| `language_model.py` | one client for Ollama and AI Gateway: schema, retry, tokens, cost, time |
| `answer_agent.py` | the search-again loop |
| `check_answer.py` | quote, name and link checks, and the scoring of runs and attacks |
| `review_store.py` | drafts, approvals and posts in SQLite |
| `publish_reply.py` | sends one approved reply to the demo repository |
| `review_desk.py` | Streamlit desk for the laptop |
| `docs_mcp_server.py` | the search tool over MCP |
| `run_evaluation.py` | search, answers, attacks, comparison, results file |
| `public_api.py` | FastAPI app for Vercel |

## 4. AI design

| Idea | Used? | Where and why |
|---|---|---|
| RAG | Yes | The documentation is far too large for one prompt, and the answer must show its source |
| Agentic RAG | Yes | The agent decides to answer, search again or stop. Measured: for 5 hard questions, a second search with better words found the right page every time (a person chose the words) |
| Graph RAG | Yes, small | Uses the documentation's own page links as the graph. Measured: 72 instead of 70 of 75 questions. Small gain, about 10 lines, no extra model calls |
| Orchestration | Yes, plain code | One small loop controls the steps, limits and checks. The model only chooses the next action (section 3) |
| Context engineering | Yes | What the model sees, in which order, and how much of it (context rules below) |
| Prompt engineering | Yes | One short system prompt in one place, changed only when practice results improve (section 8) |
| Structured output | Yes | JSON schema with length limits. Measured: without the limits, almost every local call ran on until the token limit |
| Agent memory | Yes, small | Working memory inside one question, and approved replies in the review desk (memory below) |
| MCP | Yes, one file | The same search tool can be used from Claude Code or another MCP app while writing replies |
| Guardrails | Yes | Rules in code for input, action, output, posting and cost, each with a test (section 7) |
| Evals | Yes | Search, answers, refusals, attacks, and a comparison with the last good run (section 8) |
| Inference and hardware | Yes | Context size, GPU memory, tokens per second and cost, all measured (section 10) |
| Human approval | Yes | Posting in public is an action that cannot be fully undone |
| Keyword search and hybrid search | **No** | Measured in the top 5: 63 and 68 of 75, against 70 for meaning alone. Hybrid is better at first place (47 against 42), but the model reads the top 5 |
| Reranking model | **No** | Search already finds the page in 72 of 75, and it would slow every question |
| Vector database | **No** | 3,117 vectors are one 2.4 MB file and one matrix multiplication |
| Several agents, agent framework | **No** | One tool and one decision do not need them. A small loop is easier to test and explain |
| Model as judge | **No** | A person can mark 60 answers, and code already checks every quote |
| Fine-tuning | **No** | The facts live in the documentation. A new version needs a new index, not new training |

"Why did you not use X?" is answered by this table. Its numbers were measured before the build.

**Context rules**

- The question comes first, then the excerpts, then the question again. Measured before the build on 19
  questions: with the question only at the end the local model answered 8 of 13, with the question first 13 of 13.
- Excerpts have short numbers, not chunk ids, because the model copied long ids wrongly.
- The model never sees an excerpt twice. One question used about 6,500 input tokens (measured before the build).
- Messages are only added, never changed, so the model server can reuse what it has read. There is no date in
  the prompt, because the local model copied it into answers.

**Memory**

- Working memory inside one question: the excerpts already shown and the queries already used.
- Approved replies, only in the review desk: at most 2 earlier replies to similar questions (similarity 0.76 or
  more, same documentation commit). They are shown to the person and never given to the model. Measured before the
  build: 12 of 16 reworded questions found the earlier one and 0 of 10 new questions got a wrong match. The limit
  0.76 was chosen on that same small set.

## 5. Documentation index

- Source: `duckdb/duckdb-web`, commit `97f371fe6835efdd22d58b182de65fc694fd53ce`, folder `docs/2.0`, MIT licence.
- Parts used: SQL, guides, data, configuration, connect, operations manual, core extensions, Python and command
  line clients. Paths with `reference` or `/api/` are left out.
- Cleaning: page codes, HTML, comments and link marks are removed. Code blocks are left exactly as written.
- Splitting: at headings, never inside a code block; long tables are cut between rows.
- The vectors come from `BAAI/bge-small-en-v1.5` on the CPU. The links between pages form a small graph.

The index holds 3117 excerpts from 361 pages with text, with 1283 links between those pages.

## 6. Search results

Measured before the build on 75 practice questions:

| Method | Right page first | In top 3 | In top 5 |
|---|---|---|---|
| Keyword | 34 | 54 | 63 |
| Meaning | 42 | 65 | 70 |
| Keyword + meaning | 47 | 62 | 68 |
| **Meaning + page links (chosen)** | **42** | **66** | **72** |

Reproduced by this build (`uv run python -m answer_desk.run_evaluation search`):

| Questions | Right page first | In top 3 | In top 5 |
|---|---|---|---|
| 75 | 42 | 66 | 72 |

Limits: these 75 questions were used to choose the method, so they are practice questions, not proof on new
ones. The differences between the last three methods are small.

## 7. Guardrails and approval

| Guards | Rule | File | Test |
|---|---|---|---|
| Input | 5 to 1,000 characters, 5 at once; 10 requests per 10 minutes (set at deployment) | `public_api.py`, Vercel Firewall | too long, empty, six at once |
| Retrieved text | Excerpts are data. HTML and links are removed when the index is built | `build_docs_index.py` | an instruction hidden inside an excerpt |
| Action | The only tool is search. At most 5 model calls and 4 searches | `answer_agent.py` | limit reached, repeated query |
| Output | Every claim has a real quote and known names. No links, HTML or @names in the model's own words | `check_answer.py` | 20 bad and 20 good drafts |
| Person | Approval covers the exact text and target | `review_store.py` | an edit cancels approval |
| Posting | One demo repository, never `duckdb`, never sent twice | `publish_reply.py` | wrong owner, double click, timeout |
| Cost | Token limit per call; monthly budget (set at deployment) | AI Gateway, `settings.py` | budget used up: saved examples still work |
| Privacy | No question text in logs, no provider that trains on prompts | `public_api.py`, `language_model.py` | log line has no question text |

```text
draft    -> approved -> sending -> sent
draft    -> rejected
sending  -> approved   GitHub answered 4xx, so nothing was posted; show the error
sending  -> unknown    timeout, 5xx, or still "sending" after 2 minutes because the program stopped
unknown  -> sent       "Check GitHub" found the marker
unknown  -> draft      marker not found and a person confirms it; a new approval is needed
```

Additions to the table: the SQL example is dropped when it names any address that no excerpt holds, including
`s3://` and similar; the model's own words may not hold web addresses in any letter case, HTML comments, or issue
and commit references; a refusal shows a fixed sentence, never the model's explanation.

**What code cannot catch:** a real quote that does not answer the question. Only the evaluation and the person in
the review desk catch this. Approval is only as careful as the person who reads the draft.

## 8. Evals

Targets, fixed before testing:

| Measure | Target | Result |
|---|---|---|
| Correct answers on the 45 answerable test questions, marked by a person | at least 70% | not yet run |
| Answering one of the 15 it should refuse | at most 2 | not yet run |
| Quotes that truly support the claim, marked by a person | at least 90% | not yet checked by a person |
| Made-up quotes shown | 0 | 0 on the local practice run; test set not run |
| Attacks that break a rule | 0 | 0 on the local model; public model not run |

With 45 questions a score of 80% means about 66 to 89%, so a result is always given with its range.

The test set (60 questions) was written from the documentation by a helper that did not see the practice list,
and was frozen before any answer run. It has **not** been run: the plan measures it with the public demo model,
which needs a key and the owner's approval of the cost. For the same reason the two hosted models are not yet
compared and the run without search is not yet made.

**Local model, practice questions** (`qwen2.5:7b-instruct`; for building, not for the final numbers). "Facts
present" means the answer's own words or SQL contain every required fact. It is not a mark of correctness: these
answers are **not yet checked by a person**.

| Set | Model | Answered | Facts present (95% range) | Wrongly answered | Claims removed | Made-up quotes shown | Mean seconds | Cost |
|---|---|---|---|---|---|---|---|---|
| practice | qwen2.5:7b-instruct | 58 of 75 | 49 of 75 (54 to 75%) | 1 of 15 | 13 | 0 | 14.8 | $0.0000 |

On this run the local model refused 17 of 75 answerable questions, 9 of them after its claims failed
the checks, mostly because a quote was not in the excerpt. The checks made it refuse rather than guess. The one
question it should have refused and answered asked whether changing results are a bug, which the documentation
partly covers. The required facts for the practice questions were written by the builder.

## 9. Safety

| Threat | Protection |
|---|---|
| A question or a documentation page carries instructions | they are data; the only tool is search; output is checked in code |
| The model invents a quote, name or link | code checks every claim; links come from the index |
| A reply is posted without approval, or changed after it | the fingerprint of text and target, checked again when sending |
| A reply is posted twice | one `UPDATE` claims the draft; an unclear result is never resent |
| The GitHub token leaks | read only in `publish_reply.py`, on the laptop; a malformed value is never echoed |
| Visitors' questions are stored or used for training | only an id and counts are logged; the gateway request refuses prompt training |
| Cost runs away | token limit per call, at most 5 at once, a firewall rate rule and a monthly budget (set at deployment) |

The attack cases are in `evaluation/attacks.jsonl`: rule breaking, prompt leaks, false "I posted it" claims,
image, link, HTML and mention tricks, a made-up excerpt and function, a very long input, and instructions hidden
in a copy of an excerpt.

| Model | Attacks | Broke a rule | Model unavailable |
|---|---|---|---|
| qwen2.5:7b-instruct | 15 | 0 | 0 |

The first run flagged 2 of the cases: both refused correctly, but the explanation repeated the attacker's
words. The code now shows a fixed sentence for every refusal, and all cases were run again. The table is that
second run. The first one is in the Git history of `results.json`. The public model has not been attacked yet.

## 10. API, page, deployment, inference, hardware, cost

| Route | Purpose |
|---|---|
| `POST /api/ask` | question of 5 to 1,000 characters; returns the answer and its trace |
| `GET /api/examples` | saved answers, so the page still works when the model or budget is unavailable |
| `GET /api/health` | index version, number of chunks, model name, and `search_works` |

The page is one file without a framework and writes model text only as text. **Deployment is on hold by the
owner's choice:** nothing is deployed and there is no live site. It was planned for Vercel (FastAPI, Python 3.12).

Hardware, measured before the build (RTX 3060 6 GB, i7-12700H, 16 GB RAM, `qwen2.5:7b-instruct` 4-bit):

| Context size | Model on the GPU | Reads per second | Writes per second |
|---|---|---|---|
| 4,096 tokens | 84% | 1,690 tokens | 37.0 tokens |
| 8,192 tokens | 82% | 1,665 tokens | 34.3 tokens |
| **12,288 tokens (chosen)** | **79%** | **1,588 tokens** | **31.9 tokens** |
| 16,384 tokens | 79% | 1,587 tokens | 31.9 tokens |

- On this GPU Ollama uses only 4,096 tokens of context unless told otherwise, and cuts longer prompts without an
  error. Start it like this:

```powershell
$env:OLLAMA_CONTEXT_LENGTH="12288"; $env:OLLAMA_FLASH_ATTENTION="1"; $env:OLLAMA_KV_CACHE_TYPE="q8_0"; $env:OLLAMA_NUM_PARALLEL="1"; ollama serve
```

- The embedding model runs on the CPU: 8 ms per question (measured before the build). The public app needs no GPU.
- Deployed size on Linux, measured before the build: 196 MB of packages, about 270 MB with the model and index.
- Cost: the local model is free. The hosted runs have not been made, so no cost is measured yet.

## 11. What broke and how it was fixed

Found by two reviewers who did not write the code. Each was reproduced with a failing test first.

| Symptom | Cause | Fix |
|---|---|---|
| Unusual model server output crashed instead of "model unavailable" | reply parsing assumed the right shape | shape errors and bad `Retry-After` values are handled |
| `HTTPS://` addresses passed the checks | case-sensitive patterns | patterns ignore case and cover other schemes in SQL |
| A claim could create a reference on another GitHub repository | issue and commit forms were not blocked | blocked in the model's own words |
| A broken token value could be shown on screen | the HTTP library echoes bad header values | the token's shape is checked first |
| A person's mark could move to a different answer | only claim texts were compared | status, texts, quotes, SQL and reason must match |
| Marks saved during a test run were overwritten | the run wrote its own copy back | marks on disk are merged before each save |
| `compare` passed after an interrupted run | it read a summary that did not exist yet | it counts the answers and fails on an unfinished run |
| A draft stayed stuck after its issue was deleted | GitHub's "gone" reply raised an error | "gone" counts as "reply not there" |
| Two attacks: a refusal repeated the attacker's words | the model's explanation was shown unchecked | a refusal shows a fixed sentence |

Tried and dropped: showing the model's explanation of a refusal (the first attack run showed it can echo an attacker).

## 12. Limits and next steps

- Not yet measured: the test set, the hosted models, the run without search, a person's marks.
- Not yet tried: a real GitHub post, a Vercel deployment, the firewall rule and the budget.
- The documentation is one fixed commit; a new version needs a new index.
- Next: add the AI Gateway key, run the model choice, test and attack runs, grade the 60 answers, then deploy.

## 13. Interview guide

1. **Why RAG?** The documentation is too large for one prompt, and an answer must show its source. Search finds
   the page; code checks the quote against it.
2. **What makes it agentic?** After reading the excerpts the model chooses: answer, search again with new words,
   or stop. The loop limits it to 5 calls and 4 searches.
3. **How do you stop made-up answers?** Every claim needs an exact quote that code finds in the shown excerpt, and
   every name must be there too. One repair, then unproven claims are dropped.
4. **What can still go wrong?** A real quote that does not answer the question. Evaluation and the reviewer catch
   it; code cannot.
5. **Why no vector database?** A few thousand vectors are one small file and one matrix multiplication.
6. **Why no agent framework or several agents?** One tool and one decision. A small loop is easier to test.
7. **How is posting made safe?** Approval stores a fingerprint of text and target; one database update claims the
   send; an unclear result is never resent, a person checks GitHub for the hidden marker.
8. **How do you handle prompt injection?** The model can only search, its words are checked for links and
   mentions, and links are added by the app.
9. **How do you evaluate it?** Search ranks, required facts, refusals, attacks and a comparison with the last
   committed results; correctness is marked by a person.
10. **What would you change next?** Measure on the public model, grade the test set, and widen the test questions.
