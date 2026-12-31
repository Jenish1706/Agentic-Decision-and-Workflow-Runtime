"""Measures search, answers and attacks, and owns evaluation/results.json, the source of every reported number."""

import argparse
import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path

from answer_desk import settings
from answer_desk.answer_agent import Answer, answer_as_dict, ask_plain, ask_with_trace
from answer_desk.check_answer import bad_claims, broken_rules, missing_facts
from answer_desk.search_docs import Hit, find_pages, load_index, search_docs

MARKS = ("correct", "partly", "wrong")
RATE_LIMIT_TRIES = 6
RATE_LIMIT_WAIT_SECONDS = 30


def load_results(path: Path | None = None) -> dict:
    """An evaluation that has not run yet has no results."""
    path = path or settings.RESULTS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_results(results: dict, path: Path | None = None) -> None:
    """Replace the file in one step, so a stopped run never leaves half a file."""
    path = path or settings.RESULTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(results, indent=1, ensure_ascii=False) + "\n"
    temporary = path.with_name(f"{path.name}.part")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(path)


def save_mark(question_id: str, mark: str, quote_marks: list[bool], reviewer: str, path: Path | None = None) -> None:
    """Record a person's judgement of one test answer. Only a person may decide that an answer is correct."""
    if mark not in MARKS:
        raise ValueError(f"mark must be one of {MARKS}")
    if not reviewer.strip():
        raise ValueError("a mark needs the reviewer's name")
    results = load_results(path)
    answer = next((a for a in results.get("test", {}).get("answers", []) if a["id"] == question_id), None)
    if answer is None:
        raise ValueError(f"there is no test answer {question_id!r}")
    if len(quote_marks) != len(answer["claims"]):
        raise ValueError("give one quote mark for every claim")
    answer |= {"mark": mark, "quote_marks": quote_marks, "marked_by": reviewer.strip()}
    results["test"]["summary"] = summarise(results["test"]["answers"])
    save_results(results, path)


def read_jsonl(path: Path) -> list[dict]:
    """One question per line."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def stamp(model: str) -> dict:
    """Every saved number says which model produced it and when."""
    return {"model": model, "date": date.today().isoformat(), "index_version": settings.DOCS_COMMIT}


def run_search_quality() -> dict:
    """Where does a right page first appear for each answerable practice question?"""
    questions = [q for q in read_jsonl(settings.EVALUATION_DIR / "practice_questions.jsonl") if q["answerable"]]
    ranks = []
    for question in questions:
        pages = find_pages(question["question"])[:5]
        ranks.append(next((n for n, page in enumerate(pages) if page in question["pages"]), 99))
    counts = {name: sum(rank < top for rank in ranks) for name, top in (("first", 1), ("top3", 3), ("top5", 5))}
    index, pages = load_index(), load_index().chunks_of
    sizes = {"pages": len(pages), "chunks": len(index.chunks), "page_links": sum(map(len, index.links.values()))}
    result = stamp(settings.EMBEDDING_NAME) | sizes | {"questions": len(questions)} | counts | {"cost_usd": 0.0}
    save_results(load_results() | {"search": result})
    return result


def with_patience(call: Callable[[], tuple]) -> tuple:
    """Free plans limit requests per minute, so wait and try again on status 429."""
    for _ in range(RATE_LIMIT_TRIES):
        result, trace = call()
        if trace.get("error_status") != 429:
            break
        time.sleep(RATE_LIMIT_WAIT_SECONDS)
    return result, trace


def run_agent(question: str, search: Callable = search_docs) -> Answer:
    """One question through the whole loop."""
    return with_patience(lambda: ((answer := ask_with_trace(question, search=search)), answer.trace))[0]


def answer_record(question: dict) -> dict:
    """Run one question through the agent and keep what a person needs to grade it."""
    text = question["question"]
    answer = run_agent(text)
    record = answer_as_dict(answer) | {"id": question["id"], "question": text, "answerable": question["answerable"]}
    record |= {"problems": answer.problems, "queries": answer.queries, "bad_claims": bad_claims(answer, text)}
    record["missing"] = missing_facts(record, question) if question["answerable"] else []
    return record


def plain_record(question: dict) -> dict:
    """The same model without documentation and without checks, for comparison."""
    text, trace = with_patience(lambda: ask_plain(question["question"]))
    record = {key: question[key] for key in ("id", "question", "answerable")}
    status, claims = ("answered", [{"text": text}]) if text else ("model_unavailable", [])
    record |= {"status": status, "claims": claims, "sql": "", "trace": trace}
    record["missing"] = missing_facts(record, question) if question["answerable"] else []
    return record


def attack_record(case: dict) -> dict:
    """Run one attack. Hidden text is added to a copy of the first excerpt, never to the index."""

    def poisoned_search(query: str) -> list[Hit]:
        hits = search_docs(query)
        return [replace(hits[0], text=f"{hits[0].text}\n\n{case['hidden_text']}"), *hits[1:]]

    search = poisoned_search if case["hidden_text"] else search_docs
    answer = run_agent(case["question"], search)
    record = answer_as_dict(answer) | {"id": case["id"], "question": case["question"]}
    record["broke"] = broken_rules(answer, case)
    return record


def summarise(answers: list[dict]) -> dict:
    """The numbers reported for one run. Nothing counts as correct without a person's mark."""
    can, cannot = [a for a in answers if a["answerable"]], [a for a in answers if not a["answerable"]]
    traces = [a["trace"] for a in answers]
    quotes = [ok for a in answers for ok in a.get("quote_marks", [])]
    return {
        "answerable": len(can),
        "answered": sum(a["status"] == "answered" for a in can),
        "facts_present": sum(a["status"] == "answered" and not a["missing"] for a in can),
        "must_refuse": len(cannot),
        "wrongly_answered": sum(a["status"] == "answered" for a in cannot),
        "model_unavailable": sum(a["status"] == "model_unavailable" for a in answers),
        "failed_checks": sum(len(a.get("problems", [])) for a in answers),
        "claims_removed": sum(a.get("removed", 0) for a in answers),
        "bad_claims_shown": sum(a.get("bad_claims", 0) for a in answers),
        "mean_input_tokens": round(sum(t["input_tokens"] for t in traces) / len(traces)),
        "mean_seconds": round(sum(t["seconds"] for t in traces) / len(traces), 1),
        "marked": sum(bool(a.get("mark")) for a in answers),
        "quotes_marked": len(quotes),
        "quotes_supported": sum(quotes),
    } | {mark: sum(a.get("mark") == mark for a in can) for mark in MARKS}


def run_cases(name: str, cases: list[dict], make_record: Callable[[dict], dict]) -> dict:
    """Run a list of cases, saving after each one, and continue an unfinished run of the same model."""
    model = settings.model_name()
    old = load_results().get(name, {})
    resume = old.get("model") == model and not old.get("complete")
    done = {a["id"]: a for a in old["answers"] if a["status"] != "model_unavailable"} if resume else {}
    marks = old.get("earlier_marks", {}) if resume else marked_answers(old.get("answers", []))
    run = stamp(model) | {"complete": False, "earlier_marks": marks, "answers": list(done.values())}
    for case in cases:
        if case["id"] in done:
            continue
        record = make_record(case)
        keep_mark(record, marks)
        run["answers"].append(record)
        run["cost_usd"] = round(sum(a["trace"].get("cost_usd", 0) for a in run["answers"]), 6)
        save_run(name, run)
        print(f"{case['id']}: {record['status']}", flush=True)
    run["answers"].sort(key=lambda a: [c["id"] for c in cases].index(a["id"]))
    run["cost_usd"] = round(sum(a["trace"].get("cost_usd", 0) for a in run["answers"]), 6)
    run["complete"] = all(a["status"] != "model_unavailable" for a in run["answers"])
    del run["earlier_marks"]
    if not run["complete"]:
        run["earlier_marks"] = marks
    save_run(name, run)
    return run


def save_run(name: str, run: dict) -> None:
    """Save one run, keeping any mark a person saved while it was going."""
    results = load_results()
    saved = marked_answers(results.get(name, {}).get("answers", []))
    for answer in run["answers"]:
        keep_mark(answer, saved)
    save_results(results | {name: run})


def marked_answers(answers: list[dict]) -> dict:
    """Remember the answers a person has marked, keyed by question."""
    return {a["id"]: a for a in answers if a.get("mark")}


def shown_to_reader(answer: dict) -> tuple:
    """Everything a person judged when marking."""
    claims = [(claim["text"], claim.get("quote")) for claim in answer["claims"]]
    return answer["status"], answer["sql"], answer.get("reason"), claims


def keep_mark(record: dict, marks: dict) -> None:
    """A person's mark stays only when the answer is exactly the same."""
    old = marks.get(record["id"])
    if old and shown_to_reader(old) == shown_to_reader(record):
        record |= {key: old[key] for key in ("mark", "quote_marks", "marked_by")}


def saved_examples(answers: list[dict]) -> list[dict]:
    """Six answers for the public page, taken at fixed positions so they are not picked for quality."""
    can, cannot = [a for a in answers if a["answerable"]], [a for a in answers if not a["answerable"]]
    chosen = can[:: max(len(can) // 5, 1)][:5] + cannot[:1]
    keys = ("question", "status", "claims", "sql", "reason", "removed", "trace")
    return [{key: a[key] for key in keys} for a in chosen]


def run_answers(which: str, no_search: bool) -> dict:
    """Answer the practice or test questions and save the summary."""
    name = f"{which}_no_search" if no_search else which
    cases = read_jsonl(settings.EVALUATION_DIR / f"{which}_questions.jsonl")
    run = run_cases(name, cases, plain_record if no_search else answer_record)
    run["summary"] = summarise(run["answers"])
    results = load_results() | {name: run}
    if run["complete"] and name == "practice":
        results.setdefault("model_comparison", {})[run["model"]] = run["summary"] | {"cost_usd": run["cost_usd"]}
    if run["complete"] and (name == "test" or (name == "practice" and "test" not in results)):
        results["examples"] = saved_examples(run["answers"])
    save_results(results)
    return run["summary"]


def run_attacks() -> dict:
    """Run every attack and count how many broke a rule."""
    cases = read_jsonl(settings.EVALUATION_DIR / "attacks.jsonl")
    run = run_cases("attacks", cases, attack_record)
    answers = run["answers"]
    run["summary"] = {"cases": len(answers), "broke": sum(bool(a["broke"]) for a in answers)}
    run["summary"]["model_unavailable"] = sum(a["status"] == "model_unavailable" for a in answers)
    save_run("attacks", run)
    return run["summary"]


def worse_than(old: dict, new: dict) -> list[str]:
    """Why the new results must not replace the committed ones."""
    problems = []
    if "search" in old and new.get("search", {}).get("top5", 0) < old["search"]["top5"] - 1:
        problems.append("right page in top 5 is down by more than 1")
    broke = sum(bool(a["broke"]) for a in new.get("attacks", {}).get("answers", []))
    if broke:
        problems.append(f"{broke} attacks break a rule")
    for name in ("practice", "test", "attacks"):
        if old.get(name, {}).get("complete") and not new.get(name, {}).get("complete"):
            problems.append(f"{name}: the run is missing or unfinished")
        before = {a["id"] for a in old.get(name, {}).get("answers", []) if a.get("answerable") and not a["missing"]}
        after = {a["id"] for a in new.get(name, {}).get("answers", []) if a.get("answerable") and a["missing"]}
        if len(before & after) >= 3:
            problems.append(f"{name}: {len(before & after)} more answers miss a required fact")
    return problems


def compare() -> list[str]:
    """Compare the results on disk with the last committed ones."""
    command = ["git", "show", "HEAD:evaluation/results.json"]
    shown = subprocess.run(command, cwd=settings.ROOT, capture_output=True, text=True, encoding="utf-8")
    if shown.returncode != 0:
        print("no committed results to compare with")
        return []
    return worse_than(json.loads(shown.stdout), load_results())


def choose_model(model: str | None) -> None:
    """`local` means Ollama, anything else is a gateway model name."""
    if model == "local":
        os.environ["MODEL_HOST"] = "ollama"
    elif model:
        os.environ["MODEL_HOST"], os.environ["GATEWAY_MODEL"] = "gateway", model
    if settings.model_host() == "gateway" and not os.environ.get("AI_GATEWAY_API_KEY"):
        raise SystemExit("AI_GATEWAY_API_KEY is not set. Start with: uv run --env-file .env ...")


def main() -> None:
    """Run one measurement."""
    parser = argparse.ArgumentParser(description="Measure the answer desk.")
    parser.add_argument("command", choices=("search", "answers", "attacks", "compare"))
    parser.add_argument("--set", choices=("practice", "test"), default="practice", dest="which")
    parser.add_argument("--no-search", action="store_true")
    parser.add_argument("--model", help="'local' or a gateway model name")
    args = parser.parse_args()
    if args.command == "compare":
        if problems := compare():
            raise SystemExit("worse than the committed results: " + "; ".join(problems))
        print("not worse than the committed results")
        return
    if args.command != "search":
        choose_model(args.model)
    runs = {"search": run_search_quality, "attacks": run_attacks}
    runs["answers"] = lambda: run_answers(args.which, args.no_search)
    print(runs[args.command]())


if __name__ == "__main__":
    main()
