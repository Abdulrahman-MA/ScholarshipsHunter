import io
import os
import sys

import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core import config, dates, exporter, http_client, queue_store
from core.matcher import OpportunityExtraction


def run() -> int:
    print("=" * 60)
    print(" PIPELINE: GradSchoolShopper (Target 2) ")
    print(" URL: https://gradschoolshopper.com/ (AIP Physics Directory)")
    print("=" * 60)

    url = (
        "https://docs.google.com/spreadsheets/d/1T-0dmLaaWsMaT_azrIq5jIflwlp_3XmkYc5pGJdbVCs/"
        "export?format=csv&id=1T-0dmLaaWsMaT_azrIq5jIflwlp_3XmkYc5pGJdbVCs&gid=0"
    )
    print("\n[Step 1/5] Fetching live AIP Master CSV database from Google Sheets...")

    names = [
        "School",
        "Department",
        "Specialty",
        "PhD_Type",
        "Master_Type",
        "Campus",
        "Acceptance",
        "Deadline_Fall",
        "Deadline_Spring",
        "Unk1",
        "Unk2",
        "Unk3",
        "Unk4",
        "Link",
    ]

    try:
        _, csv_body, status = http_client.fetch_url(url, timeout=30.0)
        if status >= 400 or not csv_body:
            print(f"  [!] HTTP {status} fetching GradSchoolShopper CSV.")
            return 1
        df = pd.read_csv(io.StringIO(csv_body), skiprows=3, names=names)
        print(f"  -> Successfully downloaded CSV table ({len(df):,} total graduate programs).")
    except Exception as exc:
        print(f"  [!] Failed to fetch CSV from Google Docs: {exc}")
        return 1

    print("\n[Step 2/5] Cleaning table records and removing null specialty rows...")
    df = df.dropna(subset=["Specialty"])
    print(f"  -> {len(df):,} programs with valid research specialties.")

    print("\n[Step 3/5] Applying discipline filters for Applicant Profile...")
    keywords = [
        "theoretic",
        "high energy",
        "particle",
        "cosmology",
        "relativity",
        "astrophysic",
        "computational",
        "plasma",
        "quantum",
        "atmospheric",
    ]
    print(f"  * Target Specialties: {', '.join(keywords)}")

    pattern = "|".join(keywords)
    df_filtered = df[df["Specialty"].str.contains(pattern, case=False, na=False)]
    print(f"  -> Found {len(df_filtered):,} programs specifically matching Tier 1 & Tier 2 physics interests.")

    print(f"\n[Step 4/5] Checking against SQLite database ({config.PROCESSED_SQLITE_DB})...")
    queue_store.init_db()

    evaluated_opps = []
    processed_keys: list[str] = []
    skipped_count = 0
    expired_count = 0

    for _, row in df_filtered.iterrows():
        school = str(row["School"]).strip()
        dept = str(row["Department"]).strip()
        specialty = str(row["Specialty"]).strip()
        opportunity_title = f"{specialty} at {school}"
        acceptance = str(row["Acceptance"]).strip() if not pd.isna(row["Acceptance"]) else "N/A"

        raw_fall = "" if pd.isna(row["Deadline_Fall"]) else str(row["Deadline_Fall"]).strip()
        fall_deadline = dates.normalize_deadline(raw_fall, prefer_month_first=True)
        fall_expired = dates.is_deadline_expired(fall_deadline)

        raw_spring = "" if pd.isna(row["Deadline_Spring"]) else str(row["Deadline_Spring"]).strip()
        spring_deadline = dates.normalize_deadline(raw_spring, prefer_month_first=True)
        spring_expired = dates.is_deadline_expired(spring_deadline)

        if not fall_expired and fall_deadline != "Unspecified":
            deadline = fall_deadline
        elif not spring_expired and spring_deadline != "Unspecified":
            deadline = spring_deadline
        elif fall_expired or spring_expired:
            expired_count += 1
            continue
        else:
            deadline = "Unspecified"

        raw_link = "" if pd.isna(row["Link"]) else str(row["Link"]).strip()
        has_real_link = raw_link.startswith(("http://", "https://"))
        link = (
            raw_link
            if has_real_link
            else f"https://www.google.com/search?q={school.replace(' ', '+')}+{specialty.replace(' ', '+')}+physics"
        )

        phd_type = "" if pd.isna(row["PhD_Type"]) else str(row["PhD_Type"])
        ms_type = "" if pd.isna(row["Master_Type"]) else str(row["Master_Type"])

        types = []
        if any(w in phd_type for w in ["Both", "Theoretical", "Experimental"]):
            types.append("PhD")
        if any(w in ms_type for w in ["Both", "Terminal", "Enroute"]):
            types.append("Master")
        type_str = "/".join(types) if types else "MSc/PhD Graduate"

        gss_key = f"gss::{school}::{specialty}"
        legacy_key = f"gss_{opportunity_title}_{link}"
        check_keys = [gss_key, legacy_key] + ([link] if has_real_link else [])

        if queue_store.is_processed_or_suppressed(check_keys):
            skipped_count += 1
            continue

        has_phd = "PhD" in types
        has_master = "Master" in types
        if has_phd:
            score = 85
            category = "Green"
            funding_status = "Usually Full Tuition Waiver + Teaching/Research Assistantship (TA/RA)"
            if has_master:
                track_note = "Master's and PhD tracks available (or combined MSc/PhD) in physics specialty."
            else:
                track_note = "US physics PhD program (direct entry from B.Sc. typically eligible with TA/RA funding)."
        elif has_master:
            score = 78
            category = "Green"
            funding_status = "Check department funding (MSc TA/RA varies)"
            track_note = "Terminal/Master's-only physics track in specialty; verify department TA/RA availability."
        else:
            score = 78
            category = "Green"
            funding_status = "Check department funding (MSc TA/RA varies)"
            track_note = "Graduate physics program (track unspecified in directory); verify MSc/PhD TA/RA funding."

        opp = OpportunityExtraction(
            match_score=score,
            category=category,
            opportunity_title=opportunity_title,
            opportunity_type=type_str,
            institution_or_country=school,
            deadline=deadline,
            funding_status=funding_status,
            fields_of_study=[specialty],
            application_link=link,
            reasoning=f"{track_note} Acceptance Rate: {acceptance}. Department: {dept}.",
            action_items="Check department physics portal for TA/RA stipend packages and fee waiver details.",
        )

        msg_dict = {
            "source": "GradSchoolShopper",
            "link": link,
            "text": f"School: {school}\nDept: {dept}\nSpecialty: {specialty}\nDeadline: {deadline}",
            "scraped_date": dates.normalize_scraped_date(None),
        }

        evaluated_opps.append({"opp": opp, "msg": msg_dict})
        processed_keys.append(gss_key)
        processed_keys.append(legacy_key)
        if has_real_link:
            processed_keys.append(link)
        print(f"  + [NEW] [{score}] {school[:35]} | {specialty[:30]} | Deadline: {deadline}")

    print(
        f"\n  -> Found {len(evaluated_opps)} brand new programs "
        f"({skipped_count} already processed/suppressed, {expired_count} expired)."
    )

    if evaluated_opps:
        print(f"\n[Step 5/5] Exporting {len(evaluated_opps)} new records to {config.OUTPUT_EXCEL_FILE}...")
        saved = exporter.export_to_excel(evaluated_opps, config.OUTPUT_EXCEL_FILE)
        if saved:
            queue_store.mark_processed(processed_keys)
            print("  -> Export and database sync completed successfully!")
        else:
            print("  [!] Export returned False. Database was NOT marked processed.")
            return 1
    else:
        print("\n[Step 5/5] Database is fully up-to-date! No new records needed exporting.")

    print("\n" + "=" * 60)
    print(" GradSchoolShopper Pipeline Finished ")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(run())
