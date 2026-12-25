"""GitHub GraphQL API v4 client with deterministic local mock fallback (stdlib only)."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

GRAPHQL_ENDPOINT = "https://api.github.com/graphql"

LANG_SHORT = {
    "Jupyter Notebook": "Jupyter",
    "TypeScript": "TS",
    "JavaScript": "JS",
    "Objective-C": "Obj-C",
    "Shell": "Shell",
    "Dockerfile": "Docker",
    "Makefile": "Make",
    "Batchfile": "Batch",
}

GRAPHQL_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      restrictedContributionsCount
    }
    pinnedItems(first: 6, types: REPOSITORY) {
      nodes {
        ... on Repository {
          name
          url
          description
          stargazerCount
          pushedAt
          isFork
          isPrivate
          primaryLanguage {
            name
          }
        }
      }
    }
    repositories(
      first: 100
      privacy: PUBLIC
      ownerAffiliations: OWNER
      isFork: false
      orderBy: { field: PUSHED_AT, direction: DESC }
    ) {
      totalCount
      nodes {
        name
        url
        description
        stargazerCount
        pushedAt
        primaryLanguage {
          name
        }
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node {
              name
            }
          }
        }
      }
    }
  }
}
""".strip()


@dataclass(frozen=True)
class RepoInfo:
    name: str
    url: str
    language: str
    stars: int
    pushed_at: str  # formatted e.g. "Dec 20"
    description: str


@dataclass(frozen=True)
class ProfileStats:
    username: str
    commits_year: int
    public_repos: int
    total_stars: int
    top_languages: list[tuple[str, float]]  # (name, percentage 0-100)
    last_push: str  # formatted e.g. "Dec 20"
    repos: list[RepoInfo]
    is_mock: bool = False


def short_lang(name: str | None) -> str:
    if not name:
        return "Text"
    return LANG_SHORT.get(name, name)


def format_short_date(iso_ts: str | None) -> str:
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return f"{dt.strftime('%b')} {dt.day:02d}"
    except ValueError:
        return "—"


def truncate_text(text: str | None, max_len: int = 34) -> str:
    if not text:
        return ""
    cleaned = " ".join(text.strip().split())
    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 3:
        return cleaned[:max_len]
    return cleaned[: max_len - 3].rstrip(" ,.;:-") + "..."


def _apply_override(
    name: str, raw_desc: str | None, overrides: dict[str, dict[str, Any]], max_desc_len: int
) -> str:
    override = overrides.get(name, {})
    desc = override.get("description") or raw_desc or ""
    return truncate_text(desc, max_len=max_desc_len)


def get_mock_stats(
    username: str,
    overrides: dict[str, dict[str, Any]] | None = None,
    max_repos: int = 6,
    max_desc_len: int = 34,
) -> ProfileStats:
    """Deterministic sample data modeled after @bearcut's public repositories."""
    overrides = overrides or {}
    sample_repos = [
        (
            "GLaDOS",
            f"https://github.com/{username}/GLaDOS",
            "Python",
            3,
            "2026-12-20T20:24:15Z",
            "Sub-10ms multilingual LLM firewall & router",
        ),
        (
            "iml-project",
            f"https://github.com/{username}/iml-project",
            "Jupyter Notebook",
            1,
            "2026-11-10T17:06:07Z",
            "12-class wearable sensor activity classifier",
        ),
        (
            "omen-ry",
            f"https://github.com/{username}/omen-ry",
            "Rust",
            0,
            "2026-10-18T19:46:30Z",
            "Event-driven RGB daemon for HP OMEN",
        ),
        (
            "A-mazing",
            f"https://github.com/{username}/A-mazing",
            "C",
            3,
            "2026-04-20T12:40:57Z",
            "Real-time C/Raylib maze & pathfinding viz",
        ),
        (
            "Issue-Resolution-System",
            f"https://github.com/{username}/Issue-Resolution-System",
            "Python",
            1,
            "2024-10-21T13:36:03Z",
            "Class 12 Python + MySQL project",
        ),
    ]

    repos = [
        RepoInfo(
            name=name,
            url=url,
            language=short_lang(lang),
            stars=stars,
            pushed_at=format_short_date(pushed),
            description=_apply_override(name, desc, overrides, max_desc_len),
        )
        for name, url, lang, stars, pushed, desc in sample_repos[:max_repos]
    ]

    return ProfileStats(
        username=username,
        commits_year=184,
        public_repos=6,
        total_stars=8,
        top_languages=[
            ("Jupyter", 57.1),
            ("Python", 40.3),
            ("Rust", 1.5),
            ("C", 1.2),
        ],
        last_push="Dec 20",
        repos=repos,
        is_mock=True,
    )


def fetch_github_stats(
    username: str,
    overrides: dict[str, dict[str, Any]] | None = None,
    max_repos: int = 6,
    max_desc_len: int = 34,
    mock: bool = False,
) -> ProfileStats:
    """Fetch live GitHub stats via GraphQL API v4, falling back to mock data when offline."""
    overrides = overrides or {}
    token = os.environ.get("GITHUB_TOKEN", "").strip()

    if mock or not token:
        if not mock and not token:
            print(
                "[github_api] GITHUB_TOKEN not set; using deterministic mock data.",
                file=sys.stderr,
            )
        return get_mock_stats(
            username=username,
            overrides=overrides,
            max_repos=max_repos,
            max_desc_len=max_desc_len,
        )

    now = datetime.now(timezone.utc)
    start_of_year = datetime(now.year, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    payload = json.dumps(
        {
            "query": GRAPHQL_QUERY,
            "variables": {
                "login": username,
                "from": start_of_year.isoformat().replace("+00:00", "Z"),
                "to": now.isoformat().replace("+00:00", "Z"),
            },
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        GRAPHQL_ENDPOINT,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{username}-profile-terminal/1.0",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"GitHub GraphQL HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub GraphQL network error: {exc.reason}") from exc

    if "errors" in data:
        raise RuntimeError(f"GitHub GraphQL errors: {data['errors']}")

    user = (data.get("data") or {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub user {username!r} not found in GraphQL response.")

    contrib = user.get("contributionsCollection") or {}
    commits_year = int(contrib.get("totalCommitContributions") or 0)

    repo_conn = user.get("repositories") or {}
    all_nodes: list[dict[str, Any]] = repo_conn.get("nodes") or []
    public_repos = int(repo_conn.get("totalCount") or len(all_nodes))

    total_stars = 0
    lang_bytes: dict[str, int] = {}
    most_recent_iso: str | None = None

    for node in all_nodes:
        total_stars += int(node.get("stargazerCount") or 0)
        pushed = node.get("pushedAt")
        if pushed and (most_recent_iso is None or pushed > most_recent_iso):
            most_recent_iso = pushed
        for edge in (node.get("languages") or {}).get("edges") or []:
            lang_name = (edge.get("node") or {}).get("name")
            size = int(edge.get("size") or 0)
            if lang_name and size > 0:
                key = short_lang(lang_name)
                lang_bytes[key] = lang_bytes.get(key, 0) + size

    total_lang_bytes = sum(lang_bytes.values()) or 1
    sorted_langs = sorted(lang_bytes.items(), key=lambda kv: kv[1], reverse=True)[:4]
    top_languages = [(name, (size / total_lang_bytes) * 100.0) for name, size in sorted_langs]

    # Collect pinned repos first, then backfill with most recently pushed non-fork repos
    # excluding the profile repository (username/username).
    profile_repo_lower = username.lower()
    seen: set[str] = set()
    chosen: list[dict[str, Any]] = []

    pinned_nodes = (user.get("pinnedItems") or {}).get("nodes") or []
    for node in pinned_nodes:
        if not node or node.get("isPrivate") or node.get("isFork"):
            continue
        name = node.get("name") or ""
        if not name or name.lower() == profile_repo_lower or name.lower() in seen:
            continue
        seen.add(name.lower())
        chosen.append(node)
        if len(chosen) >= max_repos:
            break

    if len(chosen) < max_repos:
        for node in all_nodes:
            name = node.get("name") or ""
            if not name or name.lower() == profile_repo_lower or name.lower() in seen:
                continue
            seen.add(name.lower())
            chosen.append(node)
            if len(chosen) >= max_repos:
                break

    repos = [
        RepoInfo(
            name=node["name"],
            url=node["url"],
            language=short_lang((node.get("primaryLanguage") or {}).get("name")),
            stars=int(node.get("stargazerCount") or 0),
            pushed_at=format_short_date(node.get("pushedAt")),
            description=_apply_override(
                node["name"], node.get("description"), overrides, max_desc_len
            ),
        )
        for node in chosen
    ]

    return ProfileStats(
        username=username,
        commits_year=commits_year,
        public_repos=public_repos,
        total_stars=total_stars,
        top_languages=top_languages,
        last_push=format_short_date(most_recent_iso),
        repos=repos,
        is_mock=False,
    )
