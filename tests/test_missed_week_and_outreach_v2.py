# -*- coding: utf-8 -*-
"""
tests/test_missed_week_and_outreach_v2.py
==========================================
Regression fixtures for the 2026-11-30 refresh:

  * Missed-weekly-snapshot recovery (one real 15-day interval, no fabricated
    intermediate week, correct weekly-pace normalisation, baseline and
    history preservation, correct chronological previous-folder selection).
  * Daily Outreach Operational Consistency V2 (one reply triage shared by
    Daily Outreach / Action Plan / Weekly Diagnosis, follow-up recency tiers,
    stable manual action IDs, no fabricated completed actions).
  * Market-fit guards, November month-end scoping, lazy-page payloads, privacy.

All names/companies/URLs are synthetic fixture data — not real contacts.

Run: python -m pytest tests/test_missed_week_and_outreach_v2.py -q
"""

import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import action_plan_progress as app  # noqa: E402
from src import daily_outreach as do  # noqa: E402
from src import weekly_kpi_delta as wkd  # noqa: E402
from src import weekly_snapshot_refresh as wsr  # noqa: E402
from src.export_public_dashboard_data import split_payload_into_pages  # noqa: E402

AS_OF = date(2026, 11, 30)


# ── fixtures ───────────────────────────────────────────────────────────────
def _lead(name, url, **kw):
    base = {
        "other_person_name": name, "other_person_profile_url": url,
        "company_clean": "Acme Nearshore", "position_clean": "Technical Recruiter",
        "persona": "Recruiter", "strategic_market": "LATAM_USD",
        "process_state": "WARM_RELATIONSHIP_NO_ACTIVE_ROLE",
        "response_queue_segment": "HIGH_VALUE_RECRUITER_REPLY",
        "recommended_response_timing": "THIS_WEEK",
        "conversation_recency_band": "AGING", "days_since_last_message": 60,
        "last_message_date": "2026-10-01", "last_sender_type": "me",
        "response_priority_score": 80, "sourcing_quality_segment": "HIGH_FIT_USD_REMOTE",
        "next_action_date": "2026-11-30", "sanitized_intent_label": "Generic acknowledgement",
        "message_angle": "Reply directly based on their last message.",
        "lead_category": "Warm reactivation",
    }
    base.update(kw)
    return base


def _payload(leads=(), untapped=(), usd=None):
    return {
        "meta": {"report_date": "2026-11-30"},
        "lead_reactivation": {"top_reactivation_contacts": list(leads),
                              "needs_my_response_confirmed": 1, "needs_my_response_likely": 3},
        "untapped_network": {"top_untapped_contacts": list(untapped), "summary": {}},
        "usd_contract_crm": usd or {},
        "weekly_history": [],
    }


def _empty_manual():
    return do.load_manual_activity(Path("does/not/exist.csv"))


def _nmr_payload():
    """Four 'Needs My Response' threads with different real urgency."""
    leads = [
        _lead("Urgent Ursula", "https://www.linkedin.com/in/u-urgent", needs_my_response=True,
              recommended_response_timing="TODAY", process_state="CV_REQUESTED",
              conversation_recency_band="CURRENT", days_since_last_message=3, last_sender_type="other",
              sanitized_intent_label="Asked for CV"),
        _lead("Active Ari", "https://www.linkedin.com/in/a-active", needs_my_response=True,
              response_queue_segment="ACTIVE_PROCESS_NEEDS_REPLY", process_state="INTERVIEW_PIPELINE",
              conversation_recency_band="CURRENT", days_since_last_message=6, last_sender_type="other"),
        _lead("Normal Noa", "https://www.linkedin.com/in/n-normal", needs_my_response=True),
        _lead("Courtesy Cleo", "https://www.linkedin.com/in/c-courtesy", needs_my_response=True,
              response_queue_segment="LOW_PRIORITY_COURTESY", recommended_response_timing="NO_ACTION_NEEDED",
              courtesy_only_flag=True),
    ]
    return _payload(leads)


# 1 ── missed-week recovery ─────────────────────────────────────────────────
def test_missed_week_recovered_as_single_observed_interval():
    p = wkd.build_observed_period("2026-11-15", "2026-11-30", 440, 385)
    assert p["available"] and p["period_days"] == 15
    assert p["period_weeks"] == 2.14
    assert p["is_multi_week"] is True
    assert p["data_coverage_status"] == "MULTI_WEEK_GAP_SINGLE_INTERVAL"
    assert p["removed_or_lost_estimate"] == 55
    assert "unobserved (not zero)" in p["coverage_note"]
    weekly = wkd.build_observed_period("2026-11-08", "2026-11-15", 205, 178)
    assert weekly["data_coverage_status"] == "WEEKLY" and weekly["coverage_note"] is None


# 2 ── no fabricated intermediate week ──────────────────────────────────────
def _history_row(n, cur, prev, days, gross, net):
    return {"available": True, "snapshot_number": n, "week_key": "week_4", "current_snapshot_date": cur,
            "previous_snapshot_date": prev, "period_days": days, "period_weeks": round(days / 7, 2),
            "gross_new_connections": gross, "net_connection_growth": net,
            "total_connections_previous": None}


def test_no_fabricated_intermediate_week(tmp_path, monkeypatch):
    hist = tmp_path / "hist.csv"
    monkeypatch.setattr(app, "HISTORY_CSV", hist)
    app.upsert_weekly_history(_history_row(19, "2026-11-15", "2026-11-08", 7, 205, 178))
    out = app.upsert_weekly_history(_history_row(20, "2026-11-30", "2026-11-15", 15, 440, 385))
    assert list(out["current_snapshot_date"]) == ["2026-11-15", "2026-11-30"]
    assert not any("2026-11-22" in str(v) or "2026-11-23" in str(v) for v in out.values.ravel())


# 3 ── 15-day pace normalisation ────────────────────────────────────────────
def test_fifteen_day_weekly_pace_uses_exact_divisor():
    period = app.compute_period({"weekly_evolution": {"current_snapshot_label": "2026-11-30",
                                                      "previous_snapshot_label": "2026-11-15"}})
    assert period["period_days"] == 15 and period["is_multi_week"]
    pace = app._pace_metrics(440, 20, 40, period)
    assert pace["weekly_pace_actual"] == round(440 / (15 / 7), 1) == 205.3
    # Period targets scale with the interval; a 15-day total is never judged
    # against a single 7-day target.
    assert pace["period_target_max"] == round(40 * 15 / 7, 1)


# 4 ── baseline + history preservation across reruns ───────────────────────
def test_history_rows_stay_byte_identical_and_rerun_is_idempotent(tmp_path, monkeypatch):
    hist = tmp_path / "hist.csv"
    hist.write_text(
        "﻿available,snapshot_number,current_snapshot_date,total_connections_previous\n"
        "True,18,2026-11-08,\n"
        "True,19,2026-11-15,14034\n", encoding="utf-8")
    monkeypatch.setattr(app, "HISTORY_CSV", hist)
    row = {"available": True, "snapshot_number": 20, "current_snapshot_date": "2026-11-30",
           "total_connections_previous": 14212}
    app.upsert_weekly_history(row)
    first = hist.read_text(encoding="utf-8")
    app.upsert_weekly_history(row)  # rerun
    second = hist.read_text(encoding="utf-8")
    assert first == second
    assert "True,19,2026-11-15,14034\n" in second  # not "14034.0"
    assert second.count("2026-11-30") == 1


def test_same_snapshot_rerun_never_overwrites_baseline(tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"snapshots": [{"snapshot_date": "2026-11-30"}]}), encoding="utf-8")
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    (outputs / "public_dashboard_data.json").write_text('{"meta": {"report_date": "2026-11-30"}}', encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text('{"meta": {"report_date": "2026-11-15"}}', encoding="utf-8")
    monkeypatch.setattr(wsr, "MANIFEST_PATH", manifest)
    monkeypatch.setattr(wsr, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(wsr, "PREVIOUS_BASELINE_JSON", baseline)
    monkeypatch.setattr(wsr, "DATA_PROCESSED_DIR", tmp_path)
    wsr.stash_previous_baseline("2026-11-30")
    assert "2026-11-15" in baseline.read_text(encoding="utf-8")


# 5 ── multiple real snapshots processed chronologically ───────────────────
def test_previous_folder_is_latest_strictly_earlier_snapshot(tmp_path, monkeypatch):
    for name in ("15-11", "22-11", "30-11", "data"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(wsr, "ROOT_DIR", tmp_path)
    # Processing the intermediate first must diff against 15-11, never 30-11.
    assert wsr.find_previous_snapshot_folder("22-11", 2026).name == "15-11"
    assert wsr.find_previous_snapshot_folder("30-11", 2026).name == "22-11"
    (tmp_path / "22-11").rmdir()
    assert wsr.find_previous_snapshot_folder("30-11", 2026).name == "15-11"


# 6 ── Daily Outreach == Action Plan == Weekly Diagnosis reply counts ───────
def test_reply_triage_is_shared_and_never_calls_raw_population_urgent():
    payload = _nmr_payload()
    out = do.build_daily_outreach(payload, _empty_manual(), as_of=AS_OF)
    t = out["reply_triage"]
    assert t["raw_needs_my_response"] == 4
    assert t["urgent_replies"] == 1 == out["kpis"]["urgent"]["count"]
    assert t["active_process_actions"] == 1
    assert t["nonurgent_reply_obligations"] == 1
    assert t["courtesy_low_priority"] == 1
    assert (t["urgent_replies"] + t["active_process_actions"] + t["nonurgent_reply_obligations"]
            + t["courtesy_low_priority"]) == t["raw_needs_my_response"]

    leads = app.build_lead_reactivation(payload, {}, {}, {"baseline_available": True, "period_weeks": 1}, t)
    assert leads["urgent_replies_current"] == t["urgent_replies"]
    assert leads["actionable_reply_obligations_current"] == 3

    text = wkd.reply_next_action_text(t, payload)
    assert "Reply to the 1 genuinely urgent conversation today" in text
    assert "Reply to the 4" not in text

    rec = app._reply_queue_phrase(leads)
    assert rec.startswith("1 urgent, 1 active-process and 1 non-urgent")


def test_report_date_anchors_as_of():
    out = do.build_daily_outreach(_nmr_payload(), _empty_manual())
    assert out["as_of_date"] == "2026-11-30"


# 7 ── stable, deduplicated manual action IDs ───────────────────────────────
def test_manual_log_has_unique_stable_action_ids(tmp_path):
    log = tmp_path / "log.csv"
    cols = do.OUTREACH_LOG_COLUMNS
    rows = [
        dict.fromkeys(cols, "") | {"date": "2026-11-28", "contact_name": "Noa Normal",
                                    "profile_url": "https://www.linkedin.com/in/n-normal/", "message_type": "FOLLOW_UP"},
        dict.fromkeys(cols, "") | {"date": "2026-11-28", "contact_name": "Noa Normal",
                                    "profile_url": "https://linkedin.com/in/n-normal", "message_type": "Follow-up sent"},
        dict.fromkeys(cols, "") | {"date": "2026-11-29", "contact_name": "Noa Normal",
                                    "profile_url": "https://linkedin.com/in/n-normal", "message_type": "FOLLOW_UP"},
    ]
    pd.DataFrame(rows, columns=cols).to_csv(log, index=False, encoding="utf-8-sig")
    m = do.load_manual_activity(log)
    assert len(m) == 2 and m["action_id"].is_unique
    key = do.identity_key("https://www.linkedin.com/in/n-normal", "Noa Normal", "")
    assert set(m["action_id"]) == {f"{do._short_id(key)}|2026-11-28|FOLLOW_UP",
                                   f"{do._short_id(key)}|2026-11-29|FOLLOW_UP"}
    # The public row carries the same IDs so the browser can skip logged ticks.
    out = do.build_daily_outreach(_nmr_payload(), m, as_of=AS_OF)
    row = next(r for r in out["rows"] if r["name"] == "Normal Noa")
    assert sorted(row["manual"]["aids"]) == sorted(m["action_id"])


# 8 ── no fabricated completed actions ──────────────────────────────────────
def test_completed_actions_never_fabricated(tmp_path):
    out = do.build_daily_outreach(_nmr_payload(), _empty_manual(), as_of=AS_OF)
    assert out["summary"]["completed_this_week"] is None
    assert out["summary"]["completed_today"] is None
    assert not any(r.get("ev") == "manual" for r in out["rows"])
    # A recruiter-side outcome is not an action I completed.
    log = tmp_path / "log.csv"
    cols = do.OUTREACH_LOG_COLUMNS
    pd.DataFrame([dict.fromkeys(cols, "") | {"date": "2026-11-30", "contact_name": "Noa Normal",
                                             "profile_url": "https://linkedin.com/in/n-normal",
                                             "message_type": "RECRUITER_REPLIED"}],
                 columns=cols).to_csv(log, index=False, encoding="utf-8-sig")
    out2 = do.build_daily_outreach(_nmr_payload(), do.load_manual_activity(log), as_of=AS_OF)
    assert out2["summary"]["completed_today"] == 0


# 9 ── follow-up recency tiers ──────────────────────────────────────────────
def test_followup_recency_tiers():
    assert do.followup_tier(48, "ACTIVE_OPPORTUNITY", "") == "FOLLOW_UP_NOW"
    assert do.followup_tier(120, "WARM_RELATIONSHIP_NO_ACTIVE_ROLE", "Warm reactivation") == "THIS_MONTH"
    assert do.followup_tier(250, "WARM_RELATIONSHIP_NO_ACTIVE_ROLE", "Warm reactivation") == "KEEP_WARM"
    assert do.followup_tier(60, "SOFT_CLOSED_KEEP_WARM", "") == "KEEP_WARM"
    assert do.followup_tier(120, "", "Dormant warm") == "KEEP_WARM"


# 10 ── old soft-closed leads are not prioritised ───────────────────────────
def test_old_soft_closed_lead_is_keep_warm_not_due_now():
    leads = [
        _lead("Recent Rita", "https://www.linkedin.com/in/r-recent", days_since_last_message=40,
              last_message_date="2026-10-21"),
        _lead("Old Olga", "https://www.linkedin.com/in/o-old", days_since_last_message=260,
              last_message_date="2026-03-15", conversation_recency_band="HISTORICAL",
              lead_category="Dormant warm"),
    ]
    out = do.build_daily_outreach(_payload(leads), _empty_manual(), as_of=AS_OF)
    rita = next(r for r in out["rows"] if r["name"] == "Recent Rita")
    olga = next(r for r in out["rows"] if r["name"] == "Old Olga")
    assert rita["fu_tier"] == "FOLLOW_UP_NOW" and olga["fu_tier"] == "KEEP_WARM"
    assert rita["score"] > olga["score"]
    assert out["kpis"]["followup_due"]["count"] == 1
    assert out["kpis"]["keep_warm"]["count"] == 1
    assert out["followup_triage"]["follow_up_now_due"] == 1


# 11 ── USD remote-fit preserved ────────────────────────────────────────────
def test_usd_remote_fit_preserved():
    out = do.build_daily_outreach(_payload([_lead("Fit Fay", "https://www.linkedin.com/in/f-fit")]),
                                  _empty_manual(), as_of=AS_OF)
    row = out["rows"][0]
    assert row["usd"] is True and "high_fit_usd" in row["tags"] and row["cat"] == "USD_FOLLOWUP"


# 12 ── Mexican recruiter without geographic prejudice ──────────────────────
def test_mexican_recruiter_not_penalised_without_evidence():
    mx = _lead("Mex Mateo", "https://www.linkedin.com/in/m-mx", company_clean="Talento Monterrey",
               position_clean="Reclutador TI")
    blocked = _lead("Local Lupe", "https://www.linkedin.com/in/l-local", company_clean="Talento Monterrey",
                    mexico_local_only_flag=True)
    out = do.build_daily_outreach(_payload([mx, blocked]), _empty_manual(), as_of=AS_OF)
    names = {r["name"] for r in out["rows"]}
    assert "Mex Mateo" in names           # no downgrade for being in Mexico
    assert "Local Lupe" not in names      # only explicit local-only evidence blocks


# 13 ── untapped activation consistency ─────────────────────────────────────
def test_contacted_person_leaves_first_outreach_queue():
    url = "https://www.linkedin.com/in/t-talked"
    untapped = [{"full_name": "Talked Tom", "profile_url": url, "company_clean": "Bridge",
                 "position_clean": "IT Recruiter", "persona": "Recruiter",
                 "opportunity_bucket": "GLOBAL_STAFFING", "contact_history_status": "NEVER_CONTACTED_CONFIRMED",
                 "untapped_execution_score": 90, "untapped_activation_potential_score": 90,
                 "untapped_outreach_score": 90, "days_connected": 400}]
    out = do.build_daily_outreach(_payload([_lead("Talked Tom", url)], untapped), _empty_manual(), as_of=AS_OF)
    row = next(r for r in out["rows"] if r["name"] == "Talked Tom")
    assert "FIRST_OUTREACH" not in row["q"] and "nc_recruiter" not in row["tags"]


# 14 ── November month-end scoping ──────────────────────────────────────────
def test_only_november_events_count_as_this_months_inbound():
    usd = {"opportunity_history": {"inbound_opportunities": [
        {"profile_url": "https://www.linkedin.com/in/n-nov", "event_month": "2026-11"},
        {"profile_url": "https://www.linkedin.com/in/o-oct", "event_month": "2026-10"},
        {"profile_url": "https://www.linkedin.com/in/d-dec", "event_month": "2026-12"},
    ]}}
    _by_url, inbound = do._monthly_index(usd, AS_OF)
    assert set(inbound) == {do.normalize_url("https://www.linkedin.com/in/n-nov")}


# 15 ── lazy-loaded page payload compatibility ──────────────────────────────
def test_triage_reaches_overview_and_daily_pages():
    payload = _nmr_payload()
    do_out = do.build_daily_outreach(payload, _empty_manual(), as_of=AS_OF)
    payload["daily_outreach"] = do_out
    payload["lead_reactivation"]["operational_triage"] = {
        k: v for k, v in do_out["reply_triage"].items() if k != "definitions"}
    manifest, pages = split_payload_into_pages(payload)
    ot = pages["overview"]["lead_reactivation_summary"]["operational_triage"]
    assert ot["urgent_replies"] == do_out["kpis"]["urgent"]["count"]
    assert pages["daily"]["daily_outreach"]["reply_triage"]["raw_needs_my_response"] == 4
    assert "meta" in manifest


# 16 ── no private information in public payloads ───────────────────────────
def test_public_daily_outreach_has_no_private_fields(tmp_path):
    log = tmp_path / "log.csv"
    cols = do.OUTREACH_LOG_COLUMNS
    pd.DataFrame([dict.fromkeys(cols, "") | {
        "date": "2026-11-29", "contact_name": "Noa Normal", "profile_url": "https://linkedin.com/in/n-normal",
        "message_type": "FOLLOW_UP", "notes_private": "SECRET-NOTE salary 9999 call me +55 11 91234-5678"}],
        columns=cols).to_csv(log, index=False, encoding="utf-8-sig")
    out = do.build_daily_outreach(_nmr_payload(), do.load_manual_activity(log), as_of=AS_OF)
    blob = json.dumps(out, ensure_ascii=False)
    assert "SECRET-NOTE" not in blob and "91234" not in blob and "notes_private\"" not in blob
    for r in out["rows"]:
        for aid in (r.get("manual") or {}).get("aids", []):
            assert "linkedin" not in aid and "@" not in aid
