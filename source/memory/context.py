import json
import os
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI

PROMPT_PATH = Path(__file__).resolve().parent / "prompt.md"
SUMMARY_PREFIX = "[Previous conversation summary]"
DEFAULT_KEEP_TURNS = 5
DEFAULT_MODEL = "deepseek-chat"


def load_summary_prompt(path: Path = PROMPT_PATH) -> str:
    return path.read_text(encoding="utf-8").strip()


def _parse_history(history: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = json.loads(history) if isinstance(history, str) else history
    if not isinstance(data, list) or not all(isinstance(m, dict) for m in data):
        raise ValueError("history phải là mảng JSON gồm các tin nhắn dạng object.")
    return data


def _split_history(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], list[list[dict[str, Any]]]]:
    system_messages: list[dict[str, Any]] = []
    previous_summaries: list[str] = []
    leading_messages: list[dict[str, Any]] = []
    turns: list[list[dict[str, Any]]] = []

    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            if isinstance(content, str) and content.startswith(SUMMARY_PREFIX):
                body = content[len(SUMMARY_PREFIX):].strip()
                if body:
                    previous_summaries.append(body)
            else:
                system_messages.append(msg)
            continue

        if role == "user":
            turns.append([msg])
        elif turns:
            turns[-1].append(msg)
        else:
            leading_messages.append(msg)

    return system_messages, previous_summaries, leading_messages, turns


async def _summarize_messages(
    older_messages: list[dict[str, Any]],
    previous_summaries: list[str],
    *,
    client: Any | None,
    model: str,
    prompt_path: Path,
) -> str:
    payload: dict[str, Any] = {"older_history": older_messages}
    if previous_summaries:
        payload["previous_summary"] = "\n\n".join(previous_summaries)

    request_messages = [
        {"role": "system", "content": load_summary_prompt(prompt_path)},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]

    if client is not None:
        resp = await client.chat.completions.create(model=model, messages=request_messages)
        return (resp.choices[0].message.content or "").strip()

    async with AsyncOpenAI(
        api_key=os.environ["DEEPSEEK_API_KEY"],
        base_url="https://api.deepseek.com",
        timeout=30.0,
    ) as created_client:
        resp = await created_client.chat.completions.create(
            model=model,
            messages=request_messages,
        )
        return (resp.choices[0].message.content or "").strip()


async def compress_history(
    history: str | list[dict[str, Any]],
    k: int = DEFAULT_KEEP_TURNS,
    *,
    client: Any | None = None,
    model: str = DEFAULT_MODEL,
    prompt_path: Path = PROMPT_PATH,
) -> str:
    """Nén lịch sử hội thoại JSON của agent_loop: giữ K lượt gần nhất, tóm tắt phần trước đó."""
    if k < 0:
        raise ValueError("k phải >= 0.")

    messages = _parse_history(history)
    system_messages, previous_summaries, leading_messages, turns = _split_history(messages)

    if k == 0:
        older_turns = turns
        recent_turns: list[list[dict[str, Any]]] = []
    else:
        older_turns = turns[:-k]
        recent_turns = turns[-k:]

    older_messages = leading_messages + [msg for turn in older_turns for msg in turn]
    if not older_messages:
        return json.dumps(messages, ensure_ascii=False)

    summary = await _summarize_messages(
        older_messages,
        previous_summaries,
        client=client,
        model=model,
        prompt_path=prompt_path,
    )

    compressed: list[dict[str, Any]] = list(system_messages)
    if summary:
        compressed.append({"role": "system", "content": f"{SUMMARY_PREFIX}\n{summary}"})
    for turn in recent_turns:
        compressed.extend(turn)

    return json.dumps(compressed, ensure_ascii=False)
