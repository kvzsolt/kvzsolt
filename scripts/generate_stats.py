"""Generate a minimalist dark-slate GitHub telemetry SVG with the GitHub CLI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import html
import json
import logging
import os
from pathlib import Path
import subprocess
from typing import Any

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

ACTIVITY_QUERY = """
query($from: DateTime!, $to: DateTime!) {
  viewer {
    login
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalPullRequestContributions
      contributionCalendar {
        totalContributions
        weeks { contributionDays { contributionCount } }
      }
    }
  }
}
"""

REPOS_QUERY = """
query($after: String) {
  viewer {
    repositories(first: 25, after: $after, ownerAffiliations: [OWNER]) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        isFork
        languages(first: 100) {
          totalCount
          edges { size node { name color } }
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
    """Read owner-only repository statistics and the signed-in user's calendar."""

    def __init__(self, username: str) -> None:
        self.username = username

    def _request_json(
        self, endpoint: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        command = ["gh", "api", "--hostname", "github.com", endpoint]
        if payload is None:
            command.extend(["--jq", "{login, public_repos, owned_private_repos}"])
        else:
            command.extend(["--method", "POST", "--input", "-"])

        # Keep credentials out of command arguments and API error bodies out of logs.
        env = os.environ.copy()
        if token := env.pop("STATS_TOKEN", "").strip():
            env["GH_TOKEN"] = token
        result = subprocess.run(
            command,
            env=env,
            input=json.dumps(payload) if payload else None,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(f"gh api {endpoint} failed. Check GitHub CLI access.")
        response = json.loads(result.stdout)
        if response.get("errors"):
            raise RuntimeError("GitHub returned incomplete profile data.")
        return response

    def collect(self) -> ProfileStats:
        """Only replace the public card with a verified, complete account snapshot."""
        user = self._request_json("user")
        if user["login"].casefold() != self.username.casefold():
            raise RuntimeError("GitHub CLI is authenticated as a different user.")
        if user.get("owned_private_repos") is None:
            raise RuntimeError("GitHub did not provide the private repository count.")
        repo_count = user["public_repos"] + user["owned_private_repos"]
        shares, other_pct = self._language_shares(repo_count)

        now = datetime.now(UTC).replace(microsecond=0)
        start = (now - timedelta(days=364)).replace(hour=0, minute=0, second=0)
        response = self._request_json(
            "graphql",
            {
                "query": ACTIVITY_QUERY,
                "variables": {"from": start.isoformat(), "to": now.isoformat()},
            },
        )
        viewer = response["data"]["viewer"]
        if viewer["login"].casefold() != self.username.casefold():
            raise RuntimeError("Unexpected GitHub calendar owner.")
        contrib = viewer["contributionsCollection"]
        calendar = contrib["contributionCalendar"]
        weekly_counts = []
        active_days = 0
        for week in calendar["weeks"]:
            counts = [day["contributionCount"] for day in week["contributionDays"]]
            weekly_counts.append(sum(counts))
            active_days += sum(count > 0 for count in counts)

        if sum(weekly_counts) != calendar["totalContributions"]:
            raise RuntimeError("GitHub returned an incomplete contribution calendar.")
        return ProfileStats(
            username=self.username,
            scope_label="public + private",
            total_contributions=calendar["totalContributions"],
            commits=contrib["totalCommitContributions"],
            pull_requests=contrib["totalPullRequestContributions"],
            repo_count=repo_count,
            active_days=active_days,
            weekly_counts=weekly_counts[-52:],
            languages=shares,
            other_percentage=other_pct,
        )

    def _language_shares(self, expected: int) -> tuple[list[LanguageShare], float]:
        totals: dict[str, int] = {}
        colors: dict[str, str] = {}
        cursor = None
        seen = 0
        while True:
            response = self._request_json(
                "graphql", {"query": REPOS_QUERY, "variables": {"after": cursor}}
            )
            repos = response["data"]["viewer"]["repositories"]
            if repos["totalCount"] != expected:
                raise RuntimeError("GitHub CLI needs access to all owned repositories.")
            seen += len(repos["nodes"])
            for repo in repos["nodes"]:
                # Forks count toward ownership but their upstream code skews the chart.
                if repo["isFork"]:
                    continue
                languages = repo["languages"]
                if len(languages["edges"]) != languages["totalCount"]:
                    raise RuntimeError("GitHub returned incomplete language data.")
                for edge in languages["edges"]:
                    name = edge["node"]["name"]
                    totals[name] = totals.get(name, 0) + edge["size"]
                    if edge["node"]["color"]:
                        colors[name] = edge["node"]["color"]

            page = repos["pageInfo"]
            if not page["hasNextPage"]:
                break
            if not page["endCursor"] or page["endCursor"] == cursor or seen >= expected:
                raise RuntimeError("Invalid GitHub repository page.")
            cursor = page["endCursor"]

        if seen != expected:
            raise RuntimeError("GitHub returned an incomplete repository list.")
        return self._compute_language_shares(totals, colors)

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
        updated_str = datetime.now(UTC).strftime("%Y-%m-%d")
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
  <text x="206" y="95" class="sans stat-label">Owned repositories</text>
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
    if os.environ.get("GITHUB_ACTIONS") and not os.environ.get("STATS_TOKEN", "").strip():
        logging.warning("STATS_TOKEN is missing. Keeping the last verified stats card.")
        return

    stats = GitHubStatsCollector(username).collect()
    svg_content = StatsSVGRenderer().render(stats)
    output_path = Path("assets/stats.svg")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(svg_content, encoding="utf-8")
    logging.info("Generated %s with %d owned repositories.", output_path, stats.repo_count)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
