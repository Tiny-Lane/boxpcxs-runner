"""Token boundaries shared by the active and passive telemetry readers."""


def split_top_level_tokens(body: str) -> list[str]:
    tokens: list[str] = []
    buf: list[str] = []
    paren_depth = 0
    bracket_depth = 0
    for ch in body:
        if ch == "(":
            paren_depth += 1
            buf.append(ch)
        elif ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            buf.append(ch)
        elif ch == "[":
            bracket_depth += 1
            buf.append(ch)
        elif ch == "]":
            if bracket_depth > 0:
                bracket_depth -= 1
            buf.append(ch)
        elif ch.isspace() and paren_depth == 0 and bracket_depth == 0:
            if buf:
                tokens.append("".join(buf))
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def find_top_level_eq(tok: str) -> int:
    paren_depth = 0
    bracket_depth = 0
    for idx, ch in enumerate(tok):
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "=" and paren_depth == 0 and bracket_depth == 0:
            return idx
    return -1
