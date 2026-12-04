"""How much each open job resembles the jobs I've applied to, and the company sections built on it.

Rule-based and free. Recomputed after every scoring run (so on every scheduled refresh) and whenever I mark a
job applied. Likeness never changes a job's match score or Apply/Maybe/Skip; it adds a label, a sort, and two
home-page sections:

- "More at companies you've applied to": open, untracked roles at those companies that look like my applications.
- "Keep your eyes on": companies that posted roles like mine before (or that I applied to) with nothing like
  them open right now.

Likeness (0-100) = title (60) + role family (20) + early-career (10) + location (10):
- title: word overlap with the closest application's title (cosine of the two word sets)
- family: how often I apply to this job's role family (config/backlog.yaml role_families), relative to my top one
- early-career: the job is early-career and at least 3 of my applications were
- location: the share of my applications in the same location group (NYC/NJ, remote, ...)
"""

import logging
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.backlog import APPLIED
from app.ingestion.normalize import normalize_company
from app.models import Company, Job, JobLikeness, JobScore, JobStatus, UserSettings
from app.scoring import extract
from app.scoring.rules import SCORER, is_off_target, tuned_off_target

logger = logging.getLogger(__name__)

LIKE_MIN = 60.0  # "Like your applications" label and filter
MORE_AT_MIN = 45.0  # roles shown under "More at companies you've applied to"
STORE_MIN = 25.0  # likeness rows below this aren't stored
EARLY_MIN_APPS = 3
MORE_AT_PER_COMPANY = 6

_SYNONYMS = [(re.compile(p, re.I), r) for p, r in [
    (r"\bs&o\b", "strategy operations"), (r"\bfp&a\b", "fpa"), (r"\bapm\b", "associate product manager"),
    (r"\bbiz ?ops\b", "business operations"), (r"\bops\b", "operations"), (r"\bjr\.?\b", "junior"),
]]
_STOP = frozenset("""a an and the of for to in on at with by from or & i ii iii iv v new grad grads graduate graduates
    early career entry level start based remote hybrid onsite us usa full time fulltime role team""".split())
_WORD = re.compile(r"[a-z][a-z0-9+]*")
# Not full-time entry-level, but missed by the scorer's seniority check.
_NOT_ENTRY = re.compile(r"\bintern(?:ship)?s?\b|\bco-?op\b|\bsummer (?:20\d\d|analyst|associate)|\bgroup product\b|"
                        r"\bmid(?:-level)?\b", re.I)


def title_words(title: str) -> frozenset[str]:
    t = title.lower()
    for pattern, repl in _SYNONYMS:
        t = pattern.sub(repl, t)
    return frozenset(w for w in _WORD.findall(t) if w not in _STOP and len(w) > 1)


def title_similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / math.sqrt(len(a) * len(b))


def _yaml(path: Path) -> dict[str, Any]:
    return (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}


def load_families(config_dir: Path) -> dict[str, re.Pattern[str]]:
    cfg = _yaml(config_dir / "backlog.yaml")
    return {name: re.compile("|".join(f"(?:{p})" for p in pats), re.I)
            for name, pats in (cfg.get("role_families") or {}).items()}


def role_family(title: str, families: dict[str, re.Pattern[str]]) -> str:
    return next((name for name, p in families.items() if p.search(title)), "other")


@dataclass
class Application:
    job_id: int
    title: str
    company: str
    words: frozenset[str]


@dataclass
class Profile:
    """What my applications have in common."""
    applications: list[Application]
    family_counts: Counter[str]
    early_career: int
    location_counts: Counter[str]

    @property
    def size(self) -> int:
        return len(self.applications)


def build_profile(session: Session, families: dict[str, re.Pattern[str]]) -> Profile:
    rows = session.execute(
        select(Job, Company.name, JobScore.breakdown)
        .join(JobStatus, JobStatus.job_id == Job.id).join(Company, Company.id == Job.company_id)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .where(JobStatus.status.in_(APPLIED))).all()
    return Profile(
        applications=[Application(j.id, j.title, name, title_words(j.title)) for j, name, _ in rows],
        family_counts=Counter(role_family(j.title, families) for j, _, _ in rows),
        early_career=sum(1 for j, _, _ in rows if j.is_early_career_program),
        # Only applications whose location is known: one added from an email with no location says nothing.
        location_counts=Counter(b["location_class"] for j, _, b in rows
                                if j.location_raw and b and b.get("location_class")),
    )


@dataclass
class Likeness:
    score: float
    like: Application | None
    reasons: list[str]


def likeness(title: str, early_career: bool, location_class: str | None, profile: Profile,
             families: dict[str, re.Pattern[str]]) -> Likeness:
    if not profile.size:
        return Likeness(0.0, None, [])
    words = title_words(title)
    best, best_sim = None, 0.0
    for app in profile.applications:
        sim = title_similarity(words, app.words)
        if sim > best_sim:
            best, best_sim = app, sim
    reasons: list[str] = []
    score = 60 * best_sim
    if best and best_sim >= 0.5:
        reasons.append(f"Title like your application to {best.title} at {best.company}")

    fam = role_family(title, families)
    fam_n = profile.family_counts.get(fam, 0) if fam != "other" else 0
    if fam_n:
        score += 20 * fam_n / max(profile.family_counts.values())
        reasons.append(f"{fam}: {fam_n} of your {profile.size} applications")

    if early_career and profile.early_career >= EARLY_MIN_APPS:
        score += 10
        reasons.append(f"Early-career, like {profile.early_career} of your applications")

    loc = location_class or "other"
    loc_n = profile.location_counts.get(loc, 0)
    if loc_n:
        score += 10 * loc_n / sum(profile.location_counts.values())
    return Likeness(round(min(score, 100.0), 1), best, reasons)


def _candidate(job: Job, location_class: str | None, off_target: re.Pattern[str], max_years: float,
               hidden: frozenset[str], company: str) -> bool:
    """Jobs worth comparing: not senior, not an off-target role type, not abroad, not hidden, years I allow."""
    if extract.seniority(job.title) in ("senior", "level_iii") or is_off_target(job.title, off_target):
        return False
    if _NOT_ENTRY.search(job.title) or job.employment_type == "internship":
        return False
    if location_class == "foreign" or company.lower() in hidden:
        return False
    return job.exp_min_years is None or float(job.exp_min_years) <= max_years


def refresh_likeness(session: Session, config_dir: Path, private_dir: Path | None = None) -> int:
    """Recompute likeness for every open, untracked job. Returns how many rows were stored."""
    if private_dir is not None:
        sync_careers_links(session, private_dir / "careers.yaml")
    families = load_families(config_dir)
    profile = build_profile(session, families)
    s = session.get(UserSettings, 1)
    tuning = _yaml(config_dir / "scoring.yaml")
    if s and s.excluded_title_words:
        tuning["off_target_title_words"] = [*(tuning.get("off_target_title_words") or []),
                                            *(rf"\b{re.escape(w)}\b" for w in s.excluded_title_words)]
    off_target = tuned_off_target(tuning)
    max_years = float(s.experience_max_years) if s else 3.0
    hidden = frozenset(c.lower() for c in (s.excluded_companies or [])) if s else frozenset()

    rows = session.execute(
        select(Job, Company.name, JobScore.breakdown)
        .join(Company, Company.id == Job.company_id)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .outerjoin(JobStatus, JobStatus.job_id == Job.id)
        .where(Job.is_active.is_(True), JobStatus.job_id.is_(None))).all()
    now = datetime.now(UTC)
    out = []
    for job, company, breakdown in rows:
        loc = (breakdown or {}).get("location_class")
        if not _candidate(job, loc, off_target, max_years, hidden, company):
            continue
        lk = likeness(job.title, job.is_early_career_program, loc, profile, families)
        if lk.score >= STORE_MIN or job.is_early_career_program:
            out.append({"job_id": job.id, "score": lk.score, "like_job_id": lk.like.job_id if lk.like else None,
                        "reasons": lk.reasons, "computed_at": now})
    session.execute(delete(JobLikeness))
    for start in range(0, len(out), 1000):
        session.execute(insert(JobLikeness).values(out[start:start + 1000]))
    session.commit()
    logger.info("likeness refreshed", extra={"fields": {"stored": len(out), "applications": profile.size}})
    return len(out)


# ---------- careers-page links (looked up by hand, kept private because they list where I've applied) ----------

def sync_careers_links(session: Session, path: Path) -> int:
    """Copy careers / early-careers links from data/private/careers.yaml onto matching companies."""
    if not path.exists():
        return 0
    data: dict[str, dict[str, Any]] = yaml.safe_load(path.read_text()) or {}
    by_name = {c.normalized_name: c for c in session.scalars(
        select(Company).where(Company.normalized_name.in_([normalize_company(n) for n in data])))}
    updated = 0
    for name, info in data.items():
        company = by_name.get(normalize_company(name))
        if not company or not isinstance(info, dict):
            continue
        checked = info.get("checked")
        company.careers_url = info.get("careers") or company.careers_url
        company.early_careers_url = info.get("early_careers")
        company.careers_note = info.get("note")
        company.careers_checked_at = checked if isinstance(checked, date) else None
        updated += 1
    session.flush()
    return updated


_BOARD_URL = {"greenhouse": "https://job-boards.greenhouse.io/{}", "lever": "https://jobs.lever.co/{}",
              "ashby": "https://jobs.ashbyhq.com/{}"}


def careers_links(company: Company) -> dict[str, Any] | None:
    """Links I looked up, else the company's public job board when the app fetches one."""
    board = _BOARD_URL[company.ats_type].format(company.ats_token) \
        if company.ats_type in _BOARD_URL and company.ats_token else None
    careers = company.careers_url or board
    if not (careers or company.early_careers_url):
        return None
    return {"careers": careers, "early_careers": company.early_careers_url,
            "note": company.careers_note,
            "checked": company.careers_checked_at.isoformat() if company.careers_checked_at else None}


# ---------- home-page sections ----------

def _role(job: Job, lk: JobLikeness | None, score: JobScore | None, like_title: dict[int, str]) -> dict[str, Any]:
    return {"id": job.id, "title": job.title, "location": job.location_raw, "early_career": job.is_early_career_program,
            "likeness": float(lk.score) if lk else None,
            "like": like_title.get(lk.like_job_id) if lk and lk.like_job_id else None,
            "recommendation": score.recommendation if score else None,
            "score": float(score.score) if score else None,
            "posted_at": job.posted_at.isoformat() if job.posted_at else None}


def more_at_applied_companies(session: Session) -> list[dict[str, Any]]:
    """Per company I've applied to: open, untracked roles that look like my applications, or early-career roles
    the scorer recommends (a 2027 program can look nothing like the title I applied to). Best first."""
    applied = session.execute(
        select(Job.company_id, Job.id, Job.title).join(JobStatus, JobStatus.job_id == Job.id)
        .where(JobStatus.status.in_(APPLIED))).all()
    if not applied:
        return []
    apps_by_company: dict[int, int] = Counter(cid for cid, _, _ in applied)
    like_title = {jid: title for _, jid, title in applied}
    rows = session.execute(
        select(Job, JobLikeness, JobScore)
        .join(JobLikeness, JobLikeness.job_id == Job.id)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .where(Job.company_id.in_(apps_by_company),
               (JobLikeness.score >= MORE_AT_MIN)
               | (Job.is_early_career_program.is_(True) & JobScore.recommendation.in_(("apply", "maybe"))))
        .order_by(Job.is_early_career_program.desc(), JobLikeness.score.desc(),
                  JobScore.score.desc().nulls_last())).all()
    roles: dict[int, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[int, str]] = set()
    for job, lk, score in rows:
        key = (job.company_id, job.title.lower())  # one row per role, not per city
        if key in seen or len(roles[job.company_id]) >= MORE_AT_PER_COMPANY:
            continue
        seen.add(key)
        roles[job.company_id].append(_role(job, lk, score, like_title))
    companies = {c.id: c for c in session.scalars(select(Company).where(Company.id.in_(apps_by_company)))}
    # Companies with nothing open like my applications show up under "Keep your eyes on" instead.
    out = [{"company_id": cid, "company": companies[cid].name, "applications": apps_by_company[cid],
            "careers": careers_links(companies[cid]), "roles": roles[cid]}
           for cid in apps_by_company if roles.get(cid)]
    out.sort(key=lambda c: (-c["applications"], c["company"]))
    return out


def keep_eyes_on(session: Session, limit: int = 30) -> list[dict[str, Any]]:
    """Companies that posted roles like mine (Apply/Maybe, or I applied) with none open and untracked now."""
    rows = session.execute(
        select(Job, JobScore.recommendation, JobStatus.status)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .outerjoin(JobStatus, JobStatus.job_id == Job.id)
        .where((JobScore.recommendation.in_(("apply", "maybe"))) | JobStatus.status.in_(APPLIED))).all()
    open_now = set(session.scalars(
        select(Job.company_id).join(JobLikeness, JobLikeness.job_id == Job.id)
        .where(JobLikeness.score >= MORE_AT_MIN)))  # same bar as "More at", so no company is in both
    open_now |= set(session.scalars(
        select(Job.company_id).join(JobScore, JobScore.job_id == Job.id)
        .outerjoin(JobStatus, JobStatus.job_id == Job.id)
        .where(Job.is_active.is_(True), JobStatus.job_id.is_(None), JobScore.scorer == SCORER,
               JobScore.recommendation.in_(("apply", "maybe")))))

    by_company: dict[int, list[tuple[Job, str | None]]] = defaultdict(list)
    for job, _, status in rows:
        by_company[job.company_id].append((job, status))
    picks = []
    for cid, jobs in by_company.items():
        if cid in open_now:
            continue
        applied = sum(1 for _, st in jobs if st in APPLIED)
        if applied == 0 and len(jobs) < 2:
            continue  # one past match isn't a pattern
        last_seen = max(j.last_seen_at for j, _ in jobs)
        early = sum(1 for j, _ in jobs if j.is_early_career_program)
        titles, seen_words = [], set()
        for j, _ in sorted(jobs, key=lambda x: x[0].last_seen_at, reverse=True):
            if title_words(j.title) not in seen_words:  # "Analyst - Product" and "Analyst – Product" are one role
                seen_words.add(title_words(j.title))
                titles.append(j.title)
        picks.append({"company_id": cid, "past_roles": len(jobs), "applied": applied, "early_career": early,
                      "last_seen": last_seen.date().isoformat(), "titles": titles[:4],
                      "still_open_applied": sum(1 for j, st in jobs if st in APPLIED and j.is_active),
                      "_rank": (applied * 3 + len(jobs) + 2 * min(early, 2), last_seen)})
    picks.sort(key=lambda p: p["_rank"], reverse=True)
    picks = picks[:limit]
    companies = {c.id: c for c in session.scalars(select(Company).where(Company.id.in_([p["company_id"] for p in picks])))}
    for p in picks:
        del p["_rank"]
        p["company"] = companies[p["company_id"]].name
        p["careers"] = careers_links(companies[p["company_id"]])
    return picks
