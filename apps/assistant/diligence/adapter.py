"""ClinicalTrials.gov API-v2 adapter with one fixed public network boundary."""

from __future__ import annotations

import json
import re
from urllib.parse import quote, quote_plus

from core import safe_fetch


API_ROOT = "https://clinicaltrials.gov/api/v2/studies"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
STARTER_NCT_IDS = (
    "NCT06619860", "NCT07221344", "NCT06911112", "NCT06672237", "NCT05299658", "NCT06976268",
)


class TrialError(ValueError):
    """A safe, user-facing failure while validating or loading a trial."""


def normalize_nct_id(value):
    nct_id = str(value or "").strip().upper()
    if not re.fullmatch(r"NCT\d{8}", nct_id):
        raise TrialError("Enter an NCT ID in the form NCT12345678.")
    return nct_id


def _text(value):
    return " ".join(str(value or "").split())


def _items(values, *keys):
    out = []
    for value in values or []:
        if isinstance(value, str):
            item = _text(value)
        else:
            item = _text(next((value.get(key) for key in keys if value.get(key)), ""))
        if item and item not in out:
            out.append(item)
    return out


def normalize_trial(payload, expected_nct_id=None):
    """Reduce an API-v2 study to the stable fields Dieter reads and snapshots."""
    try:
        protocol = payload["protocolSection"]
        identity = protocol["identificationModule"]
    except (KeyError, TypeError) as exc:
        raise TrialError("ClinicalTrials.gov returned an incomplete study.") from exc
    nct_id = normalize_nct_id(identity.get("nctId"))
    if expected_nct_id and nct_id != normalize_nct_id(expected_nct_id):
        raise TrialError("ClinicalTrials.gov returned a different study.")
    status = protocol.get("statusModule") or {}
    design = protocol.get("designModule") or {}
    contacts = protocol.get("contactsLocationsModule") or {}
    arms = protocol.get("armsInterventionsModule") or {}
    outcomes = protocol.get("outcomesModule") or {}
    enrollment = design.get("enrollmentInfo") or {}
    sponsor = (contacts.get("overallOfficials") or [{}])[0].get("affiliation", "")
    sponsor = (protocol.get("sponsorCollaboratorsModule") or {}).get("leadSponsor", {}).get("name") or sponsor
    interventions = []
    for intervention in arms.get("interventions") or []:
        name = _text(intervention.get("name"))
        kind = _text(intervention.get("type"))
        interventions.append(f"{name} ({kind})" if name and kind else name)
    phases = design.get("phases") or []
    return {
        "nct_id": nct_id,
        "title": _text(identity.get("briefTitle") or identity.get("officialTitle")),
        "official_title": _text(identity.get("officialTitle")),
        "sponsor": _text(sponsor),
        "conditions": _items((protocol.get("conditionsModule") or {}).get("conditions")),
        "interventions": [item for item in interventions if item],
        "arms": _items(arms.get("armGroups"), "label"),
        "primary_endpoints": _items(outcomes.get("primaryOutcomes"), "measure"),
        "secondary_endpoints": _items(outcomes.get("secondaryOutcomes"), "measure"),
        "phase": ", ".join(_text(item).replace("PHASE", "Phase ") for item in phases),
        "enrollment": enrollment.get("count"),
        "status": _text(status.get("overallStatus")).replace("_", " ").title(),
        "primary_completion": _text((status.get("primaryCompletionDateStruct") or {}).get("date")),
        "source_updated": _text((status.get("studyFirstPostDateStruct") or {}).get("date")),
    }


def fetch_trial(nct_id, fetch=safe_fetch.fetch):
    """Fetch exactly one validated NCT record; callers may inject a no-network test fetcher."""
    nct_id = normalize_nct_id(nct_id)
    url = f"{API_ROOT}/{nct_id}"
    try:
        raw = fetch(url, max_bytes=MAX_RESPONSE_BYTES, content_types=("application/json",), timeout=15,
                    max_redirects=0)
        payload = json.loads(raw.decode("utf-8"))
    except (safe_fetch.FetchError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TrialError("ClinicalTrials.gov is temporarily unavailable. Saved trials are still available.") from exc
    if not isinstance(payload, dict):
        raise TrialError("ClinicalTrials.gov returned an incomplete study.")
    return normalize_trial(payload, nct_id)


def research_links(trial):
    """Four public research links built from a validated NCT ID or URL-encoded search terms; never fetched."""
    nct_id = normalize_nct_id(trial.get("nct_id"))
    drug = _text((trial.get("interventions") or [""])[0]).split(" (")[0]
    condition = _text((trial.get("conditions") or [""])[0])
    sponsor = _text(trial.get("sponsor"))
    pubmed_terms = " ".join(part for part in (drug, condition) if part) or nct_id
    return [
        {"label": "ClinicalTrials.gov record", "url": f"https://clinicaltrials.gov/study/{nct_id}"},
        {"label": "PubMed: this trial", "url": f"https://pubmed.ncbi.nlm.nih.gov/?term={quote_plus(nct_id)}"},
        {"label": "PubMed: drug and condition",
         "url": f"https://pubmed.ncbi.nlm.nih.gov/?term={quote_plus(pubmed_terms)}"},
        {"label": "SEC filings: sponsor", "url": "https://www.sec.gov/edgar/search/#/q=" + quote(sponsor or nct_id, safe="")},
    ]


def runway_months(cash_m, quarterly_burn_m):
    """Months of cash at the current burn: cash / quarterly burn * 3; None unless burn is positive."""
    if cash_m is None or quarterly_burn_m is None or quarterly_burn_m <= 0 or cash_m < 0:
        return None
    return cash_m / quarterly_burn_m * 3
