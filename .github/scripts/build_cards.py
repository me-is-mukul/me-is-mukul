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
        "bg": "#0b0d12", "border": "#1d2130", "title": "#f5f7fa", "text": "#9aa3b2",
        "muted": "#5b6475", "track": "#1a1e29", "glow": 0.22,
        # signature gradient + a small palette that every card draws from
        "a1": "#22d3ee", "a2": "#a78bfa", "a3": "#f472b6",
        "palette": ["#22d3ee", "#a78bfa", "#f472b6", "#fbbf24", "#34d399", "#60a5fa"],
    },
    "light": {
        "bg": "#ffffff", "border": "#e5e7ef", "title": "#0f1219", "text": "#5b6475",
        "muted": "#9aa3b2", "track": "#eef0f5", "glow": 0.10,
        "a1": "#0891b2", "a2": "#7c3aed", "a3": "#db2777",
        "palette": ["#0891b2", "#7c3aed", "#db2777", "#d97706", "#059669", "#2563eb"],
    },
}
CYAN, VIOLET, PINK, AMBER, EMERALD, BLUE = range(6)  # indexes into palette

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


def defs(theme: str, width: int, height: int, x0: float = 0, span: float | None = None) -> str:
    """Shared gradients: a slowly drifting accent, a static one, and a corner glow."""
    t = THEMES[theme]
    span = span or width
    stops = (f'<stop offset="0" stop-color="{t["a1"]}"/><stop offset=".5" stop-color="{t["a2"]}"/>'
             f'<stop offset="1" stop-color="{t["a3"]}"/>')
    return f"""<defs>
<linearGradient id="flow" gradientUnits="userSpaceOnUse" x1="{x0}" y1="0" x2="{x0 + span}" y2="0" spreadMethod="reflect">{stops}
<animateTransform attributeName="gradientTransform" type="translate" values="0 0;{2 * span} 0" dur="12s" repeatCount="indefinite"/></linearGradient>
<linearGradient id="acc" x1="0" y1="0" x2="1" y2="0">{stops}</linearGradient>
<linearGradient id="accd" x1="0" y1="0" x2="1" y2="1">{stops}</linearGradient>
<radialGradient id="glow" cx="1" cy="0" r=".8"><stop offset="0" stop-color="{t["a2"]}" stop-opacity="{t["glow"]}"/>
<stop offset=".55" stop-color="{t["a3"]}" stop-opacity="{t["glow"] / 4:.3f}"/><stop offset="1" stop-color="{t["a3"]}" stop-opacity="0"/></radialGradient>
<clipPath id="clip"><rect width="{width}" height="{height}" rx="12"/></clipPath>
</defs>"""


def style(theme: str) -> str:
    t = THEMES[theme]
    return f"""<style>
text{{font-family:{FONT};}}
.t{{font-size:14px;font-weight:700;fill:{t['title']};}}
.s{{font-size:11px;font-style:italic;fill:{t['muted']};}}
.l{{font-size:11px;fill:{t['text']};}}
.m{{font-size:10px;fill:{t['muted']};letter-spacing:.04em;}}
.v{{font-size:12px;font-weight:700;fill:{t['title']};}}
.b{{font-size:24px;font-weight:800;}}
.bar{{transform-box:fill-box;transform-origin:left center;animation:grow 1.1s cubic-bezier(.2,.7,.2,1) both;}}
.in{{animation:fade .7s ease-out both;}}
@keyframes grow{{from{{transform:scaleX(0)}}}}
@keyframes fade{{from{{opacity:0}}}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}}}
</style>"""


def card(theme: str, height: int, title: str, subtitle: str, body: str, label: str) -> str:
    t = THEMES[theme]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" viewBox="0 0 {W} {height}" role="img" aria-label="{escape(label)}">
<title>{escape(label)}</title>
{defs(theme, W, height)}
{style(theme)}
<g clip-path="url(#clip)">
<rect width="{W}" height="{height}" fill="{t['bg']}"/>
<rect width="{W}" height="{height}" fill="url(#glow)"/>
<rect width="{W}" height="2" fill="url(#flow)"/>
</g>
<rect x=".5" y=".5" width="{W - 1}" height="{height - 1}" rx="11.5" fill="none" stroke="{t['border']}"/>
<text x="20" y="34"><tspan class="t" fill="url(#acc)" style="fill:url(#acc)">◈</tspan><tspan class="t" dx="8">{escape(title)}</tspan><tspan class="s" dx="10">{escape(subtitle)}</tspan></text>
<line x1="20" y1="48" x2="{W - 20}" y2="48" stroke="{t['border']}"/>
<g class="in">{body}</g>
</svg>
"""


def bar(x, y, w, frac, theme, h=6, color="url(#acc)", delay=0.0) -> str:
    t = THEMES[theme]
    frac = max(0.0, min(1.0, frac))
    out = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h / 2}" fill="{t["track"]}"/>'
    if frac > 0:
        out += (f'<rect class="bar" style="animation-delay:{delay:.2f}s" x="{x}" y="{y}" '
                f'width="{max(h, w * frac):.1f}" height="{h}" rx="{h / 2}" fill="{color}"/>')
    return out


def dot(x, y, color, r=3) -> str:
    return f'<circle cx="{x}" cy="{y}" r="{r}" fill="{color}"/>'


# ── cards ───────────────────────────────────────────────────────────────────


def stats_card(s: dict, theme: str) -> str:
    pal = THEMES[theme]["palette"]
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
    for c, (col, rows) in enumerate(((20, left), (228, right))):
        for i, (k, v) in enumerate(rows):
            y = 82 + i * 30
            body += dot(col + 3, y - 4, pal[(i + c * 4) % len(pal)])
            body += f'<text class="l" x="{col + 14}" y="{y}">{escape(k)}</text>'
            body += f'<text class="v" x="{col + 172}" y="{y}" text-anchor="end">{escape(fmt(v))}</text>'
    body += f'<line x1="210" y1="66" x2="210" y2="178" stroke="{THEMES[theme]["border"]}"/>'
    return card(theme, 200, "github", "— i can center a div.", body, "GitHub stats")


def lang_colors(langs: dict, theme: str) -> dict:
    pal = THEMES[theme]["palette"]
    top = sorted(langs, key=lambda k: -langs[k])[:TOP_LANGS]
    return {name: pal[i % len(pal)] for i, name in enumerate(top)}


def langs_card(langs: dict, theme: str) -> str:
    top = sorted(langs.items(), key=lambda kv: -kv[1])[:TOP_LANGS]
    colors = lang_colors(langs, theme)
    total = sum(langs.values()) or 1
    lead = top[0][1] if top else 1
    body = ""
    for i, (name, size) in enumerate(top):
        y = 76 + i * 20
        body += dot(23, y + 3, colors[name])
        body += f'<text class="l" x="34" y="{y + 7}">{escape(name.lower())}</text>'
        body += bar(140, y, 200, size / lead, theme, color=colors[name], delay=i * 0.08)
        body += f'<text class="v" x="400" y="{y + 7}" text-anchor="end">{size / total:.1%}</text>'
    return card(theme, 200, "languages", "— by bytes, notebooks excluded.", body, "Top languages")


def leetcode_card(d: dict, theme: str) -> str:
    t = THEMES[theme]
    pal = t["palette"]
    solved, total = d["solved"], d["total"]
    cx, cy, r = 80, 122, 44
    circ = 2 * 3.14159265 * r
    frac = solved.get("All", 0) / max(1, total.get("All", 1))
    body = (
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{t["track"]}" stroke-width="7"/>'
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="url(#accd)" stroke-width="7" '
        f'stroke-linecap="round" stroke-dasharray="{circ * frac:.1f} {circ:.1f}" '
        f'transform="rotate(-90 {cx} {cy})"/>'
        f'<text class="b" x="{cx}" y="{cy + 5}" text-anchor="middle" fill="url(#acc)" style="fill:url(#acc)">{solved.get("All", 0)}</text>'
        f'<text class="m" x="{cx}" y="{cy + 21}" text-anchor="middle">/ {fmt(total.get("All", 0))}</text>'
    )
    diffs = (("Easy", pal[EMERALD]), ("Medium", pal[AMBER]), ("Hard", pal[PINK]))
    most = max(1, *(solved.get(k, 0) for k, _ in diffs))
    for i, (diff, color) in enumerate(diffs):
        y = 74 + i * 34
        got, of = solved.get(diff, 0), total.get(diff, 1)
        body += dot(163, y - 4, color)
        body += f'<text class="l" x="174" y="{y}">{diff.lower()}</text>'
        body += f'<text class="v" x="400" y="{y}" text-anchor="end">{got}<tspan class="m"> / {fmt(of)}</tspan></text>'
        # bars show the mix of what's solved (vs. the biggest bucket), not % of the catalogue
        body += bar(160, y + 8, 240, got / most, theme, color=color, delay=i * 0.1)
    contest = d.get("contest")
    if contest and contest.get("rating"):
        line = (f"contest {round(contest['rating'])} · top {contest['topPercentage']:.1f}% · "
                f"{contest['attendedContestsCount']} contests")
        body += f'<text class="m" x="20" y="188">{escape(line)}</text>'
    return card(theme, 200, "leetcode", "— problems solved. ego not.", body, "LeetCode stats")


def chess_card(d: dict, theme: str) -> str:
    t = THEMES[theme]
    pal = t["palette"]
    mode_color = {"rapid": pal[EMERALD], "blitz": pal[AMBER], "bullet": pal[PINK], "daily": pal[BLUE]}
    body = (
        '<text class="m" x="20" y="68">MODE</text>'
        '<text class="m" x="134" y="68" text-anchor="end">NOW</text>'
        '<text class="m" x="184" y="68" text-anchor="end">PEAK</text>'
        '<text class="m" x="206" y="68">W · L · D</text>'
    )
    rows = [(m, d.get(f"chess_{m}")) for m in ("rapid", "blitz", "bullet", "daily")]
    rows = [(m, v) for m, v in rows if v and v.get("last")][:4]
    for i, (mode, v) in enumerate(rows):
        y = 92 + i * 24
        rec = v.get("record", {})
        w, l, dr = rec.get("win", 0), rec.get("loss", 0), rec.get("draw", 0)
        n = max(1, w + l + dr)
        body += dot(23, y - 4, mode_color[mode])
        body += f'<text class="l" x="34" y="{y}">{mode}</text>'
        body += f'<text class="v" x="134" y="{y}" text-anchor="end">{v["last"]["rating"]}</text>'
        body += f'<text class="l" x="184" y="{y}" text-anchor="end">{v.get("best", {}).get("rating", "—")}</text>'
        body += f'<text class="l" x="206" y="{y}">{w} · {l} · {dr}</text>'
        # win / draw / loss split: wins in the mode colour, draws muted, losses = empty track
        bx, bw = 330, 70
        ww, dw = bw * w / n, bw * dr / n
        delay = f"animation-delay:{i * 0.08:.2f}s"
        body += (f'<rect x="{bx}" y="{y - 7}" width="{bw}" height="6" rx="3" fill="{t["track"]}"/>'
                 f'<rect class="bar" style="{delay}" x="{bx}" y="{y - 7}" width="{ww + dw:.1f}" '
                 f'height="6" rx="3" fill="{t["muted"]}"/>'
                 f'<rect class="bar" style="{delay}" x="{bx}" y="{y - 7}" width="{ww:.1f}" '
                 f'height="6" rx="3" fill="{mode_color[mode]}"/>')
    foot = []
    if d.get("tactics", {}).get("highest"):
        foot.append(f"puzzles peak {d['tactics']['highest']['rating']}")
    if d.get("puzzle_rush", {}).get("best"):
        foot.append(f"puzzle rush {d['puzzle_rush']['best']['score']}")
    foot.append("bar = win / draw / loss")
    body += f'<text class="m" x="20" y="188">{escape(" · ".join(foot))}</text>'
    return card(theme, 200, "chess.com", "— losing with dignity.", body, "Chess.com ratings")


def repo_card(f: dict, repo: dict, colors: dict, theme: str) -> str:
    t = THEMES[theme]
    title = f.get("title", f["repo"])
    lines = textwrap.wrap(f["blurb"], 54)
    if len(lines) > 2:
        raise ValueError(f"blurb for {f['repo']} is longer than two lines; shorten it")
    body = ""
    for i, line in enumerate(lines):
        body += f'<text class="l" x="20" y="{72 + i * 18}">{escape(line)}</text>'
    lang = repo.get("language") or "—"
    meta = [lang.lower(), f"★ {repo.get('stargazers_count', 0)}"]
    forks = repo.get("forks_count", 0)
    if forks:
        meta.append(f"{forks} fork{'s' if forks > 1 else ''}")
    # top languages share the languages-card colours; anything else (e.g. java) gets amber
    color = colors.get(lang) or t["palette"][AMBER]
    body += dot(23, 114, color)
    body += f'<text class="m" x="33" y="118">{escape("  ·  ".join(meta))}</text>'
    if f.get("live"):
        body += (f'<text class="m" x="{W - 20}" y="118" text-anchor="end" fill="url(#acc)" '
                 f'style="fill:url(#acc);font-weight:700">live ↗</text>')
    return card(theme, 134, title, "", body, f"{title} repository")


HEADER_LINES = ["developer by necessity.", "artist by compulsion.",
                "chess player by delusion.", "@rotten.paintbrush"]


def header_svg(theme: str) -> str:
    """Name in a drifting gradient + rotating taglines. Transparent, sits on the page."""
    t = THEMES[theme]
    hw, hh = 840, 190
    n = len(HEADER_LINES)
    step = 3.5
    cycle = n * step
    shown = 100 / n
    lines = "".join(
        f'<text class="r" x="{hw / 2}" y="160" text-anchor="middle" '
        f'style="animation-delay:{i * step}s">{escape(s)}</text>'
        for i, s in enumerate(HEADER_LINES)
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{hw}" height="{hh}" viewBox="0 0 {hw} {hh}" role="img" aria-label="me is mukul.">
<title>me is mukul.</title>
{defs(theme, hw, hh, x0=hw / 2 - 190, span=380)}
<defs><radialGradient id="halo" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="{t['a2']}" stop-opacity="{t['glow'] * .9:.2f}"/><stop offset="1" stop-color="{t['a2']}" stop-opacity="0"/></radialGradient></defs>
<style>
text{{font-family:{FONT};}}
.k{{font-size:12px;letter-spacing:.42em;fill:{t['muted']};}}
.n{{font-size:54px;font-weight:800;letter-spacing:-.02em;}}
.r{{font-size:15px;fill:{t['text']};opacity:0;animation:rot {cycle}s infinite;}}
@keyframes rot{{0%{{opacity:0}}{shown * .12:.1f}%{{opacity:1}}{shown * .88:.1f}%{{opacity:1}}{shown:.1f}%{{opacity:0}}100%{{opacity:0}}}}
@media (prefers-reduced-motion:reduce){{*{{animation:none!important}}.r:first-of-type{{opacity:1}}}}
</style>
<ellipse cx="{hw / 2}" cy="92" rx="260" ry="70" fill="url(#halo)"/>
<text class="k" x="{hw / 2 + 6}" y="34" text-anchor="middle">CHESS · CODE · CANVAS</text>
<text class="n" x="{hw / 2}" y="104" text-anchor="middle" fill="url(#flow)" style="fill:url(#flow)">me is mukul.</text>
<rect x="{hw / 2 - 60}" y="124" width="120" height="3" rx="1.5" fill="url(#flow)"/>
{lines}
</svg>
"""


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
            write(out, f"repo-{f['repo']}", lambda th, f=f: repo_card(
                f, repos.get(f["repo"], {}), lang_colors(langs, th), th))

    write(out, "header", header_svg)
    gh_names = ["stats", "langs"] + [f"repo-{f['repo']}" for f in FEATURED]
    build(gh_names, github_job)
    build(["leetcode"], lambda: write(out, "leetcode", lambda th, d=fetch_leetcode(): leetcode_card(d, th)))
    build(["chess"], lambda: write(out, "chess", lambda th, d=fetch_chess(): chess_card(d, th)))

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
