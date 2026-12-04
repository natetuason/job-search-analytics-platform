"""Finding companies' public job boards from their own apply links."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.discovery import board_matches_name, board_tokens, discover_boards, discovered_boards
from app.ingestion.batch import BoardConfig
from app.models import Company, JobStatus
from tests.test_api import add_job
from tests.test_pipeline import FakeSource, raw

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_board_tokens_from_apply_links() -> None:
    found = board_tokens([
        "https://job-boards.greenhouse.io/Acme/jobs/123?gh_src=li",
        "https://boards.greenhouse.io/acme/jobs/456",
        "https://boards.greenhouse.io/embed/job_app?for=acme2&token=9",
        "https://jobs.lever.co/beta/2f54dda8-9a78/apply",
        "https://jobs.ashbyhq.com/gamma/8e61d2ac",
        "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/1",  # Workday: never
        "https://westmonroe.com/careers/job?gh_jid=6167513004",  # company-hosted: token unknown
    ])
    assert found == {("greenhouse", "acme"): 2, ("greenhouse", "acme2"): 1, ("lever", "beta"): 1,
                     ("ashby", "gamma"): 1}


def job_at(session: Session, title: str, company: str, url: str, **over):
    job = add_job(session, title, company=company, **over)
    job.apply_url = job.canonical_apply_url = url
    session.flush()
    return job


def _company(session: Session, name: str) -> Company:
    return session.query(Company).filter_by(name=name).one()


def test_discovers_only_interesting_companies_and_matching_boards(session: Session) -> None:
    # Applied there; its board lists the same title -> attached.
    a = job_at(session, "Data Analyst", "Acme", "https://job-boards.greenhouse.io/acme/jobs/1")
    session.add(JobStatus(job_id=a.id, status="applied", applied_at=NOW))
    # Apply-rated job, but the board at that token lists other titles (an agency) -> not attached.
    job_at(session, "Product Analyst", "Beta", "https://jobs.lever.co/agency/1")
    # Nothing I care about there (Skip, no likeness) -> never checked.
    job_at(session, "Barista", "Gamma", "https://jobs.ashbyhq.com/gamma/1", rec="skip")
    session.flush()
    calls: list[str] = []

    class Spy(FakeSource):
        def fetch(self, ref, company_name=None):
            calls.append(f"{self.kind}/{ref}")
            return super().fetch(ref, company_name)

    clients = {"greenhouse": Spy("greenhouse", [raw(title="Data Analyst"), raw(ext="acme:2", title="Ops Associate")]),
               "lever": Spy("lever", [raw("lever", title="Recruiter")]),
               "ashby": Spy("ashby", [])}
    found = discover_boards(session, clients, out=lambda _: None, now=NOW)
    assert found == [BoardConfig("Acme", "greenhouse", "acme")]
    assert sorted(calls) == ["greenhouse/acme", "lever/agency"]
    acme, beta = _company(session, "Acme"), _company(session, "Beta")
    assert (acme.ats_type, acme.ats_token, acme.board_discovered_at) == ("greenhouse", "acme", NOW)
    assert beta.ats_type is None and beta.board_checked_at == NOW
    assert _company(session, "Gamma").board_checked_at is None

    # Checked companies wait a month; boards in config/companies.yaml aren't fetched twice.
    calls.clear()
    assert discover_boards(session, clients, out=lambda _: None, now=NOW + timedelta(days=1)) == []
    assert calls == []
    assert discovered_boards(session, []) == [BoardConfig("Acme", "greenhouse", "acme")]
    assert discovered_boards(session, [BoardConfig("Acme Inc", "greenhouse", "ACME")]) == []


def test_board_name_matches_company() -> None:
    for company, token in [("AcuityMD", "acuitymd"), ("Solace Health", "solace"), ("ID.me", "idmeuniversityrecruiting"),
                           ("Eastern Research Group", "erg"), ("Global Lending Services", "glsllc"), ("Zoox", "zoox")]:
        assert board_matches_name(company, token), company
    for company, token in [("VML", "map"), ("Beta", "agency"), ("Parkdepot", "salesdemo-jr")]:
        assert not board_matches_name(company, token), company
