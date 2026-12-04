"""Apply hub "Careers to check": one careers link per company the app can't fetch."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.careers_check import job_search_url, web_search_url
from app.models import Company, JobStatus
from tests.test_api import add_job, client  # noqa: F401  (client is a fixture)


def test_job_search_url_per_applicant_system() -> None:
    cases = {
        "https://mufgub.wd3.myworkdayjobs.com/en-US/MUFG-Careers/job/NY/Analyst_123":
            "https://mufgub.wd3.myworkdayjobs.com/MUFG-Careers",
        "https://careers-endeavorair.icims.com/jobs/4421/analyst/job": "https://careers-endeavorair.icims.com/jobs/search",
        "https://eofe.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/82245":
            "https://eofe.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001",
        "https://jobs.smartrecruiters.com/my-applications/LVMHPerfumesCosmetics/f113a0d1":
            "https://jobs.smartrecruiters.com/LVMHPerfumesCosmetics",
        "https://apply.workable.com/acme/j/ABC123/": "https://apply.workable.com/acme/",
        "https://recruiting2.ultipro.com/ACM1000/JobBoard/9f1e-22/OpportunityDetail?opportunityId=1":
            "https://recruiting2.ultipro.com/ACM1000/JobBoard/9f1e-22",
        "https://ats.rippling.com/desri/jobs/123": "https://ats.rippling.com/desri/jobs",
        "https://careers.cargurus.com/jobs/123?lang=en": "https://careers.cargurus.com/",
        "https://westmonroe.com/careers/job-details-students?gh_jid=6167513004": "https://westmonroe.com/careers",
    }
    for apply_url, expected in cases.items():
        assert job_search_url(apply_url)[0] == expected, apply_url
    for aggregator in ("https://jobright.ai/jobs/info/abc", "https://www.adzuna.com/details/123",
                       "https://www.linkedin.com/jobs/view/1"):
        assert job_search_url(aggregator) is None
    assert job_search_url("https://acme.com/about") is None


def test_hub_lists_unfetched_companies_with_the_best_link(client: TestClient, session: Session) -> None:
    applied = add_job(session, "Data Analyst", company="Wd Corp", rec="skip")
    applied.apply_url = "https://wdcorp.wd5.myworkdayjobs.com/en-US/External/job/NY/Data-Analyst_R1"
    session.add(JobStatus(job_id=applied.id, status="applied", applied_at=datetime.now(UTC)))
    only_aggregator = add_job(session, "Business Analyst", company="Quiet Co")  # Apply, aggregator link only
    only_aggregator.apply_url = "https://jobright.ai/jobs/info/xyz"
    looked_up = add_job(session, "Product Analyst", company="Looked Up")
    looked_up.company.careers_url = "https://lookedup.example/careers"
    fetched = add_job(session, "Data Analyst", company="Board Co")  # the app already pulls its board
    fetched.company.ats_type, fetched.company.ats_token = "greenhouse", "boardco"
    add_job(session, "Barista", company="Nobody Cares", rec="skip")
    add_job(session, "Analyst", company="JP Morgan Chase")
    add_job(session, "Associate", company="JPMorgan Chase")
    session.flush()

    links = [l for l in client.get("/api/hub").json() if l["group"] == "Careers to check"]
    by_name = {l["name"]: l for l in links}
    assert list(by_name)[0] == "Wd Corp"  # applications rank first
    assert by_name["Wd Corp"]["url"] == "https://wdcorp.wd5.myworkdayjobs.com/External"
    assert by_name["Wd Corp"]["note"].startswith("applied to 1")
    assert by_name["Quiet Co"]["url"] == web_search_url("Quiet Co")
    assert by_name["Looked Up"]["url"] == "https://lookedup.example/careers"
    assert "Board Co" not in by_name and "Nobody Cares" not in by_name
    jpm = [l for l in links if l["name"].replace(" ", "") == "JPMorganChase"]
    assert len(jpm) == 1 and jpm[0]["note"].startswith("2 open Apply/Maybe")
    assert session.query(Company).filter_by(name="Board Co").one().ats_type == "greenhouse"
