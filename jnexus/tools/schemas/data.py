from .common import CURSOR, integer


def record(required, **properties):
    return {"type": "object", "additionalProperties": False,
            "required": list(required), "properties": properties}


def array(item, maximum):
    return {"type": "array", "items": item, "minItems": 1, "maxItems": maximum}


COLUMN = {"type": "string", "minLength": 1, "maxLength": 256}
COLUMNS = {**array(COLUMN, 32), "uniqueItems": True}
SOURCE = {
    "source": {"type": "string", "minLength": 4, "maxLength": 1024},
    "sheet": {"type": "string", "minLength": 1, "maxLength": 31},
    "header": integer(1, 1_048_576),
    "delimiter": {"enum": [",", ";", "|", "\t"]},
    "row": COLUMN,
}
QUERY = record(
    ["source"], **SOURCE, operation={"enum": ["select", "aggregate"]},
    normalize={"type": "object", "maxProperties": 32, "propertyNames": COLUMN,
               "additionalProperties": {"enum": ["trim", "upper", "lower", "code", "vnd", "date", "excel_date"]}},
    join=record(["source", "left", "right"], **SOURCE, left=COLUMN, right=COLUMN,
                mode={"enum": ["left", "inner"]}, prefix=COLUMN),
    filters=array(record(["column", "op", "value"], column=COLUMN,
                         op={"enum": ["eq", "ne", "contains", "lt", "lte", "gt", "gte"]},
                         value={"type": ["string", "number", "boolean"], "maxLength": 512}), 16),
    distinct=COLUMNS, group_by=COLUMNS, select=COLUMNS,
    metrics=array(record(["function"], function={"enum": ["sum", "count", "min", "max"]},
                         column=COLUMN, **{"as": COLUMN}), 16),
    sort=array(record(["column"], column=COLUMN, desc={"type": "boolean"}), 8),
    limit=integer(1, 200), cursor=CURSOR,
)
DATA = {
    "query_data": ("read", "Truy vấn CSV, XLSX (header từ 1), JSON mảng hoặc XML (row là tên phần tử). "
                   "Chuẩn hóa, join theo khóa, lọc, loại trùng, tổng hợp và sắp xếp. Cột join có tiền tố right.",
                   QUERY),
}
