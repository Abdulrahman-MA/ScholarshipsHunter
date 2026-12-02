"""Comprehensive offline test suite for Epic C AI tiering & gold harness (C1-C4).

All tests are 100% offline, tmp_path-isolated, and never mutate
data/gold/gold_v1.jsonl, data/processed_history.db, or config/models.yaml.
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SRC_DIR) not in sys.path:
    sys.path.append(str(SRC_DIR))

from src import cli as root_cli
from src import telemetry
from src.ai import cli as ai_cli
from src.ai import decisions, extract, gold, prompts, registry
from src.core import config as src_config
from src.core import matcher, queue_store
from src.pipeline import evaluate, persist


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
    """Isolate DB, backlog, Excel, DLQ, and telemetry into tmp_path."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "processed_history.db"
    backlog_path = data_dir / "scraped_backlog.json"
    excel_path = tmp_path / "scholarships_tracker.xlsx"
    dlq_path = data_dir / "failed_evaluations_dlq.jsonl"
    telemetry_path = data_dir / "telemetry" / "runs.jsonl"

    _patch_all_configs(
        monkeypatch,
        DATA_DIR=str(data_dir),
        PROCESSED_SQLITE_DB=str(db_path),
        DB_FILE=str(db_path),
        BACKLOG_FILE=str(backlog_path),
        OUTPUT_EXCEL_FILE=str(excel_path),
        DLQ_FILE=str(dlq_path),
    )
    for qmod_name in ("src.core.queue_store", "core.queue_store"):
        qmod = sys.modules.get(qmod_name)
        if qmod is not None:
            monkeypatch.setattr(qmod, "DB_FILE", str(db_path), raising=False)
            monkeypatch.setattr(qmod, "BACKLOG_FILE", str(backlog_path), raising=False)

    monkeypatch.setenv("HUNTER_TELEMETRY_FILE", str(telemetry_path))
    return {
        "data_dir": data_dir,
        "db": db_path,
        "backlog": backlog_path,
        "excel": excel_path,
        "dlq": dlq_path,
        "telemetry": telemetry_path,
    }


def _make_extraction(
    title: str = "CERN Theoretical Physics Fellowship",
    link: str = "https://cern.ch/fellowship",
    score: int = 90,
    deadline: str = "2026-12-15",
    institution: str = "CERN, Switzerland",
    funding: str = "Fully Funded",
    opp_type: str = "Fellowship",
) -> matcher.OpportunityExtraction:
    return matcher.OpportunityExtraction(
        match_score=score,
        category="Green" if score >= 75 else ("Yellow" if score >= 50 else "Red"),
        opportunity_title=title,
        opportunity_type=opp_type,
        institution_or_country=institution,
        deadline=deadline,
        funding_status=funding,
        fields_of_study=["Theoretical Physics", "HEP"],
        application_link=link,
        reasoning="Strong theoretical physics alignment and full funding.",
        action_items="Prepare CV and research statement.",
    )


def _sample_gold_items() -> list[gold.GoldItem]:
    return [
        gold.GoldItem(
            gold_id="gold_test_0001",
            canonical_key="cern|physics|fellowship",
            source="OpportunityGenie",
            title="CERN Theoretical Physics Fellowship",
            text=(
                "Title: CERN Theoretical Physics Fellowship\n"
                "Type: Fellowship\n"
                "Institution/Country: CERN, Switzerland\n"
                "Deadline: 2026-12-15\n"
                "Funding: Fully Funded\n"
                "Eligible Fields: Theoretical Physics, High-Energy Physics\n"
                "Program Details: Open to Egyptian and international students with B.Sc. in Physics "
                "and GPA >= 3.0. Covers tuition waiver, monthly living stipend, and airfare."
            ),
            decision_labels=gold.DecisionLabels(
                is_opportunity=True,
                field_fit="strong",
                fully_funded=True,
                egypt_eligible=True,
                gpa_clear=True,
                priority=5,
            ),
            expected=gold.ExpectedExtraction(
                category="Green",
                match_score=92,
                opp_type="Fellowship",
                deadline="2026-12-15",
                funding="Fully Funded",
                institution="CERN, Switzerland",
            ),
        ),
        gold.GoldItem(
            gold_id="gold_test_0002",
            canonical_key="univ|allfields|yellow",
            source="ProFellow",
            title="Global Graduate Scholarship",
            text=(
                "Title: Global Graduate Scholarship\n"
                "Type: MSc\n"
                "Institution/Country: Global University\n"
                "Deadline: 2026-11-30\n"
                "Funding: Partial financial support\n"
                "Eligible Fields: All fields and disciplines\n"
                "Program Details: Open to international applicants across all academic fields."
            ),
            decision_labels=gold.DecisionLabels(
                is_opportunity=True,
                field_fit="adjacent",
                fully_funded=False,
                egypt_eligible=True,
                gpa_clear=True,
                priority=3,
            ),
            expected=gold.ExpectedExtraction(
                category="Yellow",
                match_score=62,
                opp_type="MSc",
                deadline="2026-11-30",
                funding="Partially Funded",
                institution="Global University",
            ),
        ),
        gold.GoldItem(
            gold_id="gold_test_0003",
            canonical_key="nursing|self|red",
            source="Catch That Scholarship",
            title="Self-Funded Nursing Diploma",
            text=(
                "Title: Self-Funded Nursing Diploma\n"
                "Type: MSc\n"
                "Institution/Country: Regional College\n"
                "Deadline: 2026-10-15\n"
                "Funding: Self-funded, no stipend\n"
                "Eligible Fields: Nursing, Accounting\n"
                "Program Details: Self-funded program with no financial support."
            ),
            decision_labels=gold.DecisionLabels(
                is_opportunity=True,
                field_fit="unrelated",
                fully_funded=False,
                egypt_eligible=True,
                gpa_clear=True,
                priority=1,
            ),
            expected=gold.ExpectedExtraction(
                category="Red",
                match_score=10,
                opp_type="MSc",
                deadline="2026-10-15",
                funding="Self Funded",
                institution="Regional College",
            ),
        ),
    ]


@pytest.fixture(autouse=True)
def _isolated_telemetry_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Prevent any test from writing telemetry to the repo's data/ directory."""
    monkeypatch.setenv("HUNTER_TELEMETRY_FILE", str(tmp_path / "telemetry" / "runs.jsonl"))


# ---------------------------------------------------------------------------
# C4: Registry & config/models.yaml
# ---------------------------------------------------------------------------


def test_c4_load_model_registry_repo_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)

    reg = registry.load_model_registry()
    assert reg.version == 1
    assert reg.thresholds.reject_max_prob == pytest.approx(0.25)
    assert reg.thresholds.accept_min_prob == pytest.approx(0.70)
    assert reg.thresholds.escalate_score_band == (45, 78)

    decision_backends = registry.select_decision_backends(reg)
    assert [spec.name for spec in decision_backends] == [
        "laya_local",
        "jev_api",
        "calibrated_heuristic",
    ]

    fast = registry.select_extractors("fast", registry=reg)
    strong = registry.select_extractors("strong", registry=reg)
    assert [spec.name for spec in fast] == ["groq_fast", "gemini_flash"]
    assert [spec.name for spec in strong] == ["groq_120b", "gemini_fallback"]

    backlog_policy = registry.get_stage_policy("backlog_eval", registry=reg)
    deep_policy = registry.get_stage_policy("deep_eval", registry=reg)
    manual_policy = registry.get_stage_policy("manual_url", registry=reg)

    assert backlog_policy.use_decision_gate is True
    assert backlog_policy.second_opinion_on_uncertainty is False
    assert backlog_policy.allow_ollama is True

    assert deep_policy.use_decision_gate is True
    assert deep_policy.second_opinion_on_uncertainty is True
    assert deep_policy.allow_ollama is False

    assert manual_policy.use_decision_gate is False
    assert manual_policy.fast_tier == "strong_extractors"
    assert manual_policy.allow_ollama is True


def test_c4_hunter_models_config_env_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_yaml = tmp_path / "custom_models.yaml"
    custom_yaml.write_text(
        """
version: 2
thresholds:
  reject_max_prob: 0.20
  accept_min_prob: 0.80
  uncertainty_band: [0.20, 0.80]
  false_negative_budget: 0.01
  temperature: 1.0
  escalate_score_band: [50, 75]
decision_tier:
  - name: calibrated_heuristic
    backend: local_calibrated
    model: heuristic-custom
    enabled: true
generative_tier:
  fast_extractors:
    - name: custom_fast
      provider: groq
      model: llama-custom-fast
      api_key_env: GROQ_API_KEY
      enabled: true
  strong_extractors:
    - name: custom_strong
      provider: gemini
      models: [gemini-2.5-pro]
      api_key_env: GEMINI_API_KEY
      enabled: true
routing:
  backlog_eval:
    use_decision_gate: true
    second_opinion_on_uncertainty: true
    fast_tier: fast_extractors
    strong_tier: strong_extractors
    allow_ollama: false
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("HUNTER_MODELS_CONFIG", str(custom_yaml))
    assert registry.resolve_models_config_path() == custom_yaml

    reg = registry.load_model_registry()
    assert reg.version == 2
    assert reg.thresholds.accept_min_prob == pytest.approx(0.80)
    assert [s.name for s in registry.select_decision_backends(reg)] == ["calibrated_heuristic"]
    assert [s.name for s in registry.select_extractors("fast_extractors", reg)] == ["custom_fast"]
    assert [s.name for s in registry.select_extractors("strong_extractors", reg)] == ["custom_strong"]
    assert registry.get_stage_policy("backlog_eval", reg).second_opinion_on_uncertainty is True


def test_c4_health_checks_mocked_probes_and_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEYS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini-key")

    reg = registry.load_model_registry()
    local_spec = next(s for s in reg.decision_tier if s.name == "calibrated_heuristic")
    disabled_spec = next(s for s in reg.decision_tier if s.name == "kev_local")
    jev_spec = next(s for s in reg.decision_tier if s.name == "jev_api")
    laya_spec = next(s for s in reg.decision_tier if s.name == "laya_local")

    local_health = registry.check_backend_health(local_spec)
    assert local_health["ok"] is True
    assert local_health["status"] == "ok"

    disabled_health = registry.check_backend_health(disabled_spec)
    assert disabled_health["ok"] is False
    assert disabled_health["status"] == "disabled"

    missing_key_health = registry.check_backend_health(jev_spec)
    assert missing_key_health["ok"] is False
    assert missing_key_health["status"] == "missing_api_key"

    ok_probe_health = registry.check_backend_health(
        laya_spec,
        probe_fn=lambda spec, timeout_s: {"ok": True, "status": "ok", "detail": f"mock {spec.name}"},
    )
    assert ok_probe_health["ok"] is True
    assert ok_probe_health["status"] == "ok"

    down_probe_health = registry.check_backend_health(
        laya_spec,
        probe_fn=lambda spec: (False, f"{spec.name} connection refused"),
    )
    assert down_probe_health["ok"] is False
    assert down_probe_health["status"] == "unreachable"

    def _boom_probe() -> bool:
        raise OSError("simulated socket failure")

    err_probe_health = registry.check_backend_health(laya_spec, probe_fn=_boom_probe)
    assert err_probe_health["ok"] is False
    assert err_probe_health["status"] == "error"

    all_results = registry.check_all_health(
        registry=reg,
        probe_fn=lambda spec: {"ok": spec.name != "laya_local", "status": "ok" if spec.name != "laya_local" else "unreachable", "detail": "mocked"},
    )
    by_name = {item["name"]: item for item in all_results}
    assert by_name["calibrated_heuristic"]["ok"] is True
    assert by_name["laya_local"]["ok"] is False
    assert by_name["laya_local"]["status"] == "unreachable"
    assert by_name["jev_api"]["status"] == "missing_api_key"
    assert by_name["groq_fast"]["status"] == "missing_api_key"
    assert by_name["gemini_flash"]["ok"] is True


# ---------------------------------------------------------------------------
# C2: System-1 decisions, HTTP clients, and DecisionGate
# ---------------------------------------------------------------------------


def test_c2_calibrated_local_classifier_accept_escalate_reject() -> None:
    client = decisions.CalibratedLocalDecisionClient()

    accept_res = client.decide(
        "Fully funded PhD Fellowship in Theoretical and High-Energy Physics at CERN. "
        "Open to Egyptian and international students with B.Sc. in Physics and GPA >= 3.0. "
        "Covers full tuition waiver, monthly living stipend, and airfare. Deadline: 2026-12-15."
    )
    assert accept_res.route == "accept"
    assert accept_res.qualified_prob >= 0.70
    assert accept_res.field_fit == "strong"

    ambiguous_res = client.decide(
        "University Graduate Scholarship open to all fields and disciplines for international "
        "students. Financial support may be available for qualified applicants. Deadline: 2026-11-30."
    )
    assert ambiguous_res.route == "escalate"
    assert 0.25 <= ambiguous_res.qualified_prob < 0.70

    reject_cases = [
        (
            "self_funded",
            "MSc in Physics at University X. Self-funded program, no stipend or financial support "
            "available; students must pay their own tuition. Open to international students.",
        ),
        (
            "unrelated_domain",
            "Fully funded Bachelor and Master scholarship in Nursing and Accounting for "
            "international students with full tuition waiver and monthly stipend.",
        ),
        (
            "us_citizens_only",
            "Fully funded PhD Fellowship in Physics with monthly stipend. "
            "Restricted to U.S. citizens only.",
        ),
        (
            "masters_required_phd_only",
            "Fully funded PhD Position in Theoretical Physics with monthly stipend for "
            "international students. Completed Master's degree is strictly required.",
        ),
    ]
    for label, text in reject_cases:
        res = client.decide(text)
        assert res.route == "reject", f"{label} expected reject, got {res.route} ({res.qualified_prob})"
        assert res.qualified_prob < 0.25, f"{label} expected < 0.25, got {res.qualified_prob}"


def test_c2_systemone_and_laya_http_clients_deterministic_mock_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TYPESAFE_API_KEY", "dummy-typesafe-key")
    thresholds = registry.ThresholdConfig()

    sysone_spec = registry.DecisionModelSpec(
        name="jev_api",
        backend="systemone_http",
        model="typesafe/jev-1.13",
        default_endpoint="https://api.typesafe.ai/v1/systemone",
        api_key_env="TYPESAFE_API_KEY",
    )
    captured_sysone: list[dict[str, Any]] = []

    def _mock_sysone_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float) -> dict[str, Any]:
        captured_sysone.append({"url": url, "payload": payload, "headers": headers, "timeout_s": timeout_s})
        return {
            "answers": {
                "is_opportunity_prob": 0.96,
                "field_fit": "strong",
                "field_fit_probs": {"strong": 0.93, "adjacent": 0.05, "unrelated": 0.02},
                "fully_funded_prob": 0.94,
                "egypt_eligible_prob": 0.95,
                "gpa_clear_prob": 0.92,
                "priority_score": 5,
                "reasons": ["physics match", "fully funded"],
            }
        }

    sysone_client = decisions.SystemOneHTTPClient(
        spec=sysone_spec,
        thresholds=thresholds,
        post_fn=_mock_sysone_post,
    )
    sysone_res = sysone_client.decide("CERN Theoretical Physics PhD Fellowship fully funded")
    assert len(captured_sysone) == 1
    assert captured_sysone[0]["payload"]["questions"] == decisions.TYPED_QUESTIONS
    assert "Authorization" in captured_sysone[0]["headers"]
    assert sysone_res.route == "accept"
    assert sysone_res.qualified_prob >= 0.70
    assert sysone_res.field_fit == "strong"
    assert sysone_res.priority_score == 5

    laya_spec = registry.DecisionModelSpec(
        name="laya_local",
        backend="laya_http",
        model="laya",
        default_endpoint="http://localhost:11434/api/chat",
    )

    def _mock_laya_post(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        return {
            "message": {
                "content": json.dumps(
                    {
                        "is_opportunity_prob": 0.90,
                        "field_fit": "unrelated",
                        "field_fit_probs": {"strong": 0.02, "adjacent": 0.05, "unrelated": 0.93},
                        "fully_funded_prob": 0.10,
                        "egypt_eligible_prob": 0.85,
                        "gpa_clear_prob": 0.85,
                        "priority_score": 1,
                        "reasons": ["nursing self-funded"],
                    }
                )
            }
        }

    laya_client = decisions.LayaHTTPClient(
        spec=laya_spec,
        thresholds=thresholds,
        post_fn=_mock_laya_post,
    )
    laya_res = laya_client.decide("Self-funded Nursing Certificate")
    assert laya_res.route == "reject"
    assert laya_res.qualified_prob < 0.25
    assert laya_res.field_fit == "unrelated"
    assert laya_res.priority_score == 1


def test_c2_decision_gate_cascade_second_opinion_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    reg = registry.load_model_registry()

    class _FailingClient:
        def decide(self, text: str) -> decisions.DecisionResult:
            raise RuntimeError("backend unreachable")

    def _cascade_factory(spec: registry.DecisionModelSpec) -> Any:
        if spec.backend != "local_calibrated":
            return _FailingClient()
        return decisions.CalibratedLocalDecisionClient(spec=spec, thresholds=reg.thresholds)

    telemetry_file = tmp_path / "telemetry_cascade.jsonl"
    gate = decisions.DecisionGate(registry=reg, client_factory=_cascade_factory)
    with telemetry.RunRecorder("test:cascade", path=telemetry_file) as rec:
        res = gate.decide(
            "Fully funded PhD in Theoretical Physics at ICTP with monthly stipend and airfare "
            "open to Egyptian students with B.Sc. in Physics."
        )

    assert res.route == "accept"
    assert res.backend == "local_calibrated"
    assert len(rec._llm_calls) == 3
    assert [c["provider"] for c in rec._llm_calls] == [
        "system1:laya_http",
        "system1:systemone_http",
        "system1:local_calibrated",
    ]
    assert [c["ok"] for c in rec._llm_calls] == [False, False, True]
    lines = [json.loads(line) for line in telemetry_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    assert len(lines[0]["llm_calls"]) == 3

    # Second-opinion corroboration on uncertainty ("escalate")
    class _StubClient:
        def __init__(self, result: decisions.DecisionResult) -> None:
            self._result = result

        def decide(self, text: str) -> decisions.DecisionResult:
            return self._result

    primary_uncertain = decisions.DecisionResult(
        backend="laya_http",
        model="laya",
        route="escalate",
        is_opportunity_prob=0.82,
        field_fit="adjacent",
        field_fit_probs={"strong": 0.20, "adjacent": 0.65, "unrelated": 0.15},
        fully_funded_prob=0.60,
        egypt_eligible_prob=0.72,
        gpa_clear_prob=0.78,
        priority_score=3,
        qualified_prob=0.55,
        reasons=["primary ambiguous"],
        latency_ms=4.5,
    )
    secondary_corroboration = decisions.DecisionResult(
        backend="systemone_http",
        model="typesafe/jev-1.13",
        route="accept",
        is_opportunity_prob=0.95,
        field_fit="strong",
        field_fit_probs={"strong": 0.92, "adjacent": 0.06, "unrelated": 0.02},
        fully_funded_prob=0.94,
        egypt_eligible_prob=0.92,
        gpa_clear_prob=0.90,
        priority_score=5,
        qualified_prob=0.90,
        reasons=["secondary confirms physics & funding"],
        latency_ms=11.0,
    )

    def _second_opinion_factory(spec: registry.DecisionModelSpec) -> Any:
        if spec.name == "laya_local":
            return _StubClient(primary_uncertain)
        if spec.name == "jev_api":
            return _StubClient(secondary_corroboration)
        return decisions.CalibratedLocalDecisionClient(spec=spec, thresholds=reg.thresholds)

    so_gate = decisions.DecisionGate(
        registry=reg,
        client_factory=_second_opinion_factory,
        second_opinion=True,
    )
    with telemetry.RunRecorder("test:second_opinion", path=tmp_path / "telemetry_so.jsonl") as so_rec:
        so_res = so_gate.decide("General STEM fellowship with physics track")

    assert so_res.second_opinion_used is True
    assert "primary ambiguous" in so_res.reasons
    assert "secondary confirms physics & funding" in so_res.reasons
    assert len(so_rec._llm_calls) == 2
    assert [c["provider"] for c in so_rec._llm_calls] == [
        "system1:laya_http",
        "system1:systemone_http",
    ]


# ---------------------------------------------------------------------------
# C1: PII redaction, frozen gold SHA-256 integrity, gold_v1 & report
# ---------------------------------------------------------------------------


def test_c1_redact_text_strips_pii_keeps_scholarship_facts() -> None:
    raw = (
        "Applicant: Abdulrahman Mohamed Anwar (also Abdulrahman Anwar)\n"
        "Email: abdul.anwar@example.edu\n"
        "Phone: +49 30 12345678\n"
        "WhatsApp: +201012345678 and local 01012345678\n"
        "Passport No: A12345678 | National ID: 29901011234567\n"
        "Opportunity: Theoretical Physics PhD Fellowship - Fully Funded\n"
        "Deadline: 2026-12-15\n"
        "Portal: https://cern.ch/fellowship"
    )
    redacted = gold.redact_text(raw)

    assert "abdul.anwar@example.edu" not in redacted
    assert "+49 30 12345678" not in redacted
    assert "201012345678" not in redacted
    assert "01012345678" not in redacted
    assert "A12345678" not in redacted
    assert "29901011234567" not in redacted
    assert "Abdulrahman" not in redacted

    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted
    assert "[REDACTED_ID]" in redacted
    assert "[REDACTED_NAME]" in redacted

    assert "Theoretical Physics PhD Fellowship - Fully Funded" in redacted
    assert "Deadline: 2026-12-15" in redacted
    assert "https://cern.ch/fellowship" in redacted


def test_c1_write_and_load_frozen_gold_set_sha256_tamper_detection(tmp_path: Path) -> None:
    items = _sample_gold_items()
    gold_path = tmp_path / "gold_sample.jsonl"
    manifest_info = gold.write_frozen_gold_set(items, output_path=gold_path)

    assert gold_path.exists()
    manifest_path = Path(manifest_info["manifest_path"])
    assert manifest_path.exists()
    assert manifest_info["count"] == len(items)

    loaded = gold.load_gold_set(gold_path, verify_hash=True)
    assert [it.gold_id for it in loaded] == [it.gold_id for it in items]

    # Tamper JSONL on disk and verify SHA-256 verification fails
    original = gold_path.read_text(encoding="utf-8")
    tampered = original.replace("CERN Theoretical Physics Fellowship", "Tampered Fellowship Title")
    assert tampered != original
    gold_path.write_text(tampered, encoding="utf-8")

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        gold.load_gold_set(gold_path, verify_hash=True)

    # verify_hash=False still allows reading when explicitly requested
    loaded_unverified = gold.load_gold_set(gold_path, verify_hash=False)
    assert len(loaded_unverified) == len(items)


def test_c1_repo_gold_v1_exists_stratified_and_within_error_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    gold_path = REPO_ROOT / "data" / "gold" / "gold_v1.jsonl"
    manifest_path = REPO_ROOT / "data" / "gold" / "gold_v1.manifest.json"

    assert gold_path.exists()
    assert manifest_path.exists()

    items = gold.load_gold_set(gold_path, manifest_path=manifest_path, verify_hash=True)
    assert len(items) == 300

    categories = {item.expected.category for item in items}
    assert categories == {"Green", "Yellow", "Red"}

    metrics = gold.evaluate_gold_harness(items)
    assert metrics["total_items"] == 300
    assert metrics["within_error_budget"] is True
    assert metrics["false_negative_rate"] <= metrics["false_negative_budget"]


def test_c1_write_eval_report_markdown(tmp_path: Path) -> None:
    items = _sample_gold_items()
    metrics = gold.evaluate_gold_harness(items)
    report_path = tmp_path / "reports" / "c1_eval.md"

    written = gold.write_eval_report(report_path, metrics)
    assert written == report_path
    assert report_path.exists()

    content = report_path.read_text(encoding="utf-8")
    assert "# Gold Set Evaluation Report (C1)" in content
    assert "## Tier Shares" in content
    assert "## Accuracy, Calibration & Error Budget" in content
    assert "## Latency & Cost Comparison" in content
    assert f"`{metrics['total_items']}`" in content


# ---------------------------------------------------------------------------
# C3: Prompts, tiered extraction, backlog integration, and CLIs
# ---------------------------------------------------------------------------


def test_c3_matcher_delegates_to_prompts_preserving_schema_tier_and_hint() -> None:
    noisy_text = (
        "CERN Summer Student Programme\n"
        "Share this:\nShare on Facebook\n"
        "We use cookies to ensure you get the best experience. Accept\n"
        "Leave a Reply\nYour email address will not be published.\n"
        "[Official & External Links]:\nhttps://cern.ch/students\n"
    )
    cleaned_via_matcher = matcher.clean_scholarship_text(noisy_text)
    cleaned_via_prompts = prompts.clean_scholarship_text(noisy_text)
    assert cleaned_via_matcher == cleaned_via_prompts
    assert "Share on Facebook" not in cleaned_via_matcher
    assert "Leave a Reply" not in cleaned_via_matcher
    assert "https://cern.ch/students" in cleaned_via_matcher

    hint = {"route": "accept", "qualified_prob": 0.91, "field_fit": "strong"}
    prompt_with_schema = matcher.build_evaluation_prompt(
        cleaned_via_matcher,
        include_schema=True,
        tier="fast",
        decision_hint=hint,
    )
    assert "System-1 Triage Context (tier=fast):" in prompt_with_schema
    assert '"qualified_prob": 0.91' in prompt_with_schema
    assert '"opportunity_title"' in prompt_with_schema
    assert '"match_score"' in prompt_with_schema
    assert '"application_link"' in prompt_with_schema

    prompt_no_schema = matcher.build_evaluation_prompt(
        cleaned_via_matcher,
        include_schema=False,
        tier="strong",
        decision_hint=hint,
    )
    assert "System-1 Triage Context (tier=strong):" in prompt_no_schema
    assert "Output MUST be valid JSON exactly matching this schema:" not in prompt_no_schema


def test_c3_evaluate_tiered_default_gate_smoke(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify evaluate_tiered works end-to-end with default DecisionGate (gate=None)."""
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    reg = registry.load_model_registry()
    outcome = extract.evaluate_tiered(
        "Fully funded Bachelor and Master scholarship in Nursing and Accounting for international "
        "students with full tuition waiver and monthly stipend.",
        stage="backlog_eval",
        registry=reg,
        fast_extract_fn=lambda text, decision_hint=None: (_make_extraction(score=90), None, "fast"),
        strong_extract_fn=lambda text, decision_hint=None: (_make_extraction(score=88), None, "strong"),
    )
    assert outcome.route == "reject"
    assert outcome.tier_used == "system1_reject"


def test_c3_evaluate_tiered_routing_and_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    reg = registry.load_model_registry()

    class _CompatGate:
        def __init__(self, inner: decisions.DecisionGate) -> None:
            self._inner = inner

        def decide(self, text: str, stage: str | None = None, **_kwargs: Any) -> decisions.DecisionResult:
            return self._inner.decide(text, stage=stage)

    gate = _CompatGate(decisions.DecisionGate(registry=reg))

    # 1. High-confidence reject -> zero generative calls
    fast_calls: list[str] = []
    strong_calls: list[str] = []

    def _fast_accept(text: str, decision_hint: dict[str, Any] | None = None):
        fast_calls.append(text)
        return _make_extraction(score=90), None, "fast-mock"

    def _strong_accept(text: str, decision_hint: dict[str, Any] | None = None):
        strong_calls.append(text)
        return _make_extraction(score=88), None, "strong-mock"

    reject_outcome = extract.evaluate_tiered(
        "Fully funded Bachelor and Master scholarship in Nursing and Accounting for international "
        "students with full tuition waiver and monthly stipend.",
        stage="backlog_eval",
        registry=reg,
        gate=gate,
        fast_extract_fn=_fast_accept,
        strong_extract_fn=_strong_accept,
    )
    assert reject_outcome.route == "reject"
    assert reject_outcome.tier_used == "system1_reject"
    assert reject_outcome.extraction is None
    assert fast_calls == []
    assert strong_calls == []

    # 2. High-confidence accept + clear high score (90) -> fast tier, no strong call
    fast_calls.clear()
    strong_calls.clear()
    fast_outcome = extract.evaluate_tiered(
        "Fully funded PhD Fellowship in Theoretical and High-Energy Physics at CERN. "
        "Open to Egyptian and international students with B.Sc. in Physics and GPA >= 3.0. "
        "Covers full tuition waiver, monthly living stipend, and airfare. Deadline: 2026-12-15.",
        stage="backlog_eval",
        registry=reg,
        gate=gate,
        fast_extract_fn=_fast_accept,
        strong_extract_fn=_strong_accept,
    )
    assert fast_outcome.route == "accept"
    assert fast_outcome.tier_used == "fast"
    assert fast_outcome.escalated is False
    assert fast_outcome.extraction is not None
    assert fast_outcome.extraction.match_score == 90
    assert len(fast_calls) == 1
    assert strong_calls == []

    # 3a. Accept + borderline score (65 inside 45..78) -> escalates to strong
    fast_calls.clear()
    strong_calls.clear()

    def _fast_borderline(text: str, decision_hint: dict[str, Any] | None = None):
        fast_calls.append(text)
        return _make_extraction(score=65), None, "fast-mock"

    borderline_outcome = extract.evaluate_tiered(
        "Fully funded PhD Fellowship in Theoretical Physics at CERN for Egyptian B.Sc. graduates "
        "covering full tuition waiver and monthly stipend. Deadline: 2026-12-15.",
        stage="backlog_eval",
        registry=reg,
        gate=gate,
        fast_extract_fn=_fast_borderline,
        strong_extract_fn=_strong_accept,
    )
    assert borderline_outcome.route == "accept"
    assert borderline_outcome.tier_used == "strong"
    assert borderline_outcome.escalated is True
    assert borderline_outcome.escalation_reason == "fast_failure_or_borderline"
    assert len(fast_calls) == 1
    assert len(strong_calls) == 1

    # 3b. Accept + fast extractor failure -> escalates to strong
    fast_calls.clear()
    strong_calls.clear()

    def _fast_fail(text: str, decision_hint: dict[str, Any] | None = None):
        fast_calls.append(text)
        return None, "fast extractor timeout", "fast-mock"

    fast_fail_outcome = extract.evaluate_tiered(
        "Fully funded PhD Fellowship in Theoretical Physics at CERN for Egyptian B.Sc. graduates "
        "covering full tuition waiver and monthly stipend. Deadline: 2026-12-15.",
        stage="backlog_eval",
        registry=reg,
        gate=gate,
        fast_extract_fn=_fast_fail,
        strong_extract_fn=_strong_accept,
    )
    assert fast_fail_outcome.route == "accept"
    assert fast_fail_outcome.tier_used == "strong"
    assert fast_fail_outcome.escalated is True
    assert fast_fail_outcome.extraction is not None
    assert len(fast_calls) == 1
    assert len(strong_calls) == 1

    # 4. Uncertainty route == "escalate" -> direct strong extractor, zero fast calls
    fast_calls.clear()
    strong_calls.clear()
    uncertain_outcome = extract.evaluate_tiered(
        "University Graduate Scholarship open to all fields and disciplines for international "
        "students. Financial support may be available for qualified applicants. Deadline: 2026-11-30.",
        stage="backlog_eval",
        registry=reg,
        gate=gate,
        fast_extract_fn=_fast_accept,
        strong_extract_fn=_strong_accept,
    )
    assert uncertain_outcome.route == "escalate"
    assert uncertain_outcome.tier_used == "strong"
    assert uncertain_outcome.escalated is True
    assert uncertain_outcome.escalation_reason == "decision_uncertainty"
    assert uncertain_outcome.extraction is not None
    assert fast_calls == []
    assert len(strong_calls) == 1


def test_c3_evaluate_backlog_system1_reject_suppresses_and_removes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    paths = _isolate_runtime(monkeypatch, tmp_path)
    queue_store.init_db(str(paths["db"]))

    msg = {
        "source": "TestFeed",
        "link": "https://example.org/self-funded-nursing",
        "text": (
            "Self-funded Nursing Diploma at Example College with no stipend, no tuition waiver, "
            "and applicants must pay full fees for the entire academic year in advance."
        ),
    }
    added = queue_store.add_to_backlog([msg])
    assert added == 1
    assert len(queue_store.load_backlog()) == 1

    def _reject_tiered(eval_text: str, stage: str = "backlog_eval") -> extract.TieredOutcome:
        return extract.TieredOutcome(
            route="reject",
            decision={"route": "reject", "qualified_prob": 0.08},
            extraction=None,
            tier_used="system1_reject",
            model_used="heuristic-v1",
            escalated=False,
        )

    res = evaluate.evaluate_backlog(
        use_decision_gate=True,
        tiered_eval_fn=_reject_tiered,
        fetch_fn=lambda url, timeout=20.0: (url, "", 404),
        sleep_s=0.0,
        cfg=src_config,
        qs_mod=queue_store,
    )

    assert res["exit_code"] == 0
    assert res["rejected_system1"] == 1
    assert res["evaluated"] == 0
    assert queue_store.load_backlog() == []

    msg_keys = persist.collect_msg_keys(msg)
    assert queue_store.is_processed_or_suppressed(msg_keys, db_path=str(paths["db"])) is True

    conn = sqlite3.connect(str(paths["db"]))
    try:
        rows = conn.execute("SELECT hash, reason FROM suppressed_hashes").fetchall()
    finally:
        conn.close()
    assert rows
    assert all(reason == "system1_reject" for _, reason in rows)


def test_c3_ai_cli_models_health_and_root_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("TYPESAFE_API_KEYS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # Prevent any TCP sockets during `health --json`
    monkeypatch.setattr(
        registry,
        "_tcp_probe",
        lambda endpoint, timeout_s=2.0: (False, "unreachable", f"mocked offline: {endpoint}"),
    )

    assert ai_cli.main(["models", "--json"]) == 0
    models_out = json.loads(capsys.readouterr().out)
    assert models_out["version"] == 1
    assert "decision_tier" in models_out

    assert ai_cli.main(["health", "--json"]) == 0
    health_out = json.loads(capsys.readouterr().out)
    assert isinstance(health_out, list)
    assert any(entry["name"] == "calibrated_heuristic" and entry["ok"] is True for entry in health_out)

    assert root_cli.main(["ai", "models", "--json"]) == 0
    root_out = json.loads(capsys.readouterr().out)
    assert root_out["version"] == 1


def test_c3_ai_cli_decide_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    assert (
        ai_cli.main(
            [
                "decide",
                "--text",
                "Fully funded Theoretical Physics PhD Fellowship at CERN open to Egyptian students with B.Sc.",
                "--json",
            ]
        )
        == 0
    )
    decide_out = json.loads(capsys.readouterr().out)
    assert decide_out["route"] == "accept"
    assert decide_out["qualified_prob"] >= 0.70


def test_c3_ai_cli_eval_gold_tmp_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("HUNTER_MODELS_CONFIG", raising=False)
    tmp_gold = tmp_path / "gold_cli.jsonl"
    tmp_report = tmp_path / "gold_cli_report.md"
    gold.write_frozen_gold_set(_sample_gold_items(), output_path=tmp_gold)

    assert (
        ai_cli.main(
            [
                "eval-gold",
                "--gold",
                str(tmp_gold),
                "--output",
                str(tmp_report),
                "--json",
            ]
        )
        == 0
    )
    eval_out = json.loads(capsys.readouterr().out)
    assert eval_out["total_items"] == 3
    assert tmp_report.exists()
