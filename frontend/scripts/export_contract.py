"""Export the panel API and the worker's typed actions without starting the app."""

import json
import os
import sys
import tempfile
from pathlib import Path

from pydantic import TypeAdapter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
with tempfile.TemporaryDirectory(prefix="tg-api-") as data:
    os.environ.update(
        APP_DATA_DIR=data,
        APP_DATABASE_URL="sqlite://",
        APP_SECRET_KEY="isolated-openapi-export",
    )
    from backend.core.constants import PASSWORD_MAX_LENGTH
    from backend.main import app
    from tg_signer.config import ActionT
    from tg_signer_contracts.actions import SUPPORT_ACTION_IDS, WAIT_MAX, WAIT_MIN
    from tg_signer_contracts.ai import AI_INTERFACES, AI_MODEL_EFFORTS
    from tg_signer_contracts.budgets import EVENT_CHAT_RUNTIME_CONFIG_FIELDS

    api = app.openapi()
    schemas = api["components"]["schemas"]
    # The panel validates raw dictionaries. Preserve the worker's discriminated
    # union here without changing the API's legacy payload normalization.
    action = TypeAdapter(ActionT).json_schema(
        ref_template="#/components/schemas/{model}"
    )
    models = action.pop("$defs")
    ids = set()
    for model in models.values():
        discriminator = model["properties"]["action"]
        ids.add(discriminator["const"])
        discriminator.pop("default", None)
        model.setdefault("required", []).append("action")
    if ids != set(SUPPORT_ACTION_IDS):
        raise ValueError("ActionT and SupportAction disagree")
    schemas.update(models)
    schemas["SignTaskAction"] = action
    schemas["ChatConfig"]["properties"]["actions"]["items"] = {
        "$ref": "#/components/schemas/SignTaskAction"
    }
    print(
        json.dumps(
            {
                "schema": {
                    "openapi": api["openapi"],
                    "info": api["info"],
                    "paths": {},
                    "components": {"schemas": schemas},
                },
                "constants": {
                    "AI_INTERFACES": AI_INTERFACES,
                    "AI_MODEL_EFFORTS": AI_MODEL_EFFORTS,
                    "PASSWORD_MAX_LENGTH": PASSWORD_MAX_LENGTH,
                    "WAIT_MIN": WAIT_MIN,
                    "WAIT_MAX": WAIT_MAX,
                    "CHAT_OPTION_FIELDS": [
                        *EVENT_CHAT_RUNTIME_CONFIG_FIELDS,
                        "delete_after",
                    ],
                },
            }
        )
    )
