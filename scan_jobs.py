#!/usr/bin/env python3
"""Scan for remote Sales/Solutions Engineer and TAM-type roles open to someone in Denver,
paying $100k+ (top of range) with no individual sales quota. Run it manually whenever you like.

Sources: Himalayas search API, company job boards on Greenhouse/Ashby/Lever, RemoteOK, Remotive.
Standard library only. Run:  python3 -I scan_jobs.py [--open] [--dry-run] [--no-notify] [--validate]

  --open       open report.html in the browser when the scan finishes
  --dry-run    fetch and filter, print results; don't notify or update seen.json/report
  --no-notify  normal run without the desktop popup
  --validate   re-check every company in companies.json against all three job board systems
"""
import html
import json
import os
import re
import shutil
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
SECRETS = HERE / "secrets.json"          # not in git: {"himalayas_api_key": "..."}
SEED = HERE / "companies_seed.json"      # in git: starting list of company board names
COMPANIES = HERE / "companies.json"      # not in git: seed + validated/discovered boards (changes every run)
SEEN = HERE / "seen.json"
LOG = HERE / "scan.log"
REPORT = HERE / "report.html"
TEMPLATE = HERE / "report_template.html"  # in git: the interactive page; scan data is filled in
TRACKER = HERE / "tracker.json"           # not in git: your statuses, notes, hidden roles and page settings
SERVE_PORT = 8765
UA = {"User-Agent": "personal-job-scan/1.0"}

# ---------------------------------------------------------------- filters (pure functions)

TITLE_RE = re.compile(
    r"\b(sales|solutions?|customer|implementation|partner|pre-?sales|technical|field sales)"
    r"\s+(engineer|architect|consultant)s?\b"
    r"|\bsolutions? integration engineer|\bsales field engineer"
    r"|technical account manager|customer success engineer|sales engineering\b(?!\s+manager)", re.I)
SKIP_TITLE_RE = re.compile(
    r"\b(director|head of|vp|svp|vice president|chief|intern|internship|account executive|sdr|bdr|recruiter"
    r"|sales representative|apprentice|leader|forward[- ]deployed|mechanical|electrical design|software engineer)\b", re.I)
MANAGER_RE = re.compile(r"\bmanager\b", re.I)
# Title words that tie a "remote" role to a region that doesn't include Colorado.
REGION_EXCLUDE_RE = re.compile(
    r"\b(east(ern)?|north ?east|south ?east|mid-?atlantic|new england|mid-?west|great lakes|tola|pacific northwest|pnw|pac ?nw"
    r"|southern california|socal|norcal|northern california|gulf|tri-?state|carolinas|florida|texas"
    r"|west coast|east coast)\b", re.I)


def title_ok(title, skip_levels=()):
    if not TITLE_RE.search(title) or SKIP_TITLE_RE.search(title):
        return False
    if skip_levels and re.search(r"\b(" + "|".join(map(re.escape, skip_levels)) + r")\b", title, re.I):
        return False
    # "Technical Account Manager" is an IC role; any other "manager" is people management.
    return not MANAGER_RE.search(re.sub(r"technical account manager", "", title, flags=re.I))


def title_location_ok(title):
    """Titles like 'Sales Engineer - Seattle', '(SF/NYC, Hybrid)', '- APAC', '- East' aren't Denver-remote."""
    if HYBRID_ONSITE_RE.search(title) or REGION_EXCLUDE_RE.search(title):
        return False
    if NON_US_RE.search(title):
        return False
    low = title.lower()
    if COLORADO_RE.search(low):
        return True
    places = re.findall(r"[-–—,(]\s*([^-–—,()]+)", title)
    for p in places:
        for tok in location_tokens(p):
            if classify_token(tok) == "other_us":
                return False
    for m in METROS | STATE_NAMES | {"sf", "nyc", "la"}:
        if re.search(r"\b" + re.escape(m) + r"\b", low):
            return False
    return True


HYBRID_DESC_RE = re.compile(
    r"\bhybrid (role|position|schedule|work|model|arrangement)|\b\d\s*(days?|x) (a|per|each) week (in|at|from) (the|our|an?)\s*(office|hq)"
    r"|\bin[- ]office \d|\bthis (role|position) is (based )?(in|on)[- ]site\b|\bnot (a )?remote\b|\bnot eligible for remote", re.I)
def hybrid_required(desc):
    """True if the posting says *this* role is hybrid/onsite. Ignores company boilerplate such as
    "whether they are working on-site, in a hybrid model, or fully remotely"."""
    for m in HYBRID_DESC_RE.finditer(desc or ""):
        start = max(desc.rfind(".", 0, m.start()), desc.rfind("!", 0, m.start())) + 1
        end = desc.find(".", m.end())
        sentence = desc[start:end if end != -1 else len(desc)].lower()
        if "remote" in sentence and not re.search(r"\bnot (a )?remote|\bnot eligible for remote", sentence):
            continue  # mentions remote work as an option in the same breath: boilerplate, not a requirement
        return True
    return False


RESIDE_RE = re.compile(r"\b(must|should|required to|need to) (live|reside|be (?:located|based)) (in|within|near|in or near) ([^.;]{0,90})", re.I)
# Softer phrasings, e.g. Jamf: "available to individuals residing in the Midwest Territory areas",
# "only able to consider applicants who are currently based in the Midwest".
RESIDE2_RE = re.compile(r"\b(?:individuals|candidates|applicants|people|those)\b[^.;]{0,40}?\b(?:residing|currently (?:based|located|residing)|who (?:live|reside|are based|are located))"
                        r" (?:in|within) (?:the )?([^.;]{0,80})", re.I)


def _restricted_place(where):
    """True if a 'must live in X' phrase names somewhere that excludes Colorado."""
    where = where.lower()
    # "the US except the SF Bay Area, NYC..." lists *excluded* places; only the part before "except" is the allowed area.
    where = re.split(r"\b(?:except|excluding|other than|outside of)\b", where)[0]
    if COLORADO_RE.search(where) or re.search(r"\b(united states|the us|us|the u\.s|usa|u\.s\.|continental|contiguous|lower 48|one of the following|any of)\b", where):
        return False
    return bool(REGION_EXCLUDE_RE.search(where) or re.search(r"\b(commut|driving distance|miles of)\b", where)
                or any(re.search(r"\b" + re.escape(x) + r"\b", where) for x in METROS | STATE_NAMES))


TZ_NAMES = r"(?:eastern|central|mountain|pacific|est|edt|cst|cdt|mst|mdt|pst|pdt|et|ct|mt|pt)"
TZ_RESTRICT_RE = re.compile(
    r"\b(?:within|in|based in|located in|reside in|live in|work(?:ing)? in|aligned (?:to|with))\s+(?:the\s+|a\s+)?(?:US\s+)?"
    r"(" + TZ_NAMES + r"(?:\s*(?:,|/|or|and|&)\s*(?:the\s+)?" + TZ_NAMES + r")*)\s+(?:time\s*zones?|tz)\b([^.]{0,25})", re.I)
TZ_ONLY_RE = re.compile(r"\b(?:only|required|must)\b", re.I)


def timezone_ok(desc):
    """False if the posting limits candidates to US time zones that exclude Mountain Time (Denver)."""
    for m in TZ_RESTRICT_RE.finditer(desc or ""):
        zones = m.group(1).lower()
        before = desc[max(0, m.start() - 40):m.start()].lower()
        if not (TZ_ONLY_RE.search(m.group(2)) or re.search(r"\b(?:must|only|required)\b", before)):
            continue  # just a mention ("we span time zones"), not a restriction
        if re.search(r"\b(?:mountain|mst|mdt|mt)\b", zones):
            continue
        return False
    return True


def description_location_ok(desc):
    if not desc:
        return True
    if not timezone_ok(desc):
        return False
    if hybrid_required(desc) or CO_EXCLUDED_RE.search(desc):
        return False
    # e.g. Zapier lists "NAMER" but the description says "Location: Remote Canada"
    m = re.search(r"\blocation:\s*remote\s*[-,(]?\s*([A-Za-z .]{2,40})", desc, re.I)
    if m and NON_US_RE.search(m.group(1)) and not US_IN_LOC_RE.search(m.group(1)):
        return False
    for m in RESIDE_RE.finditer(desc):
        if _restricted_place(m.group(4)):
            return False
    for m in RESIDE2_RE.finditer(desc):
        if _restricted_place(m.group(1)):
            return False
    return True


INDIVIDUAL_COMMISSION_RE = re.compile(
    r"commission[^.]{0,160}\bindividual (?:performance|targets?|results|attainment)"
    r"|\bindividual (?:sales )?targets?\b", re.I)


US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas",
    "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia"}
STATE_NAMES = set(US_STATES.values())
METROS = {"seattle", "chicago", "dallas", "houston", "austin", "boston", "san francisco", "bay area", "nyc",
          "new york city", "los angeles", "san diego", "atlanta", "miami", "phoenix", "portland", "philadelphia",
          "san jose", "san mateo", "palo alto", "mountain view", "washington dc", "detroit", "minneapolis",
          "nashville", "raleigh", "charlotte", "salt lake city", "las vegas", "pittsburgh", "st. louis",
          "kansas city", "columbus", "cincinnati", "cleveland", "tampa", "orlando", "sunnyvale", "oakland",
          "brooklyn", "irvine", "sacramento", "baltimore", "indianapolis", "milwaukee", "omaha"}
COLORADO_RE = re.compile(r"\b(colorado|denver|boulder|aurora|lakewood|englewood|centennial|golden|broomfield"
                         r"|littleton|westminster|arvada|front range)\b", re.I)
NATIONAL_RE = re.compile(r"\b(us|usa|u\.s\.a?\.?|united states|north america|namer|amer|americas|anywhere"
                         r"|worldwide|global|nationwide)\b", re.I)
NON_US_RE = re.compile(
    r"\b(uk|united kingdom|england|london|emea|europe|apac|asia|latam|canada|toronto|vancouver|montreal|mexico"
    r"|brazil|india|bangalore|bengaluru|germany|berlin|munich|france|paris|spain|madrid|italy|netherlands"
    r"|amsterdam|ireland|dublin|poland|portugal|lisbon|sweden|denmark|norway|finland|switzerland|austria"
    r"|belgium|israel|tel aviv|uae|dubai|saudi|singapore|japan|tokyo|korea|seoul|china|hong kong|taiwan"
    r"|australia|sydney|melbourne|new zealand|philippines|manila|vietnam|indonesia|malaysia|thailand"
    r"|pakistan|islamabad|lahore|colombia|bogota|argentina|buenos aires|chile|peru|costa rica|south africa"
    r"|nigeria|kenya|egypt|turkey|romania|ukraine|czech|hungary|greece|dach|nordics|benelux|anz)\b", re.I)
US_IN_LOC_RE = re.compile(r"\b(us|usa|united states|u\.s\.)\b", re.I)
REMOTE_RE = re.compile(r"\b(remote|anywhere|distributed|work from home|wfh)\b", re.I)
HYBRID_ONSITE_RE = re.compile(r"\b(hybrid|on-?site|in[- ]office)\b", re.I)
CO_EXCLUDED_RE = re.compile(
    r"(exclud\w*|except(?:ing)?|not (?:open|available|eligible|able to hire)\w*|cannot (?:hire|employ)|unable to"
    r" (?:hire|employ)|outside of)[^.]{0,160}\b(colorado|denver)\b", re.I)


def location_tokens(loc):
    """Split a location string into place tokens, dropping 'Remote' prefixes."""
    parts = re.split(r"[;|•/\n]|\s+-\s+|,\s*|\bor\b|\band\b", loc or "")
    out = []
    for p in parts:
        p = re.sub(r"\b(remote|hybrid|in[- ]office|on-?site|select locations|locations?)\b[:\s-]*", " ", p, flags=re.I)
        p = re.sub(r"[()]", " ", p).strip(" .:-")
        if p:
            out.append(p)
    return out


def classify_token(tok):
    t = tok.strip().lower()
    if COLORADO_RE.search(t) or t.upper() == "CO":
        return "colorado"
    if NON_US_RE.search(t) and not US_IN_LOC_RE.search(t):
        return "foreign"
    if NATIONAL_RE.fullmatch(t) or NATIONAL_RE.fullmatch(t.replace(".", "")):
        return "national"
    if tok.strip().upper() in US_STATES or t in STATE_NAMES or t in METROS:
        return "other_us"
    if re.fullmatch(r".*\b[A-Z]{2}\b.*", tok.strip()) and any(w.upper() in US_STATES for w in re.findall(r"\b[A-Z]{2}\b", tok)):
        return "other_us"  # e.g. "San Mateo, CA"
    if NATIONAL_RE.search(t):
        return "national"
    return "other"


def location_ok(loc, remote_flag=None, description=""):
    """Return (ok, note). remote_flag: True/False if the source states it, else None (infer from text)."""
    text = loc or ""
    if remote_flag is False:
        return False, ""
    if remote_flag is None:
        if not REMOTE_RE.search(text):
            return False, ""
        # "Remote" alongside hybrid/onsite wording for the same posting: treat as not fully remote
        if HYBRID_ONSITE_RE.search(text) and not re.search(r"remote\s*[-,:]?\s*(us|usa|united states)", text, re.I):
            return False, ""
    if description and CO_EXCLUDED_RE.search(description):
        return False, ""
    # Judge each listed location (";"-separated) on its own. In "California, USA, Remote" the "USA" only
    # names the country of the state, so the entry is California-only; an entry counts as US-wide only
    # when it contains no specific state/metro.
    entries = [e for e in re.split(r"[;|•\n]", text) if e.strip()]
    if not entries:
        return True, ""
    verdicts = []
    for e in entries:
        kinds = [classify_token(t) for t in location_tokens(e)]
        if not kinds:
            verdicts.append("national")  # bare "Remote"
        elif "colorado" in kinds:
            verdicts.append("colorado")
        elif "other_us" in kinds:
            verdicts.append("other_us")
        elif "national" in kinds:
            verdicts.append("national")
        elif "foreign" in kinds:
            verdicts.append("foreign")
        else:
            verdicts.append("other")
    if "colorado" in verdicts:
        return True, ""
    if "national" in verdicts:
        if "other_us" in verdicts:
            return True, "lists specific locations — confirm Colorado is OK"
        return True, ""
    if "other_us" in verdicts or "foreign" in verdicts:
        return False, ""  # restricted to specific states/metros without Colorado, or non-US
    return True, "unclear location — confirm"


def himalayas_location_ok(restrictions, description=""):
    if description and CO_EXCLUDED_RE.search(description):
        return False, ""
    if not restrictions:
        return True, ""
    names = [r.lower() for r in restrictions]
    return ("united states" in names or "usa" in names), ""


MONEY_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kKmMbB](?![a-z]))?")
HOURLY_CTX = re.compile(r"(/\s*h(ou)?r|per hour|an hour|hourly)", re.I)
BIG_CTX = re.compile(r"^\s*(million|billion|m\b|bn\b|b\b)", re.I)


def pay_from_text(text):
    """Return max annual USD figure found in text, or None."""
    best = None
    for m in MONEY_RE.finditer(text or ""):
        num, suf = m.group(1), (m.group(2) or "").lower()
        if suf in ("m", "b"):
            continue
        tail = text[m.end():m.end() + 25]
        if BIG_CTX.match(tail):
            continue
        v = float(num.replace(",", ""))
        if suf == "k":
            v *= 1000
        if 15 <= v <= 400 and HOURLY_CTX.search(text[m.end():m.end() + 40]):
            v *= 2080
        if 20000 <= v <= 1500000:
            best = v if best is None else max(best, v)
    return best


def annualize(value, period):
    if value is None:
        return None
    p = (period or "").lower()
    if "hour" in p:
        return value * 2080
    if "month" in p:
        return value * 12
    if "week" in p:
        return value * 52
    return value


INDIVIDUAL_QUOTA_RE = re.compile(
    r"\b(carr(?:y|ies|ying)|retir\w*|attain\w*|achiev\w*|meet\w*|exceed\w*|hit\w*|own\w*)\s+"
    r"(?:(?:an?|your|their|the|his|her|individual|personal|assigned|own|annual|quarterly)\s+)*(?:sales\s+|revenue\s+)?quotas?\b"
    r"|\bquota[- ]carrying\b|\b(?:individual|personal)\s+(?:sales\s+|revenue\s+)?quotas?\b", re.I)
QUOTA_RE = re.compile(r"\bquotas?\b", re.I)


def quota_status(text):
    """'individual' -> drop, 'mention' -> keep but flag, '' -> no quota wording."""
    for m in INDIVIDUAL_QUOTA_RE.finditer(text or ""):
        window = text[max(0, m.start() - 40):m.end()].lower()
        if "team" not in window:
            return "individual"
    return "mention" if QUOTA_RE.search(text or "") else ""


TRAVEL_RE = re.compile(r"travel[^.]{0,60}?(\d{2})\s*(?:%|percent)(?:\s*(?:-|to|–)\s*(\d{2})\s*%)?"
                       r"|(\d{2})\s*(?:%|percent)(?:\s*(?:-|to|–)\s*(\d{2})\s*%)?[^.]{0,30}?travel", re.I)


NO_TRAVEL_RE = re.compile(r"\bno travel\b|\btravel (?:is )?not (?:required|expected)|\bwithout (?:any )?travel|\b0\s*% travel", re.I)
LIGHT_TRAVEL_RE = re.compile(r"\b(?:minimal|occasional|occasionally|limited|infrequent|rare|light|some|periodic|sporadic)\s+(?:\w+\s+)?travel"
                             r"|\btravel (?:is )?(?:minimal|occasional|rare|infrequent|limited)|\btravel occasionally", re.I)
HEAVY_TRAVEL_RE = re.compile(r"\b(?:extensive|frequent|significant|heavy|regular|substantial)\s+(?:\w+\s+)?travel", re.I)
GENERIC_TRAVEL_RE = re.compile(r"\b(?:travel (?:is |will be |may be )?(?:required|expected|necessary)|willing(?:ness)? to travel|ability to travel"
                               r"|travel to customer|on-?site customer visits)\b", re.I)


def travel_percent(desc):
    """Best estimate of how much travel a posting expects, as a percent. 0 = none stated or not mentioned."""
    desc = desc or ""
    top = 0
    for m in TRAVEL_RE.finditer(desc):
        nums = [int(x) for x in m.groups() if x]
        top = max([top] + [n for n in nums if n <= 100])
    if top:
        return top
    if NO_TRAVEL_RE.search(desc):
        return 0
    if HEAVY_TRAVEL_RE.search(desc):
        return 50
    if LIGHT_TRAVEL_RE.search(desc):
        return 10
    if GENERIC_TRAVEL_RE.search(desc):
        return 25
    return 0  # not mentioned: treated the same as "no travel"


def travel_note(desc, threshold=25):
    """Note travel of `threshold`% or more in the Notes column."""
    pct = travel_percent(desc)
    return f"travel up to {pct}%" if pct >= threshold else ""


ON_CALL_RE = re.compile(
    r"\bon[- ]call\b|\bafter[- ]hours?\b|\boff[- ]hours\b|\boutside (?:of )?(?:normal|regular|standard|core)? ?(?:business|working) hours"
    r"|\bweekend (?:coverage|support|work|shifts?|availability|hours)|\b(?:nights|evenings) (?:and|&) weekends\b"
    r"|\bpager rotation\b|\bescalation rotation\b|\b24/7 (?:on[- ]call|rotation|coverage) (?:rotation|schedule)"
    r"|\bholiday (?:coverage|shifts?|support)\b", re.I)
ON_CALL_SOFT_RE = re.compile(r"\b(?:occasional(?:ly)?|may|might|some|as needed|when needed|rare(?:ly)?|periodic(?:ally)?|from time to time|infrequent|potential(?:ly)?|possibl[ey]|could|volunteer)\b", re.I)


def on_call_level(desc):
    """'' (none), 'occasional' or 'required' for on-call / off-hours expectations of the employee."""
    level = ""
    for m in ON_CALL_RE.finditer(desc or ""):
        start = max(desc.rfind(".", 0, m.start()), desc.rfind(":", 0, m.start())) + 1
        end = desc.find(".", m.end())
        sentence = desc[start:end if end != -1 else len(desc)]
        if re.search(r"\b(we|our (?:team|support|platform|product)s?) (?:offer|provide)s?\b[^.]{0,40}\b24/7", sentence, re.I):
            continue  # describes the company's product support, not the employee's hours
        if re.search(r"\bnot (?:as )?(?:an? )?on[- ]call\b|\bno on[- ]call\b|\bwithout on[- ]call\b", sentence, re.I):
            continue  # "not as an on-call resource", "no on-call"
        context = desc[max(0, m.start() - 150):m.end() + 40]  # wider than the sentence: "etc." splits sentences early
        if not re.match(r"on[- ]call", m.group(0), re.I) and re.search(
                r"\byour own\b|\bpreferred work[- ]?style\b|\bif you (?:like|prefer|want)\b", context, re.I):
            continue  # describes the employee's own choice of hours, not a requirement
        if ON_CALL_SOFT_RE.search(sentence):
            level = level or "occasional"
        else:
            return "required"
    return level

# ---------------------------------------------------------------- drug tests and government clearances
# Required -> job is dropped. Only possible ("may include drug screening", "clearance a plus") -> flagged.

DRUG_TEST_RE = re.compile(
    r"\bdrug(?: and alcohol| & alcohol|/alcohol)? (?:test|screen)\w*|\b(?:urinalysis|toxicology screen\w*)\b"
    r"|\b(?:pre-?employment|post-offer) (?:drug|substance)\b", re.I)
CLEARANCE_RE = re.compile(
    r"\bsecurity clearance\b|\b(?:secret|ts|government|federal|dod|dow|doe|q|active|current|u\.?s\.? government)"
    r"(?: security)? clearance\b|\bclearance (?:requirement|required|eligib\w*)\b|\bts/sci\b|\btop[- ]secret\b"
    r"|\bpublic trust (?:position|designation|suitability|clearance|investigation|background|level)\b"
    r"|\b(?:level of|obtain (?:and maintain )?an?|federal) public trust\b|\bpolygraph\b|\bfull[- ]scope poly\b", re.I)
GOV_SCREEN_NEG_RE = re.compile(
    r"\b(?:does not|do not|doesn't|don't|will not|won't|never) (?:require|administer|conduct|perform|test)"
    r"|\bnot (?:a )?(?:required|requirement|needed)\b|\bno (?:security clearance|clearance|drug test\w*|drug screen\w*)"
    r"|\bapplicable (?:security )?clearance requirements\b|\bwithout (?:a )?(?:drug|clearance)", re.I)
GOV_SCREEN_SOFT_RE = re.compile(
    r"\b(?:a plus|plus\b|preferred|preference|nice[- ]to[- ]haves?|bonus|desired|desirable|ideal(?:ly)?|advantage\w*|helpful"
    r"|may|might|depending|where (?:required|applicable)|if required|certain positions|some positions)\b", re.I)
# Section headings: a mention under "Preferred"/"Nice to have" is optional even when the line itself doesn't say so.
PREFERRED_HEAD_RE = re.compile(r"\b(?:preferred (?:qualifications|experience|skills|requirements)|preferred:|nice[- ]to[- ]haves?|bonus points"
                               r"|pluses|extra credit|it'?s a plus if|you(?:'ll)? stand out if|ideally you)\b", re.I)
REQUIRED_HEAD_RE = re.compile(r"\b(?:requirements|required (?:qualifications|skills|experience)|minimum qualifications"
                              r"|basic qualifications|what you(?:'ll)? need|must[- ]haves?|what we look for|what you bring"
                              r"|who you are|qualifications)\b", re.I)
GOV_SCREEN_STRONG_RE = re.compile(r"\b(?:required|requires|require|must|only candidates|mandatory|contingent)\b", re.I)


def _screen_level(desc, pattern):
    """'' (not mentioned), 'mentioned' (but said not to be required), 'maybe' or 'required'."""
    desc = desc or ""
    level = ""
    for m in pattern.finditer(desc):
        # The sentence around the match, capped at ~100 characters each side: list items often lack periods.
        start = max(desc.rfind(".", 0, m.start()) + 1, m.start() - 100)
        end = desc.find(".", m.end())
        sentence = desc[start:min(end if end != -1 else len(desc), m.end() + 100)]
        if re.search(r"\bapplicable (?:security )?clearance requirements\b|\blie detector\b", sentence, re.I):
            continue  # pay-range boilerplate / legal "we don't use lie detector tests" notice
        if GOV_SCREEN_NEG_RE.search(sentence):
            level = level or "mentioned"  # "clearance is a plus, but not a requirement"
            continue
        if GOV_SCREEN_STRONG_RE.search(re.sub(r"\b(?:if|where) required\b", " ", sentence, flags=re.I)):
            return "required"  # "must", "mandatory", "offers are contingent on…"
        before = desc[max(0, m.start() - 1500):m.start()]
        last_pref = max((x.end() for x in PREFERRED_HEAD_RE.finditer(before)), default=-1)
        last_req = max((x.end() for x in REQUIRED_HEAD_RE.finditer(before)), default=-1)
        if GOV_SCREEN_SOFT_RE.search(sentence) or last_pref > last_req:
            level = "maybe"    # "clearance preferred", "may include drug screening", listed under "Preferred"
        else:
            return "required"  # listed plainly as a qualification ("Active Secret clearance")
    return level


def drug_test_level(desc):
    return _screen_level(desc, DRUG_TEST_RE)


def clearance_level(desc):
    return _screen_level(desc, CLEARANCE_RE)


SCREEN_NOTES = {("drug", "maybe"): "may require a drug test — check",
                ("drug", "mentioned"): "mentions drug testing (says not required)",
                ("clearance", "maybe"): "government clearance preferred/possible — check",
                ("clearance", "mentioned"): "mentions government clearance (says not required)"}


def screening_notes(desc):
    """Flags for roles that mention a drug test or clearance without requiring it (required ones are dropped)."""
    return [SCREEN_NOTES[(kind, lvl)] for kind, lvl in (("drug", drug_test_level(desc)), ("clearance", clearance_level(desc)))
            if (kind, lvl) in SCREEN_NOTES]


def screening_points(desc, cfg=None):
    """Top-picks penalty for any drug-test or clearance mention. Returns (points, reason or '')."""
    sc = ((cfg or CFG).get("top_picks") or {}).get("screening") or {}
    pts, reasons = 0, []
    for kind, lvl in (("drug test", drug_test_level(desc)), ("clearance", clearance_level(desc))):
        if lvl in ("maybe", "mentioned"):
            p = sc.get(f"{lvl}_penalty", -4 if lvl == "maybe" else -2)
            pts += p
            reasons.append(f"{'may need' if lvl == 'maybe' else 'mentions'} {kind}")
    return pts, "; ".join(reasons)


def on_call_note(desc):
    lvl = on_call_level(desc)
    return {"required": "on-call / off-hours required", "occasional": "occasional on-call / off-hours"}.get(lvl, "")


def on_call_points(desc, cfg=None):
    c = ((cfg or CFG).get("top_picks") or {}).get("on_call") or {}
    lvl = on_call_level(desc)
    if lvl == "required":
        return c.get("required_penalty", -3), "on-call / off-hours required"
    if lvl == "occasional":
        return c.get("occasional_penalty", -2), "occasional on-call / off-hours"
    return 0, ""


def travel_points(desc, pay, cfg=None):
    """Score adjustment for travel: bonus for none/not mentioned, growing penalty with more travel,
    softened (never reversed) by higher pay. Returns (points, reason or '')."""
    t = ((cfg or CFG).get("top_picks") or {}).get("travel") or {}
    pct = travel_percent(desc)
    if pct == 0:
        return t.get("no_travel_bonus", 2), "no travel listed"
    penalty = 0
    for limit, pts in t.get("penalties", [[10, -1], [25, -2], [50, -4], [100, -6]]):
        if pct <= limit:
            penalty = pts
            break
    offset = 0
    for floor, pts in t.get("pay_offsets", [[160000, 1], [200000, 2]]):
        if (pay or 0) >= floor:
            offset = pts
    net = min(0, penalty + offset)
    reason = f"travel ~{pct}%" + (", softened by pay" if offset and net > penalty else "")
    return net, reason


def to_date(v):
    """Normalize a source's posting timestamp (ISO string, epoch seconds or epoch ms) to 'YYYY-MM-DD'."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc).date().isoformat()
        return str(v)[:10] if re.match(r"\d{4}-\d{2}-\d{2}", str(v)) else None
    except (ValueError, OverflowError, OSError):
        return None


def age_days(job, today=None):
    """Days since posted (or since first seen by this scan), or None."""
    d = job.get("posted") or job.get("first_seen")
    if not d:
        return None
    try:
        return max(0, ((today or date.today()) - date.fromisoformat(d)).days)
    except ValueError:
        return None


# ---------------------------------------------------------------- top-picks scoring
# Encodes how standouts were chosen by hand: closeness to the user's experience (TAM/customer-facing over
# pure pre-sales), overlap with specialties (Apple devices, identity, education, IoT/hardware, support),
# Colorado connection, realistic pay, freshness, and no quota/location/travel caveats.

ROLE_TIERS = [
    (re.compile(r"technical account manager|customer success engineer|implementation (engineer|consultant|specialist)"
                r"|onboarding|support engineer|solutions integration engineer", re.I), 3, "customer-facing technical role"),
    (re.compile(r"(sales|solutions?|pre-?sales|customer|partner) engineer|solutions? consultant", re.I), 1, "sales/solutions engineering role"),
]
SPECIALTIES = {
    "Apple devices": r"\b(macos|ios|ipados|iphone|ipad|mac fleet|mdm|mobile device management|jamf|apple school manager|apple business manager|managed apple)\b",
    "identity": r"\b(sso|single sign-on|iam|identity (?:and|&) access|identity management|identity provider|idp|saml|oauth|openid|authentication|managed apple ids?)\b",
    "education": r"\b(k-12|k12|higher ed(?:ucation)?|school districts?|edtech|universities|campus(?:es)?)\b",
    "IoT/hardware": r"\b(iot|internet of things|hardware|sensors?|telematics|embedded|firmware|connected devices)\b",
    "support & escalations": r"\b(escalat\w+|technical support|support tickets?|ticketing|incident management)\b",
}

# Skills the user doesn't have yet. A posting that asks for experience with one of these is a stretch, so it
# loses points (more when required, less when nice-to-have). Delete an entry once it's been learned and can be
# claimed honestly, e.g. "object storage / S3" after the S3 lab.
SKILL_GAPS = {
    "observability tools": r"\b(datadog|dynatrace|splunk|new relic|grafana|prometheus|elastic ?search|elastic stack|elk"
                           r"|opentelemetry|otel|observability|apm|pagerduty|opsgenie)\b",
    "SRE / DevOps": r"\b(site reliability|sre|devops|distributed systems|cloud[- ]native)\b",
    "Kubernetes / containers": r"\b(kubernetes|k8s|docker|containeri[sz]ed|containers|helm|openshift|service mesh)\b",
    "infrastructure as code": r"\b(terraform|ansible|pulumi|cloudformation|puppet)\b",
    "cloud certification": r"\b(aws certified|aws certifications?|azure certifi\w+|google cloud certifi\w+|gcp certifi\w+)\b",
    "security engineering": r"\b(siem|soar|edr|xdr|threat hunting|penetration testing|pen testing|cissp|oscp|cism)\b",
    "Java / C# / Go / C++": r"(?<![\w.])(java(?!script)|c#|\.net|golang|c\+\+|scala)(?![\w+#])",
    "JavaScript / TypeScript": r"\b(javascript|typescript|node\.?js|react\.?js|react native)\b",
    "network engineering": r"\b(bgp|ospf|ccna|ccnp|ccie|sd-wan|routing and switching)\b",
    "data engineering": r"\b(spark|databricks|snowflake|airflow|dbt|kafka|data warehous\w+|etl)\b",
    "ML engineering": r"\b(pytorch|tensorflow|mlops|model training|fine-tuning models?)\b",
    "object storage / S3": r"\b(object storage|s3 api|amazon s3|s3-compatible)\b",
    "cybersecurity / Zero Trust": r"\b(zero trust|cybersecurity domain|security architecture)\b",
}
SKILL_GAP_RES = {name: re.compile(rx, re.I) for name, rx in SKILL_GAPS.items()}
# A catalog term only counts when its sentence asks for experience with it, not when the posting merely
# names it ("Snowflake is the AI Data Cloud", "help customers adopt Kubernetes").
EXPERIENCE_CUE_RE = re.compile(r"\b(experience[ds]?|proficien\w*|expertise|expert|knowledge|familiar\w*|hands-on|background"
                               r"|understanding|certifi\w+|skill(?:s|ed)?|fluen\w*|comfortable|years?"
                               r"|exposure|track record|competen\w*|mastery)\b", re.I)
# "Will learn Ansible if not already proficient", "a desire to expand those skills": not a requirement.
WILL_LEARN_RE = re.compile(r"\b(?:learn(?:ing)?|willing(?:ness)?|eager|desire|open) to\b|\bif not already\b", re.I)
# "Or equivalent experience" lets experience stand in, so the skill counts as nice-to-have, not required.
EQUIVALENT_RE = re.compile(r"\bequivalent\b|\bor (?:related |relevant )?(?:practical |work |professional )?experience\b", re.I)
# When the same sentence also offers something the user has, it's an either/or the user already meets:
# "one language such as Python, JavaScript, or Java"; "SQL, data warehousing, or BI tools (Tableau…)".
SATISFIED_BY = {
    "JavaScript / TypeScript": re.compile(r"\bpython\b", re.I),
    "Java / C# / Go / C++": re.compile(r"\bpython\b", re.I),
    "data engineering": re.compile(r"\b(?:sql|tableau|bi tools?|reporting|dashboards?)\b", re.I),
}
# These two carry their own "experience" wording, so they need no extra cue.
TECH_DEGREE_RE = re.compile(r"\b(?:bachelor'?s|b\.?s\.?|degree)\b[^.\n]{0,80}?\b(?:computer science|computer engineering"
                            r"|engineering|information technology|technical (?:field|discipline)|stem)\b", re.I)
# A degree list that also allows non-technical fields ("CS, engineering, finance, business…") isn't a gap.
NONTECH_FIELD_RE = re.compile(r"\b(?:business|finance|marketing|communications?|liberal arts|any (?:field|discipline)"
                              r"|economics|accounting)\b", re.I)
PRESALES_YEARS_RE = re.compile(r"\b\d+\+?\s*(?:-\s*\d+\s*)?(?:years?|yrs)\b[^.\n]{0,60}?\b(?:pre-?sales|sales engineer(?:ing)?"
                               r"|solutions? engineer(?:ing)?|solutions? consult(?:ing|ant))\b", re.I)
# "…in pre-sales, customer success, or support" / "a customer-facing technical role: solutions engineering, …":
# the user's support and customer-facing background satisfies these.
PRESALES_ALT_RE = re.compile(r"\b(?:support|customer success|technical success|technical account|implementation"
                             r"|account management|customer-facing (?:technical )?(?:role|position|capacity)s?)\b", re.I)


def _sentence(desc, m):
    """The sentence or list item around a match, capped at ~120 characters each side."""
    start = max(max(desc.rfind(c, 0, m.start()) for c in ".\n•;") + 1, m.start() - 120)
    ends = [i for i in (desc.find(c, m.end()) for c in ".\n•;") if i != -1]
    return desc[start:min(min(ends, default=len(desc)), m.end() + 120)]


def _gap_level(desc, m, sentence):
    """'preferred' if the sentence is soft ("a plus", "preferred") or sits under a Preferred/Nice-to-have heading."""
    before = desc[max(0, m.start() - 3000):m.start()]
    last_pref = max((x.end() for x in PREFERRED_HEAD_RE.finditer(before)), default=-1)
    last_req = max((x.end() for x in REQUIRED_HEAD_RE.finditer(before)), default=-1)
    # ">=": in "Preferred Qualifications" both heading patterns end at the same place, and it's a Preferred heading.
    if GOV_SCREEN_SOFT_RE.search(sentence) or (last_pref != -1 and last_pref >= last_req):
        return "preferred"
    return "required"


def skill_gaps(desc, company=""):
    """{gap name: 'required' | 'preferred'} for skills the posting asks for that the user doesn't have yet.
    The company's own name doesn't count ("position Databricks as the foundation…" in a Databricks posting)."""
    desc = desc or ""
    own = norm(company)
    found = {}

    def note(name, level):
        if found.get(name) != "required":
            found[name] = level

    for name, rx in SKILL_GAP_RES.items():
        for m in rx.finditer(desc):
            if own and norm(m.group(0)) in own.split():
                continue
            s = _sentence(desc, m)
            if not EXPERIENCE_CUE_RE.search(s) or WILL_LEARN_RE.search(s):
                continue
            if name in SATISFIED_BY and SATISFIED_BY[name].search(s):
                continue
            note(name, "preferred" if EQUIVALENT_RE.search(s) else _gap_level(desc, m, s))
            if found[name] == "required":
                break
    for m in TECH_DEGREE_RE.finditer(desc):
        s = _sentence(desc, m)
        if not EQUIVALENT_RE.search(s) and not NONTECH_FIELD_RE.search(s):
            note("technical degree", _gap_level(desc, m, s))
    for m in PRESALES_YEARS_RE.finditer(desc):
        s = _sentence(desc, m)
        if not PRESALES_ALT_RE.search(s):
            note("years of pre-sales experience", _gap_level(desc, m, s))
    return found


def skill_gap_points(desc, cfg=None, company=""):
    """Top-picks penalty for stretch requirements. Returns (points, reason or '')."""
    g = ((cfg or CFG).get("top_picks") or {}).get("gaps") or {}
    found = skill_gaps(desc, company)
    req = [n for n, lvl in found.items() if lvl == "required"]
    pref = [n for n, lvl in found.items() if lvl == "preferred"]
    pts = len(req) * g.get("required_penalty", -3) + len(pref) * g.get("preferred_penalty", -1)
    pts = max(pts, g.get("max_penalty", -9))
    reason = "; ".join(x for x in (("stretch: asks for " + ", ".join(req)) if req else "",
                                   ("nice-to-have: " + ", ".join(pref)) if pref else "") if x)
    return pts, reason


# Score categories, in display order: (key, label shown on the page's Ranking panel).
SCORE_CATEGORIES = [
    ("role", "Role type"), ("specialty", "Your specialties"), ("keywords", "Experience keywords"),
    ("gaps", "Skill gaps (stretch)"), ("colorado", "Colorado connection"), ("pay", "Pay $130k+"), ("senior", "Very high pay (seniority)"),
    ("fresh", "Listing age"), ("travel", "Travel"), ("on_call", "On-call / off-hours"),
    ("screening", "Drug test / clearance"), ("caveats", "Other caveats (quota, location…)"),
    ("direct", "Company's own job board"),
]


def weighted_total(parts, weights=None):
    """Sum of part points times each category's multiplier (default 1). Rounded to 0.1."""
    w = weights or {}
    total = sum(v["pts"] * float(w.get(k, 1)) for k, v in parts.items())
    total = round(total, 1)
    return int(total) if total == int(total) else total


def score(job, cfg=None):
    """Return (points, reasons, parts) for ranking. parts = {category: {"pts": n, "why": text}}; points is the
    weighted sum using the multipliers in cfg["top_picks"]["weights"] (all 1 by default)."""
    cfg = cfg or CFG
    t, d = job["title"], job.get("description") or ""
    parts = {}

    def add(cat, pts, why=""):
        if pts or why:
            cur = parts.setdefault(cat, {"pts": 0, "why": ""})
            cur["pts"] += pts
            cur["why"] = "; ".join(x for x in (cur["why"], why) if x)

    for rx, p, label in ROLE_TIERS:
        if rx.search(t):
            add("role", p, label)
            break
    spec = [name for name, rx in SPECIALTIES.items() if re.search(rx, t + " " + d, re.I)]
    if spec:
        add("specialty", min(6, 2 * len(spec)), "matches your " + ", ".join(spec))
    kws = (cfg.get("himalayas_filter") or {}).get("experience_keywords") or {}
    hits = sum(1 for p in kws.values() if re.search(p, d, re.I))
    if hits > 3:
        add("keywords", min(4, hits - 3))
    gp, greason = skill_gap_points(d, cfg, job.get("company", ""))
    add("gaps", gp, greason)
    if COLORADO_RE.search(job.get("location") or "") or re.search(r"\b(headquartered|based|office)\b[^.]{0,40}\b(denver|colorado)\b", d, re.I):
        add("colorado", 2, "Colorado/Denver connection")
    pay = job.get("pay_max") or 0
    if pay >= 130000:
        add("pay", 1)
    if pay > cfg.get("top_picks", {}).get("likely_too_senior_pay", 280000):
        add("senior", -2, "pay suggests a more senior level")
    age = age_days(job)
    if age is not None:
        if age <= 14:
            add("fresh", 2, f"fresh ({age}d)")
        elif age <= 30:
            add("fresh", 1)
        elif age > 60:
            add("fresh", -2, f"old listing ({age}d)")
    tp, treason = travel_points(d, job.get("pay_max"), cfg)
    add("travel", tp, treason)
    op, oreason = on_call_points(d, cfg)
    add("on_call", op, oreason)
    sp, sreason = screening_points(d, cfg)
    add("screening", sp, sreason)
    for f in job.get("flags", []):
        if f.startswith("travel up to") or "on-call" in f or f in SCREEN_NOTES.values():
            continue  # travel, on-call and drug-test/clearance mentions are scored above
        add("caveats", -2 if "individual targets" in f else -1)
    if job["source"].split(" ")[0] in ("Greenhouse", "Ashby", "Lever"):
        add("direct", 1)
    weights = (cfg.get("top_picks") or {}).get("weights") or {}
    why = [v["why"] for k, _ in SCORE_CATEGORIES if (v := parts.get(k)) and v["why"]]
    return weighted_total(parts, weights), why, parts


def top_picks(matches, cfg=None):
    cfg = cfg or CFG
    tp = cfg.get("top_picks", {})
    n, per_company = tp.get("count", 8), tp.get("max_per_company", 2)
    ranked = sorted(matches, key=lambda j: (-j["score"], -(j.get("pay_max") or 0)))
    out, per = [], {}
    for j in ranked:
        c = norm(j["company"])
        if per.get(c, 0) >= per_company:
            continue
        per[c] = per.get(c, 0) + 1
        out.append(j)
        if len(out) >= n:
            break
    return out


def norm(s):
    s = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|technologies|technology|labs|hq)\b\.?", "", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def job_key(company, title):
    return f"{norm(company)}|{norm(title)}"


def plain(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or "")))).strip()

# ---------------------------------------------------------------- networking

_T0 = time.time()


def progress(msg, done=False):
    """One live status line in the terminal (overwritten in place); silent when not run in a terminal."""
    if not sys.stderr.isatty():
        return
    el = int(time.time() - _T0)
    line = f"[{el // 60}:{el % 60:02d}] {msg}"[:shutil.get_terminal_size().columns - 1]
    sys.stderr.write("\r\033[K" + line + ("\n" if done else ""))
    sys.stderr.flush()


def log(msg):
    with LOG.open("a") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


class NotFound(Exception):
    pass


class RateLimited(Exception):
    def __init__(self, url, retry_after=None, details=""):
        super().__init__(url)
        self.retry_after = retry_after  # seconds, when the server says (Himalayas does with an API key)
        self.details = details          # Retry-After / X-RateLimit-* headers, for the error message


def _retry_after(e):
    try:
        return int(e.headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None


def get_json(url, headers=None, tries=4, fail_on_429=False, meta=None):
    """Fetch and parse JSON, retrying on network errors and 5xx. If `meta` is a dict, it gets
    meta['cached'] = True when a CDN served the response from its cache (Himalayas doesn't count those)."""
    delay = 5
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                if meta is not None:
                    meta["cached"] = (r.headers.get("cf-cache-status") or "").upper() == "HIT"
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotFound(url)
            if e.code == 429 and fail_on_429:
                details = ", ".join(f"{k}: {v}" for k, v in e.headers.items()
                                    if k.lower() == "retry-after" or k.lower().startswith("x-ratelimit"))
                raise RateLimited(url, _retry_after(e), details)
            if e.code == 429 or e.code >= 500:
                wait = int(e.headers.get("Retry-After") or delay) if e.code == 429 else delay
                time.sleep(min(wait, 120))
                delay *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"gave up after {tries} tries: {url}")

# ---------------------------------------------------------------- sources -> common job dict
# job = {company, title, location, remote(bool|None), description, pay_max, url, source, restrictions?}


def src_greenhouse(slug):
    d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
    out = []
    for j in d.get("jobs", []):
        desc = plain(j.get("content"))
        out.append(dict(company=j.get("company_name") or slug, title=j["title"],
                        location=(j.get("location") or {}).get("name", ""), remote=None, description=desc,
                        pay_max=pay_from_text(desc), url=j.get("absolute_url", ""), source=f"Greenhouse ({slug})",
                        posted=to_date(j.get("first_published") or j.get("updated_at"))))
    return out


def src_ashby(slug):
    d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        comp = j.get("compensation") or {}
        pay = None
        for c in comp.get("summaryComponents") or []:
            if (c.get("compensationType") or "").lower() == "salary" and (c.get("currencyCode") in (None, "USD")):
                v = c.get("maxValue") or c.get("minValue")
                if v:
                    pay = max(pay or 0, annualize(float(v), c.get("interval")))
        desc = plain(j.get("descriptionHtml") or j.get("descriptionPlain"))
        if pay is None:
            pay = pay_from_text(" ".join(filter(None, [comp.get("compensationTierSummary"),
                                                        comp.get("scrapeableCompensationSalarySummary"), desc])))
        wt = (j.get("workplaceType") or "").lower()
        remote = True if wt == "remote" else (False if wt in ("hybrid", "onsite", "on-site") else None)
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        out.append(dict(company=d.get("organizationName") or slug, title=j["title"], location="; ".join(filter(None, locs)),
                        remote=remote, description=desc, pay_max=pay, url=j.get("jobUrl", ""), source=f"Ashby ({slug})",
                        posted=to_date(j.get("publishedAt"))))
    return out


def src_lever(slug):
    d = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    out = []
    for j in d if isinstance(d, list) else []:
        cat = j.get("categories") or {}
        desc = plain(" ".join([j.get("descriptionPlain") or ""] +
                              [x.get("text", "") + " " + x.get("content", "") for x in j.get("lists") or []] +
                              [j.get("additionalPlain") or ""]))
        sr = j.get("salaryRange") or {}
        pay = None
        if sr.get("max") and sr.get("currency", "USD") == "USD":
            per = sr.get("interval", "")
            pay = annualize(float(sr["max"]), "hour" if "hour" in per else ("month" if "month" in per else "year"))
        if pay is None:
            pay = pay_from_text(desc)
        wt = (j.get("workplaceType") or "").lower()
        remote = True if wt == "remote" else (False if wt in ("hybrid", "on-site", "onsite") else None)
        loc = "; ".join(cat.get("allLocations") or [cat.get("location") or ""])
        if j.get("country") and j["country"] != "US":
            loc += f"; {j['country']}"
        out.append(dict(company=slug, title=j.get("text", ""), location=loc, remote=remote, description=desc,
                        pay_max=pay, url=j.get("hostedUrl", ""), source=f"Lever ({slug})",
                        posted=to_date(j.get("createdAt"))))
    return out


ATS = {"greenhouse": src_greenhouse, "ashby": src_ashby, "lever": src_lever}


class Pacer:
    """Keeps requests under a per-minute allowance (Himalayas with a key: 60/min, 10,000/day, per
    himalayas.app/api). The docs say responses from their cache don't count, so those are free until the
    first 429; after that (`strict`) every request counts. Without an API key the limits aren't published,
    so it falls back to a fixed pause between requests."""

    def __init__(self, per_minute=None, fixed_delay=0.0, clock=time.monotonic, sleep=time.sleep):
        self.per_minute, self.fixed_delay, self.clock, self.sleep = per_minute, fixed_delay, clock, sleep
        self.recent = []  # times of counted requests in the last 60 s
        self.first = True
        self.strict = False

    def wait(self):
        if not self.per_minute:
            if not self.first:
                self.sleep(self.fixed_delay)
            self.first = False
            return
        now = self.clock()
        self.recent = [t for t in self.recent if now - t < 60]
        if len(self.recent) >= self.per_minute:
            self.sleep(60 - (now - self.recent[0]) + 0.05)

    def record(self, cached=False):
        if self.per_minute and (self.strict or not cached):
            self.recent.append(self.clock())


def src_himalayas(cfg, stats, status=None, pacer=None, fetch=None):
    """Search Himalayas. `status` (a dict) receives live counts when this runs alongside other fetches;
    without it, progress goes straight to the terminal."""
    out, discovered = [], set()
    key = himalayas_key(cfg)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if pacer is None:
        pacer = (Pacer(per_minute=cfg.get("himalayas_requests_per_minute", 50)) if key
                 else Pacer(fixed_delay=cfg["himalayas_delay_seconds"]))
    fetch = fetch or get_json
    queries = cfg["himalayas_queries"]
    pages_done = 0
    for qi, q in enumerate(queries, 1):
        for page in range(1, cfg["himalayas_max_pages_per_query"] + 1):
            msg = f"search {qi}/{len(queries)} '{q}', page {page} — {len(out):,} postings so far"
            if status is None:
                progress("Himalayas: " + msg)
            else:
                status.update(msg=msg, pages=pages_done, postings=len(out))
            url = "https://himalayas.app/jobs/api/search?" + urllib.parse.urlencode({"q": q, "country": "US", "page": page})
            d = None
            for attempt in range(3):
                pacer.wait()
                meta = {}
                try:
                    d = fetch(url, headers, fail_on_429=True, meta=meta)
                    pacer.record(meta.get("cached", False))
                    break
                except RateLimited as e:
                    pacer.record()
                    pacer.strict = True
                    # A short (or missing) Retry-After means the per-minute allowance: wait it out and slow down.
                    # A long one means the daily allowance is used up: skip Himalayas this run rather than wait hours.
                    wait = 61 if e.retry_after is None else e.retry_after + 1
                    if key and wait <= 91 and attempt < 2:
                        msg = f"rate limit: waiting {wait}s"
                        if status is None:
                            progress("Himalayas: " + msg)
                        else:
                            status.update(msg=msg)
                        pacer.sleep(wait)
                        continue
                    stats["errors"].append(f"Himalayas rate limit reached at '{q}' page {page}; skipped the rest of "
                                           f"Himalayas this run ({len(out)} jobs collected)."
                                           + (f" Server said: {e.details}." if e.details else "")
                                           + ("" if key else " A free API key raises the limit."))
                    stats["himalayas_limited"] = True
                    return out
                except Exception as e:
                    stats["errors"].append(f"himalayas '{q}' p{page}: {e}")
                    break
            if d is None:
                break
            pages_done += 1
            jobs = d.get("jobs") or []
            if not jobs:
                break
            for j in jobs:
                pay = j.get("maxSalary") or j.get("minSalary")
                if pay and (j.get("currency") in (None, "USD")):
                    pay = annualize(float(pay), "hour" if j.get("salaryPeriod") == "hourly" else
                                    ("month" if j.get("salaryPeriod") == "monthly" else "year"))
                else:
                    pay = None
                desc = plain(j.get("description"))
                if pay is None:
                    pay = pay_from_text(desc)
                out.append(dict(company=j.get("companyName", ""), title=j.get("title", ""), location="Remote",
                                remote=True, restrictions=j.get("locationRestrictions") or [], description=desc,
                                pay_max=pay, url=j.get("applicationLink", ""), source="Himalayas",
                                company_slug=j.get("companySlug"), posted=to_date(j.get("pubDate"))))
    if status is not None:
        status.update(msg="done", pages=pages_done, postings=len(out))
    return out


def src_remoteok(stats):
    try:
        d = get_json("https://remoteok.com/api")
    except Exception as e:
        stats["errors"].append(f"remoteok: {e}")
        return []
    out = []
    for j in d[1:] if isinstance(d, list) else []:
        desc = plain(j.get("description"))
        pay = float(j["salary_max"]) if j.get("salary_max") else pay_from_text(desc)
        out.append(dict(company=j.get("company", ""), title=j.get("position", ""), location=j.get("location") or "Remote",
                        remote=True, description=desc, pay_max=pay or None, url=j.get("url", ""), source="Remote OK",
                        posted=to_date(j.get("epoch") or j.get("date"))))
    return out


def src_remotive(stats):
    out = []
    for cat in ("sales-business", "customer-support", "software-dev"):
        try:
            d = get_json(f"https://remotive.com/api/remote-jobs?category={cat}")
        except Exception as e:
            stats["errors"].append(f"remotive {cat}: {e}")
            continue
        for j in d.get("jobs", []):
            desc = plain(j.get("description"))
            out.append(dict(company=j.get("company_name", ""), title=j.get("title", ""),
                            location=j.get("candidate_required_location") or "Remote", remote=True, description=desc,
                            pay_max=pay_from_text((j.get("salary") or "") + " " + desc), url=j.get("url", ""),
                            source="Remotive", posted=to_date(j.get("publication_date"))))
    return out

# ---------------------------------------------------------------- company list

def himalayas_key(cfg):
    """API key from the HIMALAYAS_API_KEY env var or secrets.json (kept out of git); config.json as a fallback."""
    if os.environ.get("HIMALAYAS_API_KEY"):
        return os.environ["HIMALAYAS_API_KEY"]
    if SECRETS.exists():
        return json.loads(SECRETS.read_text()).get("himalayas_api_key", "")
    return cfg.get("himalayas_api_key", "")


def load_companies():
    data = json.loads(COMPANIES.read_text()) if COMPANIES.exists() else {}
    data.setdefault("boards", {})
    seed = json.loads(SEED.read_text()).get("seed", []) if SEED.exists() else data.get("seed", [])
    data["seed"] = seed
    for s in seed:
        data["boards"].setdefault(s, {"ats": None, "checked": None})
    return data


def probe(slug):
    """Return ('greenhouse'|'ashby'|'lever'|None, jobcount) or raise on network trouble."""
    best, count, net_err = None, -1, None
    for name, fn in ATS.items():
        try:
            n = len(fn(slug))
        except NotFound:
            continue
        except Exception as e:
            net_err = e
            continue
        if n > count:
            best, count = name, n
    if best is None and net_err:
        raise net_err
    return best, max(count, 0)


def validate(data, slugs, label="Checking company job boards"):
    def one(slug):
        try:
            return slug, probe(slug), None
        except Exception as e:
            return slug, None, str(e)[:80]
    with ThreadPoolExecutor(16) as ex:  # mostly waiting on "not found" replies, so more at once is faster
        for i, (slug, res, err) in enumerate(ex.map(one, slugs), 1):
            progress(f"{label}: {i}/{len(slugs)}", done=i == len(slugs))
            if err:
                continue  # network trouble: leave unchecked, try again next time
            data["boards"][slug] = {"ats": res[0], "checked": date.today().isoformat(), "jobs": res[1]}

def fetch_all(boards, stats):
    """Fetch every source at once: they're different servers, so the slow ones (Himalayas paces itself to
    its per-minute allowance; a few Greenhouse boards take 30 s+) overlap instead of adding up.
    Returns (all jobs, Himalayas jobs). Jobs keep the old order (boards, Himalayas, Remote OK, Remotive),
    so duplicates still resolve in favor of a company's own board."""
    board_jobs, hstatus = [], {"msg": "starting", "pages": 0, "postings": 0}
    bstate = {"done": 0, "postings": 0}

    def fetch_board(b):
        slug, ats = b
        try:
            return slug, ATS[ats](slug), None
        except NotFound:
            return slug, [], NotFound
        except Exception as e:
            return slug, [], str(e)[:100]

    def show(done=False):
        progress(f"Boards {bstate['done']}/{len(boards)} ({bstate['postings']:,} postings) · "
                 f"Himalayas {hstatus['pages']} pages ({hstatus['postings']:,}) · "
                 f"Remote OK/Remotive {'done' if others.done() else '…'}", done=done)

    with ThreadPoolExecutor(3) as side:
        hfut = side.submit(src_himalayas, CFG, stats, hstatus)
        others = side.submit(lambda: (src_remoteok(stats), src_remotive(stats)))
        with ThreadPoolExecutor(CFG.get("board_workers", 12)) as ex:
            for slug, js, err in ex.map(fetch_board, boards):
                if err is NotFound:  # board removed or moved to another system; main() re-checks it
                    stats.setdefault("gone_boards", []).append(slug)
                elif err:
                    stats["errors"].append(f"{slug}: {err}")
                else:
                    stats["boards_ok"] += 1
                    board_jobs.extend(js)
                bstate["done"] += 1
                bstate["postings"] = len(board_jobs)
                show()
        while not (hfut.done() and others.done()):
            show()
            time.sleep(0.5)
        show(done=True)
        hima = hfut.result()
        remoteok, remotive = others.result()
    if stats.get("himalayas_limited"):
        progress(f"Himalayas stopped early (rate limit) after {len(hima):,} postings", done=True)
    return board_jobs + hima + remoteok + remotive, hima

def recheck_gone_boards(data, stats):
    """A board that answered 404 has usually moved (e.g. Lever -> Ashby). Probe all three systems again,
    fetch from the new one, and record the result in companies.json; if it's gone everywhere, stop fetching it."""
    gone = stats.get("gone_boards") or []
    if not gone:
        return []
    old = {s: data["boards"][s].get("ats") for s in gone}
    validate(data, gone, "Re-checking job boards that moved")
    jobs = []
    for s in gone:
        new = data["boards"][s].get("ats")
        if new and new != old[s]:
            try:
                jobs.extend(ATS[new](s))
                stats["boards_ok"] += 1
                stats.setdefault("notes", []).append(f"{s}: job board moved from {old[s]} to {new}")
                continue
            except Exception as e:
                stats["errors"].append(f"{s}: moved to {new}, but fetching it failed: {str(e)[:80]}")
                continue
        if not data["boards"][s].get("checked") or new == old[s]:
            stats["errors"].append(f"{s}: {old[s]} board not found; will try again next run")
        else:
            stats.setdefault("notes", []).append(f"{s}: no job board on Greenhouse, Lever or Ashby any more; "
                                                 "removed from the scan")
    return jobs

COMPANY_SUFFIX_RE = re.compile(r"[,.]?\s+(inc|llc|ltd|limited|corp|corporation|co|gmbh|plc|pbc)\.?$", re.I)


def slug_guesses(name):
    """Likely job-board names for a company name: 'Acme Health, Inc.' -> ['acmehealth', 'acme-health'].
    Greenhouse usually joins words; Lever and Ashby often use hyphens."""
    base = COMPANY_SUFFIX_RE.sub("", (name or "").strip()).lower().replace("&", "and")
    words = re.findall(r"[a-z0-9]+", base)
    if not words or len("".join(words)) < 3:
        return []
    out = ["".join(words)]
    if len(words) > 1:
        out.append("-".join(words))
    return out


def stale_no_board(data, today, days, limit):
    """Companies marked 'no board' whose last check is at least `days` old, oldest first. Companies switch
    job systems, so these get re-probed now and then."""
    cutoff = (today - timedelta(days=days)).isoformat()
    stale = [(v.get("checked") or "", s) for s, v in data["boards"].items()
             if not v.get("ats") and (v.get("checked") or "") <= cutoff]
    return [s for _, s in sorted(stale)][:limit]


def discovery_candidates(jobs, known, limit):
    """New company boards to try, from aggregator postings with relevant titles: Himalayas gives a company
    slug; Remote OK and Remotive only give a name, so guess the board name from it."""
    per_source = {"Himalayas": [], "Remote OK": [], "Remotive": []}
    seen = set(known)
    for j in jobs:
        if j.get("source") not in per_source or not title_ok(j["title"]):
            continue
        guesses = [j["company_slug"]] if j.get("company_slug") else slug_guesses(j.get("company"))
        new = [s for s in guesses if s and s not in seen]
        if new:
            seen.update(new)
            per_source[j["source"]].append(new)   # a company's guesses stay together
    # Take turns between sources so Himalayas (the biggest) doesn't use up every slot.
    cand, queues = [], [q for q in per_source.values() if q]
    while queues and len(cand) < limit:
        for q in list(queues):
            cand.extend(q.pop(0))
            if not q:
                queues.remove(q)
    return cand[:limit]


def discover_boards(data, jobs, stats, today=None):
    """Probe new companies (from aggregator postings) and re-check old 'no board' entries in one pass, then
    fetch any boards found. Returns the new jobs."""
    today = today or date.today()
    stale = stale_no_board(data, today, CFG.get("recheck_no_board_days", 30), CFG.get("recheck_per_run", 25))
    cand = discovery_candidates(jobs, set(data["boards"]), CFG["max_discovery_probes"])
    probe_list = cand + stale
    if not probe_list:
        return []
    validate(data, probe_list, "Looking for new job boards")
    found = []
    for s in probe_list:
        ats = data["boards"].get(s, {}).get("ats")
        if not ats:
            continue
        try:
            found.extend(ATS[ats](s))
        except Exception as e:
            stats["errors"].append(f"{s}: {e}")
            continue
        if s in stale:
            stats.setdefault("notes", []).append(f"{s}: now has a {ats} job board (added to the scan)")
    return found

# ---------------------------------------------------------------- main

def close_fit_title(title, hcfg):
    """Stricter title rule for aggregator (Himalayas) results: only roles close to the user's experience."""
    allow = re.compile(hcfg.get("title_allow", r"."), re.I)
    block = re.compile(hcfg["title_block"], re.I) if hcfg.get("title_block") else None
    return bool(allow.search(title)) and not (block and block.search(title))


def experience_fit(desc, hcfg):
    """Count distinct experience keywords in a description; require a minimum and at least one hands-on one."""
    kws = hcfg.get("experience_keywords") or {}
    if not kws:
        return True
    hit = {k for k, p in kws.items() if re.search(p, desc or "", re.I)}
    core = set(hcfg.get("core_keywords") or [])
    return len(hit) >= hcfg.get("min_keyword_hits", 0) and (not core or bool(hit & core))


def evaluate(job):
    """Return (bucket, flags) where bucket in {'match','nopay',None}."""
    if not title_ok(job["title"], CFG.get("skip_levels", ())) or not title_location_ok(job["title"]):
        return None, []
    floor = CFG["min_pay_top"]
    if job["source"] == "Himalayas":
        hcfg = CFG.get("himalayas_filter") or {}
        if hcfg and not close_fit_title(job["title"], hcfg):
            return None, []
        if hcfg and not experience_fit(job["description"], hcfg):
            return None, []
        floor = hcfg.get("min_pay_top", floor)
        if job["pay_max"] is None:
            return None, []  # de-prioritized source: only show Himalayas roles with stated pay
    if not description_location_ok(job["description"]):
        return None, []
    if "restrictions" in job:
        ok, note = himalayas_location_ok(job["restrictions"], job["description"])
    else:
        ok, note = location_ok(job["location"], job.get("remote"), job["description"])
    if not ok:
        return None, []
    q = quota_status(job["description"])
    if q == "individual":
        return None, []
    if job["pay_max"] is not None and job["pay_max"] < floor:
        return None, []
    for what, lvl in (("drug test", drug_test_level(job["description"])),
                      ("government clearance", clearance_level(job["description"]))):
        if lvl == "required":
            SCREEN_DROPS[what].add(job_key(job["company"], job["title"]))
            return None, []
    commission = "commission tied to individual targets — check" if INDIVIDUAL_COMMISSION_RE.search(job["description"] or "") else ""
    flags = [f for f in (note, "mentions quota — check" if q == "mention" else "", commission,
                         travel_note(job["description"]), on_call_note(job["description"])) if f]
    flags += screening_notes(job["description"])
    if job["pay_max"] is None:
        return "nopay", flags
    return ("match", flags) if job["pay_max"] >= floor else (None, [])


def listed(j):
    a = age_days(j)
    if a is None:
        return "—"
    label = "today" if a == 0 else f"{a} day{'s' if a != 1 else ''}"
    return label if j.get("posted") else f"{label} (first seen)"


HOW_RANKED = ("Ranked by: customer-facing technical role (TAM, customer success/implementation engineer) over pure "
              "pre-sales; overlap with your specialties (Apple devices, identity, education, IoT/hardware, support and "
              "escalations); how many of your experience keywords the posting mentions; minus points for skills you don't have "
              "yet that the posting asks for (observability tools, Kubernetes, Terraform, a technical degree, years of "
              "pre-sales…; more if required, less if nice-to-have); Colorado/Denver connection; pay of "
              "$130k+ (very high pay counts against, as it suggests a more senior level); fresh listings up, listings over 60 "
              "days old down; no travel listed scores best, more travel lower (higher pay softens it); minus points for "
              "on-call/off-hours work, any drug-test or clearance mention, and quota, commission or location caveats; a point "
              "for listings from the company's own job board. Use the Ranking panel to change how much each one counts.")

# ---------------------------------------------------------------- recruiter contacts found in a posting

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
SKIP_EMAIL_RE = re.compile(r"accommodat|privacy|no-?reply|legal|eeo|accessib|disabilit|benefits|payroll|ethics|compliance"
                           r"|security|abuse|unsubscribe|dpo|gdpr|ada\b|support@|help@|info@|press@|media@", re.I)
PLACEHOLDER_LOCALS = {"name", "firstname", "first.last", "firstname.lastname", "yourname", "you", "email", "user",
                      "username", "jane.doe", "john.doe", "jdoe", "someone"}
NAME = r"([A-Z][a-z]+(?:[- ][A-Z][a-z]+){1,2})"
CONTACT_NAME_RES = [
    re.compile(r"\b(?:recruiter|talent (?:partner|acquisition partner)|hiring manager)\s*(?:is|will be|:|-|–)\s*" + NAME),
    re.compile(r"\b(?:reach out to|contact|email|connect with)\s+" + NAME + r"\b(?=[^.]{0,40}\b(?:recruit|talent|hiring|apply|application|questions)\b)"),
    re.compile(NAME + r",?\s+(?:our|the)\s+(?:recruiter|technical recruiter|talent partner|hiring manager)\b"),
]


def contacts_from_text(desc):
    """Names and emails a posting gives for its recruiter or hiring manager (accommodation/privacy addresses skipped)."""
    out, seen = [], set()
    desc = desc or ""
    for m in EMAIL_RE.finditer(desc):
        e = m.group(0).rstrip(".")
        # The sentence holding the email (". " ends a sentence; the email's own dots don't).
        start = max(desc.rfind(". ", 0, m.start()), desc.rfind("? ", 0, m.start()), desc.rfind("! ", 0, m.start())) + 1
        end = desc.find(". ", m.end())
        around = desc[start:end if end != -1 else len(desc)]
        local = e.split("@")[0].lower()
        if (SKIP_EMAIL_RE.search(e) or re.search(r"accommodat|disabilit|privacy|reasonable adjust", around, re.I)
                or local in PLACEHOLDER_LOCALS or re.search(r"example\.(?:com|org)$", e, re.I)
                or re.search(r"\b(?:e\.g\.|for example|such as)[^.]{0,30}$", desc[max(0, m.start() - 40):m.start()], re.I)):
            continue
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append({"type": "email", "value": e, "context": around.strip()[:200]})
    for rx in CONTACT_NAME_RES:
        for m in rx.finditer(desc):
            name = m.group(1)
            if name.lower() not in seen and not re.match(r"(?:The|Our|We|You|Please|Talent|Hiring|Human)\b", name):
                seen.add(name.lower())
                out.append({"type": "name", "value": name, "context": desc[max(0, m.start() - 60):m.end() + 60].strip()})
    return out[:6]

# ---------------------------------------------------------------- tracker (statuses, notes, hidden, settings)

STATUSES = ["", "interested", "applied", "interviewing", "offer", "rejected", "withdrawn"]
SNAPSHOT_KEYS = ("title", "company", "url", "pay", "location", "source")


def load_tracker(path=None):
    """{'roles': {...}, 'settings': {...}}; a missing file is empty, a corrupt one is set aside (never silently lost)."""
    path = path or TRACKER
    empty = {"roles": {}, "settings": {}}
    if not path.exists():
        return empty
    try:
        d = json.loads(path.read_text())
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except (ValueError, OSError) as e:
        bad = path.with_name(f"{path.name}.bad-{datetime.now():%Y%m%d-%H%M%S}")
        path.rename(bad)
        log(f"tracker.json unreadable ({e}); moved to {bad.name}")
        return empty
    d.setdefault("roles", {})
    d.setdefault("settings", {})
    return d


def save_tracker(d, path=None):
    """Atomic write: a crash mid-save can't leave a half-written file."""
    path = path or TRACKER
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def tracker_settings_into_cfg(cfg, tracker):
    """Page settings (weight multipliers, Top picks count, per-company limit) override config for this scan."""
    st = tracker.get("settings") or {}
    tp = cfg.setdefault("top_picks", {})
    if isinstance(st.get("weights"), dict):
        tp["weights"] = st["weights"]
    for k_set, k_cfg in (("top_count", "count"), ("max_per_company", "max_per_company")):
        if isinstance(st.get(k_set), int):
            tp[k_cfg] = st[k_set]


def due_followups(tracker, today=None):
    today = today or date.today().isoformat()
    return sorted(((k, r) for k, r in tracker.get("roles", {}).items()
                   if r.get("status") == "applied" and r.get("followup_due") and r["followup_due"] <= today),
                  key=lambda kr: kr[1]["followup_due"])


def apply_role_change(tracker, key, changes, today=None):
    """Validate and apply one role update from the page. Returns the updated record ({} if it was cleared).
    Raises ValueError on bad input."""
    today = today or date.today().isoformat()
    if not isinstance(key, str) or not 0 < len(key) <= 400 or not isinstance(changes, dict):
        raise ValueError("bad key or changes")
    roles = tracker.setdefault("roles", {})
    rec = dict(roles.get(key) or {})
    for field, val in changes.items():
        if field == "status":
            if val not in STATUSES:
                raise ValueError("bad status")
            if val != rec.get("status", ""):
                rec["status"], rec["status_date"] = val, today
                rec.setdefault("history", []).append([val, today])
                if val == "applied":
                    rec.setdefault("applied_date", today)
                    days = int((tracker.get("settings") or {}).get("followup_days", 7))
                    rec["followup_due"] = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
                else:
                    rec.pop("followup_due", None)  # interviewing/rejected/etc.: no follow-up reminder
        elif field == "note":
            if not isinstance(val, str) or len(val) > 5000:
                raise ValueError("bad note")
            rec["note"] = val
        elif field == "hidden":
            if not isinstance(val, bool):
                raise ValueError("bad hidden")
            rec["hidden"] = val
        elif field == "followup_due":
            if val is not None and not (isinstance(val, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", val)):
                raise ValueError("bad followup_due")
            if val is None:
                rec.pop("followup_due", None)
                rec["followed_up"] = today
            else:
                rec["followup_due"] = val
        elif field == "snapshot":
            if not isinstance(val, dict):
                raise ValueError("bad snapshot")
            snap = {k: val[k] for k in SNAPSHOT_KEYS if isinstance(val.get(k), (str, int, float)) and len(str(val[k])) <= 500}
            rec["snapshot"] = snap
        else:
            raise ValueError(f"unknown field {field}")
    if not rec.get("status") and not rec.get("note") and not rec.get("hidden"):
        roles.pop(key, None)
        return {}
    roles[key] = rec
    return rec


def apply_settings_change(tracker, changes):
    if not isinstance(changes, dict):
        raise ValueError("bad settings")
    st = tracker.setdefault("settings", {})
    cats = {k for k, _ in SCORE_CATEGORIES}
    for field, val in changes.items():
        if field == "weights":
            if not isinstance(val, dict) or not all(k in cats and isinstance(v, (int, float)) and 0 <= v <= 3
                                                    for k, v in val.items()):
                raise ValueError("bad weights")
            st["weights"] = {k: round(float(v), 2) for k, v in val.items()}
        elif field == "dark":
            if val not in (True, False, None):
                raise ValueError("bad dark")
            st["dark"] = val
        elif field in ("followup_days", "top_count", "max_per_company"):
            lo, hi = {"followup_days": (1, 60), "top_count": (1, 50), "max_per_company": (1, 10)}[field]
            if not isinstance(val, int) or isinstance(val, bool) or not lo <= val <= hi:
                raise ValueError(f"bad {field}")
            st[field] = val
        elif field == "reset_weights":
            st.pop("weights", None)
        else:
            raise ValueError(f"unknown setting {field}")
    return st

# ---------------------------------------------------------------- report page


def role_record(j, sections):
    pay = j.get("pay_max")
    return {"key": j["key"], "title": j["title"], "company": j["company"],
            "location": "Remote (US)" if "restrictions" in j else j.get("location", ""),
            "pay": round(pay) if pay else None, "posted": j.get("posted"), "first_seen": j.get("first_seen"),
            "listed": listed(j), "source": j["source"], "url": j.get("url", ""), "flags": list(j.get("flags", [])),
            "parts": j.get("parts", {}), "sections": sections,
            "contacts": contacts_from_text(j.get("description"))}


def duration_text(seconds):
    """'4 min 12 s', or '38 s' for short runs."""
    s = int(round(seconds))
    return f"{s // 60} min {s % 60} s" if s >= 60 else f"{s} s"


def report_data(new, current, nopay, stats, samsara=(), samsara_new=()):
    """Everything the interactive page needs, as one JSON-able dict."""
    roles = {}
    new_keys = {j["key"] for j in new}
    for j in current:
        roles[j["key"]] = role_record(j, ["match"] + (["new"] if j["key"] in new_keys else []))
    for j in nopay:
        roles[j["key"]] = role_record(j, ["nopay"])
    sam_new = {j["key"] for j in samsara_new}
    for j in samsara:
        r = roles.get(j["key"]) or role_record(j, [])
        r["sections"].append("samsara")
        r["samsara_flags"] = list(j["flags"])
        r["samsara_fits"] = bool(j.get("fits"))
        r["samsara_new"] = j["key"] in sam_new
        roles[j["key"]] = r
    cfg_tp = CONFIG_DEFAULTS.get("top_picks") or {}
    return {
        "scanned": f"{datetime.now():%Y-%m-%d %H:%M}",
        "took": duration_text(time.time() - _T0),
        "today": date.today().isoformat(),
        "filters": (f"Remote and open to Denver, CO; top of pay range ≥ ${CFG['min_pay_top']:,}; no individual quota; "
                    f"no required drug test or government clearance ({len(SCREEN_DROPS['drug test'])} and "
                    f"{len(SCREEN_DROPS['government clearance'])} roles dropped for those this scan)."),
        "checked": (f"Checked {stats['jobs_seen']:,} postings from {stats['boards_ok']} company job boards plus Himalayas, "
                    f"Remote OK and Remotive. Listings marked Himalayas, Remote OK or Remotive come from those sites."),
        "how": HOW_RANKED,
        "categories": SCORE_CATEGORIES,
        "statuses": STATUSES,
        # Config-file values; the page's Reset goes back to these (tracker.json settings override them).
        "defaults": {"top_count": cfg_tp.get("count", 8), "max_per_company": cfg_tp.get("max_per_company", 2),
                     "followup_days": 7},
        "errors": stats["errors"][:30],
        "notes": stats.get("notes", []),
        "roles": list(roles.values()),
    }


def render_report(data):
    """Fill the page template with the scan data (as JSON inside a <script> tag)."""
    blob = json.dumps(data).replace("</", "<\\/")  # can't close the script tag early
    return TEMPLATE.read_text().replace("/*__DATA__*/null", blob, 1)


def notify(summary, body):
    subprocess.run(["notify-send", "-u", "normal", "-a", "Job scan", summary, body], check=False)


# ---------------------------------------------------------------- local server for the interactive report

class ReportHandler(BaseHTTPRequestHandler):
    """Serves report.html and saves page changes to tracker.json. Bound to 127.0.0.1 only; writes must carry
    the X-Job-Scan header and come from this page's own origin, so other websites can't change your data."""
    lock = threading.Lock()
    tracker_path = None   # set by serve(); tests point it at a temp file
    report_path = None
    MAX_BODY = 64 * 1024

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        path = self.path.split("?")[0]
        if path in ("/", "/report.html"):
            rp = self.report_path or REPORT
            if not rp.exists():
                return self._send(404, b"No report yet: run scan_jobs.py first.", "text/plain")
            return self._send(200, rp.read_bytes(), "text/html")
        if path == "/api/state":
            with self.lock:
                return self._send(200, load_tracker(self.tracker_path))
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        port = self.server.server_address[1]
        origin = self.headers.get("Origin")
        if (not self._host_ok() or self.headers.get("X-Job-Scan") != "1"
                or (origin is not None and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"))):
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= self.MAX_BODY:
            return self._send(413, {"error": "body too large or empty"})
        try:
            body = json.loads(self.rfile.read(n))
        except ValueError:
            return self._send(400, {"error": "bad json"})
        path = self.path.split("?")[0]
        with self.lock:
            tracker = load_tracker(self.tracker_path)
            try:
                if path == "/api/role":
                    result = apply_role_change(tracker, body.get("key"), body.get("changes"))
                elif path == "/api/settings":
                    result = apply_settings_change(tracker, body.get("changes"))
                else:
                    return self._send(404, {"error": "not found"})
            except (ValueError, TypeError, AttributeError) as e:
                return self._send(400, {"error": str(e)})
            save_tracker(tracker, self.tracker_path)
        return self._send(200, {"ok": True, "result": result})


def serve(port=SERVE_PORT, open_browser=True):
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), ReportHandler)
    except OSError:
        print(f"Port {port} is busy — the report server may already be running. Open http://127.0.0.1:{port}/")
        return 1
    url = f"http://127.0.0.1:{port}/"
    print(f"Report at {url}  (changes save to {TRACKER.name}; press Ctrl+C to stop)")
    if open_browser:
        subprocess.run(["xdg-open", url], check=False)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return 0


def main():
    global CFG
    CFG = json.loads(CONFIG.read_text())
    CONFIG_DEFAULTS.clear()
    CONFIG_DEFAULTS.update(json.loads(CONFIG.read_text()))
    if "--serve" in sys.argv and "--open" not in sys.argv and "--dry-run" not in sys.argv:
        return serve()  # just serve the existing report; no scan
    dry, quiet = "--dry-run" in sys.argv, "--no-notify" in sys.argv
    stats = {"errors": [], "jobs_seen": 0, "boards_ok": 0}
    data = load_companies()

    if "--validate" in sys.argv:
        validate(data, list(data["boards"]))
        COMPANIES.write_text(json.dumps(data, indent=1))
        ok = {k: v for k, v in data["boards"].items() if v.get("ats")}
        print(f"{len(ok)} of {len(data['boards'])} companies have a job board: "
              + ", ".join(f"{a}={sum(1 for v in ok.values() if v['ats'] == a)}" for a in ATS))
        return 0

    unchecked = [s for s, v in data["boards"].items() if not v.get("checked")]
    if unchecked:
        validate(data, unchecked)

    jobs = []
    boards = [(s, v["ats"]) for s, v in data["boards"].items() if v.get("ats")]
    cache = os.environ.get("JOBSCAN_CACHE")  # developer aid: reuse a previous fetch when re-tuning filters
    if cache and Path(cache).exists():
        progress(f"Using saved fetch from {cache}", done=True)
        cached = json.loads(Path(cache).read_text())
        return finish(cached["jobs"], cached["hima"], cached["stats"], boards, data, dry, quiet)

    jobs, hima = fetch_all(boards, stats)
    jobs.extend(recheck_gone_boards(data, stats))
    stats["jobs_seen"] = len(jobs)

    jobs.extend(discover_boards(data, jobs, stats))
    if cache:
        Path(cache).write_text(json.dumps({"jobs": jobs, "hima": hima, "stats": stats}))
    return finish(jobs, hima, stats, boards, data, dry, quiet)


def samsara_roles(jobs):
    """Every Samsara role open to Denver, *without* the pay and quota filters (this replaces the old
    standalone Samsara watcher). Roles the main filters would hide are kept but labeled."""
    out = {}
    for j in jobs:
        if not j["source"].startswith("Greenhouse (samsara)"):
            continue
        if not title_ok(j["title"], CFG.get("skip_levels", ())) or not title_location_ok(j["title"]):
            continue
        if not description_location_ok(j["description"]):
            continue
        ok, note = location_ok(j["location"], j.get("remote"), j["description"])
        if not ok:
            continue
        flags = [note] if note else []
        q = quota_status(j["description"])
        if q == "individual":
            flags.append("individual quota")
        elif q == "mention":
            flags.append("mentions quota — check")
        if INDIVIDUAL_COMMISSION_RE.search(j["description"] or ""):
            flags.append("commission tied to individual targets — check")
        if j["pay_max"] is None:
            flags.append("pay not listed")
        elif j["pay_max"] < CFG["min_pay_top"]:
            flags.append(f"top of range under ${CFG['min_pay_top']:,}")
        t = travel_note(j["description"])
        if t:
            flags.append(t)
        oc = on_call_note(j["description"])
        if oc:
            flags.append(oc)
        if drug_test_level(j["description"]) == "required":
            flags.append("requires a drug test")
        if clearance_level(j["description"]) == "required":
            flags.append("requires a government clearance")
        flags += screening_notes(j["description"])
        key = job_key(j["company"], j["title"])
        out[key] = {**j, "flags": flags, "key": key}
    return sorted(out.values(), key=lambda j: -(j["pay_max"] or 0))


def finish(jobs, hima, stats, boards, data, dry, quiet):
    progress(f"Filtering and ranking {len(jobs):,} postings…")
    # Filter and dedupe (prefer direct job-board listings over aggregators).
    best = {}
    for j in jobs:
        bucket, flags = evaluate(j)
        if not bucket:
            continue
        j = {**j, "bucket": bucket, "flags": flags, "key": job_key(j["company"], j["title"])}
        prev = best.get(j["key"])
        direct = lambda x: x["source"].split(" ")[0] in ("Greenhouse", "Ashby", "Lever")
        if prev is None or (direct(j) and not direct(prev)) or (prev["bucket"] == "nopay" and bucket == "match"):
            best[j["key"]] = j
    matches = sorted((j for j in best.values() if j["bucket"] == "match"), key=lambda j: -j["pay_max"])
    nopay = sorted((j for j in best.values() if j["bucket"] == "nopay"), key=lambda j: j["company"].lower())

    tracker = load_tracker()
    tracker_settings_into_cfg(CFG, tracker)
    hidden = {k for k, r in tracker["roles"].items() if r.get("hidden")}

    first_run = not SEEN.exists()
    state = json.loads(SEEN.read_text()) if SEEN.exists() else {}
    if isinstance(state, list):
        state = {"keys": state, "himalayas_baselined": False}
    seen = set(state.get("keys", []))
    first_seen = dict(state.get("first_seen", {}))
    today = date.today().isoformat()
    for j in matches + nopay:
        first_seen.setdefault(j["key"], today)
        j["first_seen"] = first_seen[j["key"]]
        j["score"], j["why"], j["parts"] = score(j)
    picks = top_picks([j for j in matches if j["key"] not in hidden])
    samsara = samsara_roles(jobs)
    match_keys = {j["key"] for j in matches}
    for j in samsara:
        first_seen.setdefault(j["key"], today)
        j["first_seen"] = first_seen[j["key"]]
        j["fits"] = j["key"] in match_keys
        j["score"], j["why"], j["parts"] = score(j)
    # Roles that pass the main filters first (by ranking score), then the rest (also by score).
    samsara.sort(key=lambda j: (not j["fits"], -j["score"], -(j.get("pay_max") or 0)))
    samsara_baseline = "samsara_seen" not in state  # first run with this section: no alert flood
    samsara_seen = set(state.get("samsara_seen", []))
    samsara_new = [] if samsara_baseline else [j for j in samsara if j["key"] not in samsara_seen and j["key"] not in hidden]
    new = [j for j in matches if j["key"] not in seen and j["key"] not in hidden]
    # The first run where Himalayas actually returns jobs is a quiet baseline for its listings, so a
    # source coming online doesn't produce a flood of "new" alerts for roles that were already open.
    hima_baseline = bool(hima) and not state.get("himalayas_baselined")
    hima_baseline_count = 0
    if hima_baseline and not first_run:
        hima_new = [j for j in new if j["source"] == "Himalayas"]
        hima_baseline_count = len(hima_new)
        new = [j for j in new if j["source"] != "Himalayas"]

    summary = (f"{len(jobs)} postings, {stats['boards_ok']}/{len(boards)} boards OK, {len(hima)} from Himalayas; "
               f"{len(matches)} matches ({len(new)} new), {len(nopay)} pay-not-listed, {len(stats['errors'])} errors; "
               f"dropped {len(SCREEN_DROPS['drug test'])} for drug tests, "
               f"{len(SCREEN_DROPS['government clearance'])} for government clearances")
    progress("Done.", done=True)
    for n in stats.get("notes", []):
        print("NOTE", n)
        if not dry:
            log("NOTE " + n)
    if dry:
        print(summary)
        print("== TOP PICKS ==")
        for j in picks:
            parts = " ".join(f"{k}{v['pts']:+g}" for k, v in j["parts"].items())
            print(f"  [{j['score']:>4}] ${j['pay_max']:>9,.0f} | {listed(j):>18} | {j['title']} | {j['company']} | {parts} | {'; '.join(j['flags'])}")
        print("== SAMSARA ==")
        for j in samsara:
            pay = f"${j['pay_max']:,.0f}" if j.get("pay_max") else "—"
            print(f"  {'FITS' if j['fits'] else '    '} [{j['score']:>4}] {pay:>10} | {listed(j):>18} | {j['title']} | {j['location'][:50]} | {'; '.join(j['flags'])}")
        print("== ALL ==")
        for j in matches:
            print(f"{'NEW ' if j in new else '    '}${j['pay_max']:>9,.0f} | {j['title']} | {j['company']} | {j['location'][:60]} | {j['source']} | {'; '.join(j['flags'])} | {j['url']}")
        print(f"-- pay not listed: {len(nopay)}")
        for j in nopay[:25]:
            print(f"     {j['title']} | {j['company']} | {j['location'][:60]} | {j['url']}")
        for e in stats["errors"][:20]:
            print("ERR", e)
        COMPANIES.write_text(json.dumps(data, indent=1))
        return 0

    REPORT.write_text(render_report(report_data(new, matches, nopay, stats, samsara, samsara_new)))
    COMPANIES.write_text(json.dumps(data, indent=1))
    current = {j["key"] for j in matches + nopay + samsara}
    samsara_ok = any(s.startswith("samsara") for s, _ in boards) and not any(e.startswith("samsara:") for e in stats["errors"])
    SEEN.write_text(json.dumps({"keys": sorted(seen | {j["key"] for j in matches}),
                                "samsara_seen": sorted(samsara_seen | {j["key"] for j in samsara}) if samsara_ok
                                else sorted(samsara_seen),
                                "first_seen": {k: v for k, v in first_seen.items() if k in current},
                                "himalayas_baselined": state.get("himalayas_baselined", False) or bool(hima)}, indent=0))
    if "--open" in sys.argv and "--serve" not in sys.argv:
        subprocess.run(["xdg-open", str(REPORT)], check=False)
    log(summary)
    print(summary)
    print(f"Top picks: {len(picks)}, Samsara roles: {len(samsara)} ({len(samsara_new)} new). Report: {REPORT}")
    for j in new:
        log(f"NEW ${j['pay_max']:,.0f} | {j['title']} | {j['company']} | {j['url']}")

    if not quiet:
        failed_sources = len(stats["errors"]) > max(10, (len(boards) + 3) // 2)
        if first_run:
            notify(f"Job scan set up: {len(matches)} current remote SE roles ($100k+)", f"Report: {REPORT}")
        elif new:
            lines = [f"• {j['title']} — {j['company']} (${j['pay_max']:,.0f})" for j in new[:3]]
            more = f"\n…and {len(new) - 3} more" if len(new) > 3 else ""
            notify(f"{len(new)} new remote SE role(s) ($100k+)", "\n".join(lines) + more + f"\n\nReport: {REPORT}")
        if samsara_new:
            lines = [f"• {j['title']}" + (f" ({'; '.join(j['flags'])})" if j["flags"] else "") for j in samsara_new[:3]]
            more = f"\n…and {len(samsara_new) - 3} more" if len(samsara_new) > 3 else ""
            notify(f"{len(samsara_new)} new Samsara role(s) open to Denver", "\n".join(lines) + more + f"\n\nReport: {REPORT}")
        if hima_baseline_count:
            notify(f"Himalayas added {hima_baseline_count} current remote SE roles",
                   f"First successful Himalayas scan; these are already-open roles, listed in the report. Report: {REPORT}")
        due = due_followups(tracker)
        if due:
            lines = [f"• {(r.get('snapshot') or {}).get('title', k)} — {(r.get('snapshot') or {}).get('company', '')}"
                     for k, r in due[:3]]
            notify(f"{len(due)} application follow-up(s) due",
                   "\n".join(lines) + "\n\nOpen the report's Follow-ups section for contact search links.")
        if failed_sources:
            notify("Job scan had errors", f"{len(stats['errors'])} sources failed. See {LOG}")
    return 0


CFG = {"min_pay_top": 100000}
CONFIG_DEFAULTS = {}  # config.json as read, before tracker.json settings are applied
SCREEN_DROPS = {"drug test": set(), "government clearance": set()}  # job keys dropped for these, for the summary

if __name__ == "__main__":
    rc = main()
    if rc == 0 and "--serve" in sys.argv and "--open" in sys.argv and "--dry-run" not in sys.argv:
        rc = serve()  # scan finished: now serve the fresh report
    sys.exit(rc)
