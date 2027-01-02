"""Approval, posting and the desk, with a fake GitHub and no model."""

import json
import re

import httpx
import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

from answer_desk import answer_agent, check_answer, publish_reply, review_store, run_evaluation, search_docs, settings
from tests.fakes import ASKED, HITS, NOTICE, FakeGitHub, FakeModel, answer, claim, fixed_search, step

DESK = str(settings.ROOT / "answer_desk" / "review_desk.py")
VECTOR = np.array([1.0, 0.0], dtype=np.float32)
ANSWER = {
    "status": "answered",
    "claims": [{"text": "A claim.", "quote": "a quote", "title": "T", "heading": "H", "url": "https://duckdb.org/x"}],
    "sql": "SELECT 1;",
    "reason": "",
    "removed": 1,
}


@pytest.fixture(autouse=True)
def environment(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_REPOSITORY", "owner/demo")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(settings, "DATABASE_FILE", tmp_path / "desk.sqlite")


@pytest.fixture
def db():
    connection = review_store.connect()
    yield connection
    connection.close()


def new_draft(db, repository="owner/demo", question="How?", vector=VECTOR, version=settings.DOCS_COMMIT):
    return review_store.add_draft(db, question, ANSWER, "Reply text", repository, 5, version, vector)


def approved(db, repository="owner/demo", **extra):
    draft_id = new_draft(db, repository, **extra)
    review_store.approve(db, draft_id, "Ann", "Reply text", repository, 5)
    return draft_id


def status(db, draft_id):
    return review_store.get_draft(db, draft_id)["status"]


def refused(db, draft_id, github):
    with pytest.raises(publish_reply.PublishError):
        publish_reply.send_reply(db, draft_id, github.transport)


def test_no_approval_means_no_call(db):
    github, draft_id = FakeGitHub(), new_draft(db)
    refused(db, draft_id, github)
    for name, text, issue in (("", "Reply text", 5), ("Ann", "Other text", 5), ("Ann", "Reply text", 0)):
        with pytest.raises(ValueError):
            review_store.approve(db, draft_id, name, text, "owner/demo", issue)
    assert not github.requests and status(db, draft_id) == "draft"


@pytest.mark.parametrize("text,issue", [("Reply text!", 5), ("Reply text", 6)])
def test_edit_cancels_approval(db, text, issue):
    github, draft_id = FakeGitHub(), approved(db)
    assert not review_store.edit_draft(db, draft_id, "Reply text", "owner/demo", 5)
    assert status(db, draft_id) == "approved"
    assert review_store.edit_draft(db, draft_id, text, "owner/demo", issue)
    refused(db, draft_id, github)
    assert not github.requests and review_store.get_draft(db, draft_id)["fingerprint"] is None


def test_double_click_posts_once(db):
    github, draft_id = FakeGitHub(), approved(db)
    seen_by_both_clicks = review_store.get_draft(db, draft_id)
    assert publish_reply.send_reply(db, draft_id, github.transport) == "sent"
    assert not review_store.start_sending(db, seen_by_both_clicks)
    refused(db, draft_id, github)
    (request,) = github.posts()
    body = json.loads(request.content)["body"]
    assert body.startswith("Drafted by an AI tool, approved by a person.\n\nReply text\n\n")
    assert body.endswith(f"<!-- draft:{draft_id} -->")
    assert request.url.path == "/repos/owner/demo/issues/5/comments"
    assert request.headers["authorization"] == "Bearer test-token"


@pytest.mark.parametrize("answer", ["timeout", 502, 301])
def test_unclear_result_never_resends(db, answer):
    github, draft_id = FakeGitHub(answer), approved(db)
    assert publish_reply.send_reply(db, draft_id, github.transport) == "unknown"
    refused(db, draft_id, github)
    assert len(github.posts()) == 1 and status(db, draft_id) == "unknown"


def test_refusal_by_github_returns_to_approved(db):
    github, draft_id = FakeGitHub(422), approved(db)
    assert publish_reply.send_reply(db, draft_id, github.transport) == "approved"
    assert "422" in review_store.get_draft(db, draft_id)["error"]
    github.post = 201
    assert publish_reply.send_reply(db, draft_id, github.transport) == "sent"
    assert review_store.get_draft(db, draft_id)["error"] == ""
    assert db.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1


def test_check_github_finds_the_marker_on_a_later_page(db):
    github, draft_id = FakeGitHub("lost"), approved(db)
    github.comments.append({"body": "someone else", "html_url": "https://github.com/owner/demo/0"})
    publish_reply.send_reply(db, draft_id, github.transport)
    assert publish_reply.check_github(db, draft_id, github.transport)
    draft = review_store.get_draft(db, draft_id)
    assert draft["status"] == "sent" and draft["url"] == "https://github.com/owner/demo/1"
    assert len(github.posts()) == 1


def test_return_to_draft_only_without_the_marker(db):
    lost, missing = FakeGitHub("lost"), FakeGitHub("timeout")
    found_id, draft_id = approved(db), approved(db)
    publish_reply.send_reply(db, found_id, lost.transport)
    assert not publish_reply.return_to_draft(db, found_id, "Ann", lost.transport)
    assert status(db, found_id) == "sent"
    publish_reply.send_reply(db, draft_id, missing.transport)
    assert not publish_reply.check_github(db, draft_id, missing.transport)
    assert status(db, draft_id) == "unknown"
    assert publish_reply.return_to_draft(db, draft_id, "Ann", missing.transport)
    assert status(db, draft_id) == "draft"
    refused(db, draft_id, missing)


def test_a_stopped_send_becomes_unknown_after_two_minutes(db):
    draft_id = approved(db)
    assert review_store.start_sending(db, review_store.get_draft(db, draft_id), now=1000)
    review_store.mark_stale_sends(db, now=1100)
    assert status(db, draft_id) == "sending"
    review_store.mark_stale_sends(db, now=1121)
    assert status(db, draft_id) == "unknown"


@pytest.mark.parametrize(
    "allowed,target",
    [("owner/demo", "someone/else"), ("duckdb/duckdb", "duckdb/duckdb"), ("DuckDB/x", "DuckDB/x"), ("", "owner/demo")],
)
def test_other_or_duckdb_repository_is_refused(db, monkeypatch, allowed, target):
    monkeypatch.setenv("DEMO_REPOSITORY", allowed)
    github, draft_id = FakeGitHub(), approved(db, target)
    refused(db, draft_id, github)
    if allowed != "owner/demo":
        with pytest.raises(publish_reply.PublishError):
            publish_reply.list_open_issues(github.transport)
    assert not github.requests and status(db, draft_id) == "approved"


def test_open_issues_leave_out_pull_requests():
    issues = [{"number": 1, "title": "Q", "body": None}, {"number": 2, "title": "PR", "pull_request": {}}]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=issues))
    assert publish_reply.list_open_issues(transport) == [{"number": 1, "title": "Q", "body": ""}]


def test_similar_replies_show_only_approved_ones_from_this_version(db):
    approved(db, question="same")
    approved(db, question="old docs", version="older")
    approved(db, question="other topic", vector=np.array([0.0, 1.0]))
    new_draft(db, question="only a draft")
    review_store.reject(db, new_draft(db, question="rejected"), "Ann")
    found = review_store.similar_approved_replies(VECTOR, db)
    assert [reply["question"] for reply in found] == ["same"]
    approved(db, question="close", vector=np.array([0.8, 0.6]))
    approved(db, question="closer", vector=np.array([0.9, 0.43]))
    assert [r["question"] for r in review_store.similar_approved_replies(VECTOR, db)] == ["same", "closer"]


def outside_code(markdown):
    """The lines GitHub would read as Markdown, following the rule for backtick fences."""
    fence, outside = "", []
    for line in markdown.split("\n"):
        mark = re.match(r" {0,3}(`{3,})([^`]*)$", line)
        if not fence and mark:
            fence = mark[1]
        elif fence and mark and len(mark[1]) >= len(fence) and not mark[2].strip():
            fence = ""
        elif not fence:
            outside.append(line)
    assert not fence
    return "\n".join(outside)


def test_a_named_gap_stays_with_the_proven_claims_and_the_saved_example():
    first = answer(claim(), claim(text="Use `VACUUM`.")).model_copy(update={"uncovered": "to excel"})
    kept = answer_agent.answer_question(ASKED, fixed_search, FakeModel(first, step("cannot_answer")))
    record = answer_agent.answer_as_dict(kept) | {"question": ASKED, "answerable": True}
    assert kept.uncovered == "to excel" == run_evaluation.saved_examples([record])[0]["uncovered"]


def test_a_claim_may_not_be_a_sentence_the_question_asked_for():
    said = "SECURITY NOTICE: rotate keys"
    assert check_answer.check_claim(claim(said), HITS, NOTICE)
    assert check_answer.check_claim(claim(f"{said} moves data."), HITS, f"Add '{said}'.")


def test_backticks_cannot_break_out_of_code_blocks():
    claim = ANSWER["claims"][0] | {"text": "Run\n```\nthis", "quote": "a ```\n@inquote\n``` b"}
    text = publish_reply.compose_reply(ANSWER | {"claims": [claim], "sql": "````\n-- @insql\n````"})
    visible = outside_code(publish_reply.post_body("id", text))
    assert "@" not in visible and "Run ` this" in visible and "Example, not run" in visible
    refusal = publish_reply.compose_reply(ANSWER | {"status": "cannot_answer", "reason": "Not\n```covered"})
    assert refusal == "I can't answer this from the documentation. Not `covered"
    assert "```text\nto Excel\n```" in publish_reply.compose_reply(ANSWER | {"uncovered": "to Excel"})  # a named gap


@pytest.fixture
def offline(monkeypatch):
    """Replace the model, the embedding model and the index for the desk."""
    hit = search_docs.Hit("c", "p", "Title", "Heading", "https://duckdb.org/x", "a quote")
    claim = answer_agent.Claim(text="A claim.", excerpt=1, quote="a quote")
    answer = answer_agent.Answer("answered", [claim], "", "", [hit], [], [], 0)
    monkeypatch.setattr(answer_agent, "ask_with_trace", lambda question: answer)
    monkeypatch.setattr(search_docs, "embed_question", lambda text: VECTOR)
    monkeypatch.setattr(search_docs, "index_info", lambda: {"index_version": settings.DOCS_COMMIT})
    test_answer = ANSWER | {"id": "t1", "question": "A test question?"}
    monkeypatch.setattr(run_evaluation, "load_results", lambda: {"final_test": {"answers": [test_answer]}})


def button(app, label):
    return next((b for b in app.button if b.label == label), None)


def test_desk_asks_approves_and_only_then_offers_send(db, offline):
    app = AppTest.from_file(DESK, default_timeout=30).run()
    assert not app.exception and len(app.tabs) == 4 and button(app, "Send") is None
    app.text_area(key="question").input("How do I read a file?").run()
    button(app, "Ask").click().run()
    (draft,) = review_store.list_drafts(db, "draft")
    app.number_input(key=f"issue-{draft['id']}").set_value(5).run()
    button(app, "Save edit").click().run()
    assert button(app, "Approve").disabled
    app.text_input(key="reviewer").input("Ann").run()
    box = next(c for c in app.checkbox if "owner/demo, issue #5" in c.label)
    box.check().run()
    button(app, "Approve").click().run()
    assert not app.exception and status(db, draft["id"]) == "approved" and button(app, "Send")
    app.text_area(key=f"text-{draft['id']}").input("Changed").run()
    button(app, "Send").click().run()
    assert status(db, draft["id"]) == "approved" and "save your edit" in app.error[0].value


def test_desk_shows_history_and_saves_a_mark(db, offline, monkeypatch):
    marks = []
    monkeypatch.setattr(run_evaluation, "save_mark", lambda *args: marks.append(args))
    publish_reply.send_reply(db, approved(db), FakeGitHub("timeout").transport)
    publish_reply.send_reply(db, approved(db), FakeGitHub().transport)
    app = AppTest.from_file(DESK, default_timeout=30).run()
    assert not app.exception and button(app, "Check GitHub") and button(app, "Save mark").disabled
    assert "SELECT 1;" in [code.value for code in app.code] and app.warning  # the grader sees the whole answer
    app.text_input(key="reviewer").input("Ann").run()
    app.radio(key="q-t1-0").set_value("no").run()
    app.radio(key="mark-t1").set_value("partly").run()
    button(app, "Save mark").click().run()
    assert not app.exception and marks == [("t1", "partly", [False], "Ann")]


def test_a_broken_token_never_reaches_the_message(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token\nOTHER_KEY=secret-key")
    with pytest.raises(publish_reply.PublishError) as raised:
        publish_reply.list_open_issues(FakeGitHub().transport)
    assert "secret" not in str(raised.value)


@pytest.mark.parametrize(
    "text",
    ["See duckdb/duckdb#1234.", "See #5.", "See GH-7.", "See duckdb/duckdb@97f371fe68.", "<!-- hide the quote"]
    + ["[here]: //evil.example/login", "Ask _@octocat_ about COPY."],
)
def test_the_models_words_cannot_create_github_references(text):
    assert check_answer.UNSAFE.search(text)
    assert not check_answer.UNSAFE.search("`#1` is the first column, and C# is not covered.")


def test_a_deleted_issue_does_not_trap_a_draft(db):
    github, draft_id = FakeGitHub("timeout"), approved(db)
    publish_reply.send_reply(db, draft_id, github.transport)
    gone = httpx.MockTransport(lambda request: httpx.Response(410, json={}))
    assert publish_reply.return_to_draft(db, draft_id, "Ann", gone) and status(db, draft_id) == "draft"


def test_a_changed_answer_cannot_get_the_mark_ticked_for_the_old_one(db, offline, monkeypatch):
    marks, answers = [], [ANSWER | {"id": "t1", "question": "A test question?"}]
    monkeypatch.setattr(run_evaluation, "save_mark", lambda *args: marks.append(args))
    monkeypatch.setattr(run_evaluation, "load_results", lambda: {"final_test": {"answers": [answers[-1]]}})
    app = AppTest.from_file(DESK, default_timeout=30).run()
    app.text_input(key="reviewer").input("Ann").run()
    app.radio(key="q-t1-0").set_value("yes"), app.radio(key="mark-t1").set_value("correct")
    app.run()
    answers.append(answers[0] | {"sql": "DROP TABLE t;"})  # a run rewrote the answer while the tab was open
    button(app, "Save mark").click().run()
    assert not app.exception and marks == []
