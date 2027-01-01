#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from version_fanout import (
    FORWARD_CODE_POLICY,
    normalized_code_policy,
    positive_version_code,
)

p = argparse.ArgumentParser(description="Write a metadata-only failed or skipped variant result for publication diagnostics.")
p.add_argument("--variant-json", required=True)
p.add_argument("--target", required=True)
p.add_argument("--arch", required=True)
p.add_argument("--version", required=True)
p.add_argument("--status-file", type=Path, required=True)
p.add_argument("--output-dir", type=Path, required=True)
a = p.parse_args()

variant = json.loads(a.variant_json)
if not isinstance(variant, dict):
    raise SystemExit("variant JSON must be an object")
try:
    status = json.loads(a.status_file.read_text())
except (OSError, json.JSONDecodeError) as exc:
    raise SystemExit(f"could not read failed patch status: {exc}")
if not isinstance(status, dict) or status.get("status") not in {"failed", "skipped"}:
    raise SystemExit("variant result requires a failed or skipped patch status")

input_id = str(variant.get("inputId", ""))
result_key = str(variant.get("resultKey", ""))
variant_key = str(variant.get("key", ""))
mode = str(variant.get("mode", ""))
if not all((input_id, result_key, variant_key, mode)):
    raise SystemExit("variant JSON is missing result identity")

reason = str(status.get("reason") or "patch candidate failed before packaging")
category = str(status.get("category") or "build-failed")
failure_class = str(status.get("failureClass") or "unknown")
skipped = status["status"] == "skipped"
if skipped and not variant.get("optional"):
    raise SystemExit("required build variant cannot be reported as skipped")
compatibility = str(variant.get("compatibility") or status.get("compatibility") or "declared")
source_code_policy = normalized_code_policy(
    variant.get("sourceCodePolicy") or status.get("sourceCodePolicy")
)
stock_version_code = variant.get("stockVersionCode", status.get("stockVersionCode"))
if stock_version_code not in (None, ""):
    stock_version_code = positive_version_code(
        stock_version_code, field="stock versionCode"
    )
else:
    stock_version_code = None
if source_code_policy == FORWARD_CODE_POLICY and stock_version_code is None:
    raise SystemExit("forward-version-code failure requires the checked stock versionCode")
declared_version_code = variant.get("declaredVersionCode", status.get("declaredVersionCode"))
if declared_version_code not in (None, ""):
    declared_version_code = positive_version_code(
        declared_version_code, field="declared versionCode"
    )
else:
    declared_version_code = None
try:
    traversal_index = int(variant.get("traversalIndex", status.get("traversalIndex", 0)) or 0)
except (TypeError, ValueError):
    traversal_index = 0

a.output_dir.mkdir(parents=True, exist_ok=True)
result = {
    "schemaVersion": 1,
    "status": "skipped" if skipped else "failed",
    "skipped": True if skipped else False,
    "failed": False if skipped else True,
    "stage": str(status.get("stage") or "patch"),
    "category": category,
    "failureClass": failure_class,
    "reason": reason,
    "compatibility": compatibility,
    "sourceCodePolicy": source_code_policy,
    "traversalIndex": traversal_index,
    "diagnostics": status.get("diagnostics") if isinstance(status.get("diagnostics"), dict) else {},
    "key": result_key,
    "variantKey": variant_key,
    "inputId": input_id,
    "target": a.target,
    "arch": a.arch,
    "mode": mode,
    "version": a.version,
}
if stock_version_code is not None:
    result["stockVersionCode"] = stock_version_code
if declared_version_code is not None:
    result["declaredVersionCode"] = declared_version_code
(a.output_dir / "result.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
