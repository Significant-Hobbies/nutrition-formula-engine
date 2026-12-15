"""Confirmed, opt-in writes to the existing public Formula workspace."""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from decimal import DecimalException, Subnormal, localcontext
from typing import Annotated, Literal, TypedDict
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from mcp.server.mcpserver import Elicit, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from nutrition_formula.http_api import validate_accepted_aliases
from nutrition_formula.input_provenance import validate_input_provenance
from nutrition_formula.tsv import FormulaUploadError, parse_formula_tsv

from public_formulas import (
    COLLECTION, FORMULA_ID, MAX_RESPONSE_BYTES, ORIGIN,
    RejectRedirects, get_public_formula,
)

MAX_REQUEST_BYTES = 512 * 1024
Version = Annotated[int, Field(strict=True, ge=1, lt=2**53)]
_opener = build_opener(RejectRedirects())


class IngredientAlias(TypedDict):
    alias: str
    material_id: str


class ConfirmPublication(BaseModel):
    publish: bool = Field(strict=True, description="Approve this exact public workspace change.")


@dataclass(frozen=True)
class Publication:
    path: str
    body: bytes
    description: str
    expected_status: int
    formula_id: str | None
    version: int

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.path.encode("utf-8") + b"\n" + self.body).hexdigest()


def _version_number(value: object) -> bool:
    return type(value) is int and 1 <= value < 2**53


def _reviewed_payload(
    file_name: str, contents: str, basis: str, aliases: list[IngredientAlias] | None, provenance: dict | None,
) -> dict:
    if (
        not 1 <= len(file_name) <= 150 or not file_name.casefold().endswith(".tsv")
        or any(ch in "/\\" or ord(ch) < 32 or ord(ch) == 127 for ch in file_name)
    ):
        raise ToolError("Supply a plain TSV file name of at most 150 characters.")
    payload = {"file_name": file_name, "contents": contents, "input_basis": basis, "accepted_aliases": aliases or []}
    try:
        with localcontext(Emax=128, Emin=-128) as context:
            context.traps[Subnormal] = True
            parsed = parse_formula_tsv(contents, file_name)
        validate_accepted_aliases(payload)
        evidence = validate_input_provenance(provenance, len(parsed["rows"]))
    except (FormulaUploadError, DecimalException, UnicodeError) as error:
        raise ToolError("Review the formula TSV, exact aliases, and source rows before publishing.") from error
    if evidence is not None:
        payload["input_provenance"] = evidence
    return payload


def _request_bytes(payload: dict) -> bytes:
    try:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (ValueError, TypeError) as error:
        raise ToolError("Supply valid UTF-8 formula values before publishing.") from error
    if len(body) > MAX_REQUEST_BYTES:
        raise ToolError("The public formula request exceeds the size limit.")
    return body


def _confirmation(plan: Publication) -> Elicit[ConfirmPublication]:
    return Elicit(
        f"{plan.description}\n"
        "This publishes to the shared Formula workspace. Saved inputs, calculations, and "
        "any supplied source evidence are public.\n"
        f"Request fingerprint: {plan.fingerprint[:16]}",
        ConfirmPublication,
    )


def _post(path: str, body: bytes, expected_status: int) -> dict:
    request = Request(
        ORIGIN + path,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Nutrition-Formula-Engine-MCP/1.0",
        },
        method="POST",
    )
    unknown = "The publication outcome could not be confirmed. Check Recent Formulas before retrying."
    try:
        with _opener.open(request, timeout=12) as response:
            if response.status != expected_status or response.headers.get_content_type() != "application/json":
                raise ToolError(unknown)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        error.close()
        if error.code == 409:
            raise ToolError("The workspace version changed. Read the current version before trying again.") from error
        if error.code in (400, 401, 403, 404, 413, 422):
            raise ToolError("The public Formula workspace rejected the request.") from error
        raise ToolError(unknown) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ToolError(unknown) from error
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ToolError(unknown)
    try:
        envelope = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ToolError(unknown) from error
    version = envelope.get("version") if isinstance(envelope, dict) else None
    if not isinstance(version, dict):
        raise ToolError(unknown)
    return version


def _receipt(version: dict, formula_id: str | None, expected_version: int) -> dict:
    returned_id = version.get("formula_id")
    if (
        not isinstance(returned_id, str) or not FORMULA_ID.fullmatch(returned_id)
        or (formula_id is not None and returned_id != formula_id)
        or not _version_number(version.get("version")) or version["version"] != expected_version
    ):
        raise ToolError("The publication receipt did not match the approved workspace change. Check Recent Formulas before retrying.")
    return {
        "formula_id": returned_id,
        "public_url": ORIGIN + "/?formula=" + returned_id,
        "version": expected_version,
        **{
            field: version[field] for field in ("report_id", "cause", "input_fingerprint", "report_fingerprint")
            if isinstance(version.get(field), str)
        },
    }


def register_public_workspace_writes(server: MCPServer, authorized_ids: str) -> None:
    configured_ids = (entry.strip() for entry in authorized_ids.split(","))
    allowed = {formula_id for formula_id in configured_ids if FORMULA_ID.fullmatch(formula_id)}
    new_ids: set[str] = set()
    attempted: set[str] = set()
    annotations = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

    async def publish(plan: Publication, confirmation: ConfirmPublication) -> dict[str, object]:
        if not confirmation.publish:
            raise ToolError("Publication was cancelled.")
        if plan.fingerprint in attempted:
            raise ToolError("This exact change was already attempted in this session. Check Recent Formulas before retrying.")
        attempted.add(plan.fingerprint)
        version = await asyncio.to_thread(_post, plan.path, plan.body, plan.expected_status)
        receipt = _receipt(version, plan.formula_id, plan.version)
        if plan.formula_id is None:
            new_ids.add(receipt["formula_id"])
        return receipt

    async def current_version(formula_id: str, expected: int) -> None:
        if formula_id not in allowed and formula_id not in new_ids:
            raise ToolError("This connection is not enabled to edit that workspace.")
        if not _version_number(expected) or expected >= 2**53 - 1:
            raise ToolError("Supply an exact current version that can be incremented.")
        history = await asyncio.to_thread(get_public_formula, formula_id, None)
        if history["current_version"] != expected:
            raise ToolError("The workspace version changed. Read the current version before trying again.")

    async def plan_save(
        file_name: str,
        contents: str,
        input_basis: Literal["dose", "batch"] = "batch",
        accepted_aliases: list[IngredientAlias] | None = None,
        input_provenance: dict | None = None,
        formula_id: str | None = None,
        expected_version: Version | None = None,
    ) -> Publication:
        payload = _reviewed_payload(file_name, contents, input_basis, accepted_aliases, input_provenance)
        if formula_id is None:
            if expected_version is not None:
                raise ToolError("Use a workspace ID with an expected version.")
            return Publication(
                COLLECTION, _request_bytes(payload),
                f"Create a public Formula workspace from {json.dumps(file_name)}.", 201, None, 1,
            )
        if not FORMULA_ID.fullmatch(formula_id) or not _version_number(expected_version):
            raise ToolError("Supply the exact public workspace ID and its current version.")
        await current_version(formula_id, expected_version)
        payload["expected_version"] = expected_version
        return Publication(
            f"{COLLECTION}/{formula_id}/versions", _request_bytes(payload),
            f"Publish {json.dumps(file_name)} as version {expected_version + 1} of workspace {formula_id}.",
            200, formula_id, expected_version + 1,
        )

    def confirm_save(plan: Annotated[Publication, Resolve(plan_save)]) -> Elicit[ConfirmPublication]:
        return _confirmation(plan)

    @server.tool(annotations=annotations, structured_output=True)
    async def formula_save_public_version(
        file_name: str,
        contents: str,
        plan: Annotated[Publication, Resolve(plan_save)],
        confirmation: Annotated[ConfirmPublication, Resolve(confirm_save)],
        input_basis: Literal["dose", "batch"] = "batch",
        accepted_aliases: list[IngredientAlias] | None = None,
        input_provenance: dict | None = None,
        formula_id: str | None = None,
        expected_version: Version | None = None,
    ) -> dict[str, object]:
        """Publish reviewed TSV to a new public workspace or append one version to an enabled workspace."""
        return await publish(plan, confirmation)

    async def plan_restore(formula_id: str, expected_version: Version, target_version: Version) -> Publication:
        if (
            not FORMULA_ID.fullmatch(formula_id) or not _version_number(expected_version)
            or not _version_number(target_version) or target_version >= expected_version
        ):
            raise ToolError("Supply the exact workspace ID and an earlier version to restore.")
        await current_version(formula_id, expected_version)
        await asyncio.to_thread(get_public_formula, formula_id, target_version)
        return Publication(
            f"{COLLECTION}/{formula_id}/restore",
            _request_bytes({"expected_version": expected_version, "target_version": target_version}),
            f"Restore version {target_version} as version {expected_version + 1} of workspace {formula_id}.",
            200, formula_id, expected_version + 1,
        )

    def confirm_restore(plan: Annotated[Publication, Resolve(plan_restore)]) -> Elicit[ConfirmPublication]:
        return _confirmation(plan)

    @server.tool(annotations=annotations, structured_output=True)
    async def formula_restore_public_version(
        formula_id: str,
        expected_version: Version,
        target_version: Version,
        plan: Annotated[Publication, Resolve(plan_restore)],
        confirmation: Annotated[ConfirmPublication, Resolve(confirm_restore)],
    ) -> dict[str, object]:
        """Restore an earlier public version as a new version of an enabled workspace."""
        return await publish(plan, confirmation)
