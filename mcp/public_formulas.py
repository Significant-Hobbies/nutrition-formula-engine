"""Bounded anonymous reads of the deployed public formula workspace."""

from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from mcp.server.mcpserver.exceptions import ToolError

ORIGIN = "https://formula.significanthobbies.com"
COLLECTION = "/api/formulas"
INGREDIENT_LIBRARY = "/api/ingredients"
MAX_RESPONSE_BYTES = 2_000_000
FORMULA_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
WORKSPACE_FIELDS = ("formula_id", "product_name", "file_name", "created_at", "current_version")
VERSION_FIELDS = (
    "version", "report_id", "created_at", "cause", "engine_version",
    "input_fingerprint", "report_fingerprint", "delta",
)
REPORT_FIELDS = ("normalized_input", "decisions", "profile_references", "report")
INGREDIENT_FIELDS = (
    "id", "version", "name", "kind", "aliases", "status", "accepted_at",
    "supersedes_version", "profile_fingerprint", "source",
)


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(RejectRedirects())


def _fetch_public_json(path: str) -> dict:
    request = Request(
        ORIGIN + path,
        headers={
            "Accept": "application/json",
            "User-Agent": "Nutrition-Formula-Engine-MCP/1.0",
        },
        method="GET",
    )
    try:
        with _opener.open(request, timeout=12) as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ToolError("Public formula source returned an unexpected response.")
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        error.close()
        message = "Public formula or version was not found." if error.code == 404 else "Public formula source is unavailable."
        raise ToolError(message) from error
    except (URLError, TimeoutError, OSError) as error:
        raise ToolError("Public formula source is unavailable.") from error
    if len(body) > MAX_RESPONSE_BYTES:
        raise ToolError("Public formula response exceeded the size limit.")
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise ToolError("Public formula source returned invalid JSON.") from error
    if not isinstance(payload, dict):
        raise ToolError("Public formula source returned an invalid record.")
    return payload


def _project(record: dict, fields: tuple[str, ...]) -> dict:
    return {field: record[field] for field in fields if field in record}


def _valid_version(value: object) -> bool:
    return type(value) is int and value > 0


def list_public_formulas(limit: int, offset: int) -> dict:
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or not 0 <= offset <= 100:
        raise ToolError("Use a limit from 1 to 50 and an offset from 0 to 100.")
    records = _fetch_public_json(COLLECTION).get("workspaces")
    if not isinstance(records, list) or len(records) > 100 or any(
        not isinstance(record, dict)
        or not isinstance(record.get("formula_id"), str)
        or not FORMULA_ID.fullmatch(record["formula_id"])
        or not _valid_version(record.get("current_version"))
        for record in records
    ):
        raise ToolError("Public formula list returned an invalid workspace.")
    return {
        "source": ORIGIN + COLLECTION,
        "page": ORIGIN + "/recent-formulas/",
        "workspaces": [
            {**_project(record, WORKSPACE_FIELDS), "public_url": ORIGIN + "/?formula=" + record["formula_id"]}
            for record in records[offset:offset + limit]
        ],
        "total": len(records),
        "next_offset": offset + limit if offset + limit < len(records) else None,
    }


def get_public_formula(formula_id: str, version: int | None) -> dict:
    if not FORMULA_ID.fullmatch(formula_id):
        raise ToolError("Use an exact public formula ID from the workspace list.")
    if version is not None and not _valid_version(version):
        raise ToolError("Use a positive saved version number.")
    path = COLLECTION + "/" + formula_id
    if version is not None:
        path += "/versions/" + str(version)
    record = _fetch_public_json(path)
    if record.get("formula_id") != formula_id:
        raise ToolError("Public formula source returned a different workspace.")
    result = {
        "formula_id": formula_id,
        "source": ORIGIN + path,
        "public_url": ORIGIN + "/?formula=" + formula_id,
    }
    if version is not None:
        if record.get("version") != version or not _valid_version(record.get("version")) or not isinstance(record.get("report"), dict):
            raise ToolError("Public formula source returned an invalid version.")
        return {**result, "record": _project(record, VERSION_FIELDS + REPORT_FIELDS)}
    versions = record.get("versions")
    if not _valid_version(record.get("current_version")) or not isinstance(versions, list) or any(
        not isinstance(item, dict) or not _valid_version(item.get("version")) for item in versions
    ):
        raise ToolError("Public formula source returned invalid version history.")
    return {
        **result,
        **_project(record, ("created_at", "current_version")),
        "versions": [_project(item, VERSION_FIELDS) for item in versions],
    }


def list_public_ingredients(limit: int, offset: int) -> dict:
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or offset < 0:
        raise ToolError("Use a limit from 1 to 50 and a nonnegative offset.")
    profiles = _fetch_public_json(INGREDIENT_LIBRARY).get("profiles")
    if not isinstance(profiles, list) or any(
        not isinstance(record, dict)
        or not all(isinstance(record.get(key), str) and record[key] for key in ("id", "version", "name"))
        or record.get("status") != "active"
        or record.get("kind") not in ("food", "chemical")
        or not isinstance(record.get("aliases"), list)
        or not all(isinstance(alias, str) for alias in record["aliases"])
        or not isinstance(record.get("source"), dict)
        for record in profiles
    ):
        raise ToolError("The shared ingredient library returned an invalid saved profile.")

    return {
        "source": ORIGIN + INGREDIENT_LIBRARY,
        "page": ORIGIN + "/#ingredient-library",
        "profiles": [_project(record, INGREDIENT_FIELDS) for record in profiles[offset:offset + limit]],
        "total": len(profiles),
        "next_offset": offset + limit if offset + limit < len(profiles) else None,
    }
