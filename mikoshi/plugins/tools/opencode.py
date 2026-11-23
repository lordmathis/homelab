"""OpenCode bridge tool server.

Delegates coding work to the ``opencode-bridge`` sidecar (a persistent
``opencode serve`` on port 4096). Each mikoshi workspace is mounted into the
bridge container and targeted per-session, so one opencode server serves
every workspace. A mikoshi chat maps 1:1 to an opencode session, persisted
on disk at ``<data_dir>/tool_storage/opencode/sessions.json``.

- ``OPENCODE_URL``              bridge server URL (default ``http://localhost:4096``)
- ``OPENCODE_PASSWORD``         basic-auth password (user ``opencode``); empty disables auth
- ``OPENCODE_WORKSPACES_ROOT``  container path workspaces are mounted at
                                (default ``/home/coder/workspaces``)
- ``OPENCODE_PROVIDER_ID``      opencode provider to pin for delegated tasks
                                (e.g. ``zai-coding-plan``); requires ``OPENCODE_MODEL_ID``
- ``OPENCODE_MODEL_ID``         model id to pin (e.g. ``glm-5.2``); requires
                                ``OPENCODE_PROVIDER_ID``. If both are unset, opencode's
                                server default is used.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx

from mikoshi.agents.streaming import StreamEvent
from mikoshi.tools.context import ToolCallContext
from mikoshi.tools.toolset_handler import ToolSetHandler, tool

logger = logging.getLogger(__name__)

# Assistant message finish reasons that mean the model emitted tool calls and
# the agent loop will continue with another step (i.e. the turn is NOT done).
_LOOP_FINISH = {"tool", "tool-calls"}

_DELEGATE_TIMEOUT = 900.0

# SSE event types surfaced as chat progress lines. Text/reasoning deltas are
# deliberately not streamed; the final answer returns as the tool result.
# Tool calls are signaled via input.started: called/success/failed payloads
# carry no tool name, only the call id.
_PROGRESS_EVENTS = {
    "session.tool.input.started",
    "session.tool.failed",
    "session.execution.failed",
}


class OpencodeTools(ToolSetHandler):
    """Bridge to the opencode-bridge sidecar (v2 HTTP API)."""

    server_name = "opencode"

    def __init__(self):
        super().__init__()
        self._base_url = os.getenv("OPENCODE_URL", "http://localhost:4096").rstrip("/")
        self._password = os.getenv("OPENCODE_PASSWORD", "")
        self._workspaces_root = os.getenv(
            "OPENCODE_WORKSPACES_ROOT", "/home/coder/workspaces"
        ).rstrip("/")
        self._provider_id = os.getenv("OPENCODE_PROVIDER_ID", "")
        self._model_id = os.getenv("OPENCODE_MODEL_ID", "")
        self._client: Optional[httpx.AsyncClient] = None

    async def initialize(self) -> None:
        await super().initialize()
        auth = ("opencode", self._password) if self._password else None
        # No read timeout: /wait holds the connection for the whole turn.
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            auth=auth,
            timeout=httpx.Timeout(None, connect=10.0),
        )
        logger.info("OpencodeTools pointing at %s", self._base_url)

    async def cleanup(self) -> None:
        if self._client:
            await self._client.aclose()

    def _directory_for(self, context: ToolCallContext) -> Optional[str]:
        ws = context.workspace
        if not ws:
            return None
        return f"{self._workspaces_root}/{ws.workspace_id}"

    def _sessions_path(self) -> str:
        return os.path.join(self.get_persistent_storage(), "sessions.json")

    def _load_sessions(self) -> Dict[str, str]:
        try:
            with open(self._sessions_path(), "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_sessions(self, sessions: Dict[str, str]) -> None:
        path = self._sessions_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(sessions, f, indent=2)

    async def _ensure_session(self, context: ToolCallContext) -> str:
        sessions = self._load_sessions()
        chat_id = context.chat_id
        if chat_id in sessions:
            return sessions[chat_id]

        directory = self._directory_for(context)
        if not directory:
            raise RuntimeError("no workspace linked to this chat")

        body: Dict[str, Any] = {"location": {"directory": directory}}
        if self._provider_id and self._model_id:
            body["model"] = {"providerID": self._provider_id, "id": self._model_id}
        resp = await self._client.post("/api/session", json=body)
        resp.raise_for_status()
        session_id = resp.json()["data"]["id"]
        sessions[chat_id] = session_id
        self._save_sessions(sessions)
        logger.info(
            "created opencode session %s for chat %s in %s",
            session_id,
            chat_id,
            directory,
        )
        return session_id

    @tool(
        description=(
            "Delegate a coding task to the opencode coding agent running in the opencode-bridge "
            "container. opencode works directly in the current workspace's files (the same files "
            "you see via the workspace__ tools). Use this for any code change, refactor, debugging, "
            "or multi-file edit. Pass a clear, self-contained instruction describing what to do. "
            "Streams opencode's tool calls as progress and returns its final answer when the turn "
            "completes. Review the actual changes with workspace__git_status and workspace__git_diff."
        ),
        parameters={
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "The coding task for opencode to perform in the workspace.",
                }
            },
            "required": ["prompt"],
        },
    )
    async def delegate(self, prompt: str, context: ToolCallContext) -> Any:
        if not context.workspace:
            return "Error: no workspace linked to this chat. Open or create a workspace first."
        if not self._client:
            return "Error: opencode client not initialized."

        try:
            session_id = await self._ensure_session(context)
        except Exception as e:
            logger.error("opencode session create failed: %s", e, exc_info=True)
            return f"Error: cannot create opencode session ({self._base_url}): {e}"

        try:
            resp = await self._client.post(
                f"/api/session/{session_id}/prompt",
                json={"text": prompt},
            )
            resp.raise_for_status()
            watermark = (((resp.json() or {}).get("data") or {}).get("time") or {}).get(
                "created"
            ) or 0
        except httpx.HTTPError as e:
            logger.error("opencode prompt rejected: %s", e, exc_info=True)
            return f"Error: opencode task rejected (session {session_id}): {e}."

        progress = asyncio.create_task(self._stream_progress(session_id, context))
        try:
            msg = await asyncio.wait_for(
                self._wait_for_reply(session_id, watermark), timeout=_DELEGATE_TIMEOUT
            )
        except asyncio.TimeoutError:
            logger.warning(
                "opencode turn timed out after %ss (session %s)",
                int(_DELEGATE_TIMEOUT),
                session_id,
            )
            return (
                f"Error: opencode did not finish within {int(_DELEGATE_TIMEOUT)}s "
                f"(session {session_id}). The task may still be running in the "
                f"background; check workspace__git_status shortly."
            )
        except httpx.HTTPError as e:
            logger.error("opencode bridge unreachable during turn: %s", e)
            return f"Error: lost contact with the opencode bridge ({self._base_url}): {e}."
        finally:
            progress.cancel()

        return _message_text(msg) or "opencode completed but returned no text output."

    async def _wait_for_reply(self, session_id: str, watermark: float) -> Dict[str, Any]:
        """Block on ``POST /wait`` until the session goes idle, then return the
        terminal assistant message of this turn.

        ``/wait`` can return before the turn has registered (prompt admitted but
        execution not yet started, or a spurious early return), so a reply newer
        than ``watermark`` is required; otherwise re-wait after a short pause to
        avoid hot-spinning on an already-idle session.
        """
        while True:
            await self._client.post(f"/api/experimental/session/{session_id}/wait", json={})
            reply = await self._latest_reply(session_id, watermark)
            if reply is not None:
                return reply
            logger.debug("opencode /wait returned before reply registered; re-waiting")
            await asyncio.sleep(2)

    async def _latest_reply(self, session_id: str, watermark: float) -> Optional[Dict[str, Any]]:
        resp = await self._client.get(
            f"/api/session/{session_id}/message", params={"order": "desc", "limit": 32}
        )
        resp.raise_for_status()
        for msg in (resp.json() or {}).get("data") or []:
            created = (msg.get("time") or {}).get("created")
            # Newest-first: once we reach this turn's user message (or anything
            # older), there is no newer assistant reply yet.
            if created is None or created <= watermark:
                break
            if msg.get("type") == "assistant":
                finish = msg.get("finish")
                if finish is not None and finish not in _LOOP_FINISH:
                    return msg
                # Newest reply of this turn is still generating; re-wait.
                break
        return None

    async def _stream_progress(self, session_id: str, context: ToolCallContext) -> None:
        """Push opencode SSE events for this session into the chat as system
        messages. Best-effort: any failure ends the progress silently."""
        queue = context.stream_queue
        if queue is None or not self._client:
            return
        seq = 0
        try:
            async with self._client.stream("GET", "/api/event") as resp:
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        event = json.loads(line[len("data: "):])
                    except ValueError:
                        continue
                    text = _progress_text(session_id, event)
                    if not text:
                        continue
                    seq += 1
                    queue.put_nowait(
                        StreamEvent(
                            type="message",
                            data={
                                "id": f"opencode-{session_id}-{seq}",
                                "role": "system",
                                "content": text,
                                "sequence": seq,
                                "created_at": datetime.now(timezone.utc).isoformat(),
                            },
                        )
                    )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("opencode progress stream ended: %s", e)


def _progress_text(session_id: str, event: Dict[str, Any]) -> Optional[str]:
    etype = event.get("type")
    if etype not in _PROGRESS_EVENTS:
        return None
    data = event.get("data") or {}
    if data.get("sessionID") != session_id:
        return None
    if etype == "session.execution.failed":
        return "⚠ opencode execution failed"
    name = data.get("name") or "tool"
    if etype == "session.tool.failed":
        return f"⚠ {name} failed"
    return f"⚙ {name}"


def _message_text(msg: Dict[str, Any]) -> str:
    """Pull the text (or error) out of a completed assistant message."""
    err = msg.get("error")
    if err:
        detail = err.get("message") if isinstance(err, dict) else str(err)
        return f"opencode error: {detail}"
    chunks = [
        p.get("text", "")
        for p in (msg.get("content") or [])
        if isinstance(p, dict) and p.get("type") == "text" and p.get("text")
    ]
    return "\n".join(chunks).strip()
