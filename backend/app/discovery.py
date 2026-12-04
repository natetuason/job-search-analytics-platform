"""Find companies' public job boards from their own apply links, so the app fetches every opening there.

A job from a list, sheet or pasted link often points at its employer's Greenhouse, Lever or Ashby posting. That
board's public API lists all of the company's openings: the same data its careers page shows, early-career programs
included. Once found, the board is fetched in full on every refresh, like the ones in config/companies.yaml.

Only companies I care about are checked: ones I've applied to, or with an Apply/Maybe job, or a job like my
applications. A board is kept only if it lists a title already known for the company, or its name matches the
company's name or initials (the known posting may have closed), so an agency's or sister company's board isn't
attached. Each company is checked at most once a month. Workday and
custom career sites are never fetched (pasted links and job-alert emails only).
"""

import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.backlog import APPLIED
from app.ingestion.batch import BOARD_SOURCES, BoardConfig
from app.ingestion.normalize import normalize_title
from app.likeness import MORE_AT_MIN
from app.models import Company, Job, JobLikeness, JobScore, JobStatus
from app.scoring.rules import SCORER
from app.sources.base import Source

logger = logging.getLogger(__name__)

RECHECK_AFTER = timedelta(days=30)
MAX_PER_RUN = 100

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/(?!embed\b)([A-Za-z0-9_-]+)/jobs", re.I)),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_app\?(?:[^#]*&)?for=([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)/", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)/", re.I)),
]


def board_tokens(urls: Iterable[str]) -> Counter[tuple[str, str]]:
    """(ats, board token) pairs found in apply links, most common first."""
    found: Counter[tuple[str, str]] = Counter()
    for url in urls:
        for ats, pattern in _PATTERNS:
            m = pattern.search(url or "")
            if m:
                found[(ats, m.group(1).lower())] += 1
                break
    return found


_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|group|holdings|technologies|labs|the)\b")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def board_matches_name(company: str, token: str) -> bool:
    """'AcuityMD'~'acuitymd', 'Solace Health'~'solace', 'ID.me'~'idmeuniversityrecruiting',
    'Eastern Research Group'~'erg', 'Global Lending Services'~'glsllc'; not 'VML'~'map'."""
    tok = _squash(token)
    words = re.findall(r"[a-z0-9]+", company.lower())
    initials = "".join(w[0] for w in words) if len(words) >= 2 else ""
    names = {_squash(company), _squash(_SUFFIX.sub(" ", company.lower())), *(w for w in words if len(w) >= 4)}
    return any(len(n) >= 3 and (n in tok or tok in n) for n in names if n) or (len(initials) >= 3 and tok.startswith(initials))


def companies_to_check(session: Session, now: datetime) -> list[Company]:
    """Companies without a known board that I care about, not checked in the last month."""
    interest = (
        select(Job.company_id)
        .outerjoin(JobStatus, JobStatus.job_id == Job.id)
        .outerjoin(JobScore, (JobScore.job_id == Job.id) & (JobScore.scorer == SCORER))
        .outerjoin(JobLikeness, JobLikeness.job_id == Job.id)
        .where(or_(JobStatus.status.in_(APPLIED), JobScore.recommendation.in_(("apply", "maybe")),
                   JobLikeness.score >= MORE_AT_MIN)))
    return list(session.scalars(
        select(Company)
        .where(Company.id.in_(interest), Company.ats_type.is_(None),
               or_(Company.board_checked_at.is_(None), Company.board_checked_at < now - RECHECK_AFTER))
        .order_by(Company.board_checked_at.nulls_first(), Company.id)
        .limit(MAX_PER_RUN)))


def discover_boards(session: Session, clients: dict[str, Source] | None = None,
                    out: Callable[[str], None] = print, now: datetime | None = None) -> list[BoardConfig]:
    """Check candidate companies' apply links for a public board; return the boards found (not yet fetched)."""
    now = now or datetime.now(UTC)
    clients = clients or {kind: cls() for kind, cls in BOARD_SOURCES.items()}
    found: list[BoardConfig] = []
    for company in companies_to_check(session, now):
        jobs = session.execute(select(Job.apply_url, Job.title).where(Job.company_id == company.id)).all()
        titles = {normalize_title(t) for _, t in jobs}
        company.board_checked_at = now
        for (ats, token), _ in board_tokens(u for u, _ in jobs).most_common():
            try:
                listed = clients[ats].fetch(token, company.name)
            except Exception as exc:  # a wrong or retired token; try the next one
                logger.info("board check failed", extra={"fields": {"company": company.name, "ats": ats,
                                                                    "token": token, "error": str(exc)[:200]}})
                continue
            if listed and (any(normalize_title(r.title) in titles for r in listed)
                           or board_matches_name(company.name, token)):
                company.ats_type, company.ats_token, company.board_discovered_at = ats, token, now
                found.append(BoardConfig(company.name, ats, token))
                out(f"found board: {company.name} -> {ats}/{token} ({len(listed)} openings)")
                break
    session.commit()
    return found


def discovered_boards(session: Session, configured: list[BoardConfig]) -> list[BoardConfig]:
    """Boards found earlier, minus any that config/companies.yaml already fetches."""
    have = {(b.ats, b.token.lower()) for b in configured}
    return [BoardConfig(c.name, c.ats_type, c.ats_token) for c in session.scalars(
        select(Company).where(Company.board_discovered_at.is_not(None)).order_by(Company.name))
        if c.ats_type in BOARD_SOURCES and (c.ats_type, (c.ats_token or "").lower()) not in have]
