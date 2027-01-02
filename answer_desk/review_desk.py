"""The laptop-only desk where a person asks, reviews, approves, sends and grades."""

import sqlite3
from collections.abc import Callable

import httpx
import streamlit as st

from answer_desk import answer_agent, publish_reply, review_store, run_evaluation, search_docs, settings

REMOVED_NOTE = "Some statements were removed because their quotes did not match, so this answer may be incomplete."


def run_action(action: Callable[[], str]) -> None:
    """Run one button's work, keep its message and redraw the page with the new state."""
    try:
        st.session_state["notice"] = (True, action())
    except (ValueError, publish_reply.PublishError, httpx.HTTPError) as error:
        st.session_state["notice"] = (False, str(error))
    st.rerun()


def show_notice() -> None:
    """Show what the last button did."""
    notice = st.session_state.pop("notice", None)
    if notice:
        (st.success if notice[0] else st.error)(notice[1])


def show_claims(answer: dict) -> None:
    """Each claim beside its quote and link. Model output is shown as plain text."""
    if answer.get("removed"):
        st.warning(REMOVED_NOTE)
    if answer.get("uncovered"):
        st.text(f"Not covered by these statements: {answer['uncovered']}")
    if answer["status"] != "answered":
        st.text(f"The agent did not answer: {answer['reason']}")
    for claim in answer["claims"]:
        left, right = st.columns(2)
        left.text(claim["text"])
        right.code(claim["quote"], language=None, wrap_lines=True)
        right.text(f"{claim['title']} | {claim['heading']}")
        right.markdown(f"[Open the source page]({claim['url']})")
    if answer.get("sql"):
        st.text("Example, not run")
        st.code(answer["sql"], language="sql")


def show_similar(db: sqlite3.Connection, vector, exclude: str = "") -> None:
    """Earlier approved wording, shown to the person only."""
    replies = review_store.similar_approved_replies(vector, db, exclude=exclude)
    st.text("Earlier approved replies to similar questions:" if replies else "No earlier approved reply is similar.")
    for reply in replies:
        st.text(reply["question"])
        st.code(reply["text"], language="markdown", wrap_lines=True)


def load_issues() -> str:
    """Fetch the demo repository's open issues once, on request."""
    st.session_state["issues"] = {issue["number"]: issue for issue in publish_reply.list_open_issues()}
    return f"Loaded {len(st.session_state['issues'])} open issues."


def use_issue() -> None:
    """Copy the chosen issue into the question box. It is only ever treated as a question."""
    issue = st.session_state["issues"].get(st.session_state["issue-pick"])
    if issue:
        st.session_state["question"] = f"{issue['title']}\n\n{issue['body']}".strip()[: settings.QUESTION_MAX_CHARS]


def ask_question(db: sqlite3.Connection, question: str, issue: int) -> str:
    """Let the agent answer and save the result as a draft."""
    if len(question) < settings.QUESTION_MIN_CHARS:
        raise ValueError(f"write a question of at least {settings.QUESTION_MIN_CHARS} characters")
    answer = answer_agent.answer_as_dict(answer_agent.ask_with_trace(question))
    if answer["status"] == "model_unavailable":
        raise ValueError(f"the model is not available: {answer['reason']}")
    st.session_state["new-draft"] = review_store.add_draft(
        db,
        question,
        answer,
        publish_reply.compose_reply(answer),
        settings.demo_repository(),
        issue,
        search_docs.index_info()["index_version"],
        search_docs.embed_question(question),
    )
    return "The draft is ready in the Review tab."


def ask_tab(db: sqlite3.Connection) -> None:
    """Type a question or pick an open issue."""
    if st.button("Load open issues"):
        run_action(load_issues)
    issues = st.session_state.get("issues", {})
    number = st.selectbox(
        "Open issue",
        [0, *issues],
        format_func=lambda n: f"#{n} {issues[n]['title']}" if n else "A typed question",
        key="issue-pick",
        on_change=use_issue,
    )
    left, right = st.columns(2)
    question = left.text_area("Question", max_chars=settings.QUESTION_MAX_CHARS, key="question").strip()
    if left.button("Ask"):
        with st.spinner("The agent is reading the documentation."):
            run_action(lambda: ask_question(db, question, number))
    if len(question) >= settings.QUESTION_MIN_CHARS:
        with right:
            show_similar(db, search_docs.embed_question(question))


def save_edit(db: sqlite3.Connection, draft_id: str, text: str, repository: str, issue: int) -> str:
    """Store the edited reply."""
    if review_store.edit_draft(db, draft_id, text, repository, issue):
        return "Saved. The draft needs a new approval."
    return "Nothing changed."


def send(db: sqlite3.Connection, draft_id: str, changed: bool) -> str:
    """Send only when the screen shows the approved text."""
    if changed:
        raise ValueError("save your edit first; a changed reply needs a new approval")
    return f"The reply is now: {publish_reply.send_reply(db, draft_id)}."


def approve_buttons(db: sqlite3.Connection, draft: dict, shown: tuple[str, str, int], reviewer: str) -> None:
    """The box names the target, and any change to text or target clears the tick."""
    text, repository, issue = shown
    key = f"ok-{draft['id']}-{review_store.fingerprint(*shown)}"
    ticked = st.checkbox(f"I approve this exact text for {repository or '(no repository)'}, issue #{issue}", key=key)
    if st.button("Approve", key=f"approve-{draft['id']}", disabled=not (ticked and reviewer.strip())):
        run_action(lambda: review_store.approve(db, draft["id"], reviewer, text, repository, issue) or "Approved.")
    if st.button("Reject", key=f"reject-{draft['id']}", disabled=not reviewer.strip()):
        run_action(lambda: review_store.reject(db, draft["id"], reviewer) or "Rejected.")


def edit_and_decide(db: sqlite3.Connection, draft: dict, reviewer: str) -> None:
    """Edit, approve, reject and, for an approved draft only, send."""
    key = draft["id"]
    text = st.text_area("Reply text", value=draft["text"], height=300, key=f"text-{key}")
    repository = settings.demo_repository() or draft["repository"]
    issue = int(st.number_input("Issue number", min_value=0, value=draft["issue"], step=1, key=f"issue-{key}"))
    if st.button("Save edit", key=f"save-{key}"):
        run_action(lambda: save_edit(db, key, text, repository, issue))
    st.text("Exactly this will be posted:")
    st.code(publish_reply.post_body(key, text), language="markdown", wrap_lines=True)
    changed = (text, repository, issue) != (draft["text"], draft["repository"], draft["issue"])
    if draft["status"] == "draft":
        approve_buttons(db, draft, (text, repository, issue), reviewer)
        return
    if draft["error"]:
        st.text(f"Last try: {draft['error']}. Nothing was posted.")
    if st.button("Send", key=f"send-{key}", type="primary"):
        run_action(lambda: send(db, key, changed))


def review_tab(db: sqlite3.Connection, reviewer: str) -> None:
    """Check one waiting draft."""
    drafts = {draft["id"]: draft for draft in review_store.list_drafts(db, "draft", "approved")}
    if "new-draft" in st.session_state:
        st.session_state["review-draft"] = st.session_state.pop("new-draft")
    if st.session_state.get("review-draft") not in drafts:
        st.session_state.pop("review-draft", None)
    if not drafts:
        st.info("No draft is waiting.")
        return
    chosen = st.selectbox("Draft", list(drafts), format_func=lambda i: drafts[i]["question"][:100], key="review-draft")
    draft = drafts[chosen]
    st.subheader(f"Status: {draft['status']}")
    st.text(draft["question"])
    show_claims(draft["answer"])
    show_similar(db, draft["vector"], exclude=chosen)
    edit_and_decide(db, draft, reviewer)


def check_sent(db: sqlite3.Connection, draft_id: str) -> str:
    """Look for the marker on GitHub."""
    if publish_reply.check_github(db, draft_id):
        return "Found on GitHub and marked as sent."
    return "The marker is not on the issue. You can return this reply to draft."


def reopen(db: sqlite3.Connection, draft_id: str, reviewer: str) -> str:
    """Return a lost reply to draft after one more look."""
    if publish_reply.return_to_draft(db, draft_id, reviewer):
        return "Returned to draft. It needs a new approval."
    return "Found on GitHub after all, so it is marked as sent."


def sent_entry(db: sqlite3.Connection, draft: dict, reviewer: str) -> None:
    """One reply in the history."""
    key = draft["id"]
    st.subheader(f"{draft['status']}: {draft['repository']} issue #{draft['issue']}")
    st.text(draft["question"])
    st.code(publish_reply.post_body(key, draft["text"]), language="markdown", wrap_lines=True)
    if draft["url"]:
        st.markdown(f"[Open the reply on GitHub]({draft['url']})")
    if draft["status"] == "sending":
        st.text("Still sending. After 2 minutes it counts as unknown.")
    if draft["status"] != "unknown":
        return
    st.text(f"{draft['error'] or 'The program stopped while sending'}. It will not be sent again by itself.")
    if st.button("Check GitHub", key=f"check-{key}"):
        run_action(lambda: check_sent(db, key))
    sure = st.checkbox("I looked at the issue and the reply is not there.", key=f"missing-{key}")
    if st.button("Return to draft", key=f"reopen-{key}", disabled=not (sure and reviewer.strip())):
        run_action(lambda: reopen(db, key, reviewer))


def sent_tab(db: sqlite3.Connection, reviewer: str) -> None:
    """History and "Check GitHub"."""
    history = review_store.list_drafts(db, "sending", "sent", "unknown")
    if not history:
        st.info("Nothing has been sent yet.")
    for draft in history:
        sent_entry(db, draft, reviewer)


def grade_tab(reviewer: str) -> None:
    """A person marks test answers. Nothing is preselected, so no mark happens by accident."""
    answers = {a["id"]: a for a in run_evaluation.load_results().get(run_evaluation.EXAM, {}).get("answers", [])}
    if not answers:
        st.info("There are no test answers yet. Run the evaluation first.")
        return
    st.text(f"{sum('mark' in a for a in answers.values())} of {len(answers)} answers are marked by a person.")
    chosen = st.selectbox(
        "Test answer", list(answers), format_func=lambda i: f"{i}: {answers[i]['question'][:100]}", key="graded"
    )
    answer = answers[chosen]
    seen, now = st.session_state.get(f"seen-{chosen}"), run_evaluation.shown_to_reader(answer)
    if seen not in (None, now):  # ticks set for an earlier version of this answer must not count
        for key in [k for k in st.session_state if str(k).startswith((f"q-{chosen}-", f"mark-{chosen}"))]:
            del st.session_state[key]
    st.session_state[f"seen-{chosen}"] = now
    st.text(answer["question"])
    st.text(f"Marked {answer['mark']} by {answer.get('marked_by', '?')}." if "mark" in answer else "Not marked yet.")
    supported = []
    for number, claim in enumerate(answer["claims"]):
        show_claims({"status": "answered", "claims": [claim]})
        label = f"Does quote {number + 1} support its claim?"
        supported.append(st.radio(label, ("yes", "no"), index=None, horizontal=True, key=f"q-{chosen}-{number}"))
    show_claims(answer | {"claims": []})  # the example, the reason of a refusal and the note about removed statements
    mark = st.radio("The answer is", run_evaluation.MARKS, index=None, horizontal=True, key=f"mark-{chosen}")
    ready = bool(reviewer.strip() and mark and None not in supported)
    if st.button("Save mark", key=f"grade-{chosen}", disabled=not ready) and ready:
        quote_marks = [value == "yes" for value in supported]
        run_action(lambda: run_evaluation.save_mark(chosen, mark, quote_marks, reviewer) or "Mark saved.")


def main() -> None:
    """Draw the four tabs."""
    st.set_page_config(page_title="Docs Answer Desk review", layout="wide")
    st.title("Docs Answer Desk: review")
    db = review_store.connect()
    review_store.mark_stale_sends(db)
    show_notice()
    reviewer = st.sidebar.text_input("Your name", key="reviewer")
    ask, review, sent, grade = st.tabs(["Ask", "Review", "Sent", "Grade"])
    with ask:
        ask_tab(db)
    with review:
        review_tab(db, reviewer)
    with sent:
        sent_tab(db, reviewer)
    with grade:
        grade_tab(reviewer)


if __name__ == "__main__":
    main()
