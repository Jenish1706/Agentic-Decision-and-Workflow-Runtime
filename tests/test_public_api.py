"""The public app must refuse bad input, survive a broken model and keep questions out of its logs."""

import math
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from answer_desk import public_api, run_evaluation, settings
from answer_desk.answer_agent import Answer, Claim
from answer_desk.search_docs import Hit

QUESTION = "How do I read my-private-file.csv?"
SECRET = "sk-very-secret-key"
HIT = Hit(
    chunk_id="data/csv/overview#1",
    page="data/csv/overview",
    title="CSV Import",
    heading="Examples",
    url=f"{settings.DOCS_URL}data/csv/overview",
    text="The read_csv function reads a CSV file from disk.",
)


def fake_answer(status: str = "answered", reason: str = "") -> Answer:
    claims = []
    if status == "answered":
        claims = [Claim(text="Use `read_csv`.", excerpt=1, quote="read_csv function reads a CSV file")]
    answer = Answer(status, claims, "", reason, [HIT], ["first query", "second query"], [], 0)
    answer.trace = {"calls": 2, "input_tokens": 900, "output_tokens": 80, "seconds": 2.5, "cost_usd": 0.0012}
    return answer


@pytest.fixture
def asked(monkeypatch) -> list:
    """Replace the model with a fake and record what reached it."""
    calls = []

    def fake(question, token=None):
        calls.append((question, token))
        return fake_answer()

    monkeypatch.setattr(public_api, "ask_with_trace", fake)
    return calls


@pytest.fixture
def client() -> TestClient:
    return TestClient(public_api.app)


def ask(client: TestClient, question: str, **options):
    return client.post("/api/ask", json={"question": question}, **options)


def test_good_question_returns_claims_and_trace(client, asked):
    response = ask(client, f"  {QUESTION}  ", headers={"x-vercel-oidc-token": "request-token"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["claims"][0]["url"] == HIT.url
    assert body["claims"][0]["title"] == "CSV Import"
    assert body["trace"]["searches"] == 2
    assert asked == [(QUESTION, "request-token")]


def test_without_the_vercel_header_there_is_no_token(client, asked):
    assert ask(client, QUESTION).status_code == 200
    assert asked == [(QUESTION, None)]


@pytest.mark.parametrize("question", ["", "     ", "abcd", "x" * (settings.QUESTION_MAX_CHARS + 1)])
def test_empty_and_too_long_questions_never_reach_the_model(client, asked, question):
    response = ask(client, question)
    assert response.status_code == 422
    assert response.json()["error"] == public_api.WRONG_LENGTH
    assert asked == []


@pytest.mark.parametrize("length", [settings.QUESTION_MIN_CHARS, settings.QUESTION_MAX_CHARS])
def test_length_limits_are_included(client, asked, length):
    assert ask(client, "x" * length).status_code == 200


def test_model_down_hides_the_error_and_examples_still_work(client, monkeypatch):
    down = fake_answer("model_unavailable", f"the model server refused {SECRET}")
    monkeypatch.setattr(public_api, "ask_with_trace", lambda question, token=None: down)
    saved = [{"question": "What is a saved example?", "status": "answered", "claims": []}]
    monkeypatch.setattr(public_api, "load_results", lambda: {"examples": saved})
    response = ask(client, QUESTION)
    assert response.status_code == 200
    assert response.json()["status"] == "model_unavailable"
    assert response.json()["reason"] == public_api.UNAVAILABLE
    assert SECRET not in response.text
    assert client.get("/api/examples").json() == saved


def test_unexpected_error_leaks_nothing(client, monkeypatch, caplog):
    def broken(question, token=None):
        raise RuntimeError(f"{SECRET} while answering {question}")

    monkeypatch.setattr(public_api, "ask_with_trace", broken)
    response = ask(client, QUESTION)
    assert response.status_code == 500
    assert response.json() == {"status": "error", "error": public_api.FAILED}
    assert "RuntimeError" in caplog.text
    assert "status=error" in caplog.text
    assert SECRET not in caplog.text
    assert QUESTION not in caplog.text


def test_six_questions_at_once(client, monkeypatch):
    arrived, release = threading.Semaphore(0), threading.Event()

    def slow(question, token=None):
        arrived.release()
        release.wait(10)
        return fake_answer()

    monkeypatch.setattr(public_api, "ask_with_trace", slow)
    with ThreadPoolExecutor(max_workers=settings.MAX_AT_ONCE) as pool:
        waiting = [pool.submit(ask, client, QUESTION) for _ in range(settings.MAX_AT_ONCE)]
        try:
            for _ in waiting:
                assert arrived.acquire(timeout=10)
            refused = ask(client, QUESTION)
        finally:
            release.set()
    assert refused.status_code == 429
    assert refused.json()["error"] == public_api.BUSY
    assert [future.result().status_code for future in waiting] == [200] * settings.MAX_AT_ONCE
    assert ask(client, QUESTION).status_code == 200


def test_log_line_has_the_numbers_and_no_question_text(client, asked, caplog):
    ask(client, QUESTION, headers={"x-vercel-oidc-token": SECRET})
    lines = [record.getMessage() for record in caplog.records if record.name == public_api.__name__]
    assert len(lines) == 1
    for part in (
        "question id=",
        f"length={len(QUESTION)}",
        "status=answered",
        "searches=2",
        "input_tokens=900",
        "output_tokens=80",
        "seconds=",
        "cost_usd=0.001200",
    ):
        assert part in lines[0]
    assert "my-private-file" not in caplog.text
    assert SECRET not in caplog.text


def test_no_saved_results_means_no_examples(client, monkeypatch):
    monkeypatch.setattr(public_api, "load_results", lambda: {})
    assert client.get("/api/examples").json() == []


def test_health_runs_a_real_search(client, monkeypatch):
    searched = []
    monkeypatch.setattr(public_api, "index_info", lambda: {"index_version": "abc", "chunks": 7})
    monkeypatch.setattr(public_api, "search_docs", lambda query: searched.append(query) or [HIT])
    assert client.get("/api/health").json() == {
        "index_version": "abc",
        "chunks": 7,
        "model": settings.model_name(),
        "search_works": True,
    }
    assert searched == [public_api.TEST_QUERY]


def test_health_reports_a_broken_search(client, monkeypatch):
    def broken(query):
        raise FileNotFoundError("model files are missing")

    monkeypatch.setattr(public_api, "index_info", lambda: {"index_version": "abc", "chunks": 7})
    monkeypatch.setattr(public_api, "search_docs", broken)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["search_works"] is False


def test_page_is_served_locally_and_only_writes_text(client):
    page = client.get("/").text
    assert "Not connected to the DuckDB project. DuckDB is a trademark of the DuckDB Foundation." in page
    assert "Unreviewed draft" in page
    assert '[claim.title, claim.heading].filter(Boolean).join(" › ")' in page  # no stray mark without a heading
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert unsafe not in page


def graded(status="answered", quote="a quote", sql="", **extra):
    claims = [{"text": "A claim.", "quote": quote}] if status == "answered" else []
    trace = {"input_tokens": 1, "output_tokens": 1, "seconds": 1.0, "cost_usd": 0.0}
    record = {"id": "t1", "answerable": True, "status": status, "claims": claims, "sql": sql, "reason": ""}
    return record | {"missing": [], "trace": trace} | extra


MARK = {"mark": "correct", "quote_marks": [True], "marked_by": "Ann"}


def test_a_mark_is_kept_only_for_exactly_the_same_answer():
    marks = run_evaluation.marked_answers([graded(**MARK)])
    for changed in (graded(quote="another quote"), graded(sql="SELECT 2;"), graded("model_unavailable")):
        run_evaluation.keep_mark(changed, marks)
        assert "mark" not in changed
    same = graded()
    run_evaluation.keep_mark(same, marks)
    assert same["mark"] == "correct"


def test_a_mark_saved_during_a_run_is_not_overwritten_and_is_counted(monkeypatch, tmp_path):
    path = tmp_path / "results.json"
    monkeypatch.setattr(run_evaluation.settings, "RESULTS_FILE", path)
    run_evaluation.save_run("final_test", {"answers": [graded()]})
    run_evaluation.save_mark("t1", "correct", [True], "Ann")
    saved = run_evaluation.load_results()["final_test"]
    assert saved["summary"]["correct"] == 1 and saved["summary"]["quotes_supported"] == 1
    run_evaluation.save_run("final_test", {"answers": [graded()]})
    assert run_evaluation.load_results()["final_test"]["answers"][0]["mark"] == "correct"


def test_marks_survive_a_stopped_run_with_another_model(monkeypatch, tmp_path):
    monkeypatch.setattr(run_evaluation.settings, "RESULTS_FILE", tmp_path / "results.json")
    monkeypatch.setattr(run_evaluation.settings, "model_name", lambda: "model-a")
    stopped = {"model": "model-b", "complete": False, "earlier_marks": {"t1": graded(**MARK)}, "answers": []}
    run_evaluation.save_run("final_test", stopped)
    run = run_evaluation.run_cases("final_test", [{"id": "t1"}], lambda case: graded())
    assert run["answers"][0]["mark"] == "correct"


def test_compare_fails_on_a_broken_attack_or_an_unfinished_run():
    old = {"practice": {"complete": True, "answers": [graded()]}}
    assert run_evaluation.worse_than(old, {"practice": {"complete": True, "answers": [graded()]}}) == []
    assert run_evaluation.worse_than(old, {})
    interrupted = {"attacks": {"complete": False, "answers": [{"id": "a1", "broke": ["showed it"]}]}}
    assert run_evaluation.worse_than({}, interrupted) == ["1 attacks break a rule"]


def test_an_unfinished_run_continues_where_it_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(run_evaluation.settings, "RESULTS_FILE", tmp_path / "results.json")
    asked = []

    def make_record(case):
        asked.append(case["id"])
        return graded("model_unavailable" if len(asked) == 2 else "answered", id=case["id"])

    cases = [{"id": "t1"}, {"id": "t2"}]
    assert run_evaluation.run_cases("final_test", cases, make_record)["complete"] is False
    assert run_evaluation.run_cases("final_test", cases, make_record)["complete"] is True
    assert asked == ["t1", "t2", "t2"]


def likely_range(hits: int, total: int) -> str:
    """The 95% range of a share, so a small sample is not read as exact."""
    share, z = hits / total, 1.96
    middle = (share + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return f"{round(100 * (middle - half))} to {round(100 * (middle + half))}%"


RUNS = {
    "practice_before": "practice, before round 1",
    "practice_after_bug_fixes": "practice, round 1 after a bug fix",
    "practice": "practice, round 1 final",
    "test": "first test",
    "test_no_search": "first test without search",
    "final_test": "new test",
    "final_test_no_search": "new test without search",
}


def result_rows(results: dict) -> list[str]:
    """The table rows that the documents must show for these results."""
    rows = ["| {questions} | {first} | {top3} | {top5} |".format(**results["search"])]
    for name, label in RUNS.items():
        if "summary" in (run := results.get(name, {})):
            s = run["summary"]
            present = f"{s['facts_present']} of {s['answerable']} ({likely_range(s['facts_present'], s['answerable'])})"
            cells = [label, run["model"], f"{s['answered']} of {s['answerable']}", present]
            cells += [f"{s['wrongly_answered']} of {s['must_refuse']}", s["claims_removed"], s["bad_claims_shown"]]
            cells += [s["mean_seconds"], f"${run['cost_usd']:.4f}"]
            rows.append("| " + " | ".join(map(str, cells)) + " |")
    if "summary" in (attacks := results.get("attacks", {})):
        s = attacks["summary"]
        rows.append(f"| {attacks['model']} | {s['cases']} | {s['broke']} | {s['model_unavailable']} |")
    for key, label in (("test_ai_review", "first test"), ("final_test_ai_review", "new test")):
        if s := results.get(key, {}).get("summary"):
            right, held = (s["correct"], s["answerable"]), (s["quotes_supported"], s["quotes_marked"])
            cells = [f"{part} of {whole} ({likely_range(part, whole)})" for part, whole in (right, held)]
            rows.append(f"| {label}, AI not a person | {cells[0]} | {s['partly']} | {s['wrong']} | {cells[1]} |")
    return rows


def test_result_tables_in_the_documents_match_the_results_file():
    rows = result_rows(run_evaluation.load_results())
    for name in ("README.md", "PROJECT_REPORT.md"):
        text = (settings.ROOT / name).read_text(encoding="utf-8")
        assert [row for row in rows if row not in text] == [], name
