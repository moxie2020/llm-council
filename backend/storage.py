"""JSON-based storage for conversations."""

import json
import os
import uuid
from datetime import datetime
from typing import List, Dict, Any, Optional
from pathlib import Path
from .config import DATA_DIR
from .durable import JsonCache, atomic_write_json
import threading

# Serialises read-modify-write of conversation files (runs, rounds, title
# updates and moves can touch the same conversation concurrently).
_lock = threading.RLock()


def ensure_data_dir():
    """Ensure the data directory exists."""
    Path(DATA_DIR).mkdir(parents=True, exist_ok=True)


def is_valid_conversation_id(conversation_id: str) -> bool:
    """Only canonical UUIDs are accepted, so an ID can never escape DATA_DIR."""
    try:
        return str(uuid.UUID(conversation_id)) == conversation_id
    except (ValueError, AttributeError, TypeError):
        return False


def get_conversation_path(conversation_id: str) -> str:
    """Get the file path for a conversation."""
    if not is_valid_conversation_id(conversation_id):
        raise ValueError("Invalid conversation id")
    return os.path.join(DATA_DIR, f"{conversation_id}.json")


def create_conversation(conversation_id: str, project_id: Optional[str] = None, title: str = "New Conversation",
                        consultation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Create a new conversation.

    Args:
        conversation_id: Unique identifier for the conversation
        consultation: The external assistant that asked, if any

    Returns:
        New conversation dict
    """
    ensure_data_dir()

    conversation = {
        "id": conversation_id,
        "created_at": datetime.utcnow().isoformat(),
        "title": title,
        "project_id": project_id,
        "messages": [],
        **({"consultation": consultation} if consultation else {}),
    }

    save_conversation(conversation)

    return conversation


def get_conversation(conversation_id: str) -> Optional[Dict[str, Any]]:
    """
    Load a conversation from storage.

    Args:
        conversation_id: Unique identifier for the conversation

    Returns:
        Conversation dict or None if not found
    """
    if not is_valid_conversation_id(conversation_id):
        return None

    path = get_conversation_path(conversation_id)

    if not os.path.exists(path):
        return None

    with open(path, 'r') as f:
        return json.load(f)


def save_conversation(conversation: Dict[str, Any]):
    """
    Save a conversation to storage.

    Args:
        conversation: Conversation dict to save
    """
    ensure_data_dir()

    path = get_conversation_path(conversation['id'])
    with _lock:
        atomic_write_json(path, conversation)


def _summary(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": data["id"],
        "created_at": data["created_at"],
        "title": data.get("title", "New Conversation"),
        "message_count": len(data["messages"]),
        "project_id": data.get("project_id"),
        **({"consultation": data["consultation"]} if data.get("consultation") else {}),
    }


_summaries = JsonCache(_summary)


def list_conversations() -> List[Dict[str, Any]]:
    """
    List all conversations (metadata only).

    Returns:
        List of conversation metadata dicts
    """
    ensure_data_dir()

    conversations = []
    for filename in os.listdir(DATA_DIR):
        if filename.endswith('.json'):
            try:
                conversations.append(dict(_summaries.get(os.path.join(DATA_DIR, filename))))
            except (OSError, ValueError, KeyError, TypeError) as e:
                # One unreadable file must not hide every other conversation
                print(f"Skipping unreadable conversation file {filename}: {type(e).__name__}")

    # Sort by creation time, newest first
    conversations.sort(key=lambda x: x["created_at"], reverse=True)

    return conversations


def add_user_message(conversation_id: str, content: str):
    """
    Add a user message to a conversation.

    Args:
        conversation_id: Conversation identifier
        content: User message content
    """
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        conversation["messages"].append({
            "role": "user",
            "content": content,
            "created_at": datetime.utcnow().isoformat(),
        })

        save_conversation(conversation)


def add_assistant_message(
    conversation_id: str,
    stage1: List[Dict[str, Any]],
    stage2: List[Dict[str, Any]],
    stage3: Optional[Dict[str, Any]],
    council: Optional[Dict[str, Any]] = None,
    **extra: Any,
):
    """
    Add an assistant message with all 3 stages to a conversation. It takes the
    place of an unfinished one it completes (see runs.interrupted).

    Args:
        conversation_id: Conversation identifier
        stage1: List of individual model responses
        stage2: List of model rankings
        stage3: Final synthesized response
        council: Optional record of the council configuration that produced it
    """
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        message = {
            "role": "assistant",
            "stage1": stage1,
            "stage2": stage2,
            "stage3": stage3,
            "created_at": datetime.utcnow().isoformat(),
            **({"council": council} if council else {}),
            **extra,
        }
        last = conversation["messages"][-1] if conversation["messages"] else {}
        if last.get("unfinished") and all(r in stage1 for r in last["stage1"]) and all(r in stage2 for r in last["stage2"]):
            # The same answer, now with the steps it lacked. Nothing a model said is lost
            conversation["messages"].pop()
            message.update({k: last[k] for k in ("owner_rating",) if k in last})
        conversation["messages"].append(message)

        save_conversation(conversation)


def set_rating(conversation_id: str, index: int, rating: Dict[str, Any]) -> Dict[str, Any]:
    """The owner's opinion of an answer. The answer itself is never changed."""
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None or not 0 <= index < len(conversation["messages"]):
            raise ValueError("Answer not found")
        message = conversation["messages"][index]
        members = [r["model"] for r in message.get("stage1") or []]
        if message.get("role") != "assistant" or (rating.get("best") and rating["best"] not in members):
            raise ValueError("Answer not found")
        message["owner_rating"] = rating
        save_conversation(conversation)
        return rating


def delete_if_empty(conversation_id: str) -> None:
    """Remove a conversation that never got a message (a consultation that was refused)."""
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is not None and not conversation["messages"]:
            os.remove(get_conversation_path(conversation_id))


def final_answer(message: Dict[str, Any]) -> str:
    """The text that stands as the answer of a stored assistant message."""
    for r in reversed(message.get("rounds") or []):
        synthesis = r.get("synthesis") or {}
        if synthesis.get("response") and not synthesis.get("error"):
            return synthesis["response"]
    stage3 = message.get("stage3") or {}
    if stage3.get("response") and not stage3.get("error"):
        return stage3["response"]
    answers = message.get("stage1") or []
    if len(answers) == 1:
        return answers[0]["response"]
    if answers:
        return "\n\n".join(f"Answer {chr(65 + i)}:\n{r['response']}" for i, r in enumerate(answers))
    return (message.get("research") or {}).get("report", "")


def append_round(conversation_id: str, message_index: int, round_record: Dict[str, Any]):
    """
    Append an extended-council round to an assistant message. Earlier
    stages and rounds are never modified.
    """
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        message = conversation["messages"][message_index]
        if message.get("role") != "assistant":
            raise ValueError("Rounds can only be added to an assistant message")
        message.setdefault("rounds", []).append(round_record)
        save_conversation(conversation)


def update_conversation_title(conversation_id: str, title: str):
    """
    Update the title of a conversation.

    Args:
        conversation_id: Conversation identifier
        title: New title for the conversation
    """
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None:
            raise ValueError(f"Conversation {conversation_id} not found")

        conversation["title"] = title
        save_conversation(conversation)


def set_conversation_project(conversation_id: str, project_id: Optional[str]) -> Dict[str, Any]:
    with _lock:
        conversation = get_conversation(conversation_id)
        if conversation is None:
            raise ValueError(f"Conversation {conversation_id} not found")
        conversation["project_id"] = project_id
        save_conversation(conversation)
    return conversation
