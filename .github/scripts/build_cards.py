"""Builds the profile README cards as self-hosted SVGs (dark + light).

Runs in GitHub Actions (see .github/workflows/profile.yml) and writes into an
output directory that gets published to the `output` branch. No third-party
packages: stdlib only.

Each data source is independent. If one fails (rate limit, API hiccup), the
previously published card for it is copied from the `output` branch instead,
so the README never shows a broken image.

Local run:  python .github/scripts/build_cards.py --out dist
Set GITHUB_TOKEN for higher rate limits + contribution/streak data.
Set PROFILE_CACHE=<dir> to cache API responses while iterating on the design.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import textwrap
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

# ── config ──────────────────────────────────────────────────────────────────

GITHUB_USER = "me-is-mukul"
LEETCODE_USER = "meismukul"
CHESS_USER = "rottenpaintbrush"

# Notebooks are mostly output cells; counting them by bytes drowns everything else.
EXCLUDED_LANGS = {"Jupyter Notebook", "TeX"}
TOP_LANGS = 6

FEATURED = [
    {
        "repo": "KIWI",
        "blurb": "a git-inspired version control system in pure java. "
        "content-addressed objects, staging, commits, history.",
    },
    {
        "repo": "Vector-Valut",
        "title": "Vector Vault",
        "blurb": "offline rag desktop app. files your documents, finds "
        "anything by description, photos included.",
        "live": "https://vault.doc.meismukul.in",
    },
    {
        "repo": "IRvision",
        "blurb": "u-net that colorizes thermal-infrared landsat 8/9 imagery "
        "and checks the land-cover meaning survives.",
    },
    {
        "repo": "naughty-Pikachu",
        "blurb": "login-free global chat over websockets. you see everyone's "
        "cursor. history dies on refresh.",
        "live": "https://naughty-pikachu.onrender.com/",
    },
]

THEMES = {
    "dark": {
        "bg": "#0d0d0d", "border": "#262626", "title": "#f2f2f2", "text": "#8c8c8c",
        "muted": "#4d4d4d", "track": "#1e1e1e", "fill": "#e6e6e6", "fill2": "#7a7a7a",
    },
    "light": {
        "bg": "#ffffff", "border": "#e3e3e3", "title": "#111111", "text": "#666666",
        "muted": "#a6a6a6", "track": "#efefef", "fill": "#1a1a1a", "fill2": "#9a9a9a",
    },
}

FONT = "'JetBrains Mono','SFMono-Regular',ui-monospace,Menlo,Consolas,'Liberation Mono',monospace"
W = 420  # every card shares a width so the README grid lines up

# ── http ────────────────────────────────────────────────────────────────────

TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
CACHE = os.environ.get("PROFILE_CACHE")


def http_json(url: str, body: dict | None = None, headers: dict | None = None):
    key = hashlib.sha1((url + json.dumps(body, sort_keys=True)).encode()).hexdigest()
    if CACHE:
        cached = Path(CACHE) / f"{key}.json"
        if cached.exists():
            return json.loads(cached.read_text("utf-8"))
    hdrs = {"User-Agent": "profile-readme-cards", "Accept": "application/json"}
    hdrs.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs)
    with urllib.request.urlopen(req, timeout=20) as resp:
        result = json.load(resp)
    if CACHE:
        Path(CACHE).mkdir(parents=True, exist_ok=True)
        (Path(CACHE) / f"{key}.json").write_text(json.dumps(result), "utf-8")
    return result


def gh(path: str):
    headers = {"Accept": "application/vnd.github+json"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return http_json(f"https://api.github.com{path}", headers=headers)


def gh_graphql(query: str, variables: dict):
    if not TOKEN:
        raise RuntimeError("GraphQL needs GITHUB_TOKEN")
    res = http_json(
        "https://api.github.com/graphql",
        body={"query": query, "variables": variables},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    if res.get("errors"):
        raise RuntimeError(res["errors"])
    return res["data"]


# ── data ────────────────────────────────────────────────────────────────────


def fetch_github():
    user = gh(f"/users/{GITHUB_USER}")
    repos = gh(f"/users/{GITHUB_USER}/repos?per_page=100&type=owner")
    own = [r for r in repos if not r["fork"]]

    langs: dict[str, int] = {}
    for r in own:
        for name, size in gh(f"/repos/{GITHUB_USER}/{r['name']}/languages").items():
            if name not in EXCLUDED_LANGS:
                langs[name] = langs.get(name, 0) + size

    def search_count(kind: str, q: str) -> int:
        return gh(f"/search/{kind}?q={q}&per_page=1")["total_count"]

    stats = {
        "stars": sum(r["stargazers_count"] for r in own),
        "commits": search_count("commits", f"author:{GITHUB_USER}"),
        "prs": search_count("issues", f"author:{GITHUB_USER}+type:pr"),
        "issues": search_count("issues", f"author:{GITHUB_USER}+type:issue"),
        "repos": user["public_repos"],
        "followers": user["followers"],
    }
    try:
        stats.update(fetch_contributions(user["created_at"]))
    except Exception as exc:  # optional: needs a token, never fatal
        print(f"  contributions skipped: {exc}", file=sys.stderr)

    by_name = {r["name"]: r for r in repos}
    return stats, langs, by_name


CONTRIB_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar { weeks { contributionDays { date contributionCount } } }
    }
  }
}"""


def fetch_contributions(created_at: str) -> dict:
    days: dict[date, int] = {}
    now = datetime.now(timezone.utc)
    start = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    # contributionsCollection spans at most one year per query
    while start < now:
        end = min(start + timedelta(days=365), now)
        data = gh_graphql(CONTRIB_QUERY, {
            "login": GITHUB_USER, "from": start.isoformat(), "to": end.isoformat(),
        })
        weeks = data["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
        for week in weeks:
            for d in week["contributionDays"]:
                days[date.fromisoformat(d["date"])] = d["contributionCount"]
        start = end
    return summarize_streaks(days, now.date())


def summarize_streaks(days: dict[date, int], today: date) -> dict:
    longest = run = 0
    prev = None
    for d in sorted(days):
        if days[d] > 0:
            run = run + 1 if prev and (d - prev).days == 1 and days[prev] > 0 else 1
            longest = max(longest, run)
        prev = d
    # today not counted against the streak until the day is over
    cursor = today if days.get(today, 0) > 0 else today - timedelta(days=1)
    current = 0
    while days.get(cursor, 0) > 0:
        current += 1
        cursor -= timedelta(days=1)
    year_ago = today - timedelta(days=365)
    return {
        "contrib_year": sum(c for d, c in days.items() if d > year_ago),
        "streak": current,
        "longest": longest,
    }


def fetch_leetcode():
    query = """
    query($u: String!) {
      allQuestionsCount { difficulty count }
      matchedUser(username: $u) { submitStatsGlobal { acSubmissionNum { difficulty count } } }
      userContestRanking(username: $u) { rating attendedContestsCount topPercentage }
    }"""
    data = http_json(
        "https://leetcode.com/graphql",
        body={"query": query, "variables": {"u": LEETCODE_USER}},
        headers={"Referer": "https://leetcode.com"},
    )["data"]
    total = {q["difficulty"]: q["count"] for q in data["allQuestionsCount"]}
    solved = {
        q["difficulty"]: q["count"]
        for q in data["matchedUser"]["submitStatsGlobal"]["acSubmissionNum"]
    }
    return {"total": total, "solved": solved, "contest": data.get("userContestRanking")}


def fetch_chess():
    return http_json(f"https://api.chess.com/pub/player/{CHESS_USER}/stats")


# ── svg helpers ─────────────────────────────────────────────────────────────


def fmt(n) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def card(theme: str, height: int, title: str, subtitle: str, body: str, label: str) -> str:
    t = THEMES[theme]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" viewBox="0 0 {W} {height}" role="img" aria-label="{escape(label)}">
<title>{escape(label)}</title>
<style>
text{{font-family:{FONT};}}
.t{{font-size:14px;font-weight:700;fill:{t['title']};}}
.s{{font-size:11px;font-style:italic;fill:{t['muted']};}}
.l{{font-size:11px;fill:{t['text']};}}
.m{{font-size:10px;fill:{t['muted']};letter-spacing:.04em;}}
.v{{font-size:12px;font-weight:700;fill:{t['title']};}}
.b{{font-size:22px;font-weight:700;fill:{t['title']};}}
.bar{{transform-box:fill-box;transform-origin:left center;animation:grow .9s cubic-bezier(.2,.7,.2,1) both;}}
.in{{animation:fade .6s ease-out both;}}
@keyframes grow{{from{{transform:scaleX(0)}}}}
@keyframes fade{{from{{opacity:0}}}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}}}
</style>
<rect x=".5" y=".5" width="{W - 1}" height="{height - 1}" rx="8" fill="{t['bg']}" stroke="{t['border']}"/>
<text x="20" y="32"><tspan class="t">◈ {escape(title)}</tspan><tspan class="s" dx="10">{escape(subtitle)}</tspan></text>
<line x1="20" y1="46" x2="{W - 20}" y2="46" stroke="{t['border']}"/>
<g class="in">{body}</g>
</svg>
"""


def bar(x, y, w, frac, theme, h=6, color=None, delay=0.0) -> str:
    t = THEMES[theme]
    frac = max(0.0, min(1.0, frac))
    fill = color or t["fill"]
    out = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h / 2}" fill="{t["track"]}"/>'
    if frac > 0:
        out += (f'<rect class="bar" style="animation-delay:{delay:.2f}s" x="{x}" y="{y}" '
                f'width="{max(h, w * frac):.1f}" height="{h}" rx="{h / 2}" fill="{fill}"/>')
    return out


# ── cards ───────────────────────────────────────────────────────────────────


def stats_card(s: dict, theme: str) -> str:
    left = [("stars earned", s["stars"]), ("commits", s["commits"]),
            ("pull requests", s["prs"]), ("issues", s["issues"])]
    if "contrib_year" in s:
        right = [("contribs (1y)", s["contrib_year"]),
                 ("current streak", f"{s['streak']}d"),
                 ("longest streak", f"{s['longest']}d"),
                 ("public repos", s["repos"])]
    else:
        right = [("public repos", s["repos"]), ("followers", s["followers"])]
    body = ""
    for col, rows in ((20, left), (228, right)):
        for i, (k, v) in enumerate(rows):
            y = 80 + i * 30
            body += f'<text class="l" x="{col}" y="{y}">{escape(k)}</text>'
            body += f'<text class="v" x="{col + 172}" y="{y}" text-anchor="end">{escape(fmt(v))}</text>'
    body += f'<line x1="210" y1="64" x2="210" y2="176" stroke="{THEMES[theme]["border"]}"/>'
    return card(theme, 200, "github", "— i can center a div.", body, "GitHub stats")


def langs_card(langs: dict, theme: str) -> str:
    top = sorted(langs.items(), key=lambda kv: -kv[1])[:TOP_LANGS]
    total = sum(langs.values()) or 1
    lead = top[0][1] if top else 1
    body = ""
    for i, (name, size) in enumerate(top):
        y = 74 + i * 20
        pct = size / total
        body += f'<text class="l" x="20" y="{y + 6}">{escape(name.lower())}</text>'
        body += bar(140, y, 200, size / lead, theme, delay=i * 0.08)
        body += f'<text class="v" x="400" y="{y + 7}" text-anchor="end">{pct:.1%}</text>'
    return card(theme, 200, "languages", "— by bytes, notebooks excluded.", body, "Top languages")


def leetcode_card(d: dict, theme: str) -> str:
    t = THEMES[theme]
    solved, total = d["solved"], d["total"]
    cx, cy, r = 78, 120, 44
    circ = 2 * 3.14159265 * r
    frac = solved.get("All", 0) / max(1, total.get("All", 1))
    body = (
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{t["track"]}" stroke-width="6"/>'
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{t["fill"]}" stroke-width="6" '
        f'stroke-linecap="round" stroke-dasharray="{circ * frac:.1f} {circ:.1f}" '
        f'transform="rotate(-90 {cx} {cy})"/>'
        f'<text class="b" x="{cx}" y="{cy + 4}" text-anchor="middle">{solved.get("All", 0)}</text>'
        f'<text class="m" x="{cx}" y="{cy + 20}" text-anchor="middle">/ {fmt(total.get("All", 0))}</text>'
    )
    diffs = ("Easy", "Medium", "Hard")
    most = max(1, *(solved.get(k, 0) for k in diffs))
    for i, diff in enumerate(diffs):
        y = 72 + i * 34
        got, of = solved.get(diff, 0), total.get(diff, 1)
        body += f'<text class="l" x="160" y="{y}">{diff.lower()}</text>'
        body += f'<text class="v" x="400" y="{y}" text-anchor="end">{got}<tspan class="m"> / {fmt(of)}</tspan></text>'
        # bars show the mix of what's solved (vs. the biggest bucket), not % of the catalogue
        body += bar(160, y + 8, 240, got / most, theme, delay=i * 0.1)
    contest = d.get("contest")
    if contest and contest.get("rating"):
        line = (f"contest {round(contest['rating'])} · top {contest['topPercentage']:.1f}% · "
                f"{contest['attendedContestsCount']} contests")
        body += f'<text class="m" x="20" y="186">{escape(line)}</text>'
    return card(theme, 200, "leetcode", "— problems solved. ego not.", body, "LeetCode stats")


def chess_card(d: dict, theme: str) -> str:
    t = THEMES[theme]
    body = (
        '<text class="m" x="20" y="66">MODE</text>'
        '<text class="m" x="128" y="66" text-anchor="end">NOW</text>'
        '<text class="m" x="182" y="66" text-anchor="end">PEAK</text>'
        '<text class="m" x="206" y="66">W · L · D</text>'
    )
    rows = [(m, d.get(f"chess_{m}")) for m in ("rapid", "blitz", "bullet", "daily")]
    rows = [(m, v) for m, v in rows if v and v.get("last")][:4]
    for i, (mode, v) in enumerate(rows):
        y = 90 + i * 24
        rec = v.get("record", {})
        w, l, dr = rec.get("win", 0), rec.get("loss", 0), rec.get("draw", 0)
        n = max(1, w + l + dr)
        body += f'<text class="l" x="20" y="{y}">{mode}</text>'
        body += f'<text class="v" x="128" y="{y}" text-anchor="end">{v["last"]["rating"]}</text>'
        body += f'<text class="l" x="182" y="{y}" text-anchor="end">{v.get("best", {}).get("rating", "—")}</text>'
        body += f'<text class="l" x="206" y="{y}">{w} · {l} · {dr}</text>'
        # win / draw / loss split
        bx, bw = 330, 70
        ww, dw = bw * w / n, bw * dr / n
        body += (f'<rect x="{bx}" y="{y - 7}" width="{bw}" height="6" rx="3" fill="{t["track"]}"/>'
                 f'<rect class="bar" style="animation-delay:{i * 0.08:.2f}s" x="{bx}" y="{y - 7}" '
                 f'width="{ww + dw:.1f}" height="6" rx="3" fill="{t["fill2"]}"/>'
                 f'<rect class="bar" style="animation-delay:{i * 0.08:.2f}s" x="{bx}" y="{y - 7}" '
                 f'width="{ww:.1f}" height="6" rx="3" fill="{t["fill"]}"/>')
    foot = []
    if d.get("tactics", {}).get("highest"):
        foot.append(f"puzzles peak {d['tactics']['highest']['rating']}")
    if d.get("puzzle_rush", {}).get("best"):
        foot.append(f"puzzle rush {d['puzzle_rush']['best']['score']}")
    foot.append("bar = win / draw / loss")
    body += f'<text class="m" x="20" y="186">{escape(" · ".join(foot))}</text>'
    return card(theme, 200, "chess.com", "— losing with dignity.", body, "Chess.com ratings")


def repo_card(f: dict, repo: dict, theme: str) -> str:
    t = THEMES[theme]
    title = f.get("title", f["repo"])
    body = ""
    lines = textwrap.wrap(f["blurb"], 54)
    if len(lines) > 2:
        raise ValueError(f"blurb for {f['repo']} is longer than two lines; shorten it")
    for i, line in enumerate(lines):
        body += f'<text class="l" x="20" y="{70 + i * 18}">{escape(line)}</text>'
    meta = [(repo.get("language") or "—").lower(), f"★ {repo.get('stargazers_count', 0)}"]
    forks = repo.get("forks_count", 0)
    if forks:
        meta.append(f"{forks} fork{'s' if forks > 1 else ''}")
    body += f'<text class="m" x="20" y="116">{escape("  ·  ".join(meta))}</text>'
    if f.get("live"):
        body += f'<text class="m" x="{W - 20}" y="116" text-anchor="end" fill="{t["title"]}">live ↗</text>'
    svg = card(theme, 132, title, "", body, f"{title} repository")
    return svg


# ── main ────────────────────────────────────────────────────────────────────


def write(out: Path, name: str, render) -> None:
    for theme in THEMES:
        (out / f"{name}-{theme}.svg").write_text(render(theme), "utf-8")


def keep_previous(out: Path, name: str) -> None:
    """Re-publish the last good card so a flaky API never breaks the README."""
    repo = os.environ.get("GITHUB_REPOSITORY", f"{GITHUB_USER}/{GITHUB_USER}")
    for theme in THEMES:
        url = f"https://raw.githubusercontent.com/{repo}/output/{name}-{theme}.svg"
        with urllib.request.urlopen(url, timeout=20) as resp:
            (out / f"{name}-{theme}.svg").write_bytes(resp.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    out = Path(ap.parse_args().out)
    out.mkdir(parents=True, exist_ok=True)

    failed = []

    def build(names: list[str], job) -> None:
        try:
            job()
            print(f"built {', '.join(names)}")
        except Exception as exc:
            print(f"!! {names[0]} failed: {exc!r}", file=sys.stderr)
            for name in names:
                try:
                    keep_previous(out, name)
                    print(f"   kept previous {name}")
                except Exception as exc2:
                    print(f"!! no previous {name}: {exc2!r}", file=sys.stderr)
                    failed.append(name)

    def github_job():
        stats, langs, repos = fetch_github()
        write(out, "stats", lambda th: stats_card(stats, th))
        write(out, "langs", lambda th: langs_card(langs, th))
        for f in FEATURED:
            write(out, f"repo-{f['repo']}", lambda th, f=f: repo_card(f, repos.get(f["repo"], {}), th))

    gh_names = ["stats", "langs"] + [f"repo-{f['repo']}" for f in FEATURED]
    build(gh_names, github_job)
    build(["leetcode"], lambda: write(out, "leetcode", lambda th, d=fetch_leetcode(): leetcode_card(d, th)))
    build(["chess"], lambda: write(out, "chess", lambda th, d=fetch_chess(): chess_card(d, th)))

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
