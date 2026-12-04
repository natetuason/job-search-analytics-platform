"""Apply hub "Careers to check": companies I care about whose openings the app can't fetch.

These are companies without a public Greenhouse/Lever/Ashby board the app pulls (Workday, iCIMS, custom career
sites, or known only through an aggregator). Each gets one link to the company's own job search or careers page,
best source first:

1. the careers / early-careers page I looked up (data/private/careers.yaml, synced onto companies)
2. the company's entry in the Apply hub's employer list (config/apply_hub.yaml or my private additions)
3. the job-search page of the company's own applicant system, built from one of its posting links
   (e.g. a Workday posting -> that Workday site's search page; an iCIMS posting -> /jobs/search)
4. a web search for the company's careers page, when only aggregator links are known

The app only builds and lists these links; it never requests them.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit, urlunsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.backlog import APPLIED
from app.hub import HubLink
from app.ingestion.normalize import normalize_company
from app.likeness import LIKE_MIN
from app.models import Company, Job, JobLikeness, JobScore, JobStatus
from app.scoring.rules import SCORER

GROUP = "Careers to check"
LIMIT = 50

# Job aggregators: their links say nothing about the employer's own site.
_AGGREGATORS = re.compile(r"(^|\.)(jobright\.ai|adzuna\.[a-z.]+|jobr\.pro|linkedin\.com|indeed\.com|simplify\.jobs|"
                          r"ziprecruiter\.com|glassdoor\.com|builtin\w*\.com|dice\.com|monster\.com|wellfound\.com|"
                          r"handshake\.com|joinhandshake\.com|google\.com)$", re.I)
_CAREERS_WORD = re.compile(r"career|job|join|work-with-us|opportunit|position|opening", re.I)


def _url(host: str, path: str = "/") -> str:
    return urlunsplit(("https", host, path, "", ""))


def job_search_url(apply_url: str) -> tuple[str, str] | None:
    """The job-search / careers page of the applicant system behind one posting link, with a label for its kind;
    None for aggregator links or when no page can be inferred."""
    parts = urlsplit(apply_url or "")
    host, segs = (parts.hostname or "").lower(), [s for s in parts.path.split("/") if s]
    if not host or _AGGREGATORS.search(host):
        return None
    if host.endswith("myworkdayjobs.com"):
        segs = [s for s in segs if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s)]  # drop a locale like en-US
        return (_url(host, f"/{segs[0]}"), "Workday job search") if segs else (_url(host), "Workday job search")
    if host.endswith(".icims.com"):
        return _url(host, "/jobs/search"), "iCIMS job search"
    if "oraclecloud.com" in host and "sites" in segs:
        i = segs.index("sites")
        if i + 1 < len(segs):
            return _url(host, "/" + "/".join(segs[: i + 2])), "Oracle job search"
    if host.endswith(".taleo.net") and "careersection" in segs:
        i = segs.index("careersection")
        if i + 1 < len(segs):
            return _url(host, f"/careersection/{segs[i + 1]}/jobsearch.ftl"), "Taleo job search"
    if host == "jobs.smartrecruiters.com" and segs:
        company = segs[1] if segs[0] == "my-applications" and len(segs) > 1 else segs[0]
        return _url(host, f"/{company}"), "SmartRecruiters job list"
    if host == "apply.workable.com" and segs:
        return _url(host, f"/{segs[0]}/"), "Workable job list"
    if host == "jobs.jobvite.com" and segs:
        return _url(host, f"/{segs[0]}/jobs"), "Jobvite job list"
    if host.endswith("ultipro.com") and "JobBoard" in segs:
        i = segs.index("JobBoard")
        if i + 1 < len(segs):
            return _url(host, "/" + "/".join(segs[: i + 2])), "UKG job board"
    if host == "ats.rippling.com" and segs:
        return _url(host, f"/{segs[0]}/jobs"), "Rippling job list"
    if host.endswith(".bamboohr.com"):
        return _url(host, "/careers"), "BambooHR job list"
    if host.endswith(".avature.net") or host.endswith(".eightfold.ai"):
        return _url(host), "careers site"
    for pattern, base in ((r"(?:boards|job-boards)\.greenhouse\.io", "https://job-boards.greenhouse.io/{}"),
                          (r"jobs\.lever\.co", "https://jobs.lever.co/{}"),
                          (r"jobs\.ashbyhq\.com", "https://jobs.ashbyhq.com/{}")):
        if re.fullmatch(pattern, host) and segs and segs[0] != "embed":
            return base.format(segs[0]), "job board"
    if re.match(r"(careers?|jobs?|work|join)\.", host):
        return _url(host), "careers site"
    # A company-hosted posting: keep the path up to its careers/jobs section ("/careers", "/en/jobs").
    for i, seg in enumerate(segs):
        if _CAREERS_WORD.search(seg):
            return _url(host, "/" + "/".join(segs[: i + 1])), "careers page"
    return None


def web_search_url(company: str) -> str:
    return "https://www.google.com/search?q=" + quote_plus(f"{company} careers jobs")


@dataclass
class _Interest:
    applied: int
    open_recommended: int
    like_mine: int

    @property
    def rank(self) -> int:
        return self.applied * 10 + self.open_recommended * 3 + self.like_mine


def careers_to_check(session: Session, hub_links: list[HubLink], limit: int = LIMIT) -> list[HubLink]:
    """Companies I care about that the app can't fetch, most important first, each with one careers link."""
    tracked = select(JobStatus.job_id)
    rows = session.execute(
        select(Job.company_id,
               func.count().filter(JobStatus.status.in_(APPLIED)),
               func.count().filter(Job.is_active.is_(True), Job.id.not_in(tracked),
                                   JobScore.recommendation.in_(("apply", "maybe"))),
               func.count().filter(JobLikeness.score >= LIKE_MIN))
        .join(Company, Company.id == Job.company_id)
        .outerjoin(JobStatus, JobStatus.job_id == Job.id)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .outerjoin(JobLikeness, JobLikeness.job_id == Job.id)
        .where(Company.ats_type.is_(None))
        .group_by(Job.company_id)).all()
    interest = {cid: _Interest(a, o, lk) for cid, a, o, lk in rows if a or o or lk}
    if not interest:
        return []
    names = dict(session.execute(select(Company.id, Company.name).where(Company.id.in_(interest))).all())
    # "JPMorgan Chase" and "JP Morgan Chase" are one company here: add the counts up under one of them.
    merged: dict[str, int] = {}
    for cid in sorted(interest):
        key = re.sub(r"[^a-z0-9]", "", names[cid].lower())
        if key in merged:
            keep, extra = interest[merged[key]], interest.pop(cid)
            keep.applied += extra.applied
            keep.open_recommended += extra.open_recommended
            keep.like_mine += extra.like_mine
        else:
            merged[key] = cid
    picked = sorted(interest, key=lambda cid: -interest[cid].rank)[:limit]
    companies = {c.id: c for c in session.scalars(select(Company).where(Company.id.in_(picked)))}
    hub_by_name = {normalize_company(link.name): link for link in hub_links if link.group == "Employer career sites"}
    urls: dict[int, list[str]] = {}
    for cid, url in session.execute(select(Job.company_id, Job.apply_url).where(Job.company_id.in_(picked))
                                    .order_by(Job.last_seen_at.desc())):
        urls.setdefault(cid, []).append(url)

    out: list[HubLink] = []
    for cid in picked:
        company, why = companies[cid], interest[cid]
        if company.early_careers_url or company.careers_url:
            url, kind = company.early_careers_url or company.careers_url, "careers page you looked up"
        elif (hub := hub_by_name.get(company.normalized_name)) is not None:
            url, kind = hub.url, "from your employer list"
        else:
            found = next((f for f in map(job_search_url, urls.get(cid, [])) if f), None)
            url, kind = found if found else (web_search_url(company.name), "web search: no company link known yet")
        bits = [f"applied to {why.applied}" if why.applied else None,
                f"{why.open_recommended} open Apply/Maybe" if why.open_recommended else None,
                f"{why.like_mine} like your applications" if why.like_mine else None]
        out.append(HubLink(GROUP, company.name, url, " · ".join(b for b in bits if b) + f" · {kind}"))
    return out
