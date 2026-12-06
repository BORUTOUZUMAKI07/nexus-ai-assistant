"""Evidence conflict/dedupe resolution must rewrite prompt blocks, not headings.

The context assembler decides which evidence survives and which item loses a
conflict. These tests pin the second half of that contract: the decision has to
reach the *prompt* by rewriting the payload of the existing labelled blocks,
while keeping the block headings and the directives that travel with them.
Replacing the whole block with generic ``## Current verified facts`` headings
is the regression this guards against -- the model then disclaims evidence that
is sitting in its prompt.
"""
from __future__ import annotations

from backend.app.agents.orchestrator import nodes
from backend.app.services.context.assembler import ContextAssembler, ContextItem


def _assembled(items: list[ContextItem]):
    assembler = ContextAssembler(model="test-model", max_tokens=8000, reserve_tokens=0)
    return assembler.assemble(items, system_prompt="", user_request="")


def test_system_section_items_reach_the_system_message():
    """A section="system" item is part of the prompt, not trace-only metadata.

    Dropping it here silently removed the compiled system prompt for callers
    that hand the assembler the full message list (the /messages endpoints).
    """
    assembled = _assembled(
        [
            ContextItem(section="system", source="system", content="SYSTEM PROMPT"),
            ContextItem(
                section="recent_conversation",
                source="user",
                content="hello",
                metadata={"role": "user"},
            ),
        ]
    )

    assert assembled.messages[0]["role"] == "system"
    assert "SYSTEM PROMPT" in assembled.messages[0]["content"]
    assert assembled.trace["selected_count"] == 2


def _rag_entry(payload: str) -> str:
    boundary = nodes._UNTRUSTED_BOUNDARY
    return (
        "### Retrieved Local Context (RAG):\n"
        f'<{boundary} source="rag">\n{payload}\n</{boundary}>'
        "\n\n### Answer from the block above\n"
        "Those passages are the user's own indexed documents. Cite its [n] marker."
    )


def test_duplicate_payloads_are_collapsed_but_heading_and_directive_survive():
    first = "[1] (invoice.pdf, score=0.90) INV-2041 is due on 12 May."
    # Exact duplicate, same marker: the assembler hashes normalized content, so
    # this is the case it collapses. (Distinct [n] markers are distinct text and
    # are correctly kept as separate passages.)
    duplicate = "[1] (invoice.pdf, score=0.90) INV-2041 is due on 12 May."
    items = [
        ContextItem(
            section="current_facts",
            source="rag",
            content=first,
            item_id="c1",
            metadata={"block": "rag"},
        ),
        ContextItem(
            section="current_facts",
            source="rag",
            content=duplicate,
            item_id="c2",
            metadata={"block": "rag"},
        ),
    ]

    rendered = nodes._rewrite_evidence_blocks([_rag_entry(f"{first}\n{duplicate}")], _assembled(items))

    assert "### Retrieved Local Context (RAG):" in rendered
    assert "### Answer from the block above" in rendered
    assert "Cite its [n] marker." in rendered
    # The duplicate line is gone; one copy of the fact remains.
    assert rendered.count("INV-2041 is due on 12 May.") == 1


def test_conflicting_items_are_labelled_as_superseded_in_the_block():
    winner = "[1] The release ships on 12 May."
    loser = "[2] The release ships on 19 May."
    items = [
        ContextItem(
            section="current_facts",
            source="rag",
            content=winner,
            item_id="new",
            metadata={"block": "rag"},
            conflict_key="release-date",
        ),
        ContextItem(
            section="current_facts",
            source="rag",
            content=loser,
            item_id="old",
            metadata={"block": "rag"},
            conflict_key="release-date",
            status="historical",
        ),
    ]

    rendered = nodes._rewrite_evidence_blocks([_rag_entry(f"{winner}\n{loser}")], _assembled(items))

    assert winner in rendered
    assert loser in rendered
    # The losing item is still visible, but labelled so the model can weigh it.
    assert "[superseded by new]" in rendered


def test_a_fully_duplicated_block_is_removed_with_its_directive():
    line = "[1] (a.pdf, score=0.5) identical passage"
    # To model "block entirely dropped" we pass survivors that do not belong to
    # the rag block at all.
    survivors = [ContextItem(section="current_facts", source="memory", content="other", metadata={"block": "memory"})]

    rendered = nodes._rewrite_evidence_blocks(
        [_rag_entry(f"{line}\n{line}")], _assembled(survivors)
    )

    # No evidence + no directive: a directive pointing at nothing teaches the
    # model to ignore the next one.
    assert "Retrieved Local Context" not in rendered
    assert "Answer from the block above" not in rendered


# -- End-to-end: the rewrite reaches the model prompt ------------------------


class _Msg:
    def __init__(self, content: str, msg_type: str = "human") -> None:
        self.content = content
        self.type = msg_type


class _NoCritic:
    async def evaluate(self, **kwargs):
        return {"approved": True, "critique": ""}


async def test_duplicate_web_results_reach_the_model_only_once(monkeypatch):
    from backend.app.services.confidence.service import confidence_service

    captured: dict = {}

    async def fake_completion(**kwargs):
        captured.clear()
        captured.update(kwargs)
        return "The release is on 12 May."

    monkeypatch.setattr(nodes.ai_client, "completion", fake_completion)
    monkeypatch.setattr(nodes, "critic_subagent", _NoCritic())
    monkeypatch.setattr(
        confidence_service,
        "decide",
        lambda *a, **k: {
            "confidence": 0.95,
            "action": "answer",
            "grounded": True,
            "threshold": 0.6,
        },
    )

    repeated = {
        "title": "Release notes",
        "snippet": "Version 2.0 ships on 12 May.",
        "url": "https://example.test/release",
    }
    state = {
        "messages": [_Msg("When does version 2.0 ship?")],
        "user_id": "",
        "conversation_id": "c1",
        "trace_id": "",
        "mode": "normal",
        "system_prompt": "SYSTEM",
        "task_type": "general",
        "revision_count": 0,
        "citations": [],
        "tool_results": [
            {"tool_name": "web_search", "status": "success", "result": [repeated]},
            {"tool_name": "web_search", "status": "success", "result": [dict(repeated)]},
        ],
    }

    await nodes.synthesizer_node(state)

    everything = str(captured)
    assert "### Web Search Results (CRAG supplement):" in everything
    assert everything.count("Version 2.0 ships on 12 May.") == 1
