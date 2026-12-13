"""Guardas de la revisión automática con OpenCodeReview.

Vigilan los ajustes que la receta original equivoca (protocolo, cuerpo extra,
URL y clave `rule`), la separación de permisos y el orden de las reglas.
"""

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ocr-review.yml"
RULES = ROOT / ".opencodereview" / "rule.json"


def load_workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML interpreta la clave `on` como el booleano True.
    return workflow.get("on") or workflow[True]


def review_steps(workflow: dict) -> list:
    return workflow["jobs"]["review"]["steps"]


def ocr_step(workflow: dict) -> dict:
    return next(s for s in review_steps(workflow) if str(s.get("uses", "")).startswith("alibaba/open-code-review"))


def test_triggers_cover_every_pr_event():
    on = triggers(load_workflow())
    assert on["pull_request"]["types"] == ["opened", "synchronize", "reopened"]
    assert on["issue_comment"]["types"] == ["created"]


def test_uses_pull_request_with_least_privilege():
    workflow = load_workflow()
    assert "pull_request_target" not in triggers(workflow)
    assert workflow["permissions"] == {"contents": "read", "pull-requests": "write"}


def test_openrouter_inputs_are_explicit():
    with_ = ocr_step(load_workflow())["with"]
    # Sin este input la Action asume Anthropic y OpenRouter rechaza las peticiones.
    assert with_["llm_use_anthropic"] == "false"
    # El valor por defecto inyecta {"thinking": ...}, que es sintaxis de Anthropic.
    assert with_["llm_extra_body"] == "{}"
    assert with_["effort"] == "low"
    # `llm_url` recibe la raíz de la API; OCR añade /chat/completions.
    assert with_["llm_url"] == "${{ secrets.OCR_LLM_URL }}"
    assert "chat/completions" not in with_["llm_url"]


def test_ocr_version_supports_effort_and_is_pinned():
    with_ = ocr_step(load_workflow())["with"]
    # --effort existe desde v1.10.0.
    assert tuple(int(part) for part in with_["ocr_version"].split(".")) >= (1, 10, 0)
    assert with_["ocr_version"] != "latest"


def test_action_is_pinned_to_a_full_sha():
    uses = ocr_step(load_workflow())["uses"]
    ref = uses.split("@", 1)[1].split()[0]
    assert re.fullmatch(r"[0-9a-f]{40}", ref), ref


def test_no_expression_inside_run_scripts():
    for step in review_steps(load_workflow()):
        assert "${{" not in (step.get("run") or ""), step.get("name")


def test_referenced_step_ids_exist():
    workflow = load_workflow()
    declared = {step.get("id") for step in review_steps(workflow)}
    used = set(re.findall(r"steps\.([a-z][a-z0-9-]*)\.", WORKFLOW.read_text(encoding="utf-8")))
    assert used <= declared, used - declared


def test_missing_credentials_skip_the_review():
    workflow = load_workflow()
    gate = next(s for s in review_steps(workflow) if s.get("id") == "config")
    assert set(gate["env"]) == {"LLM_URL", "LLM_AUTH_TOKEN", "LLM_MODEL"}
    assert ocr_step(workflow)["if"] == "steps.config.outputs.ready == 'true'"


def test_concurrency_keeps_fork_runs_out_of_the_review_group():
    # El job ignora los PRs de forks por falta de credenciales; si el grupo no
    # aplica la misma condición, ese run cancelaría la revisión pedida por un
    # mantenedor sobre el mismo PR de fork. Se descartan los comentarios YAML:
    # la condición tiene que estar en la expresión, no sólo mencionada.
    group = load_workflow()["concurrency"]["group"]
    effective = " ".join(" ".join(line.split("#", 1)[0] for line in group.splitlines()).split())
    assert "head.repo.full_name == github.repository" in effective


def test_rules_merge_system_rule_and_put_specific_first():
    rules = json.loads(RULES.read_text(encoding="utf-8"))["rules"]
    # Una regla que coincide reemplaza la integrada salvo que se pida fusionar.
    assert all(rule.get("merge_system_rule") is True for rule in rules)
    # El match es del primero que coincide: el glob específico va antes.
    paths = [rule["path"] for rule in rules]
    assert paths.index("**/*.{yml,yaml}") < paths.index("**/*")
    # La clave real es `rule`; `content` se ignora en silencio.
    assert all("rule" in rule and "content" not in rule for rule in rules)
