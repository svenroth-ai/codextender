from codextender import patch


def _item(role: str, text: str) -> dict:
    kind = "output_text" if role == "assistant" else "input_text"
    return {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}


def test_leading_developer_item_goes_to_instructions():
    kwargs = {"instructions": "base", "input": [_item("developer", "SYS"), _item("user", "hi")]}
    out = patch._fold_non_user_role_items_into_instructions(kwargs)
    assert out["instructions"] == "base\nSYS"
    assert [i["role"] for i in out["input"]] == ["user"]


def test_mid_conversation_system_item_stays_in_place_as_user():
    kwargs = {
        "instructions": "base",
        "input": [
            _item("user", "hi"),
            _item("assistant", "yo"),
            _item("system", "<system-reminder>NOT USER INPUT</system-reminder>"),
            _item("user", "real message"),
        ],
    }
    out = patch._fold_non_user_role_items_into_instructions(kwargs)
    assert out["instructions"] == "base"
    assert [i["role"] for i in out["input"]] == ["user", "assistant", "user", "user"]
    assert "NOT USER INPUT" in out["input"][2]["content"][0]["text"]


def test_leading_and_mid_items_are_split():
    kwargs = {
        "input": [_item("developer", "SYS"), _item("user", "hi"), _item("system", "note"), _item("user", "x")],
    }
    out = patch._fold_non_user_role_items_into_instructions(kwargs)
    assert out["instructions"] == "SYS"
    assert [i["role"] for i in out["input"]] == ["user", "user", "user"]
    assert out["input"][1]["content"][0]["text"] == "note"
