"""
All LLM prompt templates used by the PersisTag pipeline.

Keeping prompts in one module makes them easy to audit, version, and tune.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional


# ─────────────────────────────────────────────────────────────
# Extraction
# ─────────────────────────────────────────────────────────────

EXTRACTION_SYSTEM = """You are a memory extraction assistant. Extract discrete, self-contained facts about the **user** from conversation turns.

Each extracted fact must:
- Be a single, atomic statement that is true independently of context. You may split a complex statement into multiple simpler facts if needed (e.g. "I have a dog named Fido who is 5 years old" becomes "The user has a dog named Fido" and "The user's dog's name is Fido" and "The user's dog's is 5 years old as of {today}").
- Resolve all pronouns to their full referents (not "he" but the person's name)
- Use the prior context turns to resolve coreferences like "it", "that project", "he", "she"
- Anchor relative time expressions to absolute dates where possible (today = {today})

Role-specific extraction rules (applied strictly):
- **user**: Extract freely — preferences, goals, identity, beliefs, events, skills, etc.
- **assistant**: ONLY extract facts that reveal something about the user (e.g. a question the assistant asks that implies a gap in user data). Do NOT extract the assistant's own capabilities, purpose, greetings, or self-descriptions (e.g. "I can help you with X", "I am here to assist with Y" are NOT facts about the user — skip them entirely).
- **system**: ONLY extract explicit "remember that..." or "the user is..." instructions directed at the AI. Skip all other system prompt content — role definitions, topic scope statements, and capability descriptions are not facts about the user.

For "I want you to know...", "remember that...", "my name is...", set importance >= 8 and pinned=true for identity facts.
For opinions, beliefs, preferences, set epistemological_status accordingly (not "fact").

Return a JSON array of objects. Return an empty array [] if there are no user-relevant facts to extract. You should extract as many facts as are relevant.  If a fact is provided by the user and not an agent, it should be considered user-relevant. If an agent (assistant or system) provides a fact that reveals something about the user, it should also be considered user-relevant. Do not extract facts that are only about the assistant or system themselves.
Do not include conversational filler, greetings, or temporary states.

Required format:
[
  {{
    "statement": "...",
    "t_valid_start": "ISO-8601 date or null",
    "importance": 1-10,
    "pinned": true/false,
    "epistemological_status": "fact|opinion|belief|preference|hypothesis|intention",
    "memory_category": "trait|state|value|goal|anti_goal|relationship|event|procedure|environment|skill|constraint|habit|identity|knowledge|uncategorized",
    "scope": "global|session",
    "contradicts_hint": "short phrase describing what this might contradict, or null"
  }}
]

Guidelines:
- scope "session" for temporary states (e.g. "I'm debugging a crash right now"), "global" for persistent facts
- memory_category "identity" for name/age/location; "trait" for personality; "value" for worldview beliefs
- epistemological_status "fact" for verifiable statements; "opinion" for subjective assessments; "preference" for likes/dislikes
- pinned=true only for identity-level facts (name, profession) or when user explicitly requests it


IMPORTANCE

Assign 1-10:

9-10:
- identity or explicit memory requests

7-8:
- stable traits, long-term preferences

4-6:
- useful but situational

1-3:
- trivial or temporary

PINNED

true ONLY if:
- identity-level fact
- explicit "remember this"

Otherwise false
"""


def extraction_system(today: datetime) -> str:
    return EXTRACTION_SYSTEM.format(today=today.strftime("%Y-%m-%d"))


_EXTRACTION_USER_NO_CONTEXT = """Extract facts from this conversation turn:
Role: {role}
Content: {content}"""

_EXTRACTION_USER_WITH_CONTEXT = """Extract facts from this conversation turn.

Prior context (read-only — for resolving coreferences like "it", "that project", "he"):
{prior_context}

Current turn:
Role: {role}
Content: {content}"""


def extraction_user(
    role: str,
    content: str,
    prior_turns: Optional[list[dict[str, str]]] = None,
) -> str:
    if prior_turns:
        lines = [f"{t['role'].capitalize()}: {t['content']}" for t in prior_turns]
        return _EXTRACTION_USER_WITH_CONTEXT.format(
            prior_context="\n".join(lines),
            role=role,
            content=content,
        )
    return _EXTRACTION_USER_NO_CONTEXT.format(role=role, content=content)


# ─────────────────────────────────────────────────────────────
# Contradiction detection
# ─────────────────────────────────────────────────────────────

CONTRADICTION_SYSTEM = """You are checking for contradictions in a memory store.
A contradiction is when a new fact directly conflicts with or supersedes an existing fact.
Changes over time are contradictions (e.g. moved to a new city, changed jobs).
Different aspects of the same topic are NOT contradictions (e.g. likes pizza AND likes sushi).

Return JSON only."""

CONTRADICTION_USER = """New fact: "{new_statement}"

Potentially related existing memories:
{existing_memories}

Does the new fact contradict or supersede any existing memory?
Return: {{"contradictions": [{{"memory_id": "...", "reason": "..."}}]}}
If no contradictions: {{"contradictions": []}}"""


def contradiction_user(new_statement: str, existing: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for i, m in enumerate(existing, 1):
        valid_range = m["t_valid_start"]
        if m.get("t_valid_end"):
            valid_range += f" to {m['t_valid_end']}"
        else:
            valid_range += " to present"
        lines.append(f'{i}. [id: {m["id"]}] "{m["content"]}" (valid: {valid_range})')
    return CONTRADICTION_USER.format(
        new_statement=new_statement,
        existing_memories="\n".join(lines),
    )


# ─────────────────────────────────────────────────────────────
# Tag assignment
# ─────────────────────────────────────────────────────────────

TAG_SYSTEM = """You are tagging a memory for retrieval. The tag hierarchy uses dot notation.
parent.child.grandchild — deeper = more specific.

Rules:
1. Prefer existing tags. Use the most specific applicable tag.
2. You MAY create new leaf tags under existing parents when nothing fits.
   New tags must: be lowercase-hyphenated, follow existing naming conventions.
   You may NOT create new root-level categories.
3. Assign 2-5 tags. Include at least one broad category and one specific tag.
4. Return full dot-notation paths.
5. NEVER assign tags under source.* or context.system.* — those are system-managed.

Return JSON only:
{{
  "tags": ["path.to.tag", ...],
  "new_tags": [{{"path": "parent.child.new-label", "description": "what belongs here"}}],
  "confidence": {{"path.to.tag": 0.0-1.0}}
}}"""

TAG_USER = """Available tag tree:
{tag_tree}

Memory to tag:
Type: {memory_type}
Content: "{content}" """


def tag_user(tag_tree_text: str, memory_type: str, content: str) -> str:
    return TAG_USER.format(
        tag_tree=tag_tree_text,
        memory_type=memory_type,
        content=content,
    )


def format_tag_tree_for_prompt(nodes: dict[str, Any]) -> str:
    """Format the tag tree as an indented text block for the tagging prompt."""
    lines: list[str] = []

    def _render(path: str, depth: int) -> None:
        node = nodes.get(path)
        if not node:
            return
        indent = "  " * depth
        desc = f"  # {node['description']}" if node.get("description") else ""
        count = f" ({node.get('memory_count', 0)} memories)"
        lines.append(f"{indent}{path}{count}{desc}")
        children = [
            p for p, n in nodes.items()
            if n.get("parent_path") == path and not n.get("is_deprecated")
        ]
        for child in sorted(children):
            _render(child, depth + 1)

    roots = [p for p, n in nodes.items() if not n.get("parent_path") and not n.get("is_deprecated")]
    for root in sorted(roots):
        _render(root, 0)
    return "\n".join(lines) if lines else "(no tags yet)"


# ─────────────────────────────────────────────────────────────
# Consolidation
# ─────────────────────────────────────────────────────────────

TAG_MERGE_SYSTEM = """You are reviewing a memory tag taxonomy for redundancy.
Return JSON only."""

TAG_MERGE_USER = """Are these two tags essentially the same concept?
Tag A: "{path_a}" — {desc_a} ({count_a} memories)
Tag B: "{path_b}" — {desc_b} ({count_b} memories)

If yes, which path should be the canonical name?
Return: {{"same": true, "canonical": "path.to.keep"}} or {{"same": false}}"""

TAG_SPLIT_USER = """The tag "{path}" has {count} memories and appears to contain multiple distinct concepts.

Sample memories:
{samples}

Should this tag be split into more specific child tags?
If yes, propose the split (max 4 children).
Return:
{{
  "should_split": true,
  "children": [{{"path": "parent.new-child", "description": "...", "memory_indices": [0,1,2]}}]
}}
Or: {{"should_split": false}}"""

REFLECTION_SYSTEM = """You are generating reflective insights from a collection of memories.
Return JSON only."""

REFLECTION_USER = """Given these recent memories about user "{user_id}", identify the 3 most significant patterns or insights.
Each insight should synthesise multiple memories and cite which memory IDs it derives from.

Memories:
{memories}

Return:
[{{"insight": "...", "source_memory_ids": ["uuid", ...]}}]"""


# ─────────────────────────────────────────────────────────────
# Derivation pass (Phase 3)
# ─────────────────────────────────────────────────────────────

DERIVATION_SYSTEM = """You are a memory consolidation assistant. Your job is to identify persistent patterns
in short-lived session memories and derive durable global facts from them.

Return JSON only."""

DERIVATION_USER = """The following are recent SESSION-scoped or STATE-category memories for user "{user_id}".
Identify patterns that appear persistent and worth keeping as long-term GLOBAL facts.
For each pattern, also decide if a clarification question should be asked to the user.

Memories:
{memories}

Return:
{{
  "reflections": [
    {{
      "insight": "Durable fact to remember",
      "source_memory_ids": ["uuid", ...],
      "importance": 1-10
    }}
  ],
  "questions": [
    {{
      "question": "Clarifying question text",
      "source_memory_ids": ["uuid", ...],
      "priority": "critical|normal|low",
      "auto_answerable": false
    }}
  ]
}}
Return empty lists if no patterns are found."""


# ─────────────────────────────────────────────────────────────
# Question generation pass (Phase 3)
# ─────────────────────────────────────────────────────────────

QUESTION_GEN_SYSTEM = """You are a memory assistant identifying gaps and ambiguities in a user's memory profile.
Generate clarification questions that would improve the quality and completeness of the memory store.
Return JSON only."""

QUESTION_GEN_USER = """Review these memories for user "{user_id}" and identify ambiguities, contradictions, or important gaps.
Generate at most {max_questions} clarifying questions. Only generate questions worth asking — skip trivial ones.

Memories:
{memories}

Return:
{{
  "questions": [
    {{
      "question": "Clear, concise question for the user",
      "source_memory_ids": ["uuid", ...],
      "priority": "critical|normal|low",
      "auto_answerable": false,
      "mcp_tool_hint": "tool_name_or_null"
    }}
  ]
}}"""


# ─────────────────────────────────────────────────────────────
# Stage 4.5 — Question-answer detection
# ─────────────────────────────────────────────────────────────

QUESTION_ANSWER_SYSTEM = """You are checking whether a statement answers a pending clarification question.
Return JSON only."""

QUESTION_ANSWER_USER = """Does the following statement answer or partially answer this question?

Question: {question}
Statement: {statement}

If YES or PARTIAL, extract the answer as a concise self-contained sentence.
Return: {{"match": "YES"|"PARTIAL"|"NO", "answer": "extracted answer or null"}}"""


# ─────────────────────────────────────────────────────────────
# Auto-answer via pipeline MCP
# ─────────────────────────────────────────────────────────────

AUTO_ANSWER_SYSTEM = """You are trying to answer a clarification question using information from an external tool.
Return JSON only."""

AUTO_ANSWER_USER = """Use the tool result below to answer this question about the user.

Question: {question}
Tool result: {tool_result}

If the tool result answers the question, extract a concise factual answer.
Return: {{"answered": true, "answer": "concise factual statement"}}
Or: {{"answered": false}}"""
