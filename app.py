"""IssueRadar — 메인 대시보드 + 프로젝트 피드 + 키워드 분류 관리 (제출용 단일 파일 버전).

src/ 파이프라인(collect.py, summarize.py, keywords.py, cluster.py, report.py)이 만들어 둔
data/{project}/{date}.json 을 읽어서 보여주는 화면만 담당한다. 배포 편의를 위해
report.py / keyword_overrides.py에 있던 로직을 이 파일 안에 그대로 옮겨왔다 (다른 모듈에
대한 의존성 없이 이 파일 하나 + requirements.txt만으로 실행 가능).

실행:
    streamlit run app.py
"""

import calendar
import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

DATA_DIR = Path(__file__).resolve().parent / "data"

CATEGORY_COLORS = {
    "기업/기관": "#2563eb",
    "인물": "#7c3aed",
    "정책/규제": "#dc2626",
    "산업/기술": "#059669",
    "지역/국가": "#d97706",
    "미분류": "#6b7280",
}

WEEKDAY_LABELS = ["월", "화", "수", "목", "금", "토", "일"]
DATE_FILENAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------- 데이터 로딩 ----------


def list_projects() -> list[str]:
    if not DATA_DIR.exists():
        return []
    return sorted(p.name for p in DATA_DIR.iterdir() if p.is_dir())


def list_dates(project: str) -> list[str]:
    """project 폴더 바로 아래의 날짜별 기사 파일만 반환한다.

    keyword_overrides.json 등 날짜 형식이 아닌 다른 *.json 파일(기사 목록이 아님)이
    같은 폴더에 있을 수 있으므로 파일명이 YYYY-MM-DD 형식인 것만 골라낸다.
    """
    project_dir = DATA_DIR / project
    if not project_dir.exists():
        return []
    return sorted(f.stem for f in project_dir.glob("*.json") if DATE_FILENAME_RE.match(f.stem))


def load_articles(project: str, date_str: str) -> list[dict]:
    path = DATA_DIR / project / f"{date_str}.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


# ---------- 키워드 보정 (원래 keyword_overrides.py) ----------


def _overrides_path(project: str) -> Path:
    return DATA_DIR / project / "keyword_overrides.json"


def load_overrides(project: str) -> dict[str, str]:
    path = _overrides_path(project)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_override(project: str, keyword: str, category: str) -> None:
    path = _overrides_path(project)
    overrides = load_overrides(project)
    overrides[keyword] = category
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(overrides, ensure_ascii=False, indent=2), encoding="utf-8")


def apply_overrides(keywords: list[dict], overrides: dict[str, str]) -> list[dict]:
    if not overrides:
        return keywords
    return [
        {**kw, "category": overrides[kw["text"]]} if kw["text"] in overrides else kw
        for kw in keywords
    ]


# ---------- 이슈 그룹핑 (원래 report.py의 group_issues) ----------


def group_issues(articles: list[dict]) -> list[dict]:
    """cluster 정보 기준으로 기사를 이슈 단위로 묶는다.

    cluster.representative_article_id(기사 url의 해시라 날짜와 무관하게 안정적)를
    그룹 키로 써서, 여러 날짜 파일을 합칠 때 서로 다른 날의 클러스터 번호("c1" 등)가
    우연히 같아서 잘못 뭉쳐지는 걸 피한다.
    """
    by_id = {a.get("id", a["url"]): a for a in articles}
    member_sets: dict[str, set] = {}

    for a in articles:
        aid = a.get("id", a["url"])
        cluster = a.get("cluster")
        key = cluster["representative_article_id"] if cluster else aid
        member_ids = cluster["article_ids"] if cluster else [aid]
        member_sets.setdefault(key, set()).update(member_ids)

    issues = []
    for key, member_ids in member_sets.items():
        members = [by_id[m] for m in member_ids if m in by_id]
        if not members:
            continue
        rep = next((m for m in members if m.get("summary")), members[0])
        issues.append(
            {
                "title": rep["title"],
                "source": rep["source"],
                "url": rep["url"],
                "count": len(members),
                "published_at": rep.get("published_at", ""),
            }
        )

    issues.sort(key=lambda x: (x["count"], x["published_at"]), reverse=True)
    return issues


# ---------- 프로젝트 피드 ----------


def build_clusters(articles: list[dict]) -> list[dict]:
    by_id = {a.get("id", a["url"]): a for a in articles}
    clusters_by_key = {}

    for article in articles:
        cluster_id = article.get("cluster_id")
        cluster_meta = article.get("cluster")
        if cluster_id and cluster_meta:
            key = cluster_id
            member_ids = cluster_meta["article_ids"]
            rep_id = cluster_meta["representative_article_id"]
        else:
            key = article.get("id", article["url"])
            member_ids = [article.get("id", article["url"])]
            rep_id = member_ids[0]

        if key not in clusters_by_key:
            members = [by_id[m] for m in member_ids if m in by_id]
            # 클러스터링 단계의 대표(최초 보도)는 유지하되, 화면에는 요약이 있는
            # 멤버가 있으면 그걸 우선 보여준다 (더 풍부한 정보 제공).
            display = next((m for m in members if m.get("summary")), by_id.get(rep_id, article))
            clusters_by_key[key] = {"representative": display, "members": members, "count": len(members)}

    clusters = list(clusters_by_key.values())
    clusters.sort(key=lambda c: (c["count"], c["representative"].get("published_at", "")), reverse=True)
    return clusters


def render_keywords(keywords: list[dict]) -> None:
    badges = []
    for kw in keywords:
        color = CATEGORY_COLORS.get(kw["category"], CATEGORY_COLORS["미분류"])
        badges.append(
            f'<span style="background:{color}20;color:{color};border:1px solid {color}55;'
            f'border-radius:12px;padding:2px 10px;margin:2px;font-size:0.85em;display:inline-block;">'
            f'{kw["text"]} · {kw["category"]}</span>'
        )
    st.markdown(" ".join(badges), unsafe_allow_html=True)


def render_summary(article: dict) -> None:
    summary = article.get("summary")
    if summary:
        st.markdown(
            f"- **핵심 사실**: {summary['fact']}\n"
            f"- **배경**: {summary['background']}\n"
            f"- **영향**: {summary['impact']}"
        )
        if summary.get("quote"):
            st.markdown(f"> {summary['quote']}")
    elif article.get("description"):
        st.caption(article["description"])
    else:
        st.caption("요약 없음 (원문 링크를 참고하세요)")


def render_card(cluster: dict) -> None:
    rep = cluster["representative"]
    count = cluster["count"]

    header = f"**[{rep['source']}] {rep['title']}**"
    if count > 1:
        header += f"  \U0001F525 관련 보도 {count}건"
    st.markdown(header)
    st.caption(f"{rep.get('published_at', '')} · {'AI 요약 가능' if rep.get('ai_allowed') else '원문만 표시 (AI 활용 제한 소스)'}")

    render_summary(rep)

    if rep.get("keywords"):
        render_keywords(rep["keywords"])

    st.markdown(f"[원문 보기]({rep['url']})")

    if count > 1:
        with st.expander(f"관련 기사 {count}건 보기"):
            for member in cluster["members"]:
                if member["url"] == rep["url"]:
                    continue
                st.markdown(f"- ({member['source']}) [{member['title']}]({member['url']}) · {member.get('published_at', '')}")

    st.divider()


def render_feed_page() -> None:
    projects = list_projects()
    if not projects:
        st.warning("data/ 아래에 프로젝트가 없습니다. 먼저 collect.py로 기사를 수집하세요.")
        return

    with st.sidebar:
        st.header("프로젝트")
        project = st.selectbox("프로젝트 선택", projects, key="feed_project")
        dates = list_dates(project)[::-1]
        if not dates:
            st.warning("선택한 프로젝트에 수집된 데이터가 없습니다.")
            return
        date_str = st.selectbox("날짜 선택", dates, key="feed_date")

    articles = load_articles(project, date_str)
    overrides = load_overrides(project)
    if overrides:
        for a in articles:
            if a.get("keywords"):
                a["keywords"] = apply_overrides(a["keywords"], overrides)

    clusters = build_clusters(articles)

    total_articles = len(articles)
    dup_clusters = [c for c in clusters if c["count"] > 1]

    col1, col2, col3 = st.columns(3)
    col1.metric("신규 기사", total_articles)
    col2.metric("이슈(클러스터) 수", len(clusters))
    col3.metric("중복 보도 묶음", len(dup_clusters))

    rising = rising_keywords([project], top_n=5)
    if rising and rising["deltas"]:
        top = ", ".join(
            f"{kw}({'NEW' if is_new else f'+{delta}'})" for kw, delta, _, is_new in rising["deltas"][:5]
        )
        st.info(f"\U0001F680 떠오르는 키워드 ({rising['previous']} → {rising['latest']}): {top}")

    st.divider()

    for cluster in clusters:
        render_card(cluster)


# ---------- 메인 대시보드 ----------


def _project_daily_counts(project: str) -> dict[str, int]:
    return {d: len(load_articles(project, d)) for d in list_dates(project)}


def build_trend_dataframe(projects: list[str], days: int) -> pd.DataFrame:
    end = date.today()
    start = end - timedelta(days=days - 1)
    rows = []
    for p in projects:
        for d_str, count in _project_daily_counts(p).items():
            d = date.fromisoformat(d_str)
            if start <= d <= end:
                rows.append({"date": d, "project": p, "count": count})

    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    return df.pivot_table(index="date", columns="project", values="count", fill_value=0)


def rising_keywords(projects: list[str], top_n: int = 5):
    all_dates = sorted({d for p in projects for d in list_dates(p)}, reverse=True)
    if len(all_dates) < 2:
        return None

    latest, previous = all_dates[0], all_dates[1]
    latest_counter, prev_counter = Counter(), Counter()
    for p in projects:
        for kw in (kw["text"] for a in load_articles(p, latest) for kw in a.get("keywords", [])):
            latest_counter[kw] += 1
        for kw in (kw["text"] for a in load_articles(p, previous) for kw in a.get("keywords", [])):
            prev_counter[kw] += 1

    deltas = [
        (kw, count - prev_counter.get(kw, 0), count, prev_counter.get(kw, 0) == 0)
        for kw, count in latest_counter.items()
        if count - prev_counter.get(kw, 0) > 0
    ]
    deltas.sort(key=lambda x: x[1], reverse=True)
    return {"latest": latest, "previous": previous, "deltas": deltas[:top_n]}


def _heat_icon(count: int, max_count: int) -> str:
    if count == 0 or max_count == 0:
        return "⬜"
    ratio = count / max_count
    if ratio > 0.75:
        return "🟥"
    if ratio > 0.5:
        return "🟧"
    if ratio > 0.25:
        return "🟨"
    return "🟩"


def render_calendar_heatmap(project: str, year: int, month: int) -> None:
    counts = _project_daily_counts(project)
    month_counts = {d: c for d, c in counts.items() if d.startswith(f"{year:04d}-{month:02d}")}
    max_count = max(month_counts.values(), default=0)

    header_cols = st.columns(7)
    for col, label in zip(header_cols, WEEKDAY_LABELS):
        col.markdown(f"**{label}**")

    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)
    for week in weeks:
        cols = st.columns(7)
        for col, day in zip(cols, week):
            if day.month != month:
                col.write("")
                continue
            day_str = day.isoformat()
            count = month_counts.get(day_str, 0)
            icon = _heat_icon(count, max_count)
            clicked = col.button(f"{day.day}\n{icon}", key=f"cal-{project}-{day_str}", help=f"{count}건")
            if clicked:
                st.session_state["dashboard_selected_date"] = (project, day_str)

    st.caption("⬜ 0건 · 🟩 낮음 · 🟨 중간 · 🟧 높음 · 🟥 매우 높음 (해당 월 최대치 기준 상대 강도)")

    selected = st.session_state.get("dashboard_selected_date")
    if selected and selected[0] == project:
        _, sel_date = selected
        st.markdown(f"#### {sel_date} 주요 이슈")
        arts = load_articles(project, sel_date)
        if not arts:
            st.caption("해당 날짜에는 수집된 기사가 없습니다.")
        else:
            for issue in group_issues(arts)[:5]:
                badge = f" 🔥 관련 보도 {issue['count']}건" if issue["count"] > 1 else ""
                st.markdown(f"- [{issue['source']}] [{issue['title']}]({issue['url']}){badge}")


def render_dashboard_page() -> None:
    projects = list_projects()
    if not projects:
        st.warning("data/ 아래에 프로젝트가 없습니다. 먼저 collect.py로 기사를 수집하세요.")
        return

    with st.sidebar:
        st.header("필터")
        selected_projects = st.multiselect("프로젝트 필터", projects, default=projects, key="dash_projects")
    selected_projects = selected_projects or projects

    today = date.today()
    today_total = sum(len(load_articles(p, today.isoformat())) for p in selected_projects)

    this_month_start = today.replace(day=1)
    prev_month_start = (this_month_start - timedelta(days=1)).replace(day=1)

    def month_total(p: str, month_start: date) -> int:
        return sum(
            c
            for d_str, c in _project_daily_counts(p).items()
            if d_str[:7] == month_start.isoformat()[:7]
        )

    cur_month_total = sum(month_total(p, this_month_start) for p in selected_projects)
    prev_month_total = sum(month_total(p, prev_month_start) for p in selected_projects)
    change = f"{(cur_month_total - prev_month_total) / prev_month_total * 100:+.1f}%" if prev_month_total else "N/A"

    col1, col2, col3 = st.columns(3)
    col1.metric("오늘 신규 기사", today_total)
    col2.metric("활성 프로젝트 수", len(projects))
    col3.metric("이번 달 기사 (전월 대비)", cur_month_total, change if prev_month_total else None)

    st.divider()

    st.subheader("📈 기사량 트렌드")
    window = st.radio("기간", [30, 90], horizontal=True, format_func=lambda d: f"최근 {d}일", key="trend_window")
    trend_df = build_trend_dataframe(selected_projects, window)
    if trend_df.empty:
        st.caption("선택한 기간/프로젝트에 데이터가 없습니다.")
    else:
        st.line_chart(trend_df)

    st.divider()

    st.subheader("🚀 급상승 키워드")
    rising = rising_keywords(selected_projects)
    if rising is None:
        st.caption("비교할 이전 수집 데이터가 아직 없습니다 (최소 2개 수집일 필요).")
    elif not rising["deltas"]:
        st.caption(f"{rising['previous']} → {rising['latest']} 사이 급상승 키워드가 없습니다.")
    else:
        st.caption(f"{rising['previous']} → {rising['latest']} 언급량 증가 기준")
        for kw, delta, count, is_new in rising["deltas"]:
            tag = " 🆕신규 등장" if is_new else f" (+{delta})"
            st.markdown(f"- **{kw}**{tag} — 총 {count}회")

    st.divider()

    st.subheader("🗓️ 캘린더 히트맵")
    cal_project = st.selectbox("프로젝트", selected_projects, key="cal_project")
    dates_with_data = list_dates(cal_project)
    if dates_with_data:
        default_year, default_month = map(int, dates_with_data[-1].split("-")[:2])
    else:
        default_year, default_month = today.year, today.month
    cal_col1, cal_col2 = st.columns(2)
    year = cal_col1.number_input("연도", value=default_year, step=1, key="cal_year")
    month = cal_col2.number_input("월", value=default_month, min_value=1, max_value=12, step=1, key="cal_month")
    render_calendar_heatmap(cal_project, int(year), int(month))


# ---------- 키워드 분류 관리 ----------


def render_keyword_admin_page() -> None:
    projects = list_projects()
    if not projects:
        st.warning("data/ 아래에 프로젝트가 없습니다. 먼저 collect.py로 기사를 수집하세요.")
        return

    with st.sidebar:
        st.header("프로젝트")
        project = st.selectbox("프로젝트 선택", projects, key="kwadmin_project")

    overrides = load_overrides(project)

    counter: dict[str, dict] = {}
    for d in list_dates(project):
        for article in load_articles(project, d):
            for kw in article.get("keywords", []):
                text = kw["text"]
                effective_category = overrides.get(text, kw["category"])
                entry = counter.setdefault(text, {"category": effective_category, "count": 0})
                entry["count"] += 1

    if not counter:
        st.info("추출된 키워드가 없습니다. keywords.py를 먼저 실행하세요.")
        return

    unclassified_count = sum(1 for v in counter.values() if v["category"] == "미분류")
    st.caption(f"전체 키워드 {len(counter)}개 · 검토 대기(미분류) {unclassified_count}개")
    if unclassified_count:
        st.warning(f"⚠️ 미분류 키워드 {unclassified_count}개가 검토를 기다리고 있습니다 (아래 목록 상단).")

    st.subheader("키워드 분류 보정")
    st.caption("카테고리를 바꾸면 즉시 저장되고, 이후 keywords.py 재실행 시에도 이 보정이 유지됩니다.")

    categories = list(CATEGORY_COLORS.keys())
    sorted_keywords = sorted(
        counter.items(),
        key=lambda item: (item[1]["category"] != "미분류", -item[1]["count"]),
    )

    for text, info in sorted_keywords:
        col1, col2, col3 = st.columns([3, 1, 2])
        col1.markdown(f"**{text}**")
        col2.caption(f"{info['count']}회")
        new_category = col3.selectbox(
            "카테고리",
            categories,
            index=categories.index(info["category"]),
            key=f"kwcat-{project}-{text}",
            label_visibility="collapsed",
        )
        if new_category != info["category"]:
            save_override(project, text, new_category)
            st.rerun()


def main() -> None:
    st.set_page_config(page_title="IssueRadar", layout="wide")
    st.title("\U0001F4F0 IssueRadar")

    page = st.sidebar.radio("화면", ["메인 대시보드", "프로젝트 피드", "키워드 분류 관리"], key="page")
    st.sidebar.divider()

    if page == "메인 대시보드":
        render_dashboard_page()
    elif page == "프로젝트 피드":
        render_feed_page()
    else:
        render_keyword_admin_page()


if __name__ == "__main__":
    main()
