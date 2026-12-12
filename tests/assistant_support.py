"""Helpers shared by the assistant tests."""

import json


def configure_chat(client, headers, provider="ollama", base_url=None, model="qwen2.5:latest"):
    payload = {"name": "Browser local" if provider == "ollama" else "Chat cloud", "provider_type": provider}
    if base_url is not None:
        payload["base_url"] = base_url
    connection = client.post("/api/settings/models/connections", headers=headers, json=payload)
    assert connection.status_code == 201, connection.text
    selected = client.put(
        "/api/settings/models/roles/chat",
        headers=headers,
        json={"connection_id": connection.json()["id"], "model_id": model},
    )
    assert selected.status_code == 200, selected.text
    return connection.json()


def events(text: str) -> list[tuple[str, dict[str, object]]]:
    result = []
    event_name = None
    data_lines: list[str] = []
    for line in text.splitlines() + [""]:
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            data_lines.append(line.removeprefix("data: "))
        elif not line and event_name is not None:
            result.append((event_name, json.loads("\n".join(data_lines))))
            event_name = None
            data_lines = []
    return result
