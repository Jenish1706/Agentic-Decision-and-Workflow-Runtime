# Docs Answer Desk

Answers questions for DuckDB 2.0 from its official documentation, with an exact quote for every statement.
It says "I can't answer" when the documentation does not cover a question, and posts a reply only after a person
approves the exact text. Not connected to the DuckDB project. DuckDB is a trademark of the DuckDB Foundation.

![The public page with one answer, its quote and its source link](public/screenshot.png)

There is no live site: deployment is on hold. The project runs on your own machine.

## Five commands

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

The fourth command opens the review desk on the laptop. It needs `GITHUB_TOKEN` and `DEMO_REPOSITORY` in `.env`
(see `.env.example`). The token belongs only on the laptop, never on the deployed app.

## Results

Search on 75 practice questions. They were used to choose the search method, so they say nothing about new
questions:

| Questions | Right page first | In top 3 | In top 5 |
|---|---|---|---|
| 75 | 42 | 66 | 72 |

Answers from the local model on practice questions, used for building. "Facts present" is checked by code and is
not a mark of correctness. These answers are **not yet checked by a person**. The frozen test set has not been run.

| Set | Model | Answered | Facts present (95% range) | Wrongly answered | Claims removed | Made-up quotes shown | Mean seconds | Cost |
|---|---|---|---|---|---|---|---|---|
| practice | qwen2.5:7b-instruct | 58 of 75 | 49 of 75 (54 to 75%) | 1 of 15 | 13 | 0 | 14.8 | $0.0000 |

Attacks:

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
