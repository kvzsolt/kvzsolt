"""Generate a minimalist dark-slate GitHub telemetry SVG using pure stdlib."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
from typing import Any
import urllib.error
import urllib.request

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
GITHUB_API_URL = "https://api.github.com"

FALLBACK_COLORS: dict[str, str] = {
    "Python": "#3572A5",
    "Rust": "#dea584",
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "Java": "#b07219",
    "Go": "#00ADD8",
    "C": "#555555",
    "C++": "#f34b7d",
    "HTML": "#e34c26",
    "CSS": "#563d7c",
    "Shell": "#89e051",
    "Dockerfile": "#384d54",
}

VIEWER_QUERY = """
query {
  viewer {
    login
    repositories(
      first: 100
      ownerAffiliations: [OWNER, ORGANIZATION_MEMBER]
      isFork: false
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      nodes {
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      restrictedContributionsCount
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
            date
          }
        }
      }
    }
  }
}
"""

USER_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    repositories(
      first: 100
      ownerAffiliations: OWNER
      isFork: false
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      nodes {
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      restrictedContributionsCount
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            contributionCount
            date
          }
        }
      }
    }
  }
}
"""


@dataclass(slots=True)
class LanguageShare:
    """Aggregated byte share and color for a programming language."""

    name: str
    size: int
    percentage: float
    color: str


@dataclass(slots=True)
class ProfileStats:
    """Normalized GitHub statistics ready for SVG rendering."""

    username: str
    scope_label: str
    total_contributions: int
    commits: int
    pull_requests: int
    repo_count: int
    active_days: int
    weekly_counts: list[int] = field(default_factory=list)
    languages: list[LanguageShare] = field(default_factory=list)
    other_percentage: float = 0.0


class GitHubStatsCollector:
    """Collects GitHub profile statistics via GraphQL with REST fallback."""

    def __init__(self, username: str, token: str, use_viewer: bool) -> None:
        self.username = username
        self.token = token
        self.use_viewer = use_viewer

    def collect(self) -> ProfileStats:
        """Fetch stats via GraphQL first, falling back to REST if restricted."""
        if self.token:
            graphql_stats = self._try_graphql()
            if graphql_stats is not None:
                return graphql_stats
        return self._collect_rest_fallback()

    def _request_json(
        self,
        url: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{self.username}-profile-stats-generator",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _try_graphql(self) -> ProfileStats | None:
        queries: list[tuple[str, dict[str, Any], str]] = []
        if self.use_viewer:
            queries.append((VIEWER_QUERY, {}, "public + private"))
        queries.append((USER_QUERY, {"login": self.username}, "public"))

        for query, variables, scope_label in queries:
            try:
                response = self._request_json(
                    GITHUB_GRAPHQL_URL,
                    method="POST",
                    payload={"query": query, "variables": variables},
                )
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
                continue

            data = response.get("data") or {}
            account = data.get("viewer") or data.get("user")
            if not account:
                continue
            if account.get("login", "").lower() != self.username.lower():
                continue

            return self._parse_graphql_account(account, scope_label)
        return None

    def _parse_graphql_account(
        self,
        account: dict[str, Any],
        scope_label: str,
    ) -> ProfileStats:
        repos_block = account.get("repositories") or {}
        repo_count = int(repos_block.get("totalCount") or 0)

        lang_totals: dict[str, int] = {}
        lang_colors: dict[str, str] = {}
        for repo in repos_block.get("nodes") or []:
            if not repo:
                continue
            edges = (repo.get("languages") or {}).get("edges") or []
            for edge in edges:
                if not edge:
                    continue
                node = edge.get("node") or {}
                name = node.get("name")
                size = int(edge.get("size") or 0)
                if not name or size <= 0:
                    continue
                lang_totals[name] = lang_totals.get(name, 0) + size
                if node.get("color"):
                    lang_colors[name] = node["color"]

        contrib = account.get("contributionsCollection") or {}
        commits = int(contrib.get("totalCommitContributions") or 0) + int(
            contrib.get("restrictedContributionsCount") or 0
        )
        prs = int(contrib.get("totalPullRequestContributions") or 0)

        calendar = contrib.get("contributionCalendar") or {}
        total_contributions = int(calendar.get("totalContributions") or (commits + prs))

        weekly_counts: list[int] = []
        active_days = 0
        for week in calendar.get("weeks") or []:
            week_sum = 0
            for day in week.get("contributionDays") or []:
                count = int(day.get("contributionCount") or 0)
                week_sum += count
                if count > 0:
                    active_days += 1
            weekly_counts.append(week_sum)

        shares, other_pct = self._compute_language_shares(lang_totals, lang_colors)
        return ProfileStats(
            username=self.username,
            scope_label=scope_label,
            total_contributions=total_contributions,
            commits=commits,
            pull_requests=prs,
            repo_count=repo_count,
            active_days=active_days,
            weekly_counts=weekly_counts[-52:],
            languages=shares,
            other_percentage=other_pct,
        )

    def _collect_rest_fallback(self) -> ProfileStats:
        user_info = self._request_json(f"{GITHUB_API_URL}/users/{self.username}")
        repo_count = int(user_info.get("public_repos") or 0)

        repos = self._request_json(
            f"{GITHUB_API_URL}/users/{self.username}/repos?per_page=100&type=owner"
        )
        lang_totals: dict[str, int] = {}
        for repo in repos:
            if repo.get("fork"):
                continue
            lang_url = repo.get("languages_url")
            if not lang_url:
                continue
            try:
                repo_langs = self._request_json(lang_url)
            except (urllib.error.URLError, TimeoutError):
                continue
            for name, size in repo_langs.items():
                lang_totals[name] = lang_totals.get(name, 0) + int(size)

        prs = 0
        try:
            pr_search = self._request_json(
                f"{GITHUB_API_URL}/search/issues?q=author:{self.username}+type:pr"
            )
            prs = int(pr_search.get("total_count") or 0)
        except (urllib.error.URLError, TimeoutError):
            prs = 0

        total_contribs, active_days, weekly_counts = self._scrape_public_calendar()
        shares, other_pct = self._compute_language_shares(lang_totals, {})

        return ProfileStats(
            username=self.username,
            scope_label="public",
            total_contributions=total_contribs,
            commits=max(total_contribs - prs, 0),
            pull_requests=prs,
            repo_count=repo_count,
            active_days=active_days,
            weekly_counts=weekly_counts[-52:],
            languages=shares,
            other_percentage=other_pct,
        )

    def _scrape_public_calendar(self) -> tuple[int, int, list[int]]:
        url = f"https://github.com/users/{self.username}/contributions"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"{self.username}-profile-stats-generator"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                page = resp.read().decode("utf-8", errors="ignore")
        except (urllib.error.URLError, TimeoutError):
            return 0, 0, [0] * 52

        total_match = re.search(
            r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year",
            page,
            flags=re.IGNORECASE,
        )
        total_contribs = (
            int(total_match.group(1).replace(",", "")) if total_match else 0
        )

        day_levels: list[tuple[str, int]] = []
        for tag in re.findall(r"<td[^>]*ContributionCalendar-day[^>]*>", page):
            date_m = re.search(r'data-date="([^"]+)"', tag)
            level_m = re.search(r'data-level="(\d+)"', tag)
            if date_m and level_m:
                day_levels.append((date_m.group(1), int(level_m.group(1))))

        day_levels.sort(key=lambda item: item[0])
        active_days = sum(1 for _, lvl in day_levels if lvl > 0)

        weekly_counts: list[int] = []
        for idx in range(0, len(day_levels), 7):
            chunk = day_levels[idx : idx + 7]
            weekly_counts.append(sum(lvl for _, lvl in chunk))

        return total_contribs, active_days, weekly_counts or [0] * 52

    @staticmethod
    def _compute_language_shares(
        totals: dict[str, int],
        colors: dict[str, str],
    ) -> tuple[list[LanguageShare], float]:
        total_bytes = sum(totals.values())
        if total_bytes <= 0:
            return [], 0.0

        sorted_items = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
        top_items = sorted_items[:6]
        shares: list[LanguageShare] = []
        used_pct = 0.0

        for name, size in top_items:
            pct = round((size / total_bytes) * 100, 1)
            used_pct += pct
            color = colors.get(name) or FALLBACK_COLORS.get(name, "#a1a1aa")
            shares.append(
                LanguageShare(name=name, size=size, percentage=pct, color=color)
            )

        other_pct = max(round(100.0 - used_pct, 1), 0.0) if len(sorted_items) > 6 else 0.0
        return shares, other_pct


class StatsSVGRenderer:
    """Renders ProfileStats into a clean dark-slate SVG card."""

    WIDTH = 760
    HEIGHT = 216

    def render(self, stats: ProfileStats) -> str:
        updated_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        scope_safe = html.escape(stats.scope_label)
        user_safe = html.escape(stats.username)

        lang_bar_svg = self._render_language_bar(stats)
        lang_legend_svg = self._render_language_legend(stats)
        sparkline_svg = self._render_sparkline(stats.weekly_counts)

        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{self.WIDTH}" height="{self.HEIGHT}" viewBox="0 0 {self.WIDTH} {self.HEIGHT}" fill="none" role="img" aria-label="GitHub stats for {user_safe}">
  <style>
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
    .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}
    .title {{ font-size: 13px; font-weight: 600; fill: #f4f4f5; }}
    .meta {{ font-size: 11px; fill: #71717a; }}
    .section {{ font-size: 10px; font-weight: 600; letter-spacing: 1px; fill: #71717a; }}
    .stat-label {{ font-size: 11px; fill: #a1a1aa; }}
    .stat-val {{ font-size: 16px; font-weight: 700; fill: #f4f4f5; }}
    .stat-accent {{ font-size: 16px; font-weight: 700; fill: #3ecf8e; }}
    .lang-name {{ font-size: 11.5px; fill: #e4e4e7; }}
    .lang-pct {{ font-size: 11px; fill: #a1a1aa; }}
  </style>

  <defs>
    <clipPath id="bar-clip">
      <rect x="396" y="76" width="340" height="10" rx="5" />
    </clipPath>
  </defs>

  <rect x="1" y="1" width="{self.WIDTH - 2}" height="{self.HEIGHT - 2}" rx="10" fill="#18181b" stroke="#27272a" stroke-width="1.5" />

  <!-- Header -->
  <circle cx="28" cy="25" r="4" fill="#3ecf8e" />
  <text x="40" y="29" class="mono title">@{user_safe} // telemetry</text>
  <text x="736" y="29" text-anchor="end" class="mono meta">scope: {scope_safe} · {updated_str}</text>
  <line x1="24" y1="44" x2="736" y2="44" stroke="#27272a" stroke-width="1" />

  <!-- Left Column: Activity & Footprint -->
  <text x="24" y="64" class="mono section">ACTIVITY &amp; FOOTPRINT</text>

  <rect x="24" y="76" width="158" height="52" rx="6" fill="#27272a" fill-opacity="0.4" />
  <text x="36" y="95" class="sans stat-label">Contributions (1y)</text>
  <text x="36" y="117" class="mono stat-val">{stats.total_contributions:,}</text>

  <rect x="194" y="76" width="158" height="52" rx="6" fill="#27272a" fill-opacity="0.4" />
  <text x="206" y="95" class="sans stat-label">Repositories</text>
  <text x="206" y="117" class="mono stat-val">{stats.repo_count:,}</text>

  <rect x="24" y="138" width="158" height="52" rx="6" fill="#27272a" fill-opacity="0.4" />
  <text x="36" y="157" class="sans stat-label">Commits / PRs (1y)</text>
  <text x="36" y="179" class="mono stat-val">{stats.commits:,} / {stats.pull_requests:,}</text>

  <rect x="194" y="138" width="158" height="52" rx="6" fill="#27272a" fill-opacity="0.4" />
  <text x="206" y="157" class="sans stat-label">Active Days (1y)</text>
  <text x="206" y="179" class="mono stat-accent">{stats.active_days}d</text>

  <!-- Divider -->
  <line x1="374" y1="56" x2="374" y2="194" stroke="#27272a" stroke-width="1" />

  <!-- Right Column: Languages & 52w Sparkline -->
  <text x="396" y="64" class="mono section">TOP LANGUAGES</text>
  <rect x="396" y="76" width="340" height="10" rx="5" fill="#27272a" />
  <g clip-path="url(#bar-clip)">
{lang_bar_svg}
  </g>

{lang_legend_svg}

  <text x="396" y="170" class="mono meta">52w pulse</text>
{sparkline_svg}
</svg>
"""

    @staticmethod
    def _render_language_bar(stats: ProfileStats) -> str:
        bar_x = 396.0
        bar_width = 340.0
        cursor = bar_x
        segments: list[str] = []

        for idx, lang in enumerate(stats.languages):
            seg_w = (lang.percentage / 100.0) * bar_width
            if idx == len(stats.languages) - 1 and stats.other_percentage <= 0:
                seg_w = max((bar_x + bar_width) - cursor, 0.0)
            if seg_w <= 0:
                continue
            color = html.escape(lang.color)
            segments.append(
                f'    <rect x="{cursor:.2f}" y="76" width="{seg_w:.2f}" height="10" fill="{color}" />'
            )
            cursor += seg_w

        if stats.other_percentage > 0 and cursor < bar_x + bar_width:
            rem = (bar_x + bar_width) - cursor
            segments.append(
                f'    <rect x="{cursor:.2f}" y="76" width="{rem:.2f}" height="10" fill="#52525b" />'
            )
        return "\n".join(segments)

    @staticmethod
    def _render_language_legend(stats: ProfileStats) -> str:
        lines: list[str] = []
        col_x = [396, 574]
        col_end = [556, 736]
        row_y = [106, 126, 146]

        for idx, lang in enumerate(stats.languages[:6]):
            col = idx % 2
            row = idx // 2
            x = col_x[col]
            end_x = col_end[col]
            y = row_y[row]
            name = html.escape(lang.name)
            color = html.escape(lang.color)
            lines.append(
                f'  <circle cx="{x + 5}" cy="{y - 4}" r="4" fill="{color}" />'
            )
            lines.append(
                f'  <text x="{x + 15}" y="{y}" class="sans lang-name">{name}</text>'
            )
            lines.append(
                f'  <text x="{end_x}" y="{y}" text-anchor="end" class="mono lang-pct">{lang.percentage:.1f}%</text>'
            )
        return "\n".join(lines)

    @staticmethod
    def _render_sparkline(weekly_counts: list[int]) -> str:
        counts = (weekly_counts or [0] * 52)[-52:]
        if len(counts) < 52:
            counts = ([0] * (52 - len(counts))) + counts

        max_val = max(counts) if any(counts) else 1
        start_x = 462.0
        avail_width = 736.0 - start_x
        step = avail_width / 52.0
        bar_w = max(step - 1.5, 2.0)
        baseline_y = 192.0
        max_h = 20.0

        bars: list[str] = []
        for idx, val in enumerate(counts):
            x = start_x + idx * step
            if val <= 0:
                h = 2.0
                fill = "#27272a"
                opacity = "1"
            else:
                ratio = val / max_val
                h = max(4.0, ratio * max_h)
                fill = "#3ecf8e"
                opacity = f"{0.35 + 0.65 * ratio:.2f}"
            y = baseline_y - h
            bars.append(
                f'  <rect x="{x:.2f}" y="{y:.2f}" width="{bar_w:.2f}" height="{h:.2f}" rx="1" fill="{fill}" fill-opacity="{opacity}" />'
            )
        return "\n".join(bars)


def main() -> None:
    username = os.environ.get("GITHUB_USER", "kvzsolt").strip() or "kvzsolt"
    stats_token = os.environ.get("STATS_TOKEN", "").strip()
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()

    token = stats_token or github_token
    use_viewer = bool(stats_token)

    collector = GitHubStatsCollector(
        username=username,
        token=token,
        use_viewer=use_viewer,
    )
    stats = collector.collect()
    svg_content = StatsSVGRenderer().render(stats)

    output_path = Path("assets/stats.svg")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(svg_content, encoding="utf-8")
    print(
        f"Generated {output_path} for @{username} "
        f"(scope={stats.scope_label}, repos={stats.repo_count}, contribs={stats.total_contributions})"
    )


if __name__ == "__main__":
    main()
