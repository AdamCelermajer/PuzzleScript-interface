"""Views: functions history -> the messages sent on one call. The history itself is never changed."""


def full(history: list[dict]) -> list[dict]:
    return list(history)


def strip_thinking(history: list[dict], keep_last: int = 0) -> list[dict]:
    """Drop thinking (and the provider data that resends it) from all but the last ``keep_last`` replies."""
    replies = [index for index, message in enumerate(history) if message["role"] == "assistant"]
    keep = set(replies[-keep_last:]) if keep_last else set()
    return [message if message["role"] != "assistant" or index in keep
            else {key: value for key, value in message.items() if key not in ("thinking", "extra")}
            for index, message in enumerate(history)]


def keep_last_images(history: list[dict], count: int = 1) -> list[dict]:
    """Keep the images of the last ``count`` user messages that have any; older ones become a note."""
    with_images = [index for index, message in enumerate(history) if message.get("images")]
    keep = set(with_images[-count:]) if count else set()
    out = []
    for index, message in enumerate(history):
        if message.get("images") and index not in keep:
            message = {**message, "images": [], "content": message["content"] + "\n[earlier image omitted]"}
        out.append(message)
    return out
