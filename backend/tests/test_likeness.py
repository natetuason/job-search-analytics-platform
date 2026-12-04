"""Likeness to my applications, and the home-page company sections built on it."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.likeness import (
    LIKE_MIN, Application, Profile, build_profile, likeness, load_families, refresh_likeness, title_similarity, title_words,
)
from app.models import Company, JobLikeness, JobStatus
from tests.test_api import REPO, add_job, client  # noqa: F401  (client is a fixture)

CONFIG = REPO / "config"
FAMILIES = load_families(CONFIG)


def applied(session: Session, title: str, company: str = "Acme", **over):
    job = add_job(session, title, company=company, **over)
    session.add(JobStatus(job_id=job.id, status="applied", applied_at=datetime.now(UTC)))
    session.flush()
    return job


def test_title_words_normalize_and_drop_filler() -> None:
    assert title_words("Associate, S&O - New Grad 2027") == {"associate", "strategy", "operations"}
    assert title_words("APM") == {"associate", "product", "manager"}
    assert title_similarity(title_words("Product Analyst"), title_words("Product Analyst I")) == 1.0
    assert title_similarity(title_words("Data Analyst"), title_words("Barista")) == 0.0


def test_likeness_rewards_title_family_early_career_and_location() -> None:
    apps = [Application(i, t, "Acme", title_words(t)) for i, t in
            enumerate(["Product Analyst", "Data Analyst", "Associate Product Manager, New Grad"])]
    profile = Profile(apps, family_counts=__import__("collections").Counter(
        {"data/business analyst": 2, "product/APM": 1}), early_career=3,
        location_counts=__import__("collections").Counter({"preferred": 3}))
    close = likeness("Product Analyst I", True, "preferred", profile, FAMILIES)
    far = likeness("Warehouse Associate", False, "other", profile, FAMILIES)
    assert close.score == 100.0 and close.like.title == "Product Analyst"
    assert close.reasons[0] == "Title like your application to Product Analyst at Acme"
    assert far.score < 30
    # Nothing to compare with yet: no likeness at all.
    assert likeness("Product Analyst", True, "preferred", Profile([], {}, 0, {}), FAMILIES).score == 0.0


def test_applications_without_a_location_dont_dilute_location(session: Session) -> None:
    applied(session, "Data Analyst")  # New York, preferred
    applied(session, "Product Analyst", location=None, loc_class="other")  # added from an email, no location
    profile = build_profile(session, FAMILIES)
    assert profile.size == 2 and dict(profile.location_counts) == {"preferred": 1}


def test_refresh_skips_tracked_senior_intern_and_abroad(session: Session) -> None:
    applied(session, "Product Analyst")
    applied(session, "Data Analyst")
    good = add_job(session, "Product Analyst II", company="Beta")
    skipped = add_job(session, "Product Analyst", company="Gamma")
    session.add(JobStatus(job_id=skipped.id, status="skipped"))
    senior = add_job(session, "Senior Product Analyst", company="Beta")
    intern = add_job(session, "Product Analyst Intern", company="Beta")
    abroad = add_job(session, "Product Analyst", company="Delta", loc_class="foreign")
    session.flush()
    refresh_likeness(session, CONFIG)
    stored = {lk.job_id: lk for lk in session.query(JobLikeness)}
    assert good.id in stored and float(stored[good.id].score) >= LIKE_MIN
    assert not {skipped.id, senior.id, intern.id, abroad.id} & stored.keys()


def test_jobs_list_like_filter_sort_and_label(client: TestClient, session: Session) -> None:
    mine = applied(session, "Product Analyst", company="Acme Analytics")
    similar = add_job(session, "Product Analyst", company="Beta", rec="skip", score=40)
    add_job(session, "Barista", company="Beta", rec="skip", score=90)
    refresh_likeness(session, CONFIG)
    body = client.get("/api/jobs", params={"rec": "apply,maybe,skip", "like": "true", "sort": "like",
                                           "status": "new"}).json()
    assert [j["id"] for j in body["items"]] == [similar.id]
    lk = body["items"][0]["likeness"]
    assert lk["strong"] and lk["like"] == {"id": mine.id, "title": "Product Analyst", "company": "Acme Analytics"}


def test_radar_more_at_and_keep_eyes_on(client: TestClient, session: Session, tmp_path: Path) -> None:
    applied(session, "Product Analyst", company="Acme Analytics")
    more = add_job(session, "Product Analyst, Growth", company="Acme Analytics", rec="skip", score=50)
    # Looks nothing like my application, but it's an early-career program the scorer recommends.
    program = add_job(session, "Capital Markets Specialist I (2027 Early Career Program)", company="Acme Analytics",
                      is_early_career_program=True)
    applied(session, "Clearing Risk Analyst", company="Lonely")  # nothing else open there
    add_job(session, "Software Engineer", company="Acme Analytics")  # off-target: never "more at"
    # Quiet company: two past Apply roles, both closed now.
    for title in ("Data Analyst", "Strategy Associate"):
        add_job(session, title, company="Quiet", is_active=False, expired_at=datetime.now(UTC) - timedelta(days=3))
    careers = tmp_path / "careers.yaml"
    careers.write_text("Quiet:\n  careers: https://quiet.example/careers\n  early_careers: https://quiet.example/grads\n"
                       "  checked: 2026-12-01\n")
    refresh_likeness(session, CONFIG, tmp_path)
    body = client.get("/api/radar").json()
    acme = next(c for c in body["more_at"] if c["company"] == "Acme Analytics")
    assert [r["id"] for r in acme["roles"]] == [program.id, more.id]
    assert acme["roles"][1]["like"] == "Product Analyst"
    assert "Lonely" not in {c["company"] for c in body["more_at"]}
    assert "Lonely" in {c["company"] for c in body["keep_eyes_on"]}
    quiet = next(c for c in body["keep_eyes_on"] if c["company"] == "Quiet")
    assert quiet["past_roles"] == 2 and quiet["applied"] == 0
    assert quiet["careers"]["early_careers"] == "https://quiet.example/grads"
    assert session.query(Company).filter_by(name="Quiet").one().careers_checked_at == date(2026, 12, 1)
    # A company with a matching open role isn't "keep your eyes on".
    assert "Acme Analytics" not in {c["company"] for c in body["keep_eyes_on"]}


def test_job_detail_lists_more_at_company(client: TestClient, session: Session) -> None:
    applied(session, "Product Analyst", company="Acme Analytics")
    job = add_job(session, "Product Analyst, Payments", company="Acme Analytics")
    other = add_job(session, "Product Analyst, Checkout", company="Acme Analytics")
    program = add_job(session, "Internal Auditor I (2027 Early Career Program)", company="Acme Analytics",
                      is_early_career_program=True)
    refresh_likeness(session, CONFIG)
    body = client.get(f"/api/jobs/{job.id}").json()
    assert [r["id"] for r in body["more_at_company"]] == [program.id, other.id]
    assert body["likeness"]["strong"], body["likeness"]
    assert body["careers"] is None, body["careers"]


def test_for_you_sort_boosts_jobs_like_mine(client: TestClient, session: Session) -> None:
    applied(session, "Product Analyst", company="Acme Analytics")
    like = add_job(session, "Product Analyst", company="Beta", score=78)
    unlike = add_job(session, "Warehouse Associate", company="Beta", score=80)
    refresh_likeness(session, CONFIG)
    ids = [j["id"] for j in client.get("/api/jobs", params={"status": "new"}).json()["items"]]
    assert ids.index(like.id) < ids.index(unlike.id)  # default sort is "Best for you"
    ids = [j["id"] for j in client.get("/api/jobs", params={"status": "new", "sort": "score"}).json()["items"]]
    assert ids.index(unlike.id) < ids.index(like.id)
