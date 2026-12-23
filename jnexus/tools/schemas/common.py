def integer(low: int, high: int) -> dict:
    return {"type": "integer", "minimum": low, "maximum": high}


def schema(required=(), **properties) -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "required": ["path", *required],
        "properties": {"path": {"type": "string", "minLength": 4, "maxLength": 1024}, **properties},
    }


CURSOR = {"type": "string", "pattern": "^[0-9a-f]{32}$"}
