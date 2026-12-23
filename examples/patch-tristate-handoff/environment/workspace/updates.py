import json


def encode_edit(changes):
    return json.dumps({
        "city": changes.get("city"),
        "nickname": changes.get("nickname"),
    })
