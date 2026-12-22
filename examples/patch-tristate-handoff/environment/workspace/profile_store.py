"""The server overlays the JSON object sent by the client."""

import json

from updates import encode_edit


def save(profile, changes):
    return {**profile, **json.loads(encode_edit(changes))}
