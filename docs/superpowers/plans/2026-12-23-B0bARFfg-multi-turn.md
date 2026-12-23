# Multi-turn voice follow-ups (card #54, B0bARFfg) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** When the Nexx agent ends a reply with a question, the Voice PE reopens the mic, and the answer (no wake word) lands in the same conversation with the earlier turns as context. No mic reopen after "Done."

**Architecture:** Mainly `nexx_integration` (plus one prompt line in the Conversation add-on, chunk 3). The conversation entity moves from overriding `async_process` to HA's standard `_async_handle_message(user_input, chat_log)`: HA's base `ConversationEntity.async_process` opens the chat session and the per-`conversation_id` `ChatLog` (5-min expiry, same id the satellite reuses). We send the log's user/assistant text turns to the add-on as `messages` (field already in the `/api/conversation` contract, used by the app), add the reply to the log as `AssistantContent`, and return `continue_conversation=True` only when the reply ends with a question mark. The add-on stays stateless.

**Tech Stack:** Python, HA custom integration, pytest (pure-Python tests that load modules by path).

**Findings (phase 2):**
- Box: HA 2026.12.2, Voice PE fw 26.11.0 — both support `continue_conversation` (HA ≥ 2025.4).
- The add-on does not key history by `conversation_id` (card note assumed it might); it takes the history from the request. The integration sent only the current `text`, so every turn started fresh.
- HA's assist pipeline reuses the satellite's chat-session `conversation_id` for 5 min and sends the follow-up straight to the same agent when `continue_conversation` is true.

## Chunks

| # | Repo | Scope | status |
|---|---|---|---|
| 1 | nexx-integration | `core/chat_history.py` (pure helpers) + tests | done |
| 2 | nexx-integration | `conversation.py` → `_async_handle_message` + chat log + `continue_conversation` | done |
| 3 | nexx-conversation | prompt: a question to the user is the last sentence, ending in '?'; no offers of more actions (branch thomas/B0bARFfg-multi-turn, 97c05ec + 8d772fb) | done |
| 4 | box | dev tags, install, spoken test on the Voice PE (Local fallback pipeline) | done |

## Task 1: pure helpers

**Files:** Create `custom_components/nexx_integration/core/chat_history.py`; Test `tests/test_chat_history.py`.

- `history_messages(contents, max_messages=20) -> list[dict[str, str]]`: from ChatLog content objects (anything with `.role`, `.content`) keep `user`/`assistant` entries whose content is a non-empty string, as `{"role", "content"}`; keep the last `max_messages` (cost cap), and never start the window on an assistant turn.
- `asks_follow_up(text) -> bool`: reply stripped ends with `?`, `;` (Greek) or `？` (same rule as HA's `ChatLog.continue_conversation`).
- Tests: filtering, cap, window start, question/statement/empty/None.

## Task 2: conversation entity

**Files:** Modify `custom_components/nexx_integration/conversation.py`.

- Replace `async_process` with `_async_handle_message(self, user_input, chat_log)`; `conversation_id = chat_log.conversation_id`.
- Pass `messages=history_messages(chat_log.content)` to `addon_client.conversation` (current turn is already the last user entry).
- On success: `chat_log.async_add_assistant_content_without_tools(AssistantContent(agent_id=self.entity_id, content=response_text))`; return `ConversationResult(..., continue_conversation=asks_follow_up(response_text))`.
- On error: unchanged error result, `continue_conversation` False, nothing added to the log.

## Task 3: box test (spoken)

- Dev tag `v1.7.0-dev.54.1` (manifest first), install via HACS on the box.
- Pipeline on the test Voice PE: "Local fallback" with the Nexx agent (journaled, reverted at reset); mute the other satellites (journaled).
- Spoken: "Hey Jarvis, turn on the light" (ambiguous → agent asks which one) → answer without wake word → check the pipeline run: second run starts without wake word, same `conversation_id`, answer used the context. Then a plain command → reply "Done." → no follow-up run.

## Chunk 3: why the prompt line
Text check on the box (dev.54.1): history works ("The office" was answered in the context of "How many lights are in the room?"), but clarifications came back as "Which room do you mean? Please specify the area." or "... Let me know which room you mean if you want details." Neither ends with "?", so the mic would not reopen. One line in the REPLY LENGTH rule (`core/prompts.py`) asks for the question as the last sentence, nothing after it, and names "just ask" as an ending not to use. Test: `tests/core/test_prompts.py::test_a_question_to_the_user_is_the_last_sentence`.

## Progress log
- 2026-12-23: phase 2 done, plan written; chunks 1–2 built (TDD).
- 2026-12-23: integration v1.7.0-dev.54.1 on the box; text check found the question-shape gap; chunk 3 built, add-on v2.9.0-dev.54.1 building.
- 2026-12-23: spoken round A (old prompt): follow-up works (no wake word, same conversation_id, context used), but unrequested offers ("Would you like me to turn them all on?") reopened the mic for nothing → 8d772fb, add-on v2.9.0-dev.54.2.
- 2026-12-23: spoken round B (dev.54.2), "Local fallback" pipeline: "Hey Jarvis, are the yard lights on?" → "There are two yard areas: Backyard and Front Yard. Which one do you want to know about?" → (no wake word) "The front yard." → "The Frontyard Lights are off." → idle. Plain answers ("The temperature in the Batcave is 20°C.") keep the mic closed; silence after a reopen ends with "No text recognized" (no AI call).

## Results
- Works on HA 2026.12.2 + Voice PE fw 26.11.0 with the Nexx agent. The follow-up skips the wake word step (the satellite goes straight to listening, ~1.4 s of wake audio saved, and the user doesn't repeat themselves).
- Cost: the follow-up sends earlier turns (max 20 messages, 5-min window) as history: a few hundred extra input tokens on follow-ups only.
- Known limits: within HA's 5-min chat session, a new wake-word question on the same satellite also carries the earlier turns (HA's standard behaviour for LLM agents). STT misses seen are the local faster-whisper pipeline (Groq out of credits).

