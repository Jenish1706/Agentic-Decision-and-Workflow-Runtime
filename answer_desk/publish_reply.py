"""Sends one approved reply to the demo repository. Only this file reads the GitHub token."""

import os
import re
import sqlite3

import httpx

from answer_desk import review_store, settings

HEADER = "Drafted by an AI tool, approved by a person."
REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


class PublishError(Exception):
    """Nothing was sent or changed, and the message says why."""


def marker(draft_id: str) -> str:
    """A hidden line that lets "Check GitHub" find this exact reply."""
    return f"<!-- draft:{draft_id} -->"


def post_body(draft_id: str, text: str) -> str:
    """Exactly what is posted for an approved text."""
    return f"{HEADER}\n\n{text}\n\n{marker(draft_id)}"


def fenced(content: str, language: str) -> str:
    """Use a fence longer than any backtick run inside, so GitHub makes no links or mentions from the content."""
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{content}\n{fence}"


def one_line(words: str) -> str:
    """Keep the model's own words on one line without fences, so they cannot open or close a code block."""
    return re.sub(r"`{3,}|~{3,}", "`", " ".join(words.split()))


def compose_reply(answer: dict) -> str:
    """The first text of a draft, built from the checked answer. A person may edit it before approving."""
    if answer["status"] != "answered":
        return f"I can't answer this from the documentation. {one_line(answer['reason'])}".strip()
    parts = [
        f"{one_line(claim['text'])}\n\n{fenced(claim['quote'], 'text')}\nSource: {claim['url']}"
        for claim in answer["claims"]
    ]
    if answer.get("uncovered"):
        parts.append(f"Not covered by the statements above:\n\n{fenced(answer['uncovered'], 'text')}")
    if answer["sql"]:
        parts.append(f"**Example, not run**\n\n{fenced(answer['sql'], 'sql')}")
    return "\n\n".join(parts)


def check_repository(repository: str) -> None:
    """Allow only the demo repository, and never one owned by duckdb."""
    if repository.split("/")[0].casefold() == "duckdb":
        raise PublishError("replies are never posted to a repository owned by duckdb")
    if repository != settings.demo_repository() or not REPOSITORY.fullmatch(repository):
        raise PublishError("only the repository named in DEMO_REPOSITORY may be used")


def github_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """A client that carries the token. Tests pass a fake transport."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", token):  # an odd value must never reach an error message
        raise PublishError("GITHUB_TOKEN is missing or malformed; start the desk with uv run --env-file .env")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    return httpx.Client(
        base_url=settings.GITHUB_URL, headers=headers, timeout=settings.GITHUB_SECONDS, transport=transport
    )


def list_open_issues(transport: httpx.BaseTransport | None = None) -> list[dict]:
    """Open issues of the demo repository, without pull requests."""
    repository = settings.demo_repository()
    check_repository(repository)
    with github_client(transport) as github:
        response = github.get(f"/repos/{repository}/issues", params={"state": "open", "per_page": 100})
        response.raise_for_status()
    return [
        {"number": issue["number"], "title": issue["title"], "body": issue.get("body") or ""}
        for issue in response.json()
        if "pull_request" not in issue
    ]


def send_reply(db: sqlite3.Connection, draft_id: str, transport: httpx.BaseTransport | None = None) -> str:
    """Post one approved draft at most once and return its new state. It is never resent automatically."""
    draft = review_store.get_draft(db, draft_id)
    check_repository(draft["repository"])
    with github_client(transport) as github:
        if not review_store.start_sending(db, draft):
            raise PublishError("nothing was sent: the draft is not approved, or it is already sending or sent")
        path = f"/repos/{draft['repository']}/issues/{draft['issue']}/comments"
        try:
            response = github.post(path, json={"body": post_body(draft_id, draft["text"])})
        except httpx.HTTPError as error:
            review_store.finish_sending(db, draft, "unknown", error=f"no answer from GitHub: {type(error).__name__}")
            return "unknown"
    if response.is_success:
        review_store.finish_sending(db, draft, "sent", url=response.json().get("html_url", ""))
        return "sent"
    status = "approved" if response.is_client_error else "unknown"
    error = f"GitHub answered {response.status_code}: {response.text[:200]}"
    review_store.finish_sending(db, draft, status, error=error)
    return status


def find_comment(github: httpx.Client, draft: dict) -> str | None:
    """Return the address of the comment that holds this draft's marker, reading every page."""
    url, params = f"/repos/{draft['repository']}/issues/{draft['issue']}/comments", {"per_page": 100}
    while url:
        response = github.get(url, params=params)
        if response.status_code == 410:  # the issue was deleted, so the reply cannot be there
            return None
        response.raise_for_status()
        for comment in response.json():
            if marker(draft["id"]) in (comment.get("body") or ""):
                return comment["html_url"]
        url, params = response.links.get("next", {}).get("url"), None
        if url and not url.startswith(f"{settings.GITHUB_URL}/"):
            raise PublishError("GitHub pointed to another host, so the search stopped")
    return None


def check_github(db: sqlite3.Connection, draft_id: str, transport: httpx.BaseTransport | None = None) -> bool:
    """unknown -> sent if the reply is on GitHub. False leaves the draft unknown."""
    draft = review_store.get_draft(db, draft_id)
    if draft["status"] != "unknown":
        raise PublishError("only a reply with an unknown result needs this check")
    check_repository(draft["repository"])
    with github_client(transport) as github:
        url = find_comment(github, draft)
    if url is None:
        return False
    review_store.confirm_sent(db, draft, url)
    return True


def return_to_draft(
    db: sqlite3.Connection, draft_id: str, reviewer: str, transport: httpx.BaseTransport | None = None
) -> bool:
    """A person says the reply is missing. GitHub is read once more before the draft is reopened."""
    review_store.require_name(reviewer)
    if check_github(db, draft_id, transport):
        return False
    review_store.return_to_draft(db, review_store.get_draft(db, draft_id), reviewer)
    return True
