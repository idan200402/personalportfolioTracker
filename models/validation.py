"""Short validation feedback without internal payloads, paths or documentation URLs."""
from pydantic import ValidationError


def validation_message(error):
    if not isinstance(error, ValidationError):
        return str(error)
    messages = []
    for detail in error.errors(include_input=False, include_url=False, include_context=False):
        message = detail["msg"].removeprefix("Value error, ")
        field = ".".join(map(str, detail["loc"]))
        messages.append(f"{field}: {message}" if field else message)
    return "; ".join(dict.fromkeys(messages))
