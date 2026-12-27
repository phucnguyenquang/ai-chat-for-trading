"""Bind provider evidence to the caller's verified connection metadata."""

from typing import Any

from .errors import require


def check_identity(
    row: dict[str, Any],
    symbol: str,
    symbol_id: int | None,
    feed: str | None = None,
    digits: int | None = None,
    code: str = "QUOTE_ERROR",
) -> None:
    names = [row[k] for k in ("symbol", "symbolName") if row.get(k) is not None]
    ids = [row[k] for k in ("symbolId", "symbol_id") if row.get(k) is not None]
    require(all(name == symbol for name in names), "symbol mismatch", code=code)
    require(
        all(type(i) is int and i > 0 for i in ids) and len(set(ids)) <= 1,
        "invalid symbol ID",
        code=code,
    )
    if ids:
        require(
            ids[0] == symbol_id or (symbol_id is None and names),
            "unverified or mismatched symbol ID",
            code=code,
        )
    for k, expected in (("feed", feed), ("digits", digits)):
        if expected is not None:
            require(row.get(k, expected) == expected, f"{k} mismatch", code=code)


def extract_quote(
    payload: Any,
    symbol: str,
    symbol_id: int | None = None,
    feed: str | None = None,
    digits: int | None = None,
) -> dict[str, Any]:
    require(isinstance(payload, dict), "expected quote object", code="QUOTE_ERROR")
    check_identity(payload, symbol, symbol_id, feed, digits)
    error = payload.get("error") or payload.get("errorCode")
    require(not error, f"broker quote error: {error}", code="QUOTE_ERROR")
    if "bid" in payload and "ask" in payload:
        require(
            not any(
                isinstance(payload.get(key), (dict, list))
                for key in ("prices", "quote", "spot", "data", "result")
            ),
            "ambiguous direct and nested quote",
            code="QUOTE_ERROR",
        )
        return dict(payload)
    matches = []
    for key in ("prices", "quote", "spot", "data", "result"):
        inner = payload.get(key)
        if isinstance(inner, dict):
            matches.append(inner)
        elif isinstance(inner, list):
            for row in inner:
                if not isinstance(row, dict):
                    continue
                names = [row.get(k) for k in ("symbol", "symbolName")]
                ids = [row.get(k) for k in ("symbolId", "symbol_id")]
                if (
                    symbol in names
                    or (symbol_id is not None and symbol_id in ids)
                    or (
                        key != "prices"
                        and len(inner) == 1
                        and all(v is None for v in names + ids)
                    )
                ):
                    matches.append(row)
    require(
        len(matches) == 1, "expected one quote for verified symbol", code="QUOTE_ERROR"
    )
    return extract_quote(matches[0], symbol, symbol_id, feed, digits)
