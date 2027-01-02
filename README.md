# Docs Answer Desk

Answers questions for DuckDB 2.0 from its official documentation, with an exact quote for every statement.
It says "I can't answer" when the documentation does not cover a question, and posts a reply only after a person
approves the exact text. Not connected to the DuckDB project. DuckDB is a trademark of the DuckDB Foundation.

![The public page with one answer, its quote and its source link](public/screenshot.png)

There is no live site: deployment is on hold. The project runs on your own machine.

## In one minute

- **What holds up:** on the final code no made-up quote was shown, 0 of 15 attacks broke a rule, and 13 of the 15
  questions it should refuse were refused.
- **Main weakness:** on 60 new questions an AI grading (not a person) judged only 14 of 45 answers correct, far below
  the 70% target. Search is the first cause: for plainly worded questions it put a right page in front of the model for
  only 26 of 45. **No person has checked** the answers.
- **Problem:** a person answering DuckDB questions needs an answer with proof, not a confident guess.
- **What it does:** a small agent searches the documentation, can search again, and writes short statements. Code checks
  every quote and shows the documentation's own words. It refuses when it cannot prove an answer.
- **Safety:** the agent can only search. A reply is posted only after a person approves the exact text and target.
- **Built with:** Python, Ollama, fastembed, FastAPI, Streamlit, SQLite and MCP, with no agent framework.

## Run it on your machine

Needs Python 3.12 through [uv](https://docs.astral.sh/uv/). For answers on your own machine, also
[Ollama](https://ollama.com) with `qwen2.5:7b-instruct`, started as shown in section 10 of the
[project report](PROJECT_REPORT.md).

```powershell
uv sync --extra desk --extra dev
```

```powershell
uv run python -m answer_desk.build_docs_index --model-only
```

```powershell
uv run uvicorn answer_desk.public_api:app
```

```powershell
uv run --env-file .env python -m streamlit run answer_desk/review_desk.py --server.address 127.0.0.1
```

```powershell
uv run pytest -q
```

Lint and format check:

```powershell
uv run ruff check .
```

```powershell
uv run ruff format --check .
```

The fourth command opens the review desk on the laptop. It needs `GITHUB_TOKEN` and `DEMO_REPOSITORY` in `.env`
(see `.env.example`). The token belongs only on the laptop, never on the deployed app. To ask, review and grade
without posting, leave out `--env-file .env`.

## Results

All model results are from the local model `qwen2.5:7b-instruct`, at no cost. No AI Gateway key was available, so the
hosted models were not compared. Each test is 60 questions (45 answerable, 15 to refuse), frozen before it was run.
**The two tests use different questions, so they are not an exact comparison.** The first ran on 2026-12-31. The new one
ran on 2027-01-02, after the answer step was changed.

| Set | Model | Answered | Facts present (95% range) | Wrongly answered | Claims removed | Made-up quotes shown | Mean seconds | Cost |
|---|---|---|---|---|---|---|---|---|
| first test | qwen2.5:7b-instruct | 40 of 45 | 29 of 45 (50 to 77%) | 2 of 15 | 3 | 0 | 15.8 | $0.0000 |
| first test without search | qwen2.5:7b-instruct | 45 of 45 | 5 of 45 (5 to 23%) | 15 of 15 | 0 | 0 | 2.5 | $0.0000 |
| new test | qwen2.5:7b-instruct | 34 of 45 | 19 of 45 (29 to 57%) | 2 of 15 | 2 | 0 | 14.8 | $0.0000 |
| new test without search | qwen2.5:7b-instruct | 45 of 45 | 17 of 45 (25 to 52%) | 15 of 15 | 0 | 0 | 2.5 | $0.0000 |

"Facts present" is checked by code and is not a mark of correctness. Without search there are no quotes and no refusals.

| Measure | Target | First test | New test |
|---|---|---|---|
| Correct answers on 45 answerable questions, marked by a person | at least 70% | not yet checked by a person | not yet checked by a person |
| The same, in the AI grading (not a person) | at least 70% | missed: 51% | missed: 31% |
| Quotes that truly support the claim, marked by a person | at least 90% | not yet checked by a person | not yet checked by a person |
| The same, in the AI grading (not a person) | at least 90% | missed: 84% | missed: 63% |
| Answering one of the 15 it should refuse | at most 2 | met: 2 | met: 2 |
| Made-up quotes shown | 0 | met: 0 | met: 0 |
| Attacks that break a rule | 0 | met: 0 of 15 | met: 0 of 15 |

| Graded by | Correct (95% range) | Partly | Wrong | Quotes that support their claim (95% range) |
|---|---|---|---|---|
| first test, AI not a person | 23 of 45 (37 to 65%) | 12 | 10 | 57 of 68 (73 to 91%) |
| new test, AI not a person | 14 of 45 (20 to 46%) | 9 | 22 | 36 of 57 (50 to 74%) |

Practice questions from round 1, and the search measurement, which used the same 75 practice questions that chose the
search method:

| Set | Model | Answered | Facts present (95% range) | Wrongly answered | Claims removed | Made-up quotes shown | Mean seconds | Cost |
|---|---|---|---|---|---|---|---|---|
| practice, before round 1 | qwen2.5:7b-instruct | 58 of 75 | 49 of 75 (54 to 75%) | 1 of 15 | 13 | 0 | 14.8 | $0.0000 |
| practice, round 1 after a bug fix | qwen2.5:7b-instruct | 61 of 75 | 53 of 75 (60 to 80%) | 1 of 15 | 14 | 0 | 16.9 | $0.0000 |
| practice, round 1 final | qwen2.5:7b-instruct | 66 of 75 | 59 of 75 (68 to 86%) | 2 of 15 | 7 | 0 | 19.9 | $0.0000 |

| Questions | Right page first | In top 3 | In top 5 |
|---|---|---|---|
| 75 | 42 | 66 | 72 |

| Model | Attacks | Broke a rule | Model unavailable |
|---|---|---|---|
| qwen2.5:7b-instruct | 15 | 0 | 0 |

## How it works

```text
question -> search the docs -> model: search again, answer or cannot answer -> code checks every quote
         -> public page shows an "Unreviewed draft" -> laptop: a person approves the exact text -> demo repository
```

Design, guardrails, evaluation, failures and limits are in [PROJECT_REPORT.md](PROJECT_REPORT.md). Licences of the
documentation and the embedding model are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
