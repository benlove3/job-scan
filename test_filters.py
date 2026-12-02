"""Unit tests for scan_jobs.py filters. Run: python3 -I test_filters.py"""
import importlib.util
import sys
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("scan_jobs", Path(__file__).resolve().parent / "scan_jobs.py")
sj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sj)


class Titles(unittest.TestCase):
    def test_included(self):
        for t in ["Enterprise Core Sales Engineer - West", "Senior Solutions Engineer, Enterprise",
                  "Technical Account Manager", "Sr. Technical Account Manager", "Solutions Architect - Federal",
                  "Implementation Architect", "Customer Engineer", "Solutions Consultant, Mid-Market",
                  "Staff Partner Engineer", "Presales Engineer", "Solutions Integration Engineer IV"]:
            self.assertTrue(sj.title_ok(t), t)

    def test_excluded(self):
        for t in ["Director, Field Sales Engineering", "Manager, Mid-Market Sales Engineering-Mexico",
                  "Senior Solutions Architect Operations Manager", "Account Executive, Enterprise",
                  "Software Engineer", "Head of Solutions Engineering", "Sales Engineering Manager",
                  "Solutions Engineer Intern", "Forward Deployed Engineer", "Leader, Solutions Engineer, Splunk FSI",
                  "Sr. Principal Mechanical Integration Engineer", "Senior System Integration Engineer, Memory",
                  "Field Engineer, Data Center Design and Engineering"]:
            self.assertFalse(sj.title_ok(t), t)

    def test_skip_levels(self):
        levels = ["principal", "staff", "lead"]
        self.assertFalse(sj.title_ok("Principal Solutions Architect", levels))
        self.assertFalse(sj.title_ok("Staff Solutions Architect, AI Subject Matter Expert", levels))
        self.assertTrue(sj.title_ok("Senior Solutions Engineer, Enterprise", levels))

    def test_title_location(self):
        for t in ["Sales Engineer - Seattle", "Solutions Architect, AI Infrastructure (SF/NYC, Hybrid)",
                  "Senior Solutions Engineer - APAC", "Senior Sales Engineer (East/Central)",
                  "Senior Security Solution Architect: Presales - Southern California",
                  "Senior Sales  Engineer - New York", "Senior Solution Engineer, Partnerships - Brazil",
                  "Senior Solutions Engineer, Acquisition | West Coast | Remote"]:
            self.assertFalse(sj.title_location_ok(t), t)
        for t in ["Enterprise Core Sales Engineer - West", "Solutions Architect - Federal",
                  "Sales Engineer - Central US", "Solutions Engineer, Mid-Market", "Sales Engineer - Denver"]:
            self.assertTrue(sj.title_location_ok(t), t)

    def test_description_location(self):
        self.assertFalse(sj.description_location_ok("This is a hybrid role requiring 3 days a week in the office."))
        self.assertFalse(sj.description_location_ok("Candidates must reside in the Seattle metro area."))
        self.assertTrue(sj.description_location_ok("Candidates must reside in the United States."))
        self.assertTrue(sj.description_location_ok("Must be located in Colorado or Utah."))
        self.assertTrue(sj.description_location_ok("Fully remote with up to 50% travel."))
        self.assertFalse(sj.description_location_ok("Job posted: 8/28/2026 Location: Remote Canada, Pacific Time hours"))
        self.assertTrue(sj.description_location_ok("Location: Remote US, any time zone"))
        jamf = ("This is a remote position available to individuals residing in the Midwest Territory areas. "
                "Please note that we are only able to consider applicants who are currently based in the Midwest Territory areas.")
        self.assertFalse(sj.description_location_ok(jamf))
        self.assertTrue(sj.description_location_ok("Open to candidates residing in the United States."))
        self.assertTrue(sj.description_location_ok("Open to candidates residing in Colorado, Utah, or Arizona."))
        self.assertTrue(sj.description_location_ok("We're headquartered in Denver, Colorado with employees around the globe."))

    def test_individual_commission_flag(self):
        j = dict(company="X", title="Sales Engineer", location="Remote - US", remote=None, pay_max=150000, url="u",
                 source="Greenhouse (x)", description="OTE includes estimated commission based on achieving 100% of "
                 "performance targets. Commission varies based on individual performance results.")
        bucket, flags = sj.evaluate(j)
        self.assertEqual(bucket, "match")
        self.assertIn("commission tied to individual targets — check", flags)

    def test_travel_note(self):
        self.assertEqual(sj.travel_note("Travel of 50 to 75% is required to support customers"), "travel up to 75%")
        self.assertEqual(sj.travel_note("This position requires travel up to 50% of the time"), "travel up to 50%")
        self.assertEqual(sj.travel_note("Some travel required"), "")
        self.assertEqual(sj.travel_note("Up to 20% travel"), "")

    def test_travel_percent(self):
        self.assertEqual(sj.travel_percent("Great remote role."), 0)                      # not mentioned
        self.assertEqual(sj.travel_percent("This role has no travel."), 0)
        self.assertEqual(sj.travel_percent("Occasional travel to customer sites."), 10)
        self.assertEqual(sj.travel_percent("Frequent travel across the region."), 50)
        self.assertEqual(sj.travel_percent("Willingness to travel is required."), 25)
        self.assertEqual(sj.travel_percent("Travel up to 30%."), 30)

    def test_travel_points(self):
        cfg = {"top_picks": {}}
        self.assertEqual(sj.travel_points("Remote role.", 120000, cfg)[0], 2)            # not mentioned = no travel
        self.assertEqual(sj.travel_points("No travel required.", 120000, cfg)[0], 2)
        self.assertEqual(sj.travel_points("Occasional travel.", 120000, cfg)[0], -1)
        self.assertEqual(sj.travel_points("Travel up to 50%.", 120000, cfg)[0], -4)
        self.assertEqual(sj.travel_points("Travel up to 50%.", 170000, cfg)[0], -3)       # softened by pay
        self.assertEqual(sj.travel_points("Travel up to 50%.", 230000, cfg)[0], -2)
        self.assertEqual(sj.travel_points("Occasional travel.", 230000, cfg)[0], 0)       # never turns positive
        self.assertEqual(sj.travel_points("Travel of 50 to 75% is required.", 230000, cfg)[0], -4)


class Locations(unittest.TestCase):
    def ok(self, loc, remote=None, desc=""):
        return sj.location_ok(loc, remote, desc)[0]

    def test_colorado_in_state_list(self):
        self.assertTrue(self.ok("Remote - AZ; Remote - CA; Remote - CO; Remote - NV; Remote - OR; Remote - Seattle"))

    def test_state_list_without_colorado(self):
        self.assertFalse(self.ok("Remote - MI; Remote - MN; Remote - MO; Remote - OH; Remote - WI"))
        self.assertFalse(self.ok("Remote - OK; Remote - TX"))
        # "USA" here only names the state's country (Datadog / Fivetran formats)
        self.assertFalse(self.ok("California, USA, Remote"))
        self.assertFalse(self.ok("Illinois, USA, Remote; Texas, USA, Remote"))
        self.assertFalse(self.ok("Remote, California, United States, AMER"))
        self.assertFalse(self.ok("Connecticut; Delaware; Florida; Northeast - United States"))

    def test_us_wide_entry_alongside_cities(self):
        ok, note = sj.location_ok("Remote (US); Remote (Canada); San Francisco, CA; New York, NY (HQ)")
        self.assertTrue(ok)
        self.assertIn("confirm", note)
        self.assertTrue(self.ok("Remote - US; San Francisco; New York"))
        self.assertTrue(self.ok("US-IL-Remote; Dallas, TX; US-CO-Denver"))

    def test_us_wide(self):
        self.assertTrue(self.ok("Remote - US"))
        self.assertTrue(self.ok("Remote, United States"))
        self.assertTrue(self.ok("Remote US"))
        self.assertTrue(self.ok("Remote, Colorado, United States, AMER"))

    def test_not_remote(self):
        self.assertFalse(self.ok("San Francisco, CA • New York, NY • United States"))
        self.assertFalse(self.ok("Boston, Massachusetts, USA"))
        self.assertFalse(self.ok("Dublin, Ireland", remote=False))

    def test_foreign(self):
        self.assertFalse(self.ok("Remote - United Kingdom"))
        self.assertFalse(self.ok("Remote - Islamabad & Lahore"))
        self.assertFalse(self.ok("Remote, South Korea"))
        self.assertFalse(self.ok("Remote - Mexico"))
        self.assertFalse(self.ok("BR-Brazil-Remote; BR-Sao Paulo-WW"))
        self.assertTrue(self.ok("Remote (US); Remote (Canada)"))  # US option present -> allowed

    def test_source_remote_flag(self):
        self.assertTrue(self.ok("Denver, CO", remote=True))
        self.assertFalse(self.ok("New York, NY", remote=True))  # remote but restricted to NY area

    def test_description_excludes_colorado(self):
        self.assertFalse(self.ok("Remote - US", desc="This role is open to US residents, excluding Colorado, Hawaii and Alaska."))
        self.assertTrue(self.ok("Remote - US", desc="Open to all US states except San Francisco Bay Area metros."))

    def test_himalayas(self):
        self.assertTrue(sj.himalayas_location_ok(["United States"])[0])
        self.assertTrue(sj.himalayas_location_ok([])[0])
        self.assertFalse(sj.himalayas_location_ok(["Canada", "United Kingdom"])[0])


class Pay(unittest.TestCase):
    def test_greenhouse_range(self):
        self.assertEqual(sj.pay_from_text("Annual OTE Salary $139,400 — $184,500 USD"), 184500)

    def test_k_suffix(self):
        self.assertEqual(sj.pay_from_text("The range is $150K - $200K plus equity"), 200000)

    def test_hourly(self):
        self.assertEqual(sj.pay_from_text("Pay: $45 - $60 per hour"), 60 * 2080)

    def test_ignores_funding_and_stipends(self):
        self.assertIsNone(sj.pay_from_text("We raised $100M and offer a $1,500 home office stipend"))
        self.assertIsNone(sj.pay_from_text("a $2 billion market"))

    def test_annualize(self):
        self.assertEqual(sj.annualize(50, "hour"), 104000)
        self.assertEqual(sj.annualize(120000, "year"), 120000)


class Quota(unittest.TestCase):
    def test_individual_dropped(self):
        samsara = ("An Enterprise Sales Engineer will still carry a quota, so a successful Enterprise Sales "
                   "Engineer will maintain a clear focus on retiring quota")
        self.assertEqual(sj.quota_status(samsara), "individual")
        self.assertEqual(sj.quota_status("This is a quota-carrying role."), "individual")
        self.assertEqual(sj.quota_status("You will own an individual sales quota"), "individual")
        self.assertEqual(sj.quota_status("consistently exceed your quarterly quota"), "individual")

    def test_team_ok(self):
        self.assertEqual(sj.quota_status("You'll help the team meet its team quota each quarter"), "mention")
        self.assertEqual(sj.quota_status("Compensation includes a bonus tied to team quota attainment"), "mention")

    def test_none(self):
        self.assertEqual(sj.quota_status("Base salary plus OTE commission and equity"), "")


class Evaluate(unittest.TestCase):
    def job(self, **kw):
        base = dict(company="X", title="Technical Account Manager", location="Remote - US", remote=None,
                    description="Great role.", pay_max=130050, url="u", source="Greenhouse (x)")
        base.update(kw)
        return base

    def test_match(self):
        self.assertEqual(sj.evaluate(self.job())[0], "match")

    def test_low_pay(self):
        self.assertIsNone(sj.evaluate(self.job(pay_max=95000))[0])

    def test_top_of_range_counts(self):
        # Samsara Solutions Integration Engineer III: $87,465-$117,600
        self.assertEqual(sj.evaluate(self.job(title="Solutions Integration Engineer III", pay_max=117600))[0], "match")

    def test_no_pay(self):
        self.assertEqual(sj.evaluate(self.job(pay_max=None))[0], "nopay")

    def test_quota_dropped(self):
        self.assertIsNone(sj.evaluate(self.job(description="You will carry a quota."))[0])


class DatesAndScoring(unittest.TestCase):
    def test_to_date(self):
        self.assertEqual(sj.to_date("2026-10-22T00:41:23-04:00"), "2026-10-22")   # Greenhouse
        self.assertEqual(sj.to_date("2026-06-25T09:59:57.840+00:00"), "2026-06-25")  # Ashby
        self.assertEqual(sj.to_date(1792767640768), "2026-10-23")                 # Lever (ms)
        self.assertEqual(sj.to_date(1795110529), "2026-11-19")                    # Himalayas (s)
        self.assertIsNone(sj.to_date(None))
        self.assertIsNone(sj.to_date("soon"))

    def test_age(self):
        from datetime import date
        self.assertEqual(sj.age_days({"posted": "2026-11-01"}, date(2026, 11, 29)), 28)
        self.assertEqual(sj.age_days({"first_seen": "2026-11-28"}, date(2026, 11, 29)), 1)
        self.assertIsNone(sj.age_days({}))

    def base(self, **kw):
        j = dict(company="X", title="Technical Account Manager", location="USA - Remote", description="",
                 pay_max=140000, url="u", source="Greenhouse (x)", flags=[], posted=None)
        j.update(kw)
        return j

    def test_ping_like_role_scores_high(self):
        ping = self.base(company="Ping Identity", description="We're headquartered in Denver, Colorado. Identity "
                         "management, SSO, escalation of support tickets, SaaS cloud APIs, integrations, troubleshoot.")
        generic = self.base(title="Sales Engineer", description="Sell our product.")
        self.assertGreater(sj.score(ping)[0], sj.score(generic)[0] + 5)
        self.assertIn("Colorado/Denver connection", sj.score(ping)[1])

    def test_flags_and_age_lower_score(self):
        clean = self.base()
        flagged = self.base(flags=["mentions quota — check", "commission tied to individual targets — check"])
        self.assertEqual(sj.score(clean)[0] - sj.score(flagged)[0], 3)
        from datetime import date, timedelta
        fresh = self.base(posted=(date.today() - timedelta(days=3)).isoformat())
        old = self.base(posted=(date.today() - timedelta(days=90)).isoformat())
        self.assertEqual(sj.score(fresh)[0] - sj.score(old)[0], 4)

    def test_specialties_ignore_boilerplate(self):
        eeo = self.base(title="Sales Engineer", description="We do not discriminate based on sexual orientation, gender "
                        "identity or expression. Education: Bachelor's degree. Works across devices.")
        self.assertFalse(any("matches your" in w for w in sj.score(eeo)[1]))
        real = self.base(description="Support K-12 school districts with SSO and Jamf-managed iPad fleets.")
        why = " ".join(sj.score(real)[1])
        for name in ("Apple devices", "identity", "education"):
            self.assertIn(name, why)

    def test_hybrid_boilerplate_and_except_lists(self):
        self.assertTrue(sj.description_location_ok(
            "Our teams contribute effectively, whether they are working on-site, in a hybrid model, or fully remotely."))
        self.assertTrue(sj.description_location_ok("This is a remote position open to candidates residing in the US "
                        "except the San Francisco Bay Metro Area, NYC Metro Area, and Washington, D.C. Metro Area."))
        self.assertFalse(sj.description_location_ok("This position is not remote; it is a hybrid position based in Austin."))

    def test_on_call(self):
        ping = ("Occasional availability during off-hours to act as a liaison or escalation point of contact. "
                "On-call may be a requirement for this position.")
        samsara = "may need to be online for some after-hour or weekend coverage depending on the customers' needs."
        self.assertEqual(sj.on_call_level(ping), "occasional")
        self.assertEqual(sj.on_call_level(samsara), "occasional")
        self.assertEqual(sj.on_call_level("You will participate in the on-call rotation."), "required")
        self.assertEqual(sj.on_call_level("We provide 24/7 support to our customers."), "")
        self.assertEqual(sj.on_call_level("Experience with PagerDuty and Datadog."), "")
        self.assertEqual(sj.on_call_level("Remote role, standard business hours."), "")
        cfg = {"top_picks": {}}
        self.assertEqual(sj.on_call_points(ping, cfg)[0], -2)
        self.assertEqual(sj.on_call_points("Join the on-call rotation.", cfg)[0], -3)
        self.assertEqual(sj.on_call_points("Remote role.", cfg)[0], 0)
        self.assertEqual(sj.on_call_note("Join the on-call rotation."), "on-call / off-hours required")

    def test_on_call_edge_cases(self):
        self.assertEqual(sj.on_call_level("There will also be the potential need to volunteer for holiday coverage on a stipend basis."), "occasional")
        self.assertEqual(sj.on_call_level("You work as one team with your Account Executives, not as an on-call technical resource."), "")
        self.assertEqual(sj.on_call_level("Flex to customer needs or your own preferred work-style (doing research, building things, etc. off hours)."), "")
        self.assertEqual(sj.on_call_level("Work in your own time zone. You will join the on-call rotation."), "required")

    def test_timezone_restrictions(self):
        self.assertFalse(sj.description_location_ok("** Open to remote within the Central Time Zone only**"))
        self.assertFalse(sj.description_location_ok("Candidates must be based in the Eastern time zone."))
        self.assertTrue(sj.description_location_ok("Must be based in MST or PST time zone"))
        self.assertTrue(sj.description_location_ok("Our team spans multiple time zones across 12 countries."))
        self.assertTrue(sj.description_location_ok("Work in your own time zone; we align key meetings across a shared window."))

    def test_top_picks_limits_per_company(self):
        jobs = [dict(self.base(company="A", title=f"TAM {i}"), score=10 - i) for i in range(4)]
        jobs += [dict(self.base(company="B"), score=1)]
        picks = sj.top_picks(jobs, {"top_picks": {"count": 3, "max_per_company": 2}})
        self.assertEqual([p["company"] for p in picks], ["A", "A", "B"])


class DrugTestAndClearance(unittest.TestCase):
    """Required -> dropped; preferred/possible -> flagged (-4 in Top picks); mentioned as not required -> -2."""
    def test_required(self):
        for d in ["All employment is contingent upon the successful clearance of a background check and drug test.",
                  "Security Clearance: This position requires an active U.S. Secret Security Clearance.",
                  "Must be able to obtain and maintain a federal Public Trust designation.",
                  "Qualifications: 5+ years in presales. Active Secret clearance. Expected travel: 20%.",
                  "Secret Clearance is preferred, or the ability to obtain Secret Clearance required.",
                  "Location: Ottawa Security Clearance: Active Top Secret clearance is mandatory for this role What You'll Do May…"]:
            self.assertEqual("required", max(sj.drug_test_level(d), sj.clearance_level(d)), d)

    def test_maybe(self):
        self.assertEqual("maybe", sj.drug_test_level(
            "a background screen, which may include checks for criminal records and/or drug screening, depending on the position"))
        for d in ["Government security requirements may be needed; active security clearance a plus.",
                  "Nice To Haves Active security clearance or the ability to obtain and maintain one.",
                  "Must be a U.S. citizen and be able to obtain a security clearance if required by federal clients.",
                  "Preferred Experience at an OT company. " + "Certifications such as CISSP. " * 20
                  + "Eligibility for or experience working in environments requiring U.S. security clearance"]:
            self.assertEqual("maybe", sj.clearance_level(d), d)

    def test_mentioned_or_ignored(self):
        self.assertEqual("mentioned", sj.clearance_level("TS/SCI security clearance is a plus, but not a requirement."))
        for d in ["Fertility drug coverage (up to $4,000 lifetime)", "We maintain a drug-free workplace.",
                  "Everbridge does not require or administer lie detector (polygraph) tests as a condition of employment",
                  "Pay depends on work location, applicable security clearance requirements, market conditions",
                  "Elsevier Drug Information sits inside clinical workflows."]:
            self.assertEqual("", sj.drug_test_level(d) + sj.clearance_level(d), d)

    def test_evaluate_drops_and_scores(self):
        base = dict(company="Acme", title="Technical Account Manager", location="Remote - US", remote=True,
                    pay_max=150000, url="", source="Greenhouse (acme)", posted=None)
        req = dict(base, description="Fully remote in the US. Offers are contingent on passing a drug screen.")
        self.assertIsNone(sj.evaluate(req)[0])
        soft = dict(base, description="Fully remote in the US. Active security clearance a plus.")
        bucket, flags = sj.evaluate(soft)
        self.assertEqual("match", bucket)
        plain = dict(base, description="Fully remote in the US.")
        s_soft = sj.score(dict(soft, flags=flags))[0]
        s_plain = sj.score(dict(plain, flags=sj.evaluate(plain)[1]))[0]
        self.assertEqual(s_plain - 4, s_soft)


class SamsaraLikeAnyCompany(unittest.TestCase):
    """Samsara no longer has its own section: its roles go through the same filters as every company."""
    def j(self, title, loc, desc="Great role.", pay=184500):
        return dict(company="Samsara", title=title, location=loc, remote=None, description=desc, pay_max=pay,
                    url="u", source="Greenhouse (samsara)")

    def test_main_filters_apply(self):
        west = self.j("Enterprise Core Sales Engineer - West",
                      "Remote - AZ; Remote - CA; Remote - CO; Remote - NV; Remote - OR; Remote - Seattle",
                      "An Enterprise Sales Engineer will still carry a quota.")
        self.assertIsNone(sj.evaluate(west)[0])                                    # individual quota: dropped
        self.assertEqual(sj.evaluate(self.j("Technical Account Manager", "Remote - US; USA", pay=130050))[0], "match")
        self.assertIsNone(sj.evaluate(self.j("Solutions Integration Engineer III", "Remote - US", pay=95000))[0])
        self.assertFalse(hasattr(sj, "samsara_roles"))

    def test_report_has_no_samsara_fields(self):
        role = dict(self.j("Technical Account Manager", "Remote - US"), key="samsara|technical account manager",
                    flags=[], parts={}, posted=None, first_seen=None)
        stats = {"jobs_seen": 1, "boards_ok": 1, "errors": []}
        data = sj.report_data([], [role], [], stats)
        self.assertEqual(data["roles"][0]["sections"], ["match"])
        self.assertFalse(any(k.startswith("samsara") for k in data["roles"][0]))


class TopPickCandidates(unittest.TestCase):
    def test_applied_or_later_leave_top_picks(self):
        self.assertEqual(sj.APPLIED_OR_LATER, {"applied", "interviewing", "offer", "rejected", "withdrawn"})
        jobs = [{"key": k} for k in ("new", "interested", "applied", "interviewing", "rejected", "hidden")]
        tracker = {"roles": {"interested": {"status": "interested"}, "applied": {"status": "applied"},
                             "interviewing": {"status": "interviewing"}, "rejected": {"status": "rejected"},
                             "hidden": {"hidden": True}}}
        self.assertEqual([j["key"] for j in sj.top_pick_candidates(jobs, tracker)], ["new", "interested"])
        self.assertEqual(len(sj.top_pick_candidates(jobs, {"roles": {}})), 6)


class FakeClock:
    def __init__(self):
        self.t, self.slept = 0.0, []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class HimalayasPacing(unittest.TestCase):
    CFG = {"himalayas_queries": ["sales engineer"], "himalayas_max_pages_per_query": 3, "himalayas_delay_seconds": 1.2}

    def setUp(self):
        self.saved_key = sj.himalayas_key
        sj.himalayas_key = lambda cfg: "test-key"

    def tearDown(self):
        sj.himalayas_key = self.saved_key

    def page(self, n=1):
        return {"jobs": [{"title": f"SE {i}", "companyName": "Acme", "applicationLink": f"https://x/{i}"} for i in range(n)]}

    def test_pacer_allows_a_burst_then_waits_for_the_window(self):
        fc = FakeClock()
        p = sj.Pacer(per_minute=3, clock=fc.clock, sleep=fc.sleep)
        for _ in range(3):
            p.wait(); p.record(); fc.t += 1
        self.assertEqual(fc.slept, [])
        p.wait()                                   # 4th request in the same minute must wait
        self.assertAlmostEqual(fc.slept[0], 57.05)

    def test_cached_responses_dont_use_the_allowance(self):
        fc = FakeClock()
        p = sj.Pacer(per_minute=2, clock=fc.clock, sleep=fc.sleep)
        for _ in range(10):
            p.wait(); p.record(cached=True)
        self.assertEqual(fc.slept, [])

    def test_no_key_uses_fixed_pause_between_requests(self):
        fc = FakeClock()
        p = sj.Pacer(fixed_delay=1.2, clock=fc.clock, sleep=fc.sleep)
        for _ in range(3):
            p.wait()
        self.assertEqual(fc.slept, [1.2, 1.2])

    def test_short_retry_after_is_waited_out(self):
        fc, calls = FakeClock(), []

        def fetch(url, headers, fail_on_429, meta):
            calls.append(url)
            if len(calls) == 2:
                raise sj.RateLimited(url, retry_after=20)
            return self.page() if len(calls) < 4 else {"jobs": []}
        stats = {"errors": []}
        out = sj.src_himalayas(self.CFG, stats, status={}, fetch=fetch,
                               pacer=sj.Pacer(per_minute=50, clock=fc.clock, sleep=fc.sleep))
        self.assertEqual(len(out), 2)               # page 1, then page 2 after the retry
        self.assertIn(21, fc.slept)
        self.assertEqual(stats["errors"], [])
        self.assertFalse(stats.get("himalayas_limited"))

    def test_long_retry_after_skips_himalayas_for_the_run(self):
        fc = FakeClock()

        def fetch(url, headers, fail_on_429, meta):
            raise sj.RateLimited(url, retry_after=3600, details="Retry-After: 3600, X-RateLimit-Remaining: 0")
        stats = {"errors": []}
        out = sj.src_himalayas(self.CFG, stats, status={}, fetch=fetch,
                               pacer=sj.Pacer(per_minute=50, clock=fc.clock, sleep=fc.sleep))
        self.assertEqual(out, [])
        self.assertTrue(stats["himalayas_limited"])
        self.assertEqual(fc.slept, [])              # didn't sit and wait an hour
        self.assertIn("X-RateLimit-Remaining: 0", stats["errors"][0])

    def test_429_without_retry_after_waits_a_minute_then_counts_every_request(self):
        fc, calls = FakeClock(), []

        def fetch(url, headers, fail_on_429, meta):
            calls.append(url)
            if len(calls) == 1:
                raise sj.RateLimited(url)
            meta["cached"] = True
            return self.page() if len(calls) < 4 else {"jobs": []}
        stats = {"errors": []}
        pacer = sj.Pacer(per_minute=50, clock=fc.clock, sleep=fc.sleep)
        out = sj.src_himalayas(self.CFG, stats, status={}, fetch=fetch, pacer=pacer)
        self.assertEqual(len(out), 2)
        self.assertEqual(fc.slept, [61])
        self.assertTrue(pacer.strict)
        self.assertEqual(len(pacer.recent), 3)      # cached replies after the wait count (the 429 aged out)


class BoardRecheck(unittest.TestCase):
    def setUp(self):
        self.saved = (sj.ATS, sj.probe)

    def tearDown(self):
        sj.ATS, sj.probe = self.saved

    def run_recheck(self, found):
        sj.probe = lambda slug: found[slug]
        sj.ATS = {"lever": lambda s: [], "ashby": lambda s: [{"title": f"{s} job"}], "greenhouse": lambda s: []}
        data = {"boards": {"latch": {"ats": "lever", "checked": "2026-11-01"},
                           "kraken": {"ats": "lever", "checked": "2026-11-01"}}}
        stats = {"errors": [], "boards_ok": 0, "gone_boards": ["latch", "kraken"]}
        return sj.recheck_gone_boards(data, stats), data, stats

    def test_moved_board_is_fetched_from_its_new_system(self):
        jobs, data, stats = self.run_recheck({"latch": ("ashby", 1), "kraken": (None, 0)})
        self.assertEqual(jobs, [{"title": "latch job"}])
        self.assertEqual(data["boards"]["latch"]["ats"], "ashby")
        self.assertIsNone(data["boards"]["kraken"]["ats"])     # gone everywhere: no longer fetched
        self.assertEqual(stats["errors"], [])
        self.assertEqual(stats["boards_ok"], 1)
        self.assertEqual(len(stats["notes"]), 2)

    def test_board_still_on_same_system_is_reported_once(self):
        jobs, data, stats = self.run_recheck({"latch": ("lever", 3), "kraken": ("lever", 2)})
        self.assertEqual(jobs, [])
        self.assertEqual(len(stats["errors"]), 2)


class Discovery(unittest.TestCase):
    def setUp(self):
        self.saved = (sj.validate, sj.ATS, sj.CFG)

    def tearDown(self):
        sj.validate, sj.ATS, sj.CFG = self.saved

    def test_slug_guesses(self):
        self.assertEqual(sj.slug_guesses("Secure Code Warrior"), ["securecodewarrior", "secure-code-warrior"])
        self.assertEqual(sj.slug_guesses("Acme Health, Inc."), ["acmehealth", "acme-health"])
        self.assertEqual(sj.slug_guesses("Ethena"), ["ethena"])
        self.assertEqual(sj.slug_guesses("AT&T"), ["atandt"])
        self.assertEqual(sj.slug_guesses("X"), [])

    def test_sources_take_turns_and_known_companies_are_skipped(self):
        jobs = ([{"source": "Himalayas", "title": "Sales Engineer", "company_slug": f"h{i}"} for i in range(5)]
                + [{"source": "Remote OK", "title": "Solutions Engineer", "company": "Rok Labs"},
                   {"source": "Remotive", "title": "Technical Account Manager", "company": "Known"},
                   {"source": "Remote OK", "title": "Marketing Manager", "company": "Wrong Role"}])
        cand = sj.discovery_candidates(jobs, {"known", "h1"}, 4)
        self.assertEqual(cand, ["h0", "roklabs", "rok-labs", "h2"])

    def test_stale_no_board_entries_are_rechecked_oldest_first(self):
        from datetime import date
        data = {"boards": {"a": {"ats": None, "checked": "2026-10-01"}, "b": {"ats": None, "checked": "2026-09-01"},
                           "c": {"ats": None, "checked": "2026-11-20"}, "d": {"ats": "lever", "checked": "2026-01-01"}}}
        self.assertEqual(sj.stale_no_board(data, date(2026, 11, 30), 30, 25), ["b", "a"])
        self.assertEqual(sj.stale_no_board(data, date(2026, 11, 30), 30, 1), ["b"])

    def test_discover_boards_fetches_found_boards_and_notes_rechecked_ones(self):
        from datetime import date
        sj.CFG = {"max_discovery_probes": 10, "recheck_no_board_days": 30, "recheck_per_run": 5}
        data = {"boards": {"oldco": {"ats": None, "checked": "2026-09-01"}}}

        def fake_validate(data, slugs, label=""):
            for s in slugs:
                data["boards"][s] = {"ats": "lever" if s in ("oldco", "newco") else None, "checked": "2026-11-30"}
        sj.validate = fake_validate
        sj.ATS = {"lever": lambda s: [{"company": s}]}
        jobs = [{"source": "Himalayas", "title": "Sales Engineer", "company_slug": "newco"},
                {"source": "Himalayas", "title": "Sales Engineer", "company_slug": "nobody"}]
        stats = {"errors": [], "boards_ok": 0}
        found = sj.discover_boards(data, jobs, stats, today=date(2026, 11, 30))
        self.assertEqual(sorted(j["company"] for j in found), ["newco", "oldco"])
        self.assertEqual(stats["notes"], ["oldco: now has a lever job board (added to the scan)"])
        self.assertEqual(stats["boards_ok"], 0)


class FetchAll(unittest.TestCase):
    def test_sources_run_at_the_same_time_and_keep_board_first_order(self):
        import threading
        import time
        saved = (sj.ATS, sj.src_himalayas, sj.src_remoteok, sj.src_remotive, sj.CFG)
        running, peak, lock = [0], [0], threading.Lock()

        def slow(name):
            def f(*a, **k):
                with lock:
                    running[0] += 1
                    peak[0] = max(peak[0], running[0])
                time.sleep(0.2)
                with lock:
                    running[0] -= 1
                return [{"source": name}]
            return f
        try:
            sj.ATS = {"greenhouse": slow("board")}
            sj.src_himalayas, sj.src_remoteok, sj.src_remotive = slow("hima"), slow("rok"), slow("rem")
            sj.CFG = {"board_workers": 4}
            start = time.time()
            jobs, hima = sj.fetch_all([("a", "greenhouse"), ("b", "greenhouse")], {"errors": [], "boards_ok": 0})
            elapsed = time.time() - start
        finally:
            sj.ATS, sj.src_himalayas, sj.src_remoteok, sj.src_remotive, sj.CFG = saved
        self.assertEqual([j["source"] for j in jobs], ["board", "board", "hima", "rok", "rem"])
        self.assertEqual(hima, [{"source": "hima"}])
        self.assertGreaterEqual(peak[0], 3)         # boards and Himalayas overlapped
        self.assertLess(elapsed, 0.75)              # one after another would take 1.0 s


class HimalayasStrict(unittest.TestCase):
    def setUp(self):
        import json
        self.saved = sj.CFG
        sj.CFG = json.loads((Path(__file__).resolve().parent / "config.json").read_text())

    def tearDown(self):
        sj.CFG = self.saved

    FIT = ("Remote role supporting SaaS customers: troubleshoot API integrations, run demos, "
           "and partner with our technical support team.")

    def job(self, title, pay=150000, desc=FIT):
        return dict(company="X", title=title, location="Remote", remote=True, restrictions=["United States"],
                    description=desc, pay_max=pay, url="u", source="Himalayas")

    def test_experience_fit(self):
        self.assertIsNone(sj.evaluate(self.job("Energy Solutions Consultant", desc="Help businesses cut power bills."))[0])
        self.assertIsNone(sj.evaluate(self.job("Solutions Consultant", desc="Run demos and onboard new merchants."))[0])
        self.assertEqual(sj.evaluate(self.job("Technical Account Manager"))[0], "match")

    def test_new_regions(self):
        self.assertFalse(sj.title_location_ok("Sales Engineer, Identity Security - Mid-West"))
        self.assertFalse(sj.title_location_ok("Sr. Solutions Engineer, Enterprise (TOLA)"))

    def test_close_fit_kept(self):
        for t in ["Technical Account Manager", "Senior Solutions Engineer", "Sales Engineer",
                  "Customer Success Engineer", "Implementation Consultant"]:
            self.assertEqual(sj.evaluate(self.job(t))[0], "match", t)

    def test_off_target_dropped(self):
        for t in ["Senior Solutions Architect, AI Factory", "Field Sales Engineer", "Salesforce Solution Engineer",
                  "Investment Solutions Consultant", "Senior Cybersecurity Pre-Sales Technical Architect",
                  "Solution Architect (Fiber)"]:
            self.assertIsNone(sj.evaluate(self.job(t))[0], t)

    def test_higher_floor_and_no_pay(self):
        self.assertIsNone(sj.evaluate(self.job("Sales Engineer", 120000))[0])
        self.assertIsNone(sj.evaluate(self.job("Sales Engineer", None))[0])
        # company job boards keep the $100k floor
        board = dict(self.job("Sales Engineer", 120000), source="Greenhouse (x)", location="Remote - US")
        board.pop("restrictions")
        self.assertEqual(sj.evaluate(board)[0], "match")


class ScoreParts(unittest.TestCase):
    JOB = dict(company="Acme", title="Technical Account Manager", location="Remote - US; Denver, CO", remote=True,
               pay_max=150000, url="", source="Greenhouse (acme)", posted=None, flags=["mentions quota — check"],
               description="Support enterprise customers with SSO and escalations. Travel up to 30%.")

    def test_parts_add_up(self):
        pts, why, parts = sj.score(self.JOB, sj.CFG)
        self.assertEqual(pts, sum(v["pts"] for v in parts.values()))
        self.assertEqual({"role", "specialty", "colorado", "pay", "travel", "caveats", "direct"} - set(parts), set())
        self.assertIn("Colorado/Denver connection", why)

    def test_multipliers(self):
        base = sj.score(self.JOB, sj.CFG)[0]
        cfg = {**sj.CFG, "top_picks": {**sj.CFG.get("top_picks", {}), "weights": {"role": 0, "travel": 2}}}
        pts, _, parts = sj.score(self.JOB, cfg)
        self.assertEqual(pts, base - parts["role"]["pts"] + parts["travel"]["pts"])
        self.assertEqual(sj.weighted_total({"a": {"pts": 3}, "b": {"pts": -1}}, {"a": 0.5}), 0.5)

    def test_multipliers_change_order(self):
        a = dict(self.JOB, company="A", flags=[], location="Remote - US", description="Remote.",
                 posted=sj.date.today().isoformat())                                     # TAM: role +3, fresh +2                 # TAM: role +3
        b = dict(self.JOB, company="B", title="Sales Engineer", flags=[], location="Denver, CO",
                 description="Remote.")                                                   # SE: role +1, Colorado +2
        for j in (a, b):
            j["score"], j["why"], j["parts"] = sj.score(j, sj.CFG)
        self.assertGreater(a["score"], b["score"])
        cfg = {"top_picks": {"weights": {"role": 0, "colorado": 3}}}
        for j in (a, b):
            j["score"] = sj.weighted_total(j["parts"], cfg["top_picks"]["weights"])
        self.assertEqual([j["company"] for j in sj.top_picks([a, b], {"top_picks": {"count": 2}})], ["B", "A"])

    def test_duration_text(self):
        self.assertEqual(sj.duration_text(38.4), "38 s")
        self.assertEqual(sj.duration_text(252), "4 min 12 s")
        self.assertEqual(sj.duration_text(60), "1 min 0 s")


class SkillGaps(unittest.TestCase):
    CFG = {"top_picks": {"gaps": {"required_penalty": -3, "preferred_penalty": -1, "max_penalty": -9}}}
    STRETCH = ("Requirements\nHands-on experience running production observability platforms such as Datadog, Splunk, "
               "or Grafana.\nNice to have\nFamiliarity with Kubernetes and AWS.")

    def test_required_vs_nice_to_have(self):
        self.assertEqual(sj.skill_gaps(self.STRETCH),
                         {"observability tools": "required", "Kubernetes / containers": "preferred"})
        pts, why = sj.skill_gap_points(self.STRETCH, self.CFG)
        self.assertEqual(pts, -4)
        self.assertEqual(why, "stretch: asks for observability tools; nice-to-have: Kubernetes / containers")

    def test_preferred_qualifications_heading(self):
        # Both heading patterns end at the same spot in "Preferred Qualifications"; it's still a Preferred heading.
        d = "Preferred Qualifications\nExperience with Terraform."
        self.assertEqual(sj.skill_gaps(d), {"infrastructure as code": "preferred"})

    def test_mentions_without_an_experience_ask(self):
        for d in ["Snowflake is the AI Data Cloud.", "You'll help customers adopt Kubernetes.",
                  "You will also commit to learning Ansible Automation, if not already proficient."]:
            self.assertEqual(sj.skill_gaps(d), {}, d)
        own = "You combine deep technical expertise to position Databricks as the foundation of their data strategy."
        self.assertEqual(sj.skill_gaps(own, company="Databricks"), {})
        self.assertIn("data engineering", sj.skill_gaps(own, company="Acme"))

    def test_either_or_lists_the_user_meets(self):
        for d in ["Experience with at least one scripting language, such as Python, JavaScript, or Java.",
                  "Working knowledge of SQL, data warehousing, or BI tools (Tableau, Looker)."]:
            self.assertEqual(sj.skill_gaps(d), {}, d)
        self.assertEqual(sj.skill_gaps("Experience with JavaScript and React.js."), {"JavaScript / TypeScript": "required"})
        self.assertEqual(sj.skill_gaps("Experience with Java and C#."), {"Java / C# / Go / C++": "required"})
        self.assertEqual(sj.skill_gaps("Experience with JavaScript."), {"JavaScript / TypeScript": "required"})

    def test_technical_degree(self):
        self.assertEqual(sj.skill_gaps("You hold a BS in Computer Science or a closely related field."),
                         {"technical degree": "required"})
        for d in ["Bachelor's degree in Computer Science or equivalent experience.",
                  "Bachelor's degree in computer science, engineering, finance, business, or a related field."]:
            self.assertEqual(sj.skill_gaps(d), {}, d)

    def test_years_of_presales(self):
        self.assertEqual(sj.skill_gaps("5+ years of experience as a Sales Engineer in healthcare technology."),
                         {"years of pre-sales experience": "required"})
        for d in ["2+ years experience working with customers in a pre-sales, customer success, or support capacity.",
                  "4+ years in a customer-facing technical role: solutions engineering, sales engineering, implementation."]:
            self.assertEqual(sj.skill_gaps(d), {}, d)

    def test_penalty_is_capped(self):
        d = ("Requirements: experience with Datadog. Experience with Kubernetes. Experience with Terraform. "
             "Experience with Kafka. Experience with BGP.")
        self.assertEqual(len(sj.skill_gaps(d)), 5)
        self.assertEqual(sj.skill_gap_points(d, self.CFG)[0], -9)

    def test_stretch_ranks_below_a_fit(self):
        base = dict(company="X", title="Technical Account Manager", location="Remote - US", pay_max=160000, url="",
                    source="Greenhouse (x)", flags=[], posted=None)
        fit = dict(base, description="Support enterprise customers with SSO and escalations.")
        stretch = dict(base, description="Support enterprise customers with SSO and escalations. " + self.STRETCH)
        fit_pts, stretch_pts = sj.score(fit, self.CFG)[0], sj.score(stretch, self.CFG)
        self.assertEqual(fit_pts - stretch_pts[0], 4)
        self.assertEqual(stretch_pts[2]["gaps"]["pts"], -4)
        self.assertIn("stretch: asks for observability tools", " ".join(stretch_pts[1]))
        self.assertIn("gaps", dict(sj.SCORE_CATEGORIES))


class Contacts(unittest.TestCase):
    def test_finds_recruiter_and_skips_accommodation_email(self):
        d = ("Questions about the role? Reach out to Jordan Smith, our technical recruiter, at jordan.smith@acme.com. "
             "If you need an accommodation during the application process, email accommodations@acme.com. "
             "Privacy questions: privacy@acme.com")
        vals = [c["value"] for c in sj.contacts_from_text(d)]
        self.assertIn("jordan.smith@acme.com", vals)
        self.assertIn("Jordan Smith", vals)
        self.assertNotIn("accommodations@acme.com", vals)
        self.assertNotIn("privacy@acme.com", vals)

    def test_accommodation_context_skips_personal_email(self):
        d = "For reasonable accommodations please contact Pat at pat.lee@acme.com."
        self.assertEqual(sj.contacts_from_text(d), [])

    def test_placeholders_skipped(self):
        d = "Legitimate emails always use our domain (e.g., name@checkr.com or name@ext.checkr.com). Write to jane.doe@example.com."
        self.assertEqual(sj.contacts_from_text(d), [])

    def test_nothing(self):
        self.assertEqual(sj.contacts_from_text("We are hiring. Apply below."), [])


class Tracker(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "tracker.json"
        sj.LOG = self.dir / "scan.log"

    def test_missing_and_corrupt(self):
        self.assertEqual(sj.load_tracker(self.path), {"roles": {}, "settings": {}})
        self.path.write_text("{not json")
        self.assertEqual(sj.load_tracker(self.path), {"roles": {}, "settings": {}})
        self.assertTrue(any(p.name.startswith("tracker.json.bad-") for p in self.dir.iterdir()))  # set aside, not lost

    def test_save_roundtrip(self):
        d = {"roles": {"a|b": {"status": "applied"}}, "settings": {}}
        sj.save_tracker(d, self.path)
        self.assertEqual(sj.load_tracker(self.path), d)

    def test_applied_starts_followup_and_moving_on_clears_it(self):
        tr = {"roles": {}, "settings": {"followup_days": 7}}
        r = sj.apply_role_change(tr, "acme|tam", {"status": "applied"}, today="2026-11-30")
        self.assertEqual((r["applied_date"], r["followup_due"]), ("2026-11-30", "2026-12-07"))
        self.assertEqual(sj.due_followups(tr, "2026-12-06"), [])
        self.assertEqual(len(sj.due_followups(tr, "2026-12-07")), 1)
        r = sj.apply_role_change(tr, "acme|tam", {"status": "interviewing"}, today="2026-12-02")
        self.assertNotIn("followup_due", r)
        self.assertEqual([h[0] for h in r["history"]], ["applied", "interviewing"])

    def test_followup_done_and_snooze(self):
        tr = {"roles": {}, "settings": {}}
        sj.apply_role_change(tr, "k", {"status": "applied"}, today="2026-11-30")
        sj.apply_role_change(tr, "k", {"followup_due": "2026-12-20"})
        self.assertEqual(tr["roles"]["k"]["followup_due"], "2026-12-20")
        sj.apply_role_change(tr, "k", {"followup_due": None}, today="2026-12-01")
        self.assertNotIn("followup_due", tr["roles"]["k"])
        self.assertEqual(tr["roles"]["k"]["followed_up"], "2026-12-01")

    def test_empty_record_removed_and_validation(self):
        tr = {"roles": {}, "settings": {}}
        sj.apply_role_change(tr, "k", {"hidden": True})
        sj.apply_role_change(tr, "k", {"hidden": False})
        self.assertEqual(tr["roles"], {})
        for bad in [{"status": "hired!"}, {"note": 5}, {"hidden": "yes"}, {"followup_due": "soon"}, {"evil": 1}]:
            with self.assertRaises(ValueError):
                sj.apply_role_change(tr, "k", bad)
        with self.assertRaises(ValueError):
            sj.apply_settings_change(tr, {"weights": {"role": 9}})
        with self.assertRaises(ValueError):
            sj.apply_settings_change(tr, {"weights": {"nonsense": 1}})
        sj.apply_settings_change(tr, {"weights": {"role": 2}, "dark": True, "top_count": 10})
        self.assertEqual(tr["settings"], {"weights": {"role": 2.0}, "dark": True, "top_count": 10})

    def test_settings_feed_scan_config(self):
        cfg = {"top_picks": {"count": 8}}
        sj.tracker_settings_into_cfg(cfg, {"settings": {"weights": {"travel": 2}, "top_count": 12}})
        self.assertEqual(cfg["top_picks"], {"count": 12, "weights": {"travel": 2}})


class ReportServer(unittest.TestCase):
    """Run the real handler on a temporary port with temp files."""
    @classmethod
    def setUpClass(cls):
        import tempfile, threading
        cls.dir = Path(tempfile.mkdtemp())
        (cls.dir / "report.html").write_text("<html>report</html>")
        sj.ReportHandler.tracker_path = cls.dir / "tracker.json"
        sj.ReportHandler.report_path = cls.dir / "report.html"
        cls.httpd = sj.ThreadingHTTPServer(("127.0.0.1", 0), sj.ReportHandler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, method, path, body=None, headers=None):
        import http.client, json
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json", **(headers or {})}
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.status, r.read()
        c.close()
        return out

    def test_get_report_and_state(self):
        code, body = self.req("GET", "/")
        self.assertEqual((code, body), (200, b"<html>report</html>"))
        self.assertEqual(self.req("GET", "/api/state")[0], 200)
        self.assertEqual(self.req("GET", "/secrets.json")[0], 404)

    def test_post_saves(self):
        import json
        ok = {"X-Job-Scan": "1"}
        code, _ = self.req("POST", "/api/role", {"key": "acme|tam", "changes": {"status": "applied", "note": "hi"}}, ok)
        self.assertEqual(code, 200)
        saved = json.loads((self.dir / "tracker.json").read_text())
        self.assertEqual(saved["roles"]["acme|tam"]["note"], "hi")
        self.assertEqual(self.req("POST", "/api/settings", {"changes": {"dark": True}}, ok)[0], 200)
        self.assertEqual(self.req("POST", "/api/role", {"key": "x", "changes": {"status": "bogus"}}, ok)[0], 400)

    def test_rejects_foreign_writes(self):
        body = {"key": "acme|x", "changes": {"hidden": True}}
        self.assertEqual(self.req("POST", "/api/role", body)[0], 403)                                   # no header
        self.assertEqual(self.req("POST", "/api/role", body, {"X-Job-Scan": "1", "Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/role", body, {"X-Job-Scan": "1", "Host": "evil.example"})[0], 403)
        self.assertEqual(self.req("GET", "/api/state", None, {"Host": "evil.example:80"})[0], 403)    # DNS rebinding
        self.assertEqual(self.req("OPTIONS", "/api/role")[0], 501)                                      # no CORS preflight


if __name__ == "__main__":
    sys.exit(not unittest.main(exit=False, verbosity=1).result.wasSuccessful())
