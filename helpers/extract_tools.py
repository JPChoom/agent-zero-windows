
from .dirty_json import DirtyJson
import regex, re
from helpers.modules import load_classes_from_file, load_classes_from_folder # keep here for backwards compatibility
from typing import Any

def json_parse_dirty(json: str) -> dict[str, Any] | None:
    if not json or not isinstance(json, str):
        return None

    first_data: dict[str, Any] | None = None
    for ext_json in extract_json_root_strings(json.strip()):
        data = _parse_json_root_object(ext_json)
        if data is None:
            continue
        if first_data is None:
            first_data = data
        if _is_tool_request(data):
            return data
    return first_data


def extract_tool_request(content: str) -> dict[str, Any] | None:
    if not content or not isinstance(content, str):
        return None

    content = content.strip()
    # A finished call ends in its closing brace or tag. This runs on every
    # token of a stream, twice, and parsing the whole reply each time held a
    # long reply near 8 tok/s.
    if not content.endswith(("}", ">")):
        return None
    root = extract_json_root_string(content)
    if root != content:
        return _trailing_tool_request(content) or _tagged_tool_request(content)

    request = _parse_json_root_object(root)
    return request if request is not None and _is_tool_request(request) else None


# Qwen-style models fall back to their native tool-call wrapper and wrap the
# JSON in tags (<tool_call> ... </tool_call>, sometimes </tool> or </invoke>).
_OPENING_TAGS = re.compile(r"<(tool_call|tool|invoke|function_call)>\s*", re.IGNORECASE)
_CLOSING_TAGS = re.compile(r"(\s*</(tool_call|tool|invoke|function_call)>)+\s*$", re.IGNORECASE)
# ...and then often leave the last brace out, or escape the final quote of
# the last string ('...done\"}}').
_ESCAPED_FINAL_QUOTE = re.compile(r'\\"(\s*\}+)$')


def _tagged_tool_request(content: str) -> dict[str, Any] | None:
    """A tool call wrapped in tool-call tags, possibly one brace short.

    Only when the reply ends in a closing tag: that marks where the model
    meant the call to end, so a call still being streamed is never
    completed and run early. The repair only adds the missing closing
    braces (at most two) or unescapes the last quote; it never invents a
    value, and the result must still be a single valid tool request.
    """
    closing = _CLOSING_TAGS.search(content)
    if not closing:
        return None
    content = content[: closing.start()].rstrip()
    starts = _json_root_object_starts(content)
    if not starts:
        return None
    # tags are removed from the text before the call only, never from
    # inside it (code in an argument may well contain "<tool>")
    prefix = _OPENING_TAGS.sub("", content[: starts[-1]])
    call = content[starts[-1]:]
    for candidate in (call, _ESCAPED_FINAL_QUOTE.sub(r'"\1', call)):
        depth, in_string = _open_depth(candidate)
        if in_string or not 0 <= depth <= 2:
            continue
        repaired = _trailing_tool_request(prefix + candidate + "}" * depth)
        if repaired is not None:
            return repaired
    return None


def _open_depth(text: str) -> tuple[int, bool]:
    """(unclosed { and [ count, ends inside a string) for a JSON fragment."""
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
    return depth, in_string


def _trailing_tool_request(content: str) -> dict[str, Any] | None:
    """A tool call that ends the message after a sentence of prose.

    Models often announce a call ("Retrying the read:") before the JSON. That
    is still one unambiguous call, so accept it - but only when it is the
    single valid tool request and nothing follows it, so quoted examples in
    the middle of a reply, or two competing calls, are never executed.
    """
    valid: list[tuple[str, dict[str, Any]]] = []
    for root in extract_json_root_strings(content):
        data = _parse_json_root_object(root)
        if data is not None and _is_tool_request(data):
            valid.append((root, data))
    if len(valid) == 1 and content.endswith(valid[0][0]):
        return valid[0][1]
    return None


def repair_final_tool_request(content: str) -> dict[str, Any] | None:
    """A finished reply that is one tool call missing only its last closing brace.

    Local models often end `..., "tool_args": {...}` and forget the brace that
    closes the whole request; the call is otherwise complete, but it was
    refused and the model repeated it until the turn was abandoned (2 of 29
    benchmark runs). Only for a reply that is finished (never a stream still
    being written): the whole reply is one object that starts with `{`, ends
    with `}`, has exactly the root left open, and the last thing closed is the
    value of "tool_args". It adds that one brace and nothing else, and the
    result must be a valid tool request.
    """
    if not content or not isinstance(content, str):
        return None
    text = content.strip()
    if not text.startswith("{") or not text.endswith("}"):
        return None
    if extract_tool_request(text) is not None:
        return None  # already fine

    stack: list[tuple[int, str]] = []
    in_string = escaped = False
    last_closed: tuple[int, str] | None = None
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            stack.append((index, char))
        elif char in "}]":
            if not stack or (char == "}") != (stack[-1][1] == "{"):
                return None
            last_closed = stack.pop()
    if in_string or len(stack) != 1 or stack[0] != (0, "{"):
        return None
    if last_closed is None or last_closed[1] != "{":
        return None
    if re.search(r'"tool_args"\s*:\s*$', text[: last_closed[0]]) is None:
        return None
    request = _parse_json_root_object(text + "}")
    return request if request is not None and _is_tool_request(request) else None


def is_misformatted_tool_request(content: str) -> bool:
    if not content or not isinstance(content, str):
        return False

    content = content.strip()
    if repair_final_tool_request(content) is not None:
        return True  # a tool call, one brace short: not a plain answer
    roots = extract_json_root_strings(content)
    if (
        len(roots) > 1
        and content.startswith("{")
        and content.endswith("}")
        and any(extract_tool_request(root) is not None for root in roots)
    ):
        return True

    for fenced_content in re.findall(
        r"```(?:json)?\s*(.*?)```", content, flags=re.IGNORECASE | re.DOTALL
    ):
        request = json_parse_dirty(fenced_content)
        if isinstance(request, dict) and _is_tool_request(request):
            return True

    if (
        not content.endswith("}")
        or re.match(r'^\{\s*"thoughts"\s*:', content) is None
    ):
        return False

    request = json_parse_dirty(content)
    thoughts = request.get("thoughts") if isinstance(request, dict) else None
    thoughts_text = (
        "\n".join(thought for thought in thoughts if isinstance(thought, str))
        if isinstance(thoughts, list)
        else ""
    )
    return (
        isinstance(thoughts, list)
        and all(
            f'{field}\":' in thoughts_text
            for field in ("headline", "tool_name", "tool_args")
        )
    )


def normalize_tool_request(tool_request: Any) -> tuple[str, dict]:
    if not isinstance(tool_request, dict):
        raise ValueError("Tool request must be a dictionary")
    tool_name = tool_request.get("tool_name")
    if not tool_name or not isinstance(tool_name, str):
        tool_name = tool_request.get("tool")
    if not tool_name or not isinstance(tool_name, str):
        raise ValueError("Tool request must have a tool_name (type string) field")
    tool_args = tool_request.get("tool_args")
    if not isinstance(tool_args, dict):
        tool_args = tool_request.get("args")
    if not isinstance(tool_args, dict):
        raise ValueError("Tool request must have a tool_args (type dictionary) field")
    tool_args = dict(tool_args)
    if ":" in tool_name:
        tool_name, action = tool_name.split(":", 1)
        if not tool_name or not action:
            raise ValueError("tool_name method suffix must include tool and action")
        tool_args.setdefault("action", action)
    method = tool_args.get("method")
    if "action" not in tool_args and isinstance(method, str) and method:
        tool_args["action"] = method
    return tool_name, tool_args


def extract_json_root_string(content: str) -> str | None:
    first_root: str | None = None
    for root in extract_json_root_strings(content):
        if first_root is None:
            first_root = root
        data = _parse_json_root_object(root)
        if data is not None and _is_tool_request(data):
            return root
    return first_root


def extract_json_root_strings(content: str) -> list[str]:
    if not content or not isinstance(content, str):
        return []

    if content.lstrip().startswith("["):
        return []

    roots: list[str] = []
    for start in _json_root_object_starts(content):
        parser = DirtyJson()
        try:
            parser.parse(content[start:])
        except Exception:
            continue

        if not parser.completed:
            continue

        roots.append(content[start : start + parser.index])
    return roots


def _json_root_object_starts(content: str) -> list[int]:
    starts: list[int] = []
    depth = 0
    quote: str | None = None
    escaped = False

    for index, char in enumerate(content):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue

        if depth and char in ['"', "'", "`"]:
            quote = char
        elif char == "{":
            if depth == 0:
                starts.append(index)
            depth += 1
        elif depth and char == "[":
            depth += 1
        elif depth and char in ["}", "]"]:
            depth -= 1

    return starts


# A model sometimes forgets to close the "thoughts" array, so "headline",
# "tool_name" and "tool_args" end up as strings inside it.
_UNCLOSED_THOUGHTS = re.compile(r'"\s*,\s*"(headline|tool_name|tool_args)"\s*:')


def _parse_json_root_object(root: str) -> dict[str, Any] | None:
    try:
        data = DirtyJson.parse_string(root)
    except Exception:
        return None
    if isinstance(data, dict) and not _is_tool_request(data):
        # Retry once with the unclosed thoughts array closed at its first
        # stray key; a tool request only counts if the repair yields one.
        fixed = _UNCLOSED_THOUGHTS.sub(lambda m: '"], "' + m.group(1) + '":', root, count=1)
        if fixed != root:
            try:
                repaired = DirtyJson.parse_string(fixed)
            except Exception:
                repaired = None
            if isinstance(repaired, dict) and _is_tool_request(repaired):
                return repaired
    return data if isinstance(data, dict) else None


def _is_tool_request(data: dict[str, Any]) -> bool:
    try:
        normalize_tool_request(data)
    except ValueError:
        return False
    return True


def extract_json_object_string(content):
    start = content.find("{")
    if start == -1:
        return ""

    # Find the first '{'
    end = content.rfind("}")
    if end == -1:
        # If there's no closing '}', return from start to the end
        return content[start:]
    else:
        # If there's a closing '}', return the substring from start to end
        return content[start : end + 1]


def extract_json_string(content):
    # Regular expression pattern to match a JSON object
    pattern = r'\{(?:[^{}]|(?R))*\}|\[(?:[^\[\]]|(?R))*\]|"(?:\\.|[^"\\])*"|true|false|null|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?'

    # Search for the pattern in the content
    match = regex.search(pattern, content)

    if match:
        # Return the matched JSON string
        return match.group(0)
    else:
        return ""


def fix_json_string(json_string):
    # Function to replace unescaped line breaks within JSON string values
    def replace_unescaped_newlines(match):
        return match.group(0).replace("\n", "\\n")

    # Use regex to find string values and apply the replacement function
    fixed_string = re.sub(
        r'(?<=: ")(.*?)(?=")', replace_unescaped_newlines, json_string, flags=re.DOTALL
    )
    return fixed_string
