import argparse
import csv
import json
import os
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path


ROOT_DIR = Path.cwd()
DEFAULT_BASE_URL = "https://panel.flowestate.app"
DEFAULT_PAGE_LIMIT = 50
DEFAULT_BATCH_SIZE = 20

ORG_ALIASES = {
    "growthestate": {"label": "GrowthEstate", "env_var": "FLOWESTATE_API_KEY_GROWTHESTATE"},
    "growth-estate": {"label": "GrowthEstate", "env_var": "FLOWESTATE_API_KEY_GROWTHESTATE", "canonical": "growthestate"},
    "flowestate": {"label": "FlowEstate", "env_var": "FLOWESTATE_API_KEY_FLOWESTATE"},
    "flow-estate": {"label": "FlowEstate", "env_var": "FLOWESTATE_API_KEY_FLOWESTATE", "canonical": "flowestate"},
}

CATEGORIES = (
    "empty_stage_empty_assignment",
    "stage_id_only_empty_assignment",
    "stage_name_only_empty_assignment",
    "full_stage_empty_assignment",
    "empty_stage_assigned_id_only",
    "empty_stage_assigned_object_only",
    "empty_stage_full_assignment",
    "stage_id_only_assigned_id_only",
    "stage_id_only_assigned_object_only",
    "stage_id_only_full_assignment",
    "stage_name_only_assigned_id_only",
    "stage_name_only_assigned_object_only",
    "stage_name_only_full_assignment",
    "full_stage_assigned_id_only",
    "full_stage_assigned_object_only",
    "full_stage_full_assignment",
    "other",
)

ASSIGNMENT_SOURCE_CATEGORIES = {
    "empty_stage_empty_assignment",
    "full_stage_empty_assignment",
    "empty_stage_full_assignment",
}


@dataclass(frozen=True)
class Organization:
    alias: str
    label: str
    env_var: str
    api_key: str


class FlowEstateClient:
    def __init__(self, api_key: str, base_url: str, page_limit: int):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.page_limit = page_limit

    def request(self, path: str, method: str = "GET", payload=None, query=None):
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            response_body = response.read().decode("utf-8")
            return json.loads(response_body) if response_body else {}

    def get_leads_page(self, offset: int):
        payload = self.request("/api/v1/leads", query={"limit": self.page_limit, "offset": offset})
        return payload, extract_list(payload, ("data", "leads", "items", "results"), "leads")

    def iter_leads(self):
        offset = 0
        while True:
            payload, leads = self.get_leads_page(offset)
            for lead in leads:
                yield lead
            if not has_more_pages(payload, leads, offset, self.page_limit):
                break
            offset += self.page_limit

    def list_members(self):
        payload = self.request("/api/v1/members")
        return extract_list(payload, ("data", "members", "items", "results"), "members")

    def list_stages(self):
        payload = self.request("/api/v1/pipeline/stages")
        return extract_list(payload, ("data", "stages", "items", "results"), "stages")

    def update_lead(self, lead_id: str, payload):
        return self.request(f"/api/v1/leads/{urllib.parse.quote(str(lead_id), safe='')}", method="PUT", payload=payload)


def load_env_file(path=ROOT_DIR / ".env"):
    if not path.exists():
        return
    with path.open("r", encoding="utf-8-sig") as file:
        for raw_line in file:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")


def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_text = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(ascii_text.casefold().replace("_", " ").replace("-", " ").split())


def score_match(query: str, candidate: str) -> float:
    q = normalize_text(query)
    c = normalize_text(candidate)
    if not q or not c:
        return 0.0
    ratio = SequenceMatcher(None, q, c).ratio()
    if q in c or c in q:
        ratio = max(ratio, 0.88)
    q_tokens = set(q.split())
    c_tokens = set(c.split())
    if q_tokens and c_tokens:
        ratio = max(ratio, len(q_tokens & c_tokens) / len(q_tokens) * 0.92)
    return round(min(ratio, 1.0), 4)


def rank_matches(items, query, label_getter):
    ranked = []
    for item in items:
        score = score_match(query, label_getter(item))
        if score > 0:
            ranked.append({"score": score, "item": item})
    return sorted(ranked, key=lambda match: match["score"], reverse=True)


def resolve_match(items, query, label_getter, formatter, min_score=0.58, ambiguity_gap=0.06):
    ranked = rank_matches(items, query, label_getter)
    if not ranked or ranked[0]["score"] < min_score:
        return {
            "ok": False,
            "code": "no_match",
            "message": f"No encontre una coincidencia confiable para: {query}",
            "options": [formatter(match["item"], match["score"]) for match in ranked[:5]],
        }
    top = ranked[0]
    if len(ranked) > 1 and top["score"] < 0.9 and top["score"] - ranked[1]["score"] <= ambiguity_gap:
        return {
            "ok": False,
            "code": "ambiguous_match",
            "message": f"Encontre varias coincidencias posibles para: {query}",
            "options": [formatter(match["item"], match["score"]) for match in ranked[:5]],
        }
    return {
        "ok": True,
        "result": formatter(top["item"], top["score"]),
        "alternatives": [formatter(match["item"], match["score"]) for match in ranked[1:5]],
    }


def canonical_org_alias(alias: str) -> str:
    normalized = normalize_text(alias).replace(" ", "")
    return ORG_ALIASES.get(normalized, {}).get("canonical", normalized)


def resolve_organization(alias: str | None) -> Organization:
    if not alias:
        raise ValueError("Falta --org. Hermes debe preguntar la organizacion antes de consultar o modificar datos.")
    canonical = canonical_org_alias(alias)
    config = ORG_ALIASES.get(canonical)
    if not config:
        valid = ", ".join(sorted({ORG_ALIASES[key].get("canonical", key) for key in ORG_ALIASES}))
        raise ValueError(f"Organizacion no soportada: {alias}. Opciones: {valid}")
    env_var = config["env_var"]
    api_key = os.getenv(env_var, "").strip()
    fallback_used = False
    if not api_key:
        api_key = os.getenv("FLOWESTATE_API_KEY", "").strip()
        fallback_used = bool(api_key)
    if not api_key:
        raise RuntimeError(f"Falta {env_var}. Tambien puedes configurar FLOWESTATE_API_KEY como fallback temporal.")
    return Organization(canonical, config["label"], "FLOWESTATE_API_KEY" if fallback_used else env_var, api_key)


def build_client(org: Organization):
    return FlowEstateClient(
        api_key=org.api_key,
        base_url=os.getenv("FLOWESTATE_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/"),
        page_limit=int(os.getenv("FLOWESTATE_PAGE_LIMIT", DEFAULT_PAGE_LIMIT)),
    )


def organization_payload(org: Organization):
    return {"alias": org.alias, "label": org.label, "env_var": org.env_var}


def success(action, org=None, result=None, **extra):
    payload = {"ok": True, "action": action}
    if org is not None:
        payload["organization"] = organization_payload(org)
    if result is not None:
        payload["result"] = result
    payload.update(extra)
    return payload


def failure(code, message, org=None, **extra):
    payload = {"ok": False, "error": {"code": code, "message": message}}
    if org is not None:
        payload["organization"] = organization_payload(org)
    payload["error"].update(extra)
    return payload


def format_http_error(error: urllib.error.HTTPError) -> str:
    body = error.read().decode("utf-8", errors="replace")
    return f"Error HTTP {error.code}: {body}"


def extract_list(payload, preferred_keys, fallback_key):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in preferred_keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            nested = extract_list(value, preferred_keys, fallback_key)
            if nested:
                return nested
    fallback = payload.get(fallback_key)
    return fallback if isinstance(fallback, list) else []


def get_total(payload):
    if not isinstance(payload, dict):
        return None
    for container_key in ("pagination", "meta"):
        container = payload.get(container_key)
        if isinstance(container, dict):
            for key in ("total", "totalItems", "total_results", "count"):
                value = container.get(key)
                if isinstance(value, int):
                    return value
                if isinstance(value, str) and value.isdigit():
                    return int(value)
    for key in ("total", "count"):
        value = payload.get(key)
        if isinstance(value, int):
            return value
    return None


def has_more_pages(payload, leads, offset, page_limit):
    total = get_total(payload)
    if total is not None:
        return offset + len(leads) < total
    return len(leads) >= page_limit


def is_empty_value(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (dict, list)):
        return len(value) == 0
    return False


def classify_lead(lead) -> str:
    if not isinstance(lead, dict):
        return "other"
    stage_id_empty = is_empty_value(lead.get("stageId"))
    stage_name_empty = is_empty_value(lead.get("stageName"))
    assigned_to_id_empty = is_empty_value(lead.get("assignedToId"))
    assigned_to_empty = is_empty_value(lead.get("assignedTo"))
    if stage_id_empty and stage_name_empty:
        stage_state = "empty_stage"
    elif not stage_id_empty and stage_name_empty:
        stage_state = "stage_id_only"
    elif stage_id_empty and not stage_name_empty:
        stage_state = "stage_name_only"
    else:
        stage_state = "full_stage"
    if assigned_to_id_empty and assigned_to_empty:
        assignment_state = "empty_assignment"
    elif not assigned_to_id_empty and assigned_to_empty:
        assignment_state = "assigned_id_only"
    elif assigned_to_id_empty and not assigned_to_empty:
        assignment_state = "assigned_object_only"
    else:
        assignment_state = "full_assignment"
    return f"{stage_state}_{assignment_state}"


def member_display(member, score=None):
    user = member.get("user") if isinstance(member.get("user"), dict) else {}
    payload = {
        "name": user.get("name") or member.get("name") or "Sin nombre",
        "user_id": user.get("id"),
        "member_id": member.get("id"),
        "email": user.get("email"),
    }
    if score is not None:
        payload["confidence"] = score
    return payload


def stage_display(stage, score=None):
    payload = {
        "name": stage.get("name") or "Sin nombre",
        "stage_id": stage.get("id"),
        "order": stage.get("order"),
        "stage_kind": stage.get("stageKind"),
    }
    if score is not None:
        payload["confidence"] = score
    return payload


def resolve_member(client, member_name=None, user_id=None):
    members = [member for member in client.list_members() if isinstance(member, dict)]
    if user_id:
        for member in members:
            display = member_display(member)
            if display["user_id"] == user_id or display["member_id"] == user_id:
                return {"ok": True, "result": display, "alternatives": []}
        return {"ok": False, "code": "no_match", "message": f"No encontre miembro con id: {user_id}", "options": []}
    return resolve_match(members, member_name or "", lambda member: member_display(member)["name"], member_display)


def resolve_stage(client, stage_name=None, stage_id=None):
    stages = [stage for stage in client.list_stages() if isinstance(stage, dict)]
    if stage_id:
        for stage in stages:
            display = stage_display(stage)
            if display["stage_id"] == stage_id:
                return {"ok": True, "result": display, "alternatives": []}
        return {"ok": False, "code": "no_match", "message": f"No encontre stage con id: {stage_id}", "options": []}
    return resolve_match(stages, stage_name or "", lambda stage: stage_display(stage)["name"], stage_display)


def source_requires_member(source_category: str) -> bool:
    return source_category in {"empty_stage_empty_assignment", "full_stage_empty_assignment"}


def build_assignment_payload(source_category: str, lead, member, stage):
    if source_category == "empty_stage_full_assignment":
        return {
            "stageId": stage["stage_id"],
            "stageName": stage["name"],
            "assignedToId": lead.get("assignedToId"),
            "assignedTo": lead.get("assignedTo"),
        }
    if member is None:
        raise ValueError("Esta categoria requiere un usuario destino.")
    return {
        "stageId": stage["stage_id"],
        "stageName": stage["name"],
        "assignedToId": member["user_id"],
        "assignedTo": {"id": member["user_id"], "name": member["name"], "email": member["email"]},
    }


def build_transfer_payload(member, stage):
    return {
        "stageId": stage["stage_id"],
        "stageName": stage["name"],
        "assignedToId": member["user_id"],
        "assignedTo": {"id": member["user_id"], "name": member["name"], "email": member["email"]},
    }


def collect_assignment_candidates(client, source_category: str, amount: int):
    candidates = []
    processed = 0
    for lead in client.iter_leads():
        processed += 1
        if isinstance(lead, dict) and lead.get("id") and classify_lead(lead) == source_category:
            candidates.append(lead)
            if len(candidates) >= amount:
                break
    return {"processed": processed, "candidates": candidates}


def collect_transfer_candidates(client, from_user_id: str, from_stage_id: str, amount: int):
    candidates = []
    processed = 0
    for lead in client.iter_leads():
        processed += 1
        if isinstance(lead, dict) and lead.get("id") and lead.get("assignedToId") == from_user_id and lead.get("stageId") == from_stage_id:
            candidates.append(lead)
            if len(candidates) >= amount:
                break
    return {"processed": processed, "candidates": candidates}


def update_in_batches(client, candidates, payload_builder, batch_size):
    success_count = 0
    error_count = 0
    errors = []
    for index, lead in enumerate(candidates, start=1):
        try:
            client.update_lead(lead["id"], payload_builder(lead))
            success_count += 1
        except Exception as error:
            error_count += 1
            errors.append({"lead_id": lead.get("id"), "error": str(error)})
        if index % batch_size == 0:
            time.sleep(0.2)
    return {"success_count": success_count, "error_count": error_count, "errors": errors[:20]}


def clean_text(value):
    return "" if value is None else str(value).strip()


def format_exported_lead(lead):
    lead_id = clean_text(lead.get("id"))
    email = clean_text(lead.get("email"))
    if not lead_id or not email:
        return None
    name = " ".join(part for part in (clean_text(lead.get("firstName")), clean_text(lead.get("lastName"))) if part)
    return {"lead_id": lead_id, "email": email, "nombre": name}


def write_csv_atomic(path: Path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    temp_path.replace(path)


def capabilities():
    return success(
        "capabilities",
        result={
            "role": "guia operativo autonomo de FlowEstate",
            "excluded": ["NeverBounce", "validacion de emails", "consumo de creditos"],
            "can_do": [
                "preguntar y fijar organizacion activa",
                "listar y buscar miembros por nombre aunque tenga errores leves",
                "listar y buscar stages por nombre aunque tenga errores leves",
                "resumir leads por estado de stage/asignacion",
                "contar leads por miembro y stage",
                "exportar leads con email a CSV",
                "preparar simulaciones de asignacion o traspaso de leads",
                "ejecutar cambios reales solo despues de dry-run y confirmacion exacta CONFIRMAR",
            ],
        },
    )


def handle_members(args, org, client):
    if args.members_action == "list":
        members = [member_display(member) for member in client.list_members() if isinstance(member, dict)]
        return success("members.list", org=org, result={"total": len(members), "members": members})
    resolution = resolve_member(client, member_name=args.name)
    if not resolution["ok"]:
        return failure(resolution["code"], resolution["message"], org=org, options=resolution["options"])
    return success("members.find", org=org, result=resolution["result"], alternatives=resolution["alternatives"])


def handle_stages(args, org, client):
    if args.stages_action == "list":
        stages = [stage_display(stage) for stage in client.list_stages() if isinstance(stage, dict)]
        return success("stages.list", org=org, result={"total": len(stages), "stages": stages})
    resolution = resolve_stage(client, stage_name=args.name)
    if not resolution["ok"]:
        return failure(resolution["code"], resolution["message"], org=org, options=resolution["options"])
    return success("stages.find", org=org, result=resolution["result"], alternatives=resolution["alternatives"])


def summarize_leads(client):
    counts = Counter({category: 0 for category in CATEGORIES})
    processed = 0
    for lead in client.iter_leads():
        counts[classify_lead(lead)] += 1
        processed += 1
    return {"total_leads_processed": processed, "counts": dict(counts)}


def total_by_stage(client):
    stages = [stage for stage in client.list_stages() if isinstance(stage, dict)]
    stage_names_by_id = {stage.get("id"): stage.get("name", "Sin nombre") for stage in stages if stage.get("id")}
    stage_counts = {stage_id: 0 for stage_id in stage_names_by_id}
    missing_stage_count = 0
    unknown_stage_counts = Counter()
    processed = 0
    for lead in client.iter_leads():
        processed += 1
        if not isinstance(lead, dict):
            continue
        stage_id = lead.get("stageId")
        if not stage_id:
            missing_stage_count += 1
        elif stage_id in stage_counts:
            stage_counts[stage_id] += 1
        else:
            unknown_stage_counts[stage_id] += 1
    return {
        "total_leads_processed": processed,
        "stages": [{"stage_id": stage_id, "name": stage_names_by_id[stage_id], "total": count} for stage_id, count in stage_counts.items()],
        "missing_stage_count": missing_stage_count,
        "unknown_stage_counts": dict(unknown_stage_counts),
    }


def count_by_member(client, member, ignored_stage_ids=None):
    ignored_stage_ids = set(ignored_stage_ids or [])
    stages = [stage for stage in client.list_stages() if isinstance(stage, dict) and stage.get("id") not in ignored_stage_ids]
    stage_names_by_id = {stage.get("id"): stage.get("name", "Sin nombre") for stage in stages if stage.get("id")}
    stage_counts = {stage_id: 0 for stage_id in stage_names_by_id}
    user_id = member.get("user_id") or member.get("member_id")
    processed = 0
    total = 0
    for lead in client.iter_leads():
        processed += 1
        if not isinstance(lead, dict) or lead.get("assignedToId") != user_id:
            continue
        stage_id = lead.get("stageId")
        if stage_id in stage_counts:
            stage_counts[stage_id] += 1
            total += 1
    return {
        "member": member,
        "total_assigned_in_included_stages": total,
        "total_leads_processed": processed,
        "ignored_stage_ids": sorted(ignored_stage_ids),
        "stages": [{"stage_id": stage_id, "name": stage_names_by_id[stage_id], "leads": count} for stage_id, count in stage_counts.items()],
    }


def export_emails(client, output_file: Path, ignored_stage_ids=None):
    ignored_stage_ids = set(ignored_stage_ids or [])
    rows = []
    processed = 0
    ignored_by_stage = 0
    for lead in client.iter_leads():
        processed += 1
        if not isinstance(lead, dict):
            continue
        if lead.get("stageId") in ignored_stage_ids:
            ignored_by_stage += 1
            continue
        row = format_exported_lead(lead)
        if row:
            rows.append(row)
    write_csv_atomic(output_file, rows, ("lead_id", "email", "nombre"))
    return {
        "total_leads_processed": processed,
        "leads_with_email": len(rows),
        "ignored_stage_ids": sorted(ignored_stage_ids),
        "ignored_by_stage": ignored_by_stage,
        "output": str(output_file),
    }


def handle_assign(args, org, client, execute=False):
    source = args.source.strip().replace("-", "_")
    if source not in ASSIGNMENT_SOURCE_CATEGORIES:
        return failure("invalid_source", "Categoria origen invalida.", org=org, options=sorted(ASSIGNMENT_SOURCE_CATEGORIES))
    if args.amount <= 0:
        return failure("invalid_amount", "La cantidad debe ser mayor que 0.", org=org)
    stage = resolve_stage(client, args.stage, args.stage_id)
    if not stage["ok"]:
        return failure(stage["code"], stage["message"], org=org, options=stage["options"])
    member = {"result": None}
    if source_requires_member(source):
        member = resolve_member(client, args.member, args.user_id)
        if not member["ok"]:
            return failure(member["code"], member["message"], org=org, options=member["options"])
    if execute and args.confirm != "CONFIRMAR":
        return failure("confirmation_required", "Para ejecutar cambios reales debes pasar --confirm CONFIRMAR.", org=org)
    collected = collect_assignment_candidates(client, source, args.amount)
    candidates = collected["candidates"]
    if len(candidates) < args.amount:
        return failure(
            "insufficient_candidates",
            "No hay suficientes leads para cubrir la cantidad solicitada.",
            org=org,
            processed=collected["processed"],
            found=len(candidates),
            requested=args.amount,
        )
    sample_payload = build_assignment_payload(source, candidates[0], member["result"], stage["result"])
    result = {
        "mode": "execute" if execute else "dry-run",
        "source": source,
        "member": member["result"],
        "stage": stage["result"],
        "amount": args.amount,
        "processed_until_found": collected["processed"],
        "candidates_found": len(candidates),
        "sample_payload": sample_payload,
        "candidate_ids": [lead.get("id") for lead in candidates],
    }
    if execute:
        batch_size = int(os.getenv("ASSIGNMENT_BATCH_SIZE", DEFAULT_BATCH_SIZE))
        result["update_result"] = update_in_batches(
            client,
            candidates,
            lambda lead: build_assignment_payload(source, lead, member["result"], stage["result"]),
            batch_size,
        )
    return success("leads.assign-execute" if execute else "leads.assign-plan", org=org, result=result)


def handle_transfer(args, org, client, execute=False):
    if args.amount <= 0:
        return failure("invalid_amount", "La cantidad debe ser mayor que 0.", org=org)
    from_member = resolve_member(client, args.from_member, args.from_user_id)
    from_stage = resolve_stage(client, args.from_stage, args.from_stage_id)
    to_member = resolve_member(client, args.to_member, args.to_user_id)
    to_stage = resolve_stage(client, args.to_stage, args.to_stage_id)
    for item in (from_member, from_stage, to_member, to_stage):
        if not item["ok"]:
            return failure(item["code"], item["message"], org=org, options=item["options"])
    if execute and args.confirm != "CONFIRMAR":
        return failure("confirmation_required", "Para ejecutar cambios reales debes pasar --confirm CONFIRMAR.", org=org)
    collected = collect_transfer_candidates(client, from_member["result"]["user_id"], from_stage["result"]["stage_id"], args.amount)
    candidates = collected["candidates"]
    if len(candidates) < args.amount:
        return failure(
            "insufficient_candidates",
            "No hay suficientes leads en ese miembro/stage origen para cubrir la cantidad solicitada.",
            org=org,
            processed=collected["processed"],
            found=len(candidates),
            requested=args.amount,
        )
    sample_payload = build_transfer_payload(to_member["result"], to_stage["result"])
    result = {
        "mode": "execute" if execute else "dry-run",
        "from_member": from_member["result"],
        "from_stage": from_stage["result"],
        "to_member": to_member["result"],
        "to_stage": to_stage["result"],
        "amount": args.amount,
        "processed_until_found": collected["processed"],
        "candidates_found": len(candidates),
        "sample_payload": sample_payload,
        "candidate_ids": [lead.get("id") for lead in candidates],
    }
    if execute:
        batch_size = int(os.getenv("ASSIGNMENT_BATCH_SIZE", DEFAULT_BATCH_SIZE))
        result["update_result"] = update_in_batches(client, candidates, lambda lead: sample_payload, batch_size)
    return success("leads.transfer-execute" if execute else "leads.transfer-plan", org=org, result=result)


def handle_leads(args, org, client):
    if args.leads_action == "summary":
        return success("leads.summary", org=org, result=summarize_leads(client))
    if args.leads_action == "incomplete-summary":
        summary = summarize_leads(client)
        incomplete = {key: value for key, value in summary["counts"].items() if key != "full_stage_full_assignment" and value}
        return success("leads.incomplete-summary", org=org, result={**summary, "incomplete_counts": incomplete})
    if args.leads_action == "total-by-stage":
        return success("leads.total-by-stage", org=org, result=total_by_stage(client))
    if args.leads_action == "export-emails":
        output = args.output or ROOT_DIR / "outputs" / "leads_con_correo.csv"
        return success("leads.export-emails", org=org, result=export_emails(client, output, args.ignore_stage_ids))
    if args.leads_action == "count-by-member":
        member = resolve_member(client, args.member, args.user_id)
        if not member["ok"]:
            return failure(member["code"], member["message"], org=org, options=member["options"])
        return success("leads.count-by-member", org=org, result=count_by_member(client, member["result"], args.ignore_stage_ids))
    if args.leads_action in {"assign-plan", "assign-execute"}:
        return handle_assign(args, org, client, execute=args.leads_action == "assign-execute")
    if args.leads_action in {"transfer-plan", "transfer-execute"}:
        return handle_transfer(args, org, client, execute=args.leads_action == "transfer-execute")
    raise ValueError(f"Accion leads no soportada: {args.leads_action}")


def build_parser():
    parser = argparse.ArgumentParser(description="Wrapper autonomo JSON para Hermes sobre FlowEstate.")
    parser.add_argument("--org", help="Organizacion activa: growthestate o flowestate.")
    subparsers = parser.add_subparsers(dest="resource", required=True)
    subparsers.add_parser("capabilities")
    org_parser = subparsers.add_parser("org")
    org_sub = org_parser.add_subparsers(dest="org_action", required=True)
    org_sub.add_parser("current")
    members_parser = subparsers.add_parser("members")
    members_sub = members_parser.add_subparsers(dest="members_action", required=True)
    members_sub.add_parser("list")
    members_find = members_sub.add_parser("find")
    members_find.add_argument("name")
    stages_parser = subparsers.add_parser("stages")
    stages_sub = stages_parser.add_subparsers(dest="stages_action", required=True)
    stages_sub.add_parser("list")
    stages_find = stages_sub.add_parser("find")
    stages_find.add_argument("name")
    leads_parser = subparsers.add_parser("leads")
    leads_sub = leads_parser.add_subparsers(dest="leads_action", required=True)
    leads_sub.add_parser("summary")
    leads_sub.add_parser("incomplete-summary")
    leads_sub.add_parser("total-by-stage")
    export = leads_sub.add_parser("export-emails")
    export.add_argument("--output", type=Path)
    export.add_argument("--ignore-stage-ids", nargs="*", default=[])
    count = leads_sub.add_parser("count-by-member")
    count.add_argument("--member")
    count.add_argument("--user-id")
    count.add_argument("--ignore-stage-ids", nargs="*", default=[])
    for action in ("assign-plan", "assign-execute"):
        assign = leads_sub.add_parser(action)
        assign.add_argument("--source", required=True)
        assign.add_argument("--member")
        assign.add_argument("--user-id")
        assign.add_argument("--stage")
        assign.add_argument("--stage-id")
        assign.add_argument("--amount", type=int, required=True)
        assign.add_argument("--confirm")
    for action in ("transfer-plan", "transfer-execute"):
        transfer = leads_sub.add_parser(action)
        transfer.add_argument("--from-member")
        transfer.add_argument("--from-user-id")
        transfer.add_argument("--from-stage")
        transfer.add_argument("--from-stage-id")
        transfer.add_argument("--to-member")
        transfer.add_argument("--to-user-id")
        transfer.add_argument("--to-stage")
        transfer.add_argument("--to-stage-id")
        transfer.add_argument("--amount", type=int, required=True)
        transfer.add_argument("--confirm")
    return parser


def dispatch(args):
    load_env_file()
    if args.resource == "capabilities":
        return capabilities()
    org = resolve_organization(args.org)
    client = build_client(org)
    if args.resource == "org" and args.org_action == "current":
        return success("org.current", org=org, result=client.request("/api/v1/me"))
    if args.resource == "members":
        return handle_members(args, org, client)
    if args.resource == "stages":
        return handle_stages(args, org, client)
    if args.resource == "leads":
        return handle_leads(args, org, client)
    raise ValueError(f"Recurso no soportado: {args.resource}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        payload = dispatch(args)
    except urllib.error.HTTPError as error:
        payload = failure("http_error", format_http_error(error))
    except urllib.error.URLError as error:
        payload = failure("connection_error", str(error.reason))
    except Exception as error:
        payload = failure(type(error).__name__, str(error))
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
