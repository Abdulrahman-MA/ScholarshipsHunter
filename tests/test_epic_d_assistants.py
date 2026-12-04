"""Comprehensive offline test suite for Epic D assistants & embeddings (D1-D3).

All tests are 100% offline, tmp_path-isolated, make zero live network calls,
and never mutate data/processed_history.db, scholarships_tracker.xlsx, or data/lake/.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

import pyarrow.parquet as pq
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src import cli as root_cli
from src.ai import cli as ai_cli
from src.ai import embed
from src.assist import applier, profiles, review
from src.assist import cli as assist_cli
from src.core import config as src_config
from src.store import migrate, writer


def _patch_all_configs(monkeypatch: pytest.MonkeyPatch, **attrs: Any) -> None:
    """Patch config attributes on both src.core.config and core.config if loaded."""
    targets = [src_config]
    core_cfg = sys.modules.get("core.config")
    if core_cfg is not None and core_cfg is not src_config:
        targets.append(core_cfg)
    for cfg in targets:
        for key, val in attrs.items():
            monkeypatch.setattr(cfg, key, val, raising=False)


def _isolate_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Path]:
    """Isolate SQLite DB, Excel, Parquet lake, and telemetry inside tmp_path."""
    data_dir = tmp_path / "data"
    lake_dir = data_dir / "lake"
    data_dir.mkdir(parents=True, exist_ok=True)
    lake_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "processed_history.db"
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    telemetry_path = data_dir / "telemetry" / "runs.jsonl"

    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(data_dir),
        PROCESSED_SQLITE_DB=str(db_path),
        DB_FILE=str(db_path),
        OUTPUT_EXCEL_FILE=str(excel_path),
        LAKE_DIR=str(lake_dir),
    )
    monkeypatch.setenv("HUNTER_TELEMETRY_FILE", str(telemetry_path))
    return {
        "data_dir": data_dir,
        "lake_dir": lake_dir,
        "db": db_path,
        "excel": excel_path,
        "telemetry": telemetry_path,
    }


def _seed_temp_db(db_path: Path) -> Path:
    """Create and populate an isolated SQLite WAL database in tmp_path."""
    migrate.apply_migrations(str(db_path))
    today_str = dt.date.today().isoformat()

    opps = [
        {
            "canonical_key": "leiden|cosmology|msc",
            "category": "Green",
            "title": "Leiden Excellence MSc Scholarship in Cosmology",
            "opp_type": "MSc",
            "deadline": "2027-03-15",
            "funding": "Full scholarship with living stipend",
            "fields": "Cosmology, Theoretical Physics, Astrophysics",
            "link": "https://universiteitleiden.nl/scholarships/cosmology-msc",
            "action_items": "Prepare CV, Transcript, Recommendation Letters, and SOP.",
            "institution": "Leiden University, Netherlands",
            "scraped_date": today_str,
            "web_source": "OpportunityGenie",
            "match_score": 92,
            "ai_rationale": "Full tuition and stipend for international MSc students in cosmology.",
            "status": "Active",
        },
        {
            "canonical_key": "cern|summer|student",
            "category": "Green",
            "title": "CERN Summer Student Internship in High Energy Physics",
            "opp_type": "Internship",
            "deadline": "2027-04-01",
            "funding": "Fully Funded",
            "fields": "High Energy Physics, Computational Physics",
            "link": "https://careers.cern/summer-student-hep",
            "action_items": "Submit CV, Transcript, and Recommendation Letters.",
            "institution": "CERN, Switzerland",
            "scraped_date": today_str,
            "web_source": "WeMakeScholars",
            "match_score": 95,
            "ai_rationale": "Summer student research internship in particle and high energy physics.",
            "status": "Active",
        },
        {
            "canonical_key": "maxplanck|cs|phd",
            "category": "Yellow",
            "title": "Max Planck PhD Fellowship in Computer Science and Machine Learning",
            "opp_type": "PhD",
            "deadline": "2027-05-10",
            "funding": "Monthly stipend",
            "fields": "Computer Science, Machine Learning, Artificial Intelligence",
            "link": "https://mpg.de/fellowships/cs-ml-phd",
            "action_items": "Master's degree required. IELTS 7.0 and GRE required. Submit Research Proposal.",
            "institution": "Max Planck Institute, Germany",
            "scraped_date": today_str,
            "web_source": "ProFellow",
            "match_score": 88,
            "ai_rationale": "Doctoral research in computer science, artificial intelligence, and machine learning.",
            "status": "Active",
        },
        {
            "canonical_key": "cern|summer|dup",
            "category": "Green",
            "title": "CERN Summer Student Internship in High Energy Physics",
            "opp_type": "Internship",
            "deadline": "2027-04-01",
            "funding": "Fully Funded",
            "fields": "High Energy Physics, Computational Physics",
            "link": "https://mastersportal.com/studies/cern-summer-hep",
            "action_items": "Submit CV, Transcript, and Recommendation Letters.",
            "institution": "CERN, Switzerland",
            "scraped_date": today_str,
            "web_source": "MastersPortal",
            "match_score": 94,
            "ai_rationale": "Summer student research internship in particle and high energy physics.",
            "status": "Active",
        },
        {
            "canonical_key": "leiden|cosmology|same_src_dup",
            "category": "Green",
            "title": "Leiden Excellence MSc Scholarship in Cosmology",
            "opp_type": "MSc",
            "deadline": "2027-03-15",
            "funding": "Full scholarship with living stipend",
            "fields": "Cosmology, Theoretical Physics, Astrophysics",
            "link": "https://opportunitygenie.org/leiden-cosmology-duplicate",
            "action_items": "Prepare CV, Transcript, Recommendation Letters, and SOP.",
            "institution": "Leiden University, Netherlands",
            "scraped_date": today_str,
            "web_source": "OpportunityGenie",
            "match_score": 91,
            "ai_rationale": "Full tuition and stipend for international MSc students in cosmology.",
            "status": "Active",
        },
        {
            "canonical_key": "oxford|law|rolling",
            "category": "Red",
            "title": "Oxford Constitutional Law Visiting Seminar",
            "opp_type": "Fellowship",
            "deadline": "Rolling",
            "funding": "Unfunded",
            "fields": "Constitutional Law, Public Policy",
            "link": "https://law.ox.ac.uk/visiting-seminar",
            "action_items": "Submit legal writing sample.",
            "institution": "University of Oxford, UK",
            "scraped_date": today_str,
            "web_source": "ProFellow",
            "match_score": 25,
            "ai_rationale": "Legal policy seminar outside STEM.",
            "status": "Active",
        },
        {
            "canonical_key": "bergen|marine|closed",
            "category": "Red",
            "title": "Bergen Marine Biology Field Grant",
            "opp_type": "Grant",
            "deadline": "Closed",
            "funding": "Partial",
            "fields": "Marine Biology, Ecology",
            "link": "https://uib.no/marine-grant",
            "action_items": "Submit marine fieldwork proposal.",
            "institution": "University of Bergen, Norway",
            "scraped_date": today_str,
            "web_source": "WeMakeScholars",
            "match_score": 20,
            "ai_rationale": "Marine ecology fieldwork.",
            "status": "Active",
        },
        {
            "canonical_key": "delft|civil|unspec",
            "category": "Red",
            "title": "Delft Civil Engineering Bridge Design Workshop",
            "opp_type": "Workshop",
            "deadline": "Unspecified",
            "funding": "Partial",
            "fields": "Civil Engineering, Structural Mechanics",
            "link": "https://tudelft.nl/civil-workshop",
            "action_items": "Submit engineering portfolio.",
            "institution": "TU Delft, Netherlands",
            "scraped_date": today_str,
            "web_source": "MastersPortal",
            "match_score": 30,
            "ai_rationale": "Structural civil engineering workshop.",
            "status": "Active",
        },
    ]
    writer.upsert_opportunities(opps, db_path=str(db_path))

    writer.record_raw_document(
        canonical_key="leiden|cosmology|msc",
        source_key="OpportunityGenie",
        url="https://universiteitleiden.nl/scholarships/cosmology-msc",
        raw_text=(
            "Leiden Excellence MSc Scholarship covers full tuition and living allowance for "
            "non-EU graduate students in Cosmology and Astrophysics. No application fee."
        ),
        db_path=str(db_path),
    )
    writer.record_raw_document(
        canonical_key="maxplanck|cs|phd",
        source_key="ProFellow",
        url="https://mpg.de/fellowships/cs-ml-phd",
        raw_text=(
            "Max Planck Doctoral Fellowship in Informatics, Data Science, and Machine Learning. "
            "Requires completed M.Sc. degree, IELTS 7.0, GRE score, and $75 application fee."
        ),
        db_path=str(db_path),
    )

    p1 = profiles.load_profile("physics_msc_template")
    profiles.save_profile_to_store(p1, db_path=str(db_path))
    return db_path


def _db_row_counts(db_path: Path) -> dict[str, int]:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("opportunities", "raw_documents", "profiles")
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# D1: Embeddings, semantic search, near-duplicates, and src.ai.cli
# ---------------------------------------------------------------------------


def test_d1_build_embedding_index_tables_and_readonly(tmp_path: Path) -> None:
    db_path = _seed_temp_db(tmp_path / "data" / "processed_history.db")
    lake_dir = tmp_path / "lake"

    mtime_before = db_path.stat().st_mtime_ns
    size_before = db_path.stat().st_size
    counts_before = _db_row_counts(db_path)

    manifest = embed.build_embedding_index(db_path=str(db_path), lake_dir=lake_dir)

    parquet_path = lake_dir / embed.EMBEDDINGS_FILENAME
    manifest_path = lake_dir / embed.EMBEDDINGS_MANIFEST_FILENAME
    assert parquet_path.is_file()
    assert manifest_path.is_file()

    assert manifest["model_id"] == embed.DEFAULT_MODEL_ID
    assert manifest["dim"] == embed.DEFAULT_DIM
    assert manifest["counts_by_type"] == {
        "opportunity": counts_before["opportunities"],
        "raw_document": counts_before["raw_documents"],
        "profile": counts_before["profiles"],
    }
    assert manifest["total_indexed"] == sum(counts_before.values())

    table = pq.read_table(parquet_path)
    assert table.num_rows == manifest["total_indexed"]
    assert set(table.column("item_type").to_pylist()) == {"opportunity", "raw_document", "profile"}

    assert db_path.stat().st_mtime_ns == mtime_before
    assert db_path.stat().st_size == size_before
    assert _db_row_counts(db_path) == counts_before


def test_d1_build_embedding_index_missing_db(tmp_path: Path) -> None:
    missing_db = tmp_path / "nonexistent.db"
    lake_dir = tmp_path / "empty_lake"

    manifest = embed.build_embedding_index(db_path=str(missing_db), lake_dir=lake_dir)

    assert not missing_db.exists()
    assert manifest["total_indexed"] == 0
    assert manifest["counts_by_type"] == {}
    assert (lake_dir / embed.EMBEDDINGS_FILENAME).is_file()
    assert (lake_dir / embed.EMBEDDINGS_MANIFEST_FILENAME).is_file()
    assert pq.read_table(lake_dir / embed.EMBEDDINGS_FILENAME).num_rows == 0


def test_d1_paraphrase_retrieval_top3_exit_check(tmp_path: Path) -> None:
    db_path = _seed_temp_db(tmp_path / "data" / "processed_history.db")
    lake_dir = tmp_path / "lake"
    embed.build_embedding_index(db_path=str(db_path), lake_dir=lake_dir)

    paraphrase_expectations = [
        ("full tuition living allowance non-eu graduate astrophysics", "leiden|cosmology|msc"),
        ("summer school research placement particle physics", "cern|summer|student"),
        ("doctorate in informatics and data science", "maxplanck|cs|phd"),
    ]

    for query, expected_key in paraphrase_expectations:
        hits = embed.semantic_search(
            query=query,
            lake_dir=lake_dir,
            item_types=["opportunity"],
            top_k=3,
        )
        assert len(hits) == 3
        assert [h["similarity"] for h in hits] == sorted([h["similarity"] for h in hits], reverse=True)
        assert all(h["item_type"] == "opportunity" for h in hits)
        top_keys = [h["canonical_key"] for h in hits]
        assert expected_key in top_keys, f"Expected {expected_key} in top-3 for {query!r}, got {top_keys}"


def test_d1_find_near_duplicates_cross_source_and_readonly(tmp_path: Path) -> None:
    db_path = _seed_temp_db(tmp_path / "data" / "processed_history.db")
    lake_dir = tmp_path / "lake"
    embed.build_embedding_index(db_path=str(db_path), lake_dir=lake_dir)

    mtime_before = db_path.stat().st_mtime_ns
    counts_before = _db_row_counts(db_path)

    cross_pairs = embed.find_near_duplicates(
        lake_dir=lake_dir,
        threshold=0.88,
        cross_source_only=True,
    )
    assert cross_pairs, "Expected cross-source near-duplicate pair"
    pair_key_sets = [{p["key_a"], p["key_b"]} for p in cross_pairs]
    assert {"cern|summer|student", "cern|summer|dup"} in pair_key_sets
    assert {"leiden|cosmology|msc", "leiden|cosmology|same_src_dup"} not in pair_key_sets
    assert all(p["source_a"] != p["source_b"] and p["similarity"] >= 0.88 for p in cross_pairs)

    all_pairs = embed.find_near_duplicates(
        lake_dir=lake_dir,
        threshold=0.88,
        cross_source_only=False,
    )
    all_key_sets = [{p["key_a"], p["key_b"]} for p in all_pairs]
    assert {"leiden|cosmology|msc", "leiden|cosmology|same_src_dup"} in all_key_sets

    assert db_path.stat().st_mtime_ns == mtime_before
    assert _db_row_counts(db_path) == counts_before


def test_d1_ollama_and_gemini_mocked_embedders_and_manifest_tracking(tmp_path: Path) -> None:
    db_path = _seed_temp_db(tmp_path / "data" / "processed_history.db")

    def _deterministic_vec(text: str) -> list[float]:
        low = text.lower()
        return [
            2.0 if any(k in low for k in ("cosmology", "astrophysics", "physics")) else 0.2,
            2.0 if any(k in low for k in ("informatics", "machine learning", "computer science")) else 0.2,
            2.0 if any(k in low for k in ("internship", "summer", "cern")) else 0.2,
            1.0 if "stipend" in low or "funded" in low else 0.1,
        ]

    def _batch_embed_fn(texts: list[str]) -> list[list[float]]:
        return [_deterministic_vec(t) for t in texts]

    ollama = embed.get_embedder(
        model_id="nomic-embed-text-mock",
        backend="ollama",
        embed_fn=_batch_embed_fn,
    )
    assert isinstance(ollama, embed.OllamaEmbedder)
    lake_ollama = tmp_path / "lake_ollama"
    manifest_ollama = embed.build_embedding_index(
        db_path=str(db_path),
        lake_dir=lake_ollama,
        embedder=ollama,
    )
    assert manifest_ollama["model_id"] == "nomic-embed-text-mock"
    assert manifest_ollama["dim"] == 4
    saved_manifest = json.loads((lake_ollama / embed.EMBEDDINGS_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert saved_manifest["model_id"] == "nomic-embed-text-mock"

    pq_table = pq.read_table(lake_ollama / embed.EMBEDDINGS_FILENAME)
    assert set(pq_table.column("model_id").to_pylist()) == {"nomic-embed-text-mock"}

    hits_ollama = embed.semantic_search(
        query="astrophysics stipend",
        lake_dir=lake_ollama,
        item_types=["opportunity"],
        top_k=3,
        embedder=ollama,
    )
    assert hits_ollama and hits_ollama[0]["model_id"] == "nomic-embed-text-mock"

    # Single-text callable branch on GeminiEmbedder
    def _single_embed_fn(text: str) -> list[float]:
        if not isinstance(text, str):
            raise TypeError("single-text embed_fn expects str")
        return _deterministic_vec(text)

    gemini = embed.get_embedder(
        model_id="text-embedding-004-mock",
        backend="gemini",
        embed_fn=_single_embed_fn,
    )
    assert isinstance(gemini, embed.GeminiEmbedder)
    lake_gemini = tmp_path / "lake_gemini"
    manifest_gemini = embed.build_embedding_index(
        db_path=str(db_path),
        lake_dir=lake_gemini,
        embedder=gemini,
    )
    assert manifest_gemini["model_id"] == "text-embedding-004-mock"
    assert manifest_gemini["dim"] == 4

    hits_gemini = embed.semantic_search(
        query="machine learning informatics",
        lake_dir=lake_gemini,
        item_types=["opportunity"],
        top_k=2,
        embedder=gemini,
    )
    assert hits_gemini and hits_gemini[0]["canonical_key"] == "maxplanck|cs|phd"


def test_d1_ai_cli_embed_build_search_and_near_dups(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_path = _seed_temp_db(tmp_path / "data" / "processed_history.db")
    lake_dir = tmp_path / "lake"
    report_path = tmp_path / "reports" / "near_dups.md"

    rc_build = ai_cli.main(
        ["embed-build", "--db", str(db_path), "--lake-dir", str(lake_dir), "--json"]
    )
    assert rc_build == 0
    build_payload = json.loads(capsys.readouterr().out)
    assert build_payload["total_indexed"] >= 10
    assert build_payload["counts_by_type"]["opportunity"] == 8

    rc_search = ai_cli.main(
        [
            "search",
            "--lake-dir",
            str(lake_dir),
            "--query",
            "doctorate in informatics and data science",
            "--type",
            "opportunity",
            "--top-k",
            "3",
            "--json",
        ]
    )
    assert rc_search == 0
    search_hits = json.loads(capsys.readouterr().out)
    assert len(search_hits) == 3
    assert "maxplanck|cs|phd" in [h["canonical_key"] for h in search_hits]

    rc_dups = ai_cli.main(
        [
            "near-dups",
            "--lake-dir",
            str(lake_dir),
            "--threshold",
            "0.85",
            "--cross-source",
            "--output",
            str(report_path),
            "--json",
        ]
    )
    assert rc_dups == 0
    dups_payload = json.loads(capsys.readouterr().out)
    assert dups_payload["stats"]["cross_source_only"] is True
    assert dups_payload["stats"]["pair_count"] >= 1
    assert report_path.is_file()
    assert "Near-Duplicate Opportunities Report" in report_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# D2: Rubrics, verified evidence spans, and unsupported-claim detection
# ---------------------------------------------------------------------------


def test_d2_list_and_load_rubrics() -> None:
    rubric_names = review.list_rubrics()
    assert "sop_review" in rubric_names
    assert "paper_review" in rubric_names

    sop = review.load_rubric("sop_review")
    paper = review.load_rubric("paper_review")

    assert sop.id == "sop_review"
    assert len(sop.criteria) >= 4
    assert abs(sum(c.weight for c in sop.criteria) - 1.0) < 1e-6

    assert paper.id == "paper_review"
    assert len(paper.criteria) >= 4
    assert abs(sum(c.weight for c in paper.criteria) - 1.0) < 1e-6


def test_d2_evidence_spans_verified_and_hallucinations_rejected() -> None:
    doc_text = (
        "My research interest in theoretical physics was sparked by my undergraduate thesis on lattice QCD. "
        "During this research project, I wrote Python simulations and analyzed Monte Carlo data with my supervisor. "
        "I hope to collaborate with Professor Weber's quantum physics group at the institute. "
        "Specifically, my long-term goal is to contribute to postdoctoral academia."
    )
    valid_verbatim_quote = (
        "During this research project, I wrote Python simulations and analyzed Monte Carlo data with my supervisor."
    )
    hallucinated_quote_a = "I won the Fields Medal in 2024 for string theory."
    hallucinated_quote_b = "I have 15 years of faculty experience at MIT."

    def _mock_llm_review_fn(document_text: str, opportunity_text: str, rubric: review.ReviewRubric) -> dict[str, Any]:
        assert document_text == doc_text
        return {
            "summary": "Mocked LLM evaluation.",
            "criteria_results": [
                {
                    "criterion_id": "motivation_alignment",
                    "score": 85.0,
                    "evidence_quotes": [hallucinated_quote_a],
                    "feedback": "Good motivation.",
                },
                {
                    "criterion_id": "research_preparation",
                    "score": 90.0,
                    "evidence_quotes": [valid_verbatim_quote, hallucinated_quote_b],
                    "feedback": "Strong technical preparation.",
                },
            ],
        }

    report = review.review_document(
        document_text=doc_text,
        opportunity_text="Theoretical Physics MSc Fellowship.",
        rubric="sop_review",
        llm_review_fn=_mock_llm_review_fn,
    )

    all_quotes: list[str] = []
    for crit in report.criteria_results:
        for span in crit.evidence_spans:
            assert span.verified_in_document is True
            assert doc_text[span.start_char : span.end_char] == span.quote
            all_quotes.append(span.quote)

    assert hallucinated_quote_a not in all_quotes
    assert hallucinated_quote_b not in all_quotes
    assert valid_verbatim_quote in all_quotes

    motivation_res = next(c for c in report.criteria_results if c.criterion_id == "motivation_alignment")
    assert motivation_res.evidence_spans, "Expected fallback verified evidence spans when LLM quote is hallucinated"
    assert all(sp.verified_in_document for sp in motivation_res.evidence_spans)


def test_d2_exit_check_three_planted_false_claims() -> None:
    opp_text = (
        "Bonn Astrophysics Graduate Fellowship.\n"
        "Funding: This program provides a tuition waiver only with no monthly stipend and does not cover travel expenses.\n"
        "Application deadline: 2027-01-15.\n"
        "Language requirement: An official IELTS score is required for all international applicants.\n"
    )
    doc_text = (
        "My research interest in theoretical astrophysics grew out of my undergraduate thesis using Python simulations. "
        "I am applying for this fully funded fellowship with a monthly living stipend and airfare covered. "
        "I will submit my complete application package before the deadline of November 30, 2026. "
        "Furthermore, IELTS is waived for this application because my B.Sc. was taught in English. "
        "I aim to collaborate with Professor Klein's group at the institute to contribute to academia."
    )

    report = review.review_document(
        document_text=doc_text,
        opportunity_text=opp_text,
        rubric="sop_review",
    )

    assert len(report.unsupported_claims) == 3
    categories = {flag.category for flag in report.unsupported_claims}
    assert categories == {
        "funding_contradiction",
        "deadline_contradiction",
        "test_waiver_contradiction",
    }

    for flag in report.unsupported_claims:
        assert flag.claim_quote in doc_text
        assert flag.opportunity_quote in opp_text

    for crit in report.criteria_results:
        for span in crit.evidence_spans:
            assert span.verified_in_document is True
            assert doc_text[span.start_char : span.end_char] == span.quote


def test_d2_degree_nationality_gre_and_stipend_contradictions() -> None:
    opp_text = (
        "Alpine Doctoral Program in Particle Physics.\n"
        "A Master's degree is required for admission, and the program lasts 36 months.\n"
        "Eligibility: EU citizens only; Egyptian applicants are not eligible.\n"
        "Applicants must submit official GRE scores.\n"
        "The fellowship provides a stipend of EUR 1,400 per month.\n"
    )
    doc_text = (
        "I am applying directly with a B.Sc. without holding a Master's degree for this 24-month PhD program. "
        "As an Egyptian applicant, I am eligible because the program is open to all nationalities. "
        "No GRE is required for my application, and I look forward to receiving the EUR 2,500 per month stipend."
    )

    flags = review.detect_unsupported_claims(doc_text, opp_text)
    categories = {f.category for f in flags}
    assert "degree_eligibility_contradiction" in categories
    assert "test_waiver_contradiction" in categories
    assert "duration_stipend_contradiction" in categories
    for flag in flags:
        assert flag.claim_quote in doc_text
        assert flag.opportunity_quote in opp_text


def test_d2_clean_matching_document_zero_false_positives() -> None:
    opp_text = (
        "Leiden Excellence MSc Scholarship in Theoretical Physics.\n"
        "Funding: Fully funded with full tuition waiver, monthly living stipend, and travel allowance.\n"
        "Application deadline: 2027-03-15.\n"
        "Open to international and Egyptian students holding a B.Sc. in Physics.\n"
        "IELTS 6.5 is required.\n"
    )
    doc_text = (
        "I completed my B.Sc. in Physics in May 2024 and conducted my thesis research on computational astrophysics. "
        "My research interest in theoretical physics motivates me to join Professor Jansen's research group at Leiden University. "
        "I will submit my application and official IELTS score before the 2027-03-15 deadline. "
        "I am grateful to be considered for this fully funded MSc scholarship, which supports my long-term goal of contributing to academia."
    )

    report = review.review_document(
        document_text=doc_text,
        opportunity_text=opp_text,
        rubric="sop_review",
    )
    assert report.unsupported_claims == []
    assert report.overall_score > 40.0
    assert any(c.evidence_spans for c in report.criteria_results)
    for crit in report.criteria_results:
        for span in crit.evidence_spans:
            assert span.verified_in_document is True
            assert doc_text[span.start_char : span.end_char] == span.quote


# ---------------------------------------------------------------------------
# D3: Data-driven profiles, security invariants, checklists, ICS, and CLIs
# ---------------------------------------------------------------------------


def test_d3_builtin_custom_profiles_and_sqlite_roundtrip(tmp_path: Path) -> None:
    empty_db = tmp_path / "empty_profiles.db"
    discovered = profiles.list_profiles(db_path=str(empty_db))
    discovered_ids = {entry["id"] for entry in discovered}
    assert {"physics_msc_template", "cs_phd_template"}.issubset(discovered_ids)

    p1 = profiles.load_profile("physics_msc_template")
    p2 = profiles.load_profile("cs_phd_template")
    assert p1.degree_held == "B.Sc."
    assert p2.degree_held == "M.Sc."
    assert p1.english_test == "None"
    assert p2.english_test == "IELTS 7.5"

    custom_yaml = tmp_path / "bio_fellow.yaml"
    custom_yaml.write_text(
        "\n".join(
            [
                "id: bio_fellow_custom",
                "name: Computational Biology Applicant",
                "degree_held: M.Sc.",
                "field: Bioinformatics",
                "target_degrees: [PhD]",
                "target_fields: [Bioinformatics, Genomics]",
                "citizenship: Egyptian",
                "gpa: 3.6",
                "funding_requirement: full",
                "english_test: TOEFL 102",
                "ready_documents: [CV, Transcript, SOP, Research Proposal]",
                "constraints:",
                "  require_full_funding: true",
                "  max_application_fee_usd: 25",
            ]
        ),
        encoding="utf-8",
    )
    custom_json = tmp_path / "math_msc.json"
    custom_json.write_text(
        json.dumps(
            {
                "id": "math_msc_custom",
                "name": "Applied Math MSc Applicant",
                "degree_held": "B.Sc.",
                "field": "Applied Mathematics",
                "target_degrees": ["MSc"],
                "target_fields": ["Applied Mathematics", "Stochastic Analysis"],
                "citizenship": "Egyptian",
            }
        ),
        encoding="utf-8",
    )

    loaded_yaml = profiles.load_profile(custom_yaml)
    loaded_json = profiles.load_profile(custom_json)
    assert loaded_yaml.id == "bio_fellow_custom"
    assert loaded_json.id == "math_msc_custom"

    db_path = tmp_path / "data" / "profiles_store.db"
    migrate.apply_migrations(str(db_path))
    profiles.save_profile_to_store(loaded_yaml, db_path=str(db_path))

    no_files_dir = tmp_path / "no_templates"
    no_files_dir.mkdir()
    sqlite_list = profiles.list_profiles(profiles_dir=no_files_dir, db_path=str(db_path))
    assert len(sqlite_list) == 1
    assert sqlite_list[0]["id"] == "bio_fellow_custom"
    assert sqlite_list[0]["source"] == "sqlite"

    reloaded = profiles.load_profile(
        "bio_fellow_custom",
        profiles_dir=no_files_dir,
        db_path=str(db_path),
    )
    assert reloaded.name == loaded_yaml.name
    assert reloaded.english_test == "TOEFL 102"
    assert reloaded.constraints["max_application_fee_usd"] == 25


@pytest.mark.parametrize(
    "forbidden_key",
    ["password", "token", "cookie", "api_key", "passport_number", "ssn"],
)
def test_d3_security_forbidden_credential_keys_raise_value_error(
    tmp_path: Path,
    forbidden_key: str,
) -> None:
    with pytest.raises(ValueError, match="Forbidden credential"):
        profiles.ApplicantProfileData(
            id="bad_profile",
            name="Bad Profile",
            constraints={forbidden_key: "sensitive-value"},
        )

    bad_file = tmp_path / f"bad_{forbidden_key}.yaml"
    bad_file.write_text(
        f"id: bad_yaml\nname: Bad YAML\n{forbidden_key}: secret123\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Forbidden credential"):
        profiles.load_profile(bad_file)


def test_d3_ast_scan_zero_network_or_submission_imports() -> None:
    assist_dir = REPO_ROOT / "src" / "assist"
    py_files = sorted(assist_dir.rglob("*.py"))
    assert py_files, "Expected Python modules in src/assist/"

    forbidden_prefixes = (
        "requests",
        "urllib.request",
        "aiohttp",
        "playwright",
        "httpx",
        "selenium",
    )
    violations: list[str] = []
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "urllib" or any(
                        alias.name == pref or alias.name.startswith(f"{pref}.")
                        for pref in forbidden_prefixes
                    ):
                        violations.append(f"{py_file.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "urllib" or any(
                    mod == pref or mod.startswith(f"{pref}.")
                    for pref in forbidden_prefixes
                ):
                    violations.append(f"{py_file.name}: from {mod} import ...")

    assert not violations, f"Forbidden network/browser imports found in src/assist: {violations}"


def test_d3_extract_requirements_and_profile_differentiated_checklists() -> None:
    p_physics = profiles.load_profile("physics_msc_template")
    p_cs = profiles.load_profile("cs_phd_template")

    physics_msc_opp = {
        "canonical_key": "eth|hep|msc",
        "title": "ETH Zurich Theoretical Physics MSc Scholarship",
        "opp_type": "MSc",
        "deadline": "2027-03-15",
        "funding": "Fully Funded",
        "fields": "Theoretical Physics, High-Energy Physics",
        "institution": "ETH Zurich, Switzerland",
        "link": "https://ethz.ch/hep-msc",
        "action_items": "No application fee. Open to all nationalities. Submit CV, Transcript, Recommendation Letters.",
        "raw_text": "Full tuition waiver and monthly living stipend. No IELTS required.",
    }
    cs_phd_opp = {
        "canonical_key": "tum|ml|phd",
        "title": "TUM Machine Learning PhD Fellowship",
        "opp_type": "PhD",
        "deadline": "2027-05-10",
        "funding": "Partial",
        "fields": "Computer Science, Machine Learning, Data Science",
        "institution": "TU Munich, Germany",
        "link": "https://tum.de/ml-phd",
        "action_items": "Master's degree required. IELTS 7.0 and GRE required. Application fee: $75.",
        "raw_text": "Partial funding only. Submit CV, Transcript, SOP, Research Proposal, IELTS, and GRE.",
    }

    req_phys = applier.extract_requirements(physics_msc_opp)
    assert req_phys.deadline == "2027-03-15"
    assert req_phys.fee_required is False
    assert req_phys.funding_type == "Full"
    assert "MSc" in req_phys.required_degrees

    req_cs = applier.extract_requirements(cs_phd_opp)
    assert req_cs.deadline == "2027-05-10"
    assert req_cs.fee_required is True
    assert "$75" in req_cs.fee_amount
    assert req_cs.funding_type == "Partial"
    assert "M.Sc." in req_cs.required_degrees
    assert any(t.startswith("IELTS") for t in req_cs.required_tests)
    assert any(t.startswith("GRE") for t in req_cs.required_tests)

    chk_phys_p1 = applier.build_application_checklist(physics_msc_opp, p_physics)
    chk_phys_p2 = applier.build_application_checklist(physics_msc_opp, p_cs)
    assert chk_phys_p1.eligible is True
    assert chk_phys_p1.readiness_score > chk_phys_p2.readiness_score
    assert {g.code for g in chk_phys_p2.gaps} >= {"TARGET_DEGREE_MISMATCH", "FIELD_MISMATCH"}

    chk_cs_p1 = applier.build_application_checklist(cs_phd_opp, p_physics)
    chk_cs_p2 = applier.build_application_checklist(cs_phd_opp, p_cs)
    assert chk_cs_p2.eligible is True
    assert chk_cs_p1.eligible is False
    assert chk_cs_p2.readiness_score > chk_cs_p1.readiness_score

    p1_gap_codes = {g.code for g in chk_cs_p1.gaps}
    assert {"DEGREE_MSC_REQUIRED", "FUNDING_INSUFFICIENT", "FEE_EXCEEDS_LIMIT"}.issubset(p1_gap_codes)
    assert not any(g.severity == "blocker" for g in chk_cs_p2.gaps)


def test_d3_export_ics_calendar_rfc5545_crlf_and_skips_nondated(tmp_path: Path) -> None:
    ics_path = tmp_path / "reports" / "deadlines.ics"
    items = [
        {
            "canonical_key": "leiden|cosmology|msc",
            "title": "Leiden Cosmology MSc Scholarship",
            "institution": "Leiden University",
            "link": "https://universiteitleiden.nl/cosmology",
            "deadline": "2027-03-15",
            "funding": "Fully Funded",
        },
        {
            "canonical_key": "cern|summer|student",
            "title": "CERN Summer Student Internship",
            "institution": "CERN",
            "link": "https://careers.cern/summer",
            "deadline": "2027-04-01",
            "funding": "Fully Funded",
        },
        {
            "canonical_key": "oxford|rolling",
            "title": "Rolling Seminar Should Skip",
            "deadline": "Rolling",
        },
        {
            "canonical_key": "bergen|closed",
            "title": "Closed Grant Should Skip",
            "deadline": "Closed",
        },
        {
            "canonical_key": "delft|unspec",
            "title": "Unspecified Workshop Should Skip",
            "deadline": "Unspecified",
        },
    ]

    result = applier.export_ics_calendar(
        items,
        output_path=ics_path,
        reminder_days=(14, 7, 1),
    )

    assert result["events_written"] == 2
    assert result["skipped"] == 3
    assert ics_path.is_file()

    raw_bytes = ics_path.read_bytes()
    assert b"\r\n" in raw_bytes
    assert b"\n" not in raw_bytes.replace(b"\r\n", b"")

    text = raw_bytes.decode("utf-8")
    assert text.startswith("BEGIN:VCALENDAR\r\n")
    assert text.endswith("END:VCALENDAR\r\n")
    assert text.count("BEGIN:VEVENT") == 2
    assert text.count("END:VEVENT") == 2
    assert text.count("TRIGGER:-P14D") == 2
    assert text.count("TRIGGER:-P7D") == 2
    assert text.count("TRIGGER:-P1D") == 2
    assert "Rolling Seminar Should Skip" not in text
    assert "Closed Grant Should Skip" not in text
    assert "Unspecified Workshop Should Skip" not in text


def test_d3_assist_cli_and_root_cli_integration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    db_path = _seed_temp_db(paths["db"])

    doc_file = tmp_path / "sop.txt"
    doc_file.write_text(
        (
            "My research interest in theoretical physics began during my B.Sc. thesis using Python simulations. "
            "I am applying for this fully funded scholarship before the 2027-03-15 deadline."
        ),
        encoding="utf-8",
    )
    opp_file = tmp_path / "opp.txt"
    opp_file.write_text(
        "Leiden MSc Fellowship. Fully funded with monthly stipend. Application deadline: 2027-03-15.",
        encoding="utf-8",
    )
    review_md = tmp_path / "reports" / "review.md"
    checklist_md = tmp_path / "reports" / "checklist.md"
    ics_out = tmp_path / "reports" / "deadlines.ics"

    # 1. rubrics
    assert assist_cli.main(["rubrics", "--json"]) == 0
    rubrics_json = json.loads(capsys.readouterr().out)
    assert {r["id"] for r in rubrics_json["rubrics"]} >= {"sop_review", "paper_review"}

    # 2. review
    assert (
        assist_cli.main(
            [
                "review",
                "--doc",
                str(doc_file),
                "--opp",
                str(opp_file),
                "--rubric",
                "sop_review",
                "--output",
                str(review_md),
                "--json",
            ]
        )
        == 0
    )
    review_json = json.loads(capsys.readouterr().out)
    assert review_json["rubric_id"] == "sop_review"
    assert review_json["unsupported_claims"] == []
    assert review_md.is_file()

    # 3. profiles --sync-store
    assert assist_cli.main(["profiles", "--db", str(db_path), "--sync-store", "--json"]) == 0
    profiles_json = json.loads(capsys.readouterr().out)
    assert set(profiles_json["synced"]) >= {"physics_msc_template", "cs_phd_template"}

    # 4. checklist
    assert (
        assist_cli.main(
            [
                "checklist",
                "--profile",
                "physics_msc_template",
                "--key",
                "leiden|cosmology|msc",
                "--db",
                str(db_path),
                "--output",
                str(checklist_md),
                "--json",
            ]
        )
        == 0
    )
    checklist_json = json.loads(capsys.readouterr().out)
    assert checklist_json["canonical_key"] == "leiden|cosmology|msc"
    assert checklist_json["eligible"] is True
    assert checklist_md.is_file()

    # 5. ics
    assert (
        assist_cli.main(
            [
                "ics",
                "--db",
                str(db_path),
                "--output",
                str(ics_out),
                "--days",
                "14,7,1",
                "--json",
            ]
        )
        == 0
    )
    ics_json = json.loads(capsys.readouterr().out)
    assert ics_json["count"] >= 3
    assert ics_json["result"]["events_written"] == ics_json["count"]
    assert ics_out.is_file()

    # 6. Unified root CLI forwarding: python -m src.cli assist rubrics --json
    assert root_cli.main(["assist", "rubrics", "--json"]) == 0
    root_json = json.loads(capsys.readouterr().out)
    assert root_json["count"] >= 2
    assert {r["key"] for r in root_json["rubrics"]} >= {"sop_review", "paper_review"}
